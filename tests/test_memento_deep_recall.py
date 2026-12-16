"""Tests herméticos del ledger `deep_recall.log` (MEM-015 S-01 · D-M12)."""

from __future__ import annotations

import json
import math
import os
import stat
from datetime import datetime, timezone
from pathlib import Path

import pytest

from red_pill.memento.deep_recall import (
	LEDGER_NAME,
	aggregate,
	append_entry,
	compact_session,
	entry_weight,
	iter_ledgers,
	ledger_path,
	query_hash,
	read_entries,
	select_reascension,
)


def _ts(day: int) -> datetime:
	return datetime(2026, 12, day, tzinfo=timezone.utc)


def test_append_creates_private_jsonl_with_query_hash(tmp_path: Path) -> None:
	session = tmp_path / "s1"
	entry = append_entry(
		session,
		session_id="opencode:ses_x",
		note_ref="annotate/001-a.md",
		polaroid_ref="distill/001.md",
		query="  Secreto de Joan\tcon espacios ",
		now=_ts(10),
	)
	path = ledger_path(session)
	assert path.name == LEDGER_NAME
	assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
	raw = path.read_text(encoding="utf-8")
	assert "Secreto de Joan" not in raw
	assert entry["query_hash"] == query_hash("Secreto de Joan con espacios")
	assert entry["source"] == "deep_recall"
	assert entry["weight"] == 1.0
	assert entry["ts"] == "2026-12-10T00:00:00Z"
	read_back = read_entries(session)  # acepta dir o fichero
	assert read_back == [entry]
	assert read_entries(path) == [entry]


def test_append_is_append_only_and_read_skips_corrupt_lines(tmp_path: Path) -> None:
	session = tmp_path / "s1"
	append_entry(session, session_id="s", note_ref="annotate/001.md", query="a", now=_ts(1))
	append_entry(session, session_id="s", note_ref="annotate/002.md", query="b", source="operator", now=_ts(2))
	with ledger_path(session).open("a", encoding="utf-8") as fh:
		fh.write("{roto\n")
		fh.write(json.dumps({"ts": "basura", "note_ref": "x", "source": "operator"}) + "\n")
		fh.write(json.dumps({"ts": "2026-12-02T00:00:00Z", "note_ref": None, "source": "operator"}) + "\n")
	entries = read_entries(session)
	assert [e["note_ref"] for e in entries] == ["annotate/001.md", "annotate/002.md"]
	assert entries[1]["source"] == "operator"


def test_validation_rejects_bad_inputs(tmp_path: Path) -> None:
	session = tmp_path / "s1"
	with pytest.raises(ValueError):
		append_entry(session, session_id="s", note_ref="annotate/001.md", query="q", source="otro")
	with pytest.raises(ValueError):
		append_entry(session, session_id="s", query="q")
	with pytest.raises(ValueError):
		append_entry(session, session_id="s", note_ref="annotate/001.md")
	with pytest.raises(ValueError):
		append_entry(session, session_id="s", note_ref="/abs/001.md", query="q")
	with pytest.raises(ValueError):
		append_entry(session, session_id="s", note_ref="../escape.md", query="q")
	with pytest.raises(ValueError):
		append_entry(session, session_id="s", note_ref="annotate/001.md", query="q", weight=0)
	assert read_entries(session) == []


def test_weight_decays_exponentially_without_calendar_ttl(tmp_path: Path) -> None:
	session = tmp_path / "s1"
	append_entry(session, session_id="s", note_ref="annotate/001.md", query="q", now=_ts(1))
	entry = read_entries(session)[0]
	now = _ts(1).timestamp()
	assert entry_weight(entry, now=now, tau_days=90) == pytest.approx(1.0)
	after_90 = entry_weight(entry, now=now + 90 * 86400, tau_days=90)
	assert after_90 == pytest.approx(math.exp(-1.0))
	# Un año después sigue habiendo peso > 0: no hay purga por fecha; la decide el floor.
	assert entry_weight(entry, now=now + 365 * 86400, tau_days=90) > 0
	# Peso más reciente pesa más que uno viejo (ventana de relevancia, no reloj).
	append_entry(session, session_id="s", note_ref="annotate/002.md", query="q2", now=_ts(31))
	entries = read_entries(session)
	agg = aggregate(entries, now=_ts(31).timestamp(), tau_days=90, floor=0.0)
	assert agg["notes"]["annotate/002.md"]["weight"] == pytest.approx(1.0)
	assert agg["notes"]["annotate/001.md"]["weight"] < 1.0


def test_aggregate_recurrence_and_gates(tmp_path: Path) -> None:
	session = tmp_path / "s1"
	for day in (1, 2):
		append_entry(session, session_id="s", note_ref="annotate/001.md", polaroid_ref="distill/001.md", query="q", now=_ts(day))
	append_entry(session, session_id="s", note_ref="annotate/002.md", query="q2", now=_ts(3))
	entries = read_entries(session)
	now = _ts(3).timestamp()
	agg = aggregate(entries, now=now, floor=0.0)
	assert agg["notes"]["annotate/001.md"]["count"] == 2
	assert agg["polaroids"]["distill/001.md"]["count"] == 2
	assert agg["sessions"]["s"]["count"] == 3
	picked = select_reascension(entries, now=now)
	assert [c["ref"] for c in picked["notes"]] == ["annotate/001.md"]
	assert [c["ref"] for c in picked["polaroids"]] == ["distill/001.md"]
	assert [c["ref"] for c in picked["sessions"]] == ["s"]
	# Presupuesto 0 no devuelve nada (cota dura).
	assert select_reascension(entries, now=now, note_budget=0)["notes"] == []


def test_aggregate_floor_filters_decayed_entries(tmp_path: Path) -> None:
	session = tmp_path / "s1"
	append_entry(session, session_id="s", note_ref="annotate/001.md", query="q", now=_ts(1))
	entries = read_entries(session)
	now = _ts(1).timestamp() + 10 * 86400
	high_floor = aggregate(entries, now=now, tau_days=90, floor=0.95)
	low_floor = aggregate(entries, now=now, tau_days=90, floor=0.1)
	assert high_floor["notes"] == {}
	assert "annotate/001.md" in low_floor["notes"]


def test_compact_drops_resolved_and_below_floor_and_deletes_when_empty(tmp_path: Path) -> None:
	session = tmp_path / "s1"
	append_entry(session, session_id="s", note_ref="annotate/001.md", query="q1", now=_ts(1))
	append_entry(session, session_id="s", note_ref="annotate/002.md", query="q2", now=_ts(20))
	append_entry(session, session_id="s", note_ref="annotate/003.md", query="q3", now=_ts(20), source="operator")

	# Resuelta 002 por reascensión; 001 cae bajo floor (0.25) a los 129 días; 003 sobrevive.
	now = _ts(20).timestamp() + 110 * 86400
	summary = compact_session(session, now=now, floor=0.25, resolved_notes=["annotate/002.md"])
	assert summary == {
		"before": 3,
		"after": 1,
		"removed_resolved": 1,
		"removed_below_floor": 1,
		"deleted": False,
		"changed": True,
	}
	remaining = read_entries(session)
	assert [e["note_ref"] for e in remaining] == ["annotate/003.md"]
	assert remaining[0]["ts"] == "2026-12-20T00:00:00Z"  # no se reescribe ts/weight
	# Segunda pasada sin cambios: no toca el fichero.
	again = compact_session(session, now=now, floor=0.25)
	assert again["changed"] is False and again["after"] == 1

	# Resolver la última lo deja vacío y borra el fichero.
	gone = compact_session(session, now=now, floor=0.0, resolved_notes=["annotate/003.md"])
	assert gone["deleted"] is True
	assert not ledger_path(session).exists()
	# Sin fichero no revienta.
	assert compact_session(session, now=now)["before"] == 0


def test_compact_polaroid_resolution_and_iter_ledgers(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	s1 = root / "2026-12" / "opencode" / "s1"
	s2 = root / "2026-11" / "pi" / "s2"
	append_entry(s1, session_id="opencode:s1", polaroid_ref="distill/001.md", query="a", now=_ts(20))
	append_entry(s2, session_id="pi:s2", note_ref="annotate/001.md", query="b", now=_ts(20))
	found = iter_ledgers(root)
	assert found == sorted([s1 / LEDGER_NAME, s2 / LEDGER_NAME])
	summary = compact_session(s1, now=_ts(20).timestamp(), floor=0.0, resolved_polaroids=["distill/001.md"])
	assert summary["deleted"] is True
	assert s1 / LEDGER_NAME not in iter_ledgers(root) or not (s1 / LEDGER_NAME).exists()
	assert len(iter_ledgers(root)) == 1
