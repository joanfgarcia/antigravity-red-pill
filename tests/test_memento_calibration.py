"""Tests herméticos de calibración fina (MEM-015 S-05)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from red_pill.memento.deep_recall import (
	DEFAULT_FLOOR,
	DEFAULT_TAU_DAYS,
	append_entry,
	ledger_path,
	read_entries,
)
from red_pill.memento.raw_fallback import plan_raw_fallback


def _load_script() -> object:
	path = Path(__file__).resolve().parents[1] / "scripts" / "deep_recall_calibrate.py"
	spec = importlib.util.spec_from_file_location("deep_recall_calibrate", path)
	module = importlib.util.module_from_spec(spec)
	assert spec and spec.loader
	spec.loader.exec_module(module)
	return module


def test_floor_horizon_is_about_125_days() -> None:
	mod = _load_script()
	horizon = mod.floor_horizon_days(DEFAULT_TAU_DAYS, DEFAULT_FLOOR, 1.0)
	assert round(horizon, 1) == 124.8


def test_high_significance_boundary_is_inclusive_at_080(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	sd = root / "2026-12" / "opencode" / "opencode-ses_sig"
	(sd / "raw").mkdir(parents=True)
	(sd / "raw" / "raw.json").write_text(
		json.dumps({"part_rows": [["m", json.dumps({"type": "text", "text": "Contenido de prueba suficientemente largo para el raw."})]]}),
		encoding="utf-8",
	)
	append_entry(sd, session_id="opencode:ses_sig", source="deep_recall", note_ref="annotate/x.md", query="q")

	below = plan_raw_fallback(root, session_significance={"opencode:ses_sig": 0.799})
	assert below["selected"] == []
	assert below["skipped"].get("below_gate") == 1

	at = plan_raw_fallback(root, session_significance={"opencode:ses_sig": 0.8})
	assert [c["reason"] for c in at["selected"]] == ["high_significance"]


def test_budget_caps_and_operator_first(tmp_path: Path) -> None:
	root = tmp_path / "memento"
	for idx in range(5):
		sid = f"opencode:ses_b{idx}"
		sd = root / "2026-12" / "opencode" / f"opencode-ses_b{idx}"
		(sd / "raw").mkdir(parents=True)
		(sd / "raw" / "raw.json").write_text(
			json.dumps({"part_rows": [["m", json.dumps({"type": "text", "text": f"Raw de la sesión {idx} con cuerpo sobrado para pasar el mínimo."})]]}),
			encoding="utf-8",
		)
		for _ in range(3):
			append_entry(sd, session_id=sid, source="deep_recall", note_ref="annotate/x.md", query="q")
	# La sesión 4 lleva marca explícita: debe ir primera aunque tenga menos peso.
	append_entry(root / "2026-12" / "opencode" / "opencode-ses_b4", session_id="opencode:ses_b4", source="operator", note_ref="annotate/x.md", query="q")

	plan = plan_raw_fallback(root)
	assert len(plan["selected"]) == 3
	assert plan["selected"][0]["session_id"] == "opencode:ses_b4"
	assert plan["selected"][0]["reason"] == "operator_mark"
	assert plan["pending_over_budget"] == 2


def test_report_read_only_and_counts(tmp_path: Path) -> None:
	mod = _load_script()
	root = tmp_path / "memento"
	sd = root / "2026-12" / "opencode" / "opencode-ses_rep"
	(sd / "raw").mkdir(parents=True)
	(sd / "raw" / "raw.json").write_text(
		json.dumps({"part_rows": [["m", json.dumps({"type": "text", "text": "Raw de sesión sin notas para el censo de preparación."})]]}),
		encoding="utf-8",
	)
	for _ in range(3):
		append_entry(sd, session_id="opencode:ses_rep", source="deep_recall", note_ref="annotate/x.md", query="q")

	before = ledger_path(sd).read_text(encoding="utf-8")
	data = mod.report(root)
	assert data["ledgers"] == 1
	assert data["entries"] == 3
	assert data["entries_over_floor"] == 3
	assert data["raw_readiness"]["sessions"] == 1
	assert data["raw_readiness"]["counts"]["raw:verbatim"] == 1
	assert data["raw_readiness"]["counts"]["notes:none"] == 1
	assert len(read_entries(sd)) == 3
	assert ledger_path(sd).read_text(encoding="utf-8") == before
