"""Los informes de etapa viven en la carpeta del job (S-03/G-06, 1-dic).

Antes, dos jobs con el mismo id de etapa (`annotate`) escribían
`.cell/reports/annotate.json`: el segundo pisaba al primero y auditar el pasado
exigía leer el `checkpoint_data`. Ahora cada job tiene su carpeta; el lector
acepta la ruta plana para checkpoints y jobs anteriores.
"""

from __future__ import annotations

import json

import pytest

from red_pill.jobs.drivers.dag import DagJobDriver


def test_read_report_items_lee_la_carpeta_del_job(tmp_path):
	nueva = tmp_path / ".cell" / "reports" / "abcd1234" / "c"
	nueva.mkdir(parents=True)
	(nueva / "src.json").write_text(json.dumps({"items": ["del-job"]}), encoding="utf-8")
	plana = tmp_path / ".cell" / "reports" / "c"
	plana.mkdir(parents=True)
	(plana / "src.json").write_text(json.dumps({"items": ["plana"]}), encoding="utf-8")

	assert DagJobDriver._read_report_items(tmp_path, "c/src", job_prefix="abcd1234") == ["del-job"]
	# Sin prefijo (jobs anteriores) sigue leyendo la plana.
	assert DagJobDriver._read_report_items(tmp_path, "c/src") == ["plana"]


def test_read_report_items_cae_a_la_plana_si_falta_el_job(tmp_path):
	plana = tmp_path / ".cell" / "reports" / "c"
	plana.mkdir(parents=True)
	(plana / "src.json").write_text(json.dumps({"items": ["plana"]}), encoding="utf-8")
	assert DagJobDriver._read_report_items(tmp_path, "c/src", job_prefix="nuevo12") == ["plana"]


@pytest.fixture(autouse=True)
def silent_reports(monkeypatch):
	monkeypatch.setattr("red_pill.core.queue_worker._report_job", lambda *a, **kw: None)


def test_el_reporte_se_escribe_en_la_carpeta_del_job(tmp_path, monkeypatch):
	class _Fake:
		async def execute(self, task, **kwargs):
			return {"status": "success", "returncode": 0, "stdout": "ok", "summary": "ok"}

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
			"stages": [{"id": "a", "type": "command", "minion": "command_runner", "command": "echo ok"}],
		},
	}
	out = d.step(payload, {})
	assert out.completed

	assert (ws / ".cell" / "reports" / "abcdef12" / "a.json").exists()
	assert not (ws / ".cell" / "reports" / "a.json").exists()
