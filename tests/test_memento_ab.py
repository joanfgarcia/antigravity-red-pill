"""Tests del comparador A/B `whole` vs `cycles` (SESSION-002)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "memento_ab.py"
_spec = importlib.util.spec_from_file_location("memento_ab", _SCRIPT)
assert _spec and _spec.loader
memento_ab = importlib.util.module_from_spec(_spec)
sys.modules["memento_ab"] = memento_ab
_spec.loader.exec_module(memento_ab)


def _side(**kw):
	base = {
		"notes": 100,
		"coverage": 99.0,
		"p50": 200,
		"dup": 0,
		"bio": 0,
		"json_fugas": 0,
		"meta_fugas": 0,
		"coro": 0,
		"degraded": False,
		"problems": [],
	}
	base.update(kw)
	return base


def test_verdict_ok_cuando_cycles_iguala_o_supera():
	level, reasons = memento_ab._verdict(_side(notes=120, coverage=99.5), _side())
	assert level == "ok", reasons


def test_verdict_falla_sin_ciclos():
	level, _ = memento_ab._verdict(None, _side())
	assert level == "fail"


def test_verdict_incompleto_sin_whole():
	level, _ = memento_ab._verdict(_side(), None)
	assert level == "incompleto"


def test_verdict_avisa_si_cycles_degradado():
	level, reasons = memento_ab._verdict(_side(degraded=True), _side())
	assert level == "warn"
	assert any("degradado" in r for r in reasons)


def test_verdict_avisa_si_cycles_pierde_cobertura():
	level, reasons = memento_ab._verdict(_side(coverage=95.0), _side(coverage=99.5))
	assert level == "warn"
	assert any("cobertura" in r for r in reasons)


def test_menos_notas_con_igual_cobertura_no_es_warn():
	# El pase por partes consolida: 39 notas con la misma cobertura que 53 no
	# es una pérdida (medido en el A/B de la 31k).
	level, _ = memento_ab._verdict(_side(notes=39), _side(notes=53))
	assert level == "ok"


def test_verdict_avisa_si_cycles_pierde_volumen_y_cobertura():
	level, reasons = memento_ab._verdict(_side(notes=50, coverage=96.0), _side(notes=100, coverage=99.5))
	assert level == "warn"
	assert any("notas" in r for r in reasons)


def test_render_incluye_ambos_lados_y_tiempos():
	md = memento_ab._render_md(
		{
			"session": "opencode:ses_x",
			"verdict": "ok",
			"reasons": ["cycles ≥ whole"],
			"whole": _side(notes=90, coverage=98.0),
			"cycles": _side(notes=120, coverage=99.5),
			"timing": {"whole_seconds": 600, "cycles_seconds": 300},
		}
	)
	assert "| Notas | 90 | 120 |" in md
	assert "whole 600 s" in md and "cycles 300 s" in md
	assert "`ok`" in md
