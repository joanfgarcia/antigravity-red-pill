"""El fallo de una etapa no puede quedar ciego (3-dic).

`command_runner` pone el diagnóstico en `stdout` y sale rc≠0 con
`error`/`stderr` vacíos. El job acababa `DEGRADED` con «failed: » (el caso real
del nocturno del 3-dic: `close-parts` decía qué sesión bloqueaba el cierre y el
checkpoint no guardaba nada). El motivo se rescata de la última línea de
`stdout`.
"""

from __future__ import annotations

import pytest

from red_pill.jobs.drivers.dag import DagJobDriver
from red_pill.jobs.drivers.dag_exec import _failure_detail


def test_usa_error_o_stderr_si_existen():
	assert _failure_detail({"error": "boom"}) == "boom"
	assert _failure_detail({"stderr": "linea1\nlinea2"}) == "linea1 linea2"


def test_cae_al_stdout_cuando_error_y_stderr_estan_vacios():
	result = {
		"returncode": 1,
		"error": "",
		"stderr": "",
		"stdout": "close-parts: 11 cerrada(s) · 1 bloqueada(s)\n  ses_x: partes con unidades fallidas\n\n",
	}
	assert _failure_detail(result) == "ses_x: partes con unidades fallidas"


def test_sin_nada_que_contar_devuelve_vacio():
	assert _failure_detail({"returncode": 1}) == ""


@pytest.fixture(autouse=True)
def silent_reports(monkeypatch):
	monkeypatch.setattr("red_pill.core.queue_worker._report_job", lambda *a, **kw: None)


def test_el_job_degradado_lleva_el_motivo_del_stdout(tmp_path, monkeypatch, caplog):
	class _Fake:
		async def execute(self, task, **kwargs):
			return {
				"status": "failed",
				"returncode": 1,
				"stderr": "",
				"stdout": "close-parts: 1 bloqueada(s)\n  ses_e87060c6: cycle-001/part-01 (intentos 2)\n",
			}

	monkeypatch.setattr("red_pill.swarm.factory.MinionFactory.create", staticmethod(lambda mid, **kw: _Fake()))
	monkeypatch.setattr("red_pill.jobs.drivers.dag_types.base._resolve_minion_kind", lambda mid: "command")

	ws = tmp_path / "ws"
	(ws / ".cell" / "reports").mkdir(parents=True)
	d = DagJobDriver()
	d.job_id = "abcdef1234567890"
	payload = {
		"mission_id": "m",
		"manifest": {
			"workdir": str(ws),
			"stages": [{"id": "a", "type": "command", "minion": "command_runner", "command": "false", "on_fail": "warn"}],
		},
	}
	with caplog.at_level("WARNING"):
		d.step(payload, {})
	assert "ses_e87060c6: cycle-001/part-01 (intentos 2)" in caplog.text
