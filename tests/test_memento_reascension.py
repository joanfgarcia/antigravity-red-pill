"""Tests herméticos de reascensión de notas selladas ausentes (MEM-015 S-02)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pytest

from red_pill.memento.ascension import parse_refine, refine_point_id
from red_pill.memento.deep_recall import append_entry, ledger_path, read_entries
from red_pill.memento.reascension import detect_missing_sealed, reascend_missing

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
	def __init__(self, points: Dict[str, set] | None = None, *, fail_retrieve: bool = False):
		self.points = {k: set(v) for k, v in (points or {}).items()}
		self.fail_retrieve = fail_retrieve

	def collection_exists(self, name: str) -> bool:
		return name in self.points

	def retrieve(self, collection_name: str, ids: List[str], **_kwargs: Any) -> List[_Point]:
		if self.fail_retrieve:
			raise RuntimeError("qdrant down")
		return [_Point(pid) for pid in ids if pid in self.points.get(collection_name, set())]


class FakeMemoryManager:
	def __init__(self, points: Dict[str, set] | None = None, *, fail_retrieve: bool = False):
		self.client = FakeQdrantClient(points, fail_retrieve=fail_retrieve)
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
	dual_route: str = "work",
	approved: str = "true",
	title: str = "Nota curada",
	source_lines: str = SOURCE_LINES,
	point_id: str | None = None,
) -> tuple[Path, str]:
	session_dir = root / "2026-12" / "opencode" / "opencode-ses_test"
	note_dir = session_dir / "annotate"
	note_dir.mkdir(parents=True, exist_ok=True)
	path = note_dir / name
	pid = point_id or refine_point_id(SESSION_ID, source_lines, path.stem)
	path.write_text(
		NOTE_TEMPLATE.format(
			source_lines=source_lines,
			significance=significance,
			title=title,
			dual_route=dual_route,
			approved=approved,
			point_id=pid,
			body=body,
		),
		encoding="utf-8",
	)
	return path, pid


def test_detect_missing_filters_quality_and_keeps_live(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	_path_live, pid_live = _write_note(root, "001-live.md", source_lines="memento/index.md#l1-9")
	_path_missing, pid_missing = _write_note(root, "002-missing.md", significance=0.81)
	_write_note(root, "003-noise.md", dual_route="none", source_lines="memento/index.md#l20-30")
	_write_note(root, "004-rejected.md", approved="false", source_lines="memento/index.md#l31-40")
	_write_note(root, "005-notitle.md", title="", source_lines="memento/index.md#l41-50")
	_write_note(root, "006-low.md", significance=0.30, source_lines="memento/index.md#l51-60")

	mm = FakeMemoryManager(points={"work_memories": {pid_live}})
	stats = detect_missing_sealed(root, mm)

	assert stats["sealed"] == 6
	assert stats["live"] == 1
	assert stats["missing"] == 1
	assert stats["sessions_missing"] == 1
	assert stats["candidates"][0]["point_id"] == pid_missing
	assert stats["candidates"][0]["path"].endswith("002-missing.md")
	assert stats["filtered"] == {
		"dual_route_none": 1,
		"validator_rejected": 1,
		"no_title": 1,
		"below_threshold": 1,
	}


def test_dry_run_reports_without_writing(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	path, _pid = _write_note(root, "001-missing.md")
	before = path.read_text(encoding="utf-8")
	mm = FakeMemoryManager(points={"work_memories": set()})

	stats = reascend_missing(root, FakeRegistry(), memory_manager=mm, dry_run=True)

	assert stats["would_reascend"] == 1
	assert stats["reascended"] == 0
	assert mm.calls == []
	assert path.read_text(encoding="utf-8") == before


def test_reascend_restores_same_point_id_and_compacts_ledger(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	path, pid = _write_note(root, "001-missing.md")
	session_dir = path.parent.parent
	append_entry(
		session_dir,
		session_id=SESSION_ID,
		source="operator",
		note_ref="annotate/001-missing.md",
		query="memoria curada",
	)
	mm = FakeMemoryManager(points={"work_memories": set()})
	registry = FakeRegistry()

	stats = reascend_missing(root, registry, memory_manager=mm, dry_run=False, budget=5)

	assert stats["reascended"] == 1
	assert stats["errores"] == 0
	assert len(mm.calls) == 1
	assert mm.calls[0]["point_id"] == pid
	assert pid in mm.client.points["work_memories"]
	fm, _body = parse_refine(path.read_text(encoding="utf-8"))
	assert fm["ascended"] is True
	assert fm["ascended_point_id"] == pid
	assert registry.saved == 1
	# La entrada resuelta se compacta; si el ledger queda vacío se borra.
	assert read_entries(ledger_path(session_dir)) == []
	assert not ledger_path(session_dir).exists()

	# Segunda pasada: ya está vivo → nada que reascender.
	again = reascend_missing(root, registry, memory_manager=mm, dry_run=False, budget=5)
	assert again["missing"] == 0
	assert again["reascended"] == 0


def test_budget_truncates_by_significance(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	_low, pid_low = _write_note(root, "001-low.md", significance=0.61, source_lines="memento/index.md#l1-9")
	_high, pid_high = _write_note(root, "002-high.md", significance=0.93)
	mm = FakeMemoryManager(points={"work_memories": set()})

	dry = reascend_missing(root, FakeRegistry(), memory_manager=mm, dry_run=True, budget=1)
	assert dry["would_reascend"] == 1
	assert dry["pending_over_budget"] == 1
	assert dry["selected"][0].endswith("002-high.md")

	real = reascend_missing(root, FakeRegistry(), memory_manager=mm, dry_run=False, budget=1)
	assert real["reascended"] == 1
	assert pid_high in mm.client.points["work_memories"]
	assert pid_low not in mm.client.points["work_memories"]


def test_retrieve_failure_is_fail_closed(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	_write_note(root, "001-missing.md")
	mm = FakeMemoryManager(points={"work_memories": set()}, fail_retrieve=True)

	stats = detect_missing_sealed(root, mm)

	assert stats["missing"] == 0
	assert stats["unknown"] == 1
	assert stats["unknown_errors"] > 0


@pytest.mark.parametrize("budget", [0, 1, 25])
def test_budget_never_negative_or_crashing(tmp_path: Path, budget: int) -> None:
	root = tmp_path / "memento"
	mm = FakeMemoryManager(points={"work_memories": set()})
	stats = reascend_missing(root, FakeRegistry(), memory_manager=mm, dry_run=True, budget=budget)
	assert stats["reascended"] == 0
