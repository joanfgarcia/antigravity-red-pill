"""Ledger de tejidos (TIS) — registro de parámetros aplicados."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "memento_tissue.py"
_spec = importlib.util.spec_from_file_location("memento_tissue", _SCRIPT)
assert _spec and _spec.loader
tissue = importlib.util.module_from_spec(_spec)
sys.modules["memento_tissue"] = tissue
_spec.loader.exec_module(tissue)


def test_params_hash_es_estable_y_sensible():
	a = {"MEMENTO_ANNOTATE_CHUNK_CHARS": 4000, "n_ctx": 10240}
	b = {"n_ctx": 10240, "MEMENTO_ANNOTATE_CHUNK_CHARS": 4000}
	c = {"MEMENTO_ANNOTATE_CHUNK_CHARS": 5000, "n_ctx": 10240}
	assert tissue._params_hash(a) == tissue._params_hash(b)
	assert tissue._params_hash(a) != tissue._params_hash(c)
	assert tissue._params_hash(a).startswith("sha256:")


def test_error_fp_distingue_unidad_y_error():
	a = tissue._error_fp(["0444-0497"], "truncado")
	assert a == tissue._error_fp(["0444-0497"], "truncado")
	assert a != tissue._error_fp(["0444-0497"], "timeout")
	assert a != tissue._error_fp(["0001-0010"], "truncado")


def test_overrides_solo_lo_que_difiere_del_default():
	base = {"MEMENTO_ANNOTATE_CHUNK_CHARS": 8000, "MEMENTO_LLM_TIMEOUT": 180}
	snap = {"MEMENTO_ANNOTATE_CHUNK_CHARS": 4000, "MEMENTO_LLM_TIMEOUT": 180, "n_ctx": 10240}
	assert tissue._overrides(base, snap) == {"MEMENTO_ANNOTATE_CHUNK_CHARS": 4000}
	assert tissue._overrides(base, base) == {}


def test_ledger_append_y_read_roundtrip(tmp_path):
	path = tmp_path / "_tis.jsonl"
	entry = {"id": "tis-1", "state": "attempt", "tis": "TIS-001"}
	tissue._append(path, entry)
	tissue._append(path, {"id": "tis-1", "state": "result", "outcome": "failed"})
	rows = tissue._read_ledger(path)
	assert [r["state"] for r in rows] == ["attempt", "result"]
	assert rows[1]["outcome"] == "failed"


def test_part_by_id_lee_el_mapa(tmp_path):
	mapa = {
		"cycles": [
			{"id": "cycle-001", "parts": [{"id": "part-01", "parent": "cycle-001", "turns": [1, 2], "units": ["0001-0002"], "chars": 10}]},
		]
	}
	d = tmp_path / "ses"
	d.mkdir()
	(d / "cycles.json").write_text(json.dumps(mapa), encoding="utf-8")
	part = tissue._part_by_id(tmp_path, "ses", "cycle-001/part-01")
	assert part["units"] == ["0001-0002"]


def test_dry_run_no_escribe_ledger(tmp_path, monkeypatch):
	"""Un dry-run no debe tocar el ledger ni llamar al modelo."""
	mapa = {
		"cycles": [
			{"id": "cycle-001", "parts": [{"id": "part-01", "parent": "cycle-001", "turns": [1, 2], "units": ["0001-0002"], "chars": 10}]},
		]
	}
	d = tmp_path / "2026-01" / "opencode" / "ses_x"
	(d / "annotate").mkdir(parents=True)
	(d / "cycles.json").write_text(json.dumps(mapa), encoding="utf-8")

	class FakeRegistry:
		state = {"registry": {"opencode": {"ses_x": {"dir": "2026-01/opencode/ses_x"}}}}

	monkeypatch.setattr(tissue, "get_memento_root", lambda: tmp_path)
	monkeypatch.setattr(tissue, "MementoRegistry", lambda: FakeRegistry())
	called = []
	monkeypatch.setattr(tissue.subprocess, "run", lambda *a, **k: called.append(a) or type("P", (), {"returncode": 0})())
	args = type(
		"Args",
		(),
		{
			"session": "opencode:ses_x",
			"part": "cycle-001/part-01",
			"tis": "TIS-001",
			"param": ["MEMENTO_LLM_TIMEOUT=600"],
			"error": "",
			"root": None,
			"dry_run": True,
			"force_defaults": False,
		},
	)()
	assert tissue.cmd_apply(args) == 0
	assert called == []
	assert not (d / "annotate" / "_tis.jsonl").exists()


def test_snapshot_coacciona_tipos_del_default():
	"""Un param float no debe guardarse como string (rompería el diff/hash)."""
	snap = tissue._snapshot({"MEMENTO_ANNOTATE_REPEAT_PENALTY": "1.4", "MEMENTO_ANNOTATE_CHUNK_CHARS": "4000"}, {})
	assert snap["MEMENTO_ANNOTATE_REPEAT_PENALTY"] == 1.4
	assert isinstance(snap["MEMENTO_ANNOTATE_REPEAT_PENALTY"], float)
	assert snap["MEMENTO_ANNOTATE_CHUNK_CHARS"] == 4000
	assert isinstance(snap["MEMENTO_ANNOTATE_CHUNK_CHARS"], int)


def test_outcome_de_parte_sale_del_parcial_no_de_meta_vieja(tmp_path):
	"""`_meta` no se actualiza hasta finalize: un TIS en modo parte debe mirar el parcial."""
	d = tmp_path / "ses"
	(d / "annotate").mkdir(parents=True)
	(d / "annotate" / "_meta.json").write_text(json.dumps({"degraded": True, "failed_splits": {"0444-0497": {}}}), encoding="utf-8")
	(d / "annotate" / "_partial.json").write_text(json.dumps({"failed_splits": {}}), encoding="utf-8")
	part = {"units": ["0444-0497"]}
	# replicamos la regla del wrapper
	partial = json.loads((d / "annotate" / "_partial.json").read_text(encoding="utf-8"))
	failed = any(u in set(partial.get("failed_splits") or {}) for u in part["units"])
	assert failed is False


def test_outcome_de_parte_fallida_no_se_sella_healed(tmp_path):
	"""Sin `_partial.json`, un nodo de parte herido manda sobre `_meta` vieja.

	Regresión del 2-dic (`e87060c6`): el wrapper dijo `healed` de una parte que
	el pase acababa de marcar `degraded` con 0 notas, porque `_partial.json` no
	existía y miró `_meta` (de semanas antes).
	"""
	herida = {"degraded": True, "failed_units": ["0001-0044", "0045-0045"], "notas": 0}
	assert tissue._part_failed(herida, ["0001-0044", "0045-0045"]) is True
	# Una sola unidad herida basta: la parte no está cerrada.
	assert tissue._part_failed({"failed_units": ["0045-0045"]}, ["0001-0044", "0045-0045"]) is True
	# Parte sana: ni degraded ni unidades de esta parte.
	assert tissue._part_failed({"notas": 7}, ["0001-0044"]) is False
	# Un fallo de otra parte no mancha esta.
	assert tissue._part_failed({"failed_units": ["9999-9999"]}, ["0001-0044"]) is False


def test_el_chunk_no_es_una_palanca_de_tejido():
	"""8.000 es contrato: el truncado es de salida, no de entrada."""
	import pytest

	with pytest.raises(SystemExit, match="contrato"):
		tissue.main(
			[
				"apply",
				"--session",
				"opencode:ses_x",
				"--part",
				"cycle-001/part-01",
				"--tis",
				"TIS-001",
				"--param",
				"MEMENTO_ANNOTATE_CHUNK_CHARS=4000",
			]
		)
