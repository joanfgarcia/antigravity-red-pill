"""Tests herméticos del fallback de reascensión desde raw (MEM-015 S-04 · D-M17)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from red_pill.memento.deep_recall import append_entry, ledger_path, read_entries
from red_pill.memento.raw_fallback import (
	plan_raw_fallback,
	raw_fallback_pass,
	raw_point_id,
	reascend_from_raw,
)
from red_pill.metabolism.phases.deep_sleep import deep_sleep_pass

SESSION_ID = "opencode:ses_raw"
SOURCE_LINES = "memento/index.md#l1-20"
SECRET = "sk-testsecret0123456789abcdefgh"
RAW_TEXT = (
	"El Operador y yo repasamos la arquitectura de la memoria jerárquica y el "
	"sentido del archivo en disco. Quedó claro que las notas curadas van "
	f"primero y el raw es red de seguridad. Token de prueba: {SECRET}."
)

NOTE_TEMPLATE = """---
session_id: opencode:ses_raw
source: opencode
distill_ref: distill/001-x.md
source_lines: memento/index.md#l1-20
significance: {significance}
emotion: teal
intensity: 0.4
title: "Nota curada"
title_version: v1
dual_route: work
validator_approved: true
texture: {{"theme": "memoria_curada", "relics": ["El archivo es Memento"]}}
ascended: false
---

Una reflexión curada sobre la memoria y su curaduría técnica.
"""


class _Point:
	def __init__(self, pid: str):
		self.id = pid


class FakeQdrantClient:
	def __init__(self, points: Dict[str, set] | None = None):
		self.points = {k: set(v) for k, v in (points or {}).items()}

	def collection_exists(self, name: str) -> bool:
		return name in self.points

	def retrieve(self, collection_name: str, ids: List[str], **_kwargs: Any) -> List[_Point]:
		return [_Point(pid) for pid in ids if pid in self.points.get(collection_name, set())]


class FakeMemoryManager:
	def __init__(self, points: Dict[str, set] | None = None):
		self.client = FakeQdrantClient(points)
		self.calls: List[dict] = []

	def _ensure_collection(self, name: str) -> None:
		self.client.points.setdefault(name, set())

	def add_memory(self, **kwargs: Any) -> str:
		self.calls.append(kwargs)
		pid = kwargs.get("point_id") or "generated-id"
		self.client.points.setdefault(kwargs.get("collection", "work_memories"), set()).add(pid)
		return pid


class FakeRegistry:
	def __init__(self):
		self.entries: List[tuple] = []
		self.saved = 0

	def upsert(self, source: str, session_id: str, entry: dict) -> None:
		self.entries.append((source, session_id, entry))

	def save(self) -> None:
		self.saved += 1


def _session_dir(root: Path) -> Path:
	return root / "2026-12" / "opencode" / "opencode-ses_raw"


def _write_raw(session_dir: Path, text: str = RAW_TEXT) -> None:
	raw_dir = session_dir / "raw"
	raw_dir.mkdir(parents=True, exist_ok=True)
	part = ["msg_1", json.dumps({"type": "text", "text": text})]
	(raw_dir / "raw.json").write_text(json.dumps({"session_id": "ses_raw", "part_rows": [part]}), encoding="utf-8")


def _write_note(session_dir: Path, name: str = "001-curada.md", significance: float = 0.7) -> Path:
	path = session_dir / "annotate" / name
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(NOTE_TEMPLATE.format(significance=significance), encoding="utf-8")
	return path


def _entry(session_dir: Path, ref: str = "annotate/001-curada.md", *, n: int = 1, source: str = "deep_recall") -> None:
	for _ in range(n):
		append_entry(
			session_dir,
			session_id=SESSION_ID,
			source=source,
			note_ref=ref,
			query="memoria",
		)


def test_no_notes_recurrent_reascends_from_raw_and_scrubs(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	session_dir = _session_dir(root)
	_write_raw(session_dir)
	_entry(session_dir, "annotate/no-existe.md", n=3)
	mm = FakeMemoryManager()
	registry = FakeRegistry()

	plan = plan_raw_fallback(root)
	assert [c["reason"] for c in plan["selected"]] == ["no_notes"]

	dry = raw_fallback_pass(root, registry, memory_manager=mm, dry_run=True)
	assert dry["would_reascend"] == 1
	assert dry["reascended"] == 0
	assert mm.calls == []
	assert len(read_entries(ledger_path(session_dir))) == 3

	stats = raw_fallback_pass(root, registry, memory_manager=mm, dry_run=False)
	assert stats["reascended"] == 1
	assert stats["errores"] == 0
	assert len(mm.calls) == 1
	call = mm.calls[0]
	assert call["point_id"] == raw_point_id(SESSION_ID)
	assert call["metadata"]["hub_synthesized_from"] == "memento_raw"
	assert call["metadata"]["fallback_reason"] == "no_notes"
	assert call["metadata"]["raw_kind"] == "verbatim"
	assert "[SECRET_REDACTED]" in call["text"]
	assert SECRET not in call["text"]
	assert not ledger_path(session_dir).exists()
	assert registry.saved == 1
	assert registry.entries[0][2]["hub_synthesized_from"] == "memento_raw"


def test_notes_sufficient_blocks_raw_fallback(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	session_dir = _session_dir(root)
	_write_raw(session_dir)
	_write_note(session_dir)
	_entry(session_dir, "annotate/001-curada.md", n=3)

	plan = plan_raw_fallback(root)
	assert plan["selected"] == []
	assert plan["skipped"].get("notes_sufficient") == 1


def test_operator_mark_triggers_raw_even_with_one_entry(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	session_dir = _session_dir(root)
	_write_raw(session_dir)
	_write_note(session_dir)
	_entry(session_dir, "annotate/001-curada.md", source="operator")

	plan = plan_raw_fallback(root)
	assert [c["reason"] for c in plan["selected"]] == ["operator_mark"]


def test_high_significance_triggers_raw(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	session_dir = _session_dir(root)
	_write_raw(session_dir)
	_entry(session_dir, "annotate/no-existe.md", n=1)

	plan = plan_raw_fallback(root, session_significance={SESSION_ID: 0.85})
	assert [c["reason"] for c in plan["selected"]] == ["high_significance"]


def test_reconstructed_raw_is_rejected(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	session_dir = _session_dir(root)
	raw_dir = session_dir / "raw"
	raw_dir.mkdir(parents=True)
	(raw_dir / "reconstructed.md").write_text("texto reconstruido " * 20, encoding="utf-8")
	_entry(session_dir, "annotate/no-existe.md", n=3)

	plan = plan_raw_fallback(root)
	assert plan["selected"] == []
	assert plan["skipped"].get("raw_reconstructed") == 1


def test_budget_and_already_live_is_idempotent(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	for idx in range(2):
		sid = f"opencode:ses_raw{idx}"
		sd = root / "2026-12" / "opencode" / f"opencode-ses_raw{idx}"
		_write_raw(sd, RAW_TEXT + f" Sesión {idx}.")
		for _ in range(3):
			append_entry(sd, session_id=sid, source="deep_recall", note_ref="annotate/x.md", query="q")

	plan = plan_raw_fallback(root, budget=1)
	assert len(plan["selected"]) == 1
	assert plan["pending_over_budget"] == 1

	mm = FakeMemoryManager()
	stats = raw_fallback_pass(root, FakeRegistry(), memory_manager=mm, dry_run=False, budget=2, compact_ledgers=False)
	assert stats["reascended"] == 2
	assert len(mm.calls) == 2

	again = raw_fallback_pass(root, FakeRegistry(), memory_manager=mm, dry_run=False, budget=2, compact_ledgers=False)
	assert again["reascended"] == 0
	assert again["already_live"] == 2
	assert len(mm.calls) == 2


def test_short_raw_does_not_ascend(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	session_dir = _session_dir(root)
	_write_raw(session_dir, "breve")
	result = reascend_from_raw(session_dir, SESSION_ID, memory_manager=FakeMemoryManager())
	assert result["ascended"] is False
	assert result["reason"] == "raw_too_short"


def test_deep_sleep_pass_integrates_raw_fallback(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	session_dir = _session_dir(root)
	_write_raw(session_dir)
	_entry(session_dir, "annotate/no-existe.md", n=3)
	mm = FakeMemoryManager()
	registry = FakeRegistry()

	dry = deep_sleep_pass(root, registry, memory_manager=mm, dry_run=True)
	assert dry["raw_would_reascend"] == 1
	assert dry["raw_reascended"] == 0
	assert mm.calls == []

	stats = deep_sleep_pass(root, registry, memory_manager=mm, dry_run=False)
	assert stats["reascended"] == 0
	assert stats["raw_reascended"] == 1
	assert stats["raw"]["reascended"] == 1
	assert len(mm.calls) == 1
	assert mm.calls[0]["metadata"]["hub_synthesized_from"] == "memento_raw"
