"""Promoción de un pase hecho en /tmp: solo si el contenido no cambió."""

from __future__ import annotations

import json

import pytest

from red_pill.memento.agentic.annotate import session_input_hash
from scripts.memento_promote import promote

DIR = "2026-11/opencode/s1"


def _roots(tmp_path):
	real = tmp_path / "real"
	ab = tmp_path / "ab"
	for root in (real, ab):
		base = root / DIR
		(base / "memento").mkdir(parents=True)
		(base / "memento" / "index.md").write_text("---\nsession_id: s1\n---\n\nhola\n\nadios\n", encoding="utf-8")
	ab_ann = ab / DIR / "annotate"
	ab_ann.mkdir(parents=True)
	h, _ = session_input_hash(real, DIR, [])
	(ab_ann / "_meta.json").write_text(json.dumps({"notas": 2, "input_hash": h, "annotate_prompt_version": "p1:x"}), encoding="utf-8")
	(ab_ann / "001-n.md").write_text("---\ntitle: n\n---\n\nnota\n", encoding="utf-8")
	(ab / DIR / "cycles.json").write_text(json.dumps({"version": 2}), encoding="utf-8")
	return real, ab


def test_dry_run_no_toca_el_arbol(tmp_path):
	real, ab = _roots(tmp_path)
	plan = promote(ab, real, DIR, write=False)
	assert plan["notas"] == 2
	assert not (real / DIR / "annotate").exists()


def test_promueve_cuando_el_hash_coincide(tmp_path):
	real, ab = _roots(tmp_path)
	promote(ab, real, DIR, write=True)
	assert (real / DIR / "annotate" / "001-n.md").exists()
	assert (real / DIR / "annotate" / "_meta.json").exists()
	assert (real / DIR / "cycles.json").exists()


def test_no_promueve_si_la_sesion_crecio(tmp_path):
	real, ab = _roots(tmp_path)
	index = real / DIR / "memento" / "index.md"
	index.write_text(index.read_text(encoding="utf-8") + "turno nuevo\n", encoding="utf-8")
	with pytest.raises(SystemExit):
		promote(ab, real, DIR, write=True)
	assert not (real / DIR / "annotate").exists()


def test_no_promueve_una_copia_degraded(tmp_path):
	real, ab = _roots(tmp_path)
	meta = ab / DIR / "annotate" / "_meta.json"
	data = json.loads(meta.read_text(encoding="utf-8"))
	data["degraded"] = True
	data["failed_splits"] = {"x": {}}
	meta.write_text(json.dumps(data), encoding="utf-8")
	with pytest.raises(SystemExit):
		promote(ab, real, DIR, write=True)
