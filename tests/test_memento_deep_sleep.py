"""Tests herméticos de la fase deep_sleep guiada por ledger (MEM-015 S-03)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from red_pill.memento.ascension import parse_refine, refine_point_id
from red_pill.memento.deep_recall import append_entry, ledger_path, read_entries
from red_pill.metabolism.phases.deep_sleep import deep_sleep_pass, plan_deep_sleep

SESSION_ID = "opencode:ses_test"
SOURCE_LINES = "memento/index.md#l10-40"

NOTE_TEMPLATE = """---
session_id: opencode:ses_test
source: opencode
distill_ref: distill/001-x.md
source_lines: {source_lines}
significance: {significance}
emotion: teal
intensity: 0.4
title: "{title}"
title_version: v1
dual_route: {dual_route}
validator_approved: {approved}
texture: {{"theme": "memoria_curada", "relics": ["El archivo es Memento"]}}
ascended: true
ascended_at: "2026-12-01T00:00:00+00:00"
ascended_to: work_memories
ascended_point_id: "{point_id}"
---

{body}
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

	def add_memory(self, **kwargs: Any) -> str:
		self.calls.append(kwargs)
		pid = kwargs.get("point_id") or "generated-id"
		self.client.points.setdefault(kwargs.get("collection", "work_memories"), set()).add(pid)
		return pid


class FakeRegistry:
	def __init__(self):
		self.saved = 0

	def upsert(self, source: str, session_id: str, entry: dict) -> None:
		pass

	def save(self) -> None:
		self.saved += 1


def _write_note(
	root: Path,
	name: str,
	*,
	body: str = "Una reflexión personal sobre el sentido de la memoria y su curaduría técnica.",
	significance: float = 0.72,
) -> tuple[Path, Path, str]:
	session_dir = root / "2026-12" / "opencode" / "opencode-ses_test"
	note_dir = session_dir / "annotate"
	note_dir.mkdir(parents=True, exist_ok=True)
	path = note_dir / name
	pid = refine_point_id(SESSION_ID, SOURCE_LINES, path.stem)
	path.write_text(
		NOTE_TEMPLATE.format(
			source_lines=SOURCE_LINES,
			significance=significance,
			title="Nota curada",
			dual_route="work",
			approved="true",
			point_id=pid,
			body=body,
		),
		encoding="utf-8",
	)
	return path, session_dir, pid


def _ledger_entry(session_dir: Path, ref: str, *, weight: float = 1.0, source: str = "deep_recall") -> None:
	append_entry(
		session_dir,
		session_id=SESSION_ID,
		source=source,
		note_ref=ref,
		query="memoria curada",
		weight=weight,
	)


def test_plan_selects_recurrent_notes_and_ignores_single_hit(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	_recurrent, session_dir, _pid = _write_note(root, "001-recurrent.md")
	_once, _sd, _pid2 = _write_note(root, "002-once.md")
	_ledger_entry(session_dir, "annotate/001-recurrent.md")
	_ledger_entry(session_dir, "annotate/001-recurrent.md")
	_ledger_entry(session_dir, "annotate/002-once.md")

	plan = plan_deep_sleep(root)

	assert plan["ledgers"] == 1
	assert plan["entries"] == 3
	assert [c["ref"] for c in plan["selected"]] == ["annotate/001-recurrent.md"]
	assert plan["selected"][0]["count"] == 2
	assert plan["pending_over_budget"] == 0


def test_plan_skips_missing_notes_and_respects_budget(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	_hi, session_dir, _p1 = _write_note(root, "001-three.md")
	_lo, _sd, _p2 = _write_note(root, "002-two.md")
	for _ in range(3):
		_ledger_entry(session_dir, "annotate/001-three.md")
	for _ in range(2):
		_ledger_entry(session_dir, "annotate/002-two.md")
	for _ in range(4):
		_ledger_entry(session_dir, "annotate/999-missing.md")

	plan = plan_deep_sleep(root, budget=1)

	assert plan["candidates"] != []
	assert plan["selected"][0]["ref"] == "annotate/001-three.md"
	assert plan["pending_over_budget"] == 1
	assert all(c["ref"] != "annotate/999-missing.md" for c in plan["candidates"])


def test_dry_run_does_not_write_or_compact(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	_note, session_dir, _pid = _write_note(root, "001-recurrent.md")
	_ledger_entry(session_dir, "annotate/001-recurrent.md")
	_ledger_entry(session_dir, "annotate/001-recurrent.md")
	mm = FakeMemoryManager(points={"work_memories": set()})

	stats = deep_sleep_pass(root, FakeRegistry(), memory_manager=mm, dry_run=True, budget=5)

	assert stats["would_reascend"] == 1
	assert stats["reascended"] == 0
	assert stats["ledgers_compacted"] == 0
	assert mm.calls == []
	assert len(read_entries(ledger_path(session_dir))) == 2


def test_real_pass_reascends_same_point_id_and_compacts_ledger(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	path, session_dir, pid = _write_note(root, "001-recurrent.md")
	_ledger_entry(session_dir, "annotate/001-recurrent.md")
	_ledger_entry(session_dir, "annotate/001-recurrent.md")
	mm = FakeMemoryManager(points={"work_memories": set()})
	registry = FakeRegistry()

	stats = deep_sleep_pass(root, registry, memory_manager=mm, dry_run=False, budget=5)

	assert stats["reascended"] == 1
	assert stats["errores"] == 0
	assert stats["ledgers_compacted"] == 1
	assert len(mm.calls) == 1
	assert mm.calls[0]["point_id"] == pid
	assert pid in mm.client.points["work_memories"]
	fm, _body = parse_refine(path.read_text(encoding="utf-8"))
	assert fm["ascended"] is True
	assert fm["ascended_point_id"] == pid
	assert registry.saved == 1
	assert not ledger_path(session_dir).exists()


def test_sleep_phase_order_and_recipe_indices_match() -> None:
	from red_pill.metabolism.phases import SLEEP_PHASES

	assert isinstance(SLEEP_PHASES[0], object)
	assert SLEEP_PHASES[0].name == "deep_sleep"
	assert SLEEP_PHASES[1].name == "consolidation"


def test_silence_when_no_ledgers_or_no_recurrence(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	root.mkdir()
	stats = deep_sleep_pass(root, FakeRegistry(), memory_manager=FakeMemoryManager(), dry_run=False)
	assert stats["candidates"] == 0
	assert stats["reascended"] == 0

	_note, session_dir, _pid = _write_note(root, "001-once.md")
	_ledger_entry(session_dir, "annotate/001-once.md")
	stats2 = deep_sleep_pass(root, FakeRegistry(), memory_manager=FakeMemoryManager(), dry_run=False)
	assert stats2["selected"] == 0
	assert stats2["reascended"] == 0


def test_sleep_phase_minion_runs_deep_sleep_at_index_zero(tmp_path: Path, monkeypatch) -> None:
	"""Extremo a extremo del minion `sleep_phase`: `phase_index: 0` del DAG de
	sueño ejecuta de verdad `deep_sleep` (no una fase falsa) y reasciende la
	nota recurrente del ledger con su mismo point_id."""
	import asyncio

	import red_pill.core.paths as paths
	import red_pill.memento as memento_pkg
	import red_pill.memento.registry as registry_mod
	import red_pill.memory as memory_mod
	import red_pill.swarm.agents.sleep_minions as sleep_minions_mod
	from red_pill.swarm.agents.sleep_minions import SleepPhaseMinion

	root = tmp_path / "memento"
	path, session_dir, pid = _write_note(root, "001-recurrent.md")
	_ledger_entry(session_dir, "annotate/001-recurrent.md")
	_ledger_entry(session_dir, "annotate/001-recurrent.md")
	mm = FakeMemoryManager(points={"work_memories": set()})
	registry = FakeRegistry()

	monkeypatch.setattr(paths, "get_state_dir", lambda: tmp_path / "state")
	monkeypatch.setattr(memento_pkg, "get_memento_root", lambda: root)
	monkeypatch.setattr(registry_mod, "MementoRegistry", lambda: registry)
	monkeypatch.setattr(memory_mod, "MemoryManager", lambda: mm)
	monkeypatch.setattr(sleep_minions_mod, "_read_state", lambda: (0, {}))

	result = asyncio.run(SleepPhaseMinion().execute("", phase_index=0))

	assert result["status"] == "success"
	assert result["phase"] == "deep_sleep"
	assert result["phase_index"] == 0
	assert result["total_processed"] == 1
	assert result["metrics"]["deep_sleep"] == 1
	assert mm.calls and mm.calls[0]["point_id"] == pid
	fm, _body = parse_refine(path.read_text(encoding="utf-8"))
	assert fm["ascended"] is True
	assert fm["ascended_point_id"] == pid
	assert not ledger_path(session_dir).exists()
