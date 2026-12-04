"""Señal de degradados del nocturno (T-06): unidad, error e intensidad."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "report_memento_backlog.py"
_spec = importlib.util.spec_from_file_location("report_backlog", _SCRIPT)
assert _spec and _spec.loader
rb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rb)


class _Registry:
	state = {
		"registry": {
			"opencode": {
				"ses_whole": {"dir": "2026-01/opencode/ses_whole"},
				"ses_parts": {"dir": "2026-01/opencode/ses_parts"},
				"ses_ok": {"dir": "2026-01/opencode/ses_ok"},
			}
		}
	}


class _Mem:
	def __init__(self):
		self.calls = []

	def inject_signal(self, **kw):
		self.calls.append(kw)

	def evaporate_signals(self, name):
		self.calls.append({"evaporate": name})


def _sesion(root: Path, dir_rel: str, *, meta=None, partial=None, part=None):
	base = root / dir_rel / "annotate"
	(base / "_parts").mkdir(parents=True)
	if meta is not None:
		(base / "_meta.json").write_text(json.dumps(meta), encoding="utf-8")
	if partial is not None:
		(base / "_partial.json").write_text(json.dumps(partial), encoding="utf-8")
	if part is not None:
		(base / "_parts" / "cycle-001__part-01.json").write_text(json.dumps(part), encoding="utf-8")


def test_detecta_whole_y_partes(tmp_path):
	_sesion(
		tmp_path,
		"2026-01/opencode/ses_whole",
		meta={"degraded": True, "failed_splits": {"0001-0010": {"tries": 2, "error": "finish_reason=length"}}},
	)
	_sesion(
		tmp_path,
		"2026-01/opencode/ses_parts",
		part={"degraded": True, "failed_units": ["0020-0030"]},
		partial={"failed_splits": {"0020-0030": {"tries": 4, "error": "respuesta truncada"}}},
	)
	_sesion(tmp_path, "2026-01/opencode/ses_ok", meta={"degraded": False, "failed_splits": {}})
	items = rb._degraded(_Registry(), tmp_path)
	assert len(items) == 2
	by_unit = {i["unit"]: i for i in items}
	assert by_unit["0001-0010"]["tries"] == 2
	assert by_unit["0020-0030"]["tries"] == 4
	assert "truncada" in by_unit["0020-0030"]["error"]


def test_pain_desde_la_primera_noche_y_multiplica(tmp_path):
	mem = _Mem()
	out = rb.report_degraded([{"session": "opencode:ses_x", "unit": "u1", "tries": 1, "error": "x"}], memory=mem)
	assert out["degraded"] == 1
	assert out["intensity"] == 3.0
	assert mem.calls[0]["name"] == "memento_degraded"
	assert mem.calls[0]["signal_type"] == "pain"

	mem2 = _Mem()
	out2 = rb.report_degraded([{"session": "opencode:ses_x", "unit": "u1", "tries": 2, "error": "x"}], memory=mem2)
	assert out2["intensity"] > out["intensity"]


def test_sin_degradados_evapora(tmp_path):
	mem = _Mem()
	out = rb.report_degraded([], memory=mem)
	assert out["degraded"] == 0
	assert mem.calls and mem.calls[0].get("evaporate") == "memento_degraded"


def test_la_huella_del_error_manda_y_el_estado_va_en_el_payload(tmp_path):
	"""D-03: `error_fp` en el payload, `diagnosis` estable, reinicio de reloj y `stuck`.

	Un error distinto es un fallo NUEVO: cambia la huella, se re-arma el acuse y
	el reloj vuelve a cero (no hereda la gravedad del anterior).
	"""
	mem = _Mem()
	uno = [{"session": "opencode:ses_x", "unit": "u1", "tries": 1, "error": "finish_reason=length"}]
	out = rb.report_degraded(uno, memory=mem)
	call = mem.calls[0]
	assert call["reset_age_on_new_diagnosis"] is True
	assert call["diagnosis"]
	assert call["meta"]["unit"] == "u1"
	assert call["meta"]["nights"] == 1
	assert call["meta"]["stuck"] is False
	assert out["stuck"] is False

	mem2 = _Mem()
	dos = [{"session": "opencode:ses_x", "unit": "u1", "tries": 2, "error": "finish_reason=length"}]
	out2 = rb.report_degraded(dos, memory=mem2)
	assert out2["stuck"] is True
	assert "STUCK" in mem2.calls[0]["message"]
	assert mem2.calls[0]["meta"]["stuck"] is True

	# Mismo intento, error DISTINTO → huella distinta (fallo nuevo).
	mem3 = _Mem()
	otro = [{"session": "opencode:ses_x", "unit": "u1", "tries": 2, "error": "JSONDecodeError"}]
	rb.report_degraded(otro, memory=mem3)
	assert mem3.calls[0]["diagnosis"] != mem2.calls[0]["diagnosis"]


def test_la_parte_aporta_su_tries_sin_partial(tmp_path):
	"""1-dic: en modo parte la herida vive solo en el nodo de la parte.

	Antes `tries` se leía solo de `failed_splits` (pase whole): una parte clavada
	(`ses_e87060c6`) reportaba `tries=1` cada noche, la deuda no escalaba y
	`stuck` nunca se encendía mientras el nocturno la reintentaba en bucle.
	"""
	_sesion(
		tmp_path,
		"2026-01/opencode/ses_parts",
		part={
			"degraded": True,
			"failed_units": ["0001-0044", "0045-0045"],
			"tries": {"0001-0044": 3, "0045-0045": 2},
			"error": "ValueError: respuesta sin array de ideas (inyección en el material)",
		},
	)
	items = rb._degraded(_Registry(), tmp_path)
	assert len(items) == 2
	by_unit = {i["unit"]: i for i in items}
	assert by_unit["0001-0044"]["tries"] == 3
	assert by_unit["0045-0045"]["tries"] == 2
	assert "inyección" in by_unit["0001-0044"]["error"]
	# La huella es estable entre noches: el reloj del dolor no se re-arma solo.
	otra = rb._degraded(_Registry(), tmp_path)
	assert {i["unit"]: i["error_fp"] for i in items} == {i["unit"]: i["error_fp"] for i in otra}
