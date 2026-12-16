"""Tests herméticos del comparador de corridas RAG-uso."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import rag_usage_compare as compare


def _fixture(tmp_path: Path, *, arm: str, empty: bool = False) -> Path:
	ids = {"useful_budget": "u1", "distractor_budget": "d1"}
	initial = {
		"useful_budget": {"retrieved_count": 0, "used_count": 0, "reinforcement_score": 0.8},
		"distractor_budget": {"retrieved_count": 0, "used_count": 0, "reinforcement_score": 0.8},
	}
	final = {
		"useful_budget": {"retrieved_count": 3, "used_count": 1, "reinforcement_score": 0.83},
		"distractor_budget": {"retrieved_count": 10, "used_count": 0, "reinforcement_score": 0.82},
	}
	report = {
		"stamp": "20261207-000000",
		"trial": 1,
		"fixture_seed": 42,
		"commit": "0123456789abcdef",
		"arm": arm,
		"initial": initial,
		"final": final,
		"ids": ids,
	}
	manifest = tmp_path / f"RAG_USO_spark_{arm}_20261207-000000_t1_MANIFEST.json"
	manifest.write_text(json.dumps(report), encoding="utf-8")
	rows = [
		{"trial": 1, "turn": "t1", "answer": "" if empty else "H-1", "pass": True, "error": None},
		{"trial": 1, "turn": "t2", "answer": "ONP-2", "pass": True, "error": None},
	]
	(tmp_path / f"RAG_USO_spark_{arm}_20261207-000000.jsonl").write_text(
		"\n".join(json.dumps(row) for row in rows), encoding="utf-8"
	)
	return manifest


def test_summarize_separa_exposicion_de_uso(tmp_path):
	summary = compare.summarize(_fixture(tmp_path, arm="high"))

	assert summary["valid"] is True
	assert summary["exposure_per_retrieval"] == pytest.approx(0.002)  # (0.82 - 0.80) / 10 recuperaciones
	assert summary["max_exposed"] == ("distractor_budget", 0.82)
	assert summary["min_used"] == ("useful_budget", 1, 0.83)
	assert summary["exposure_beats_use"] is False


def test_summarize_marca_invalido_un_turno_vacio(tmp_path):
	summary = compare.summarize(_fixture(tmp_path, arm="high", empty=True))

	assert summary["valid"] is False
	assert summary["empty"] == 1
	assert summary["exposure_beats_use"] is False, "sin uso no se puede afirmar que lo adelante"


def test_render_resume_por_brazo(tmp_path):
	trials = [
		compare.summarize(_fixture(tmp_path, arm="treatment")),
	]
	text = compare.render(trials)

	assert "| brazo |" in text
	assert "**treatment**: 1 trial(s) válido(s)" in text
