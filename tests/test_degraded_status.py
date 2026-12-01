"""Estado DEGRADED: «completado con algo que mirar» (D-01, 1-dic).

Antes, un job donde algunas hojas degradaban (`on_fail: warn`) y el resto
completaba se sellaba `COMPLETED` limpio: el `job list` mentía y el único rastro
era un string en el checkpoint. `DEGRADED` es terminal, desbloquea hijos, se
entrega y cuenta como dolor.
"""

from __future__ import annotations

from typing import Any, Dict

import pytest

from red_pill.cognitive.queue_manager import CognitiveQueueManager
from red_pill.core.queue_worker import process_driver_jobs
from red_pill.jobs.drivers import _REGISTRY, ResumableJobDriver, StepOutcome, register_driver


@pytest.fixture
def queue(tmp_path):
	return CognitiveQueueManager(db_path=str(tmp_path / "bunker_queue.db"))


@pytest.fixture
def clean_registry():
	saved = dict(_REGISTRY)
	_REGISTRY.clear()
	yield _REGISTRY
	_REGISTRY.clear()
	_REGISTRY.update(saved)


@pytest.fixture(autouse=True)
def silent_reports(monkeypatch):
	monkeypatch.setattr("red_pill.core.queue_worker._report_job", lambda *a, **kw: None)


class DegradedDriver(ResumableJobDriver):
	source = "test_degraded"

	def step(self, payload: Dict[str, Any], checkpoint_data: Dict[str, Any]) -> StepOutcome:
		return StepOutcome(completed=True, degraded=True, summary="1 de 3 etapas degradada")


class CleanDriver(ResumableJobDriver):
	source = "test_clean"

	def step(self, payload: Dict[str, Any], checkpoint_data: Dict[str, Any]) -> StepOutcome:
		return StepOutcome(completed=True, summary="todo bien")


def test_mark_degraded_sella_y_desbloquea_hijos(queue):
	parent = queue.enqueue_task(source="x", payload={})
	child = queue.enqueue_task(source="x", payload={}, parent_task_id=parent)
	assert queue.get_task(child)["status"] == "BLOCKED"

	queue.mark_degraded(parent)

	assert queue.get_task(parent)["status"] == "DEGRADED"
	# Terminal como COMPLETED: el hijo corre (p. ej. el backup tras la crónica).
	assert queue.get_task(child)["status"] == "PENDING"


def test_job_list_muestra_degraded_por_defecto(queue):
	job_id = queue.enqueue_task(source="x", payload={})
	queue.mark_degraded(job_id)
	ids = [t["id"] for t in queue.list_tasks()]
	assert job_id in ids


def test_la_purga_acepta_degraded(queue):
	job_id = queue.enqueue_task(source="x", payload={})
	queue.mark_degraded(job_id)
	assert queue.purge_task(job_id) is True
	assert queue.get_task(job_id) is None


def test_worker_sella_degraded(queue, clean_registry):
	register_driver(DegradedDriver)
	job_id = queue.enqueue_task(source="test_degraded", payload={})

	assert process_driver_jobs(queue) == 1
	task = queue.get_task(job_id)
	assert task["status"] == "DEGRADED"
	assert task["status"] != "COMPLETED"


def test_worker_completed_limpio_no_se_degrada(queue, clean_registry):
	register_driver(CleanDriver)
	job_id = queue.enqueue_task(source="test_clean", payload={})

	assert process_driver_jobs(queue) == 1
	assert queue.get_task(job_id)["status"] == "COMPLETED"


def test_parcial_degradado_en_el_dag_marca_el_outcome(tmp_path, monkeypatch):
	"""El DAG con una hoja degradada y el resto bien → outcome.degraded, no failed."""
	from red_pill.jobs.drivers.dag import DagJobDriver

	class _Fake:
		async def execute(self, task, **kwargs):
			if task == "roto":
				return {"status": "failed", "error": "boom"}
			return {"status": "success", "response": "ok", "summary": "ok"}

	monkeypatch.setattr("red_pill.swarm.factory.MinionFactory.create", staticmethod(lambda mid, **kw: _Fake()))
	monkeypatch.setattr("red_pill.jobs.drivers.dag_types.base._resolve_minion_kind", lambda mid: "agent")

	ws = tmp_path / "ws"
	(ws / ".cell" / "reports").mkdir(parents=True)
	payload = {
		"mission_id": "m",
		"manifest": {
			"workdir": str(ws),
			"stages": [
				{"id": "roto", "type": "agent", "minion": "agent", "model": "m", "prompt": "roto", "on_fail": "warn"},
				{"id": "bien", "type": "agent", "minion": "agent", "model": "m", "prompt": "bien"},
			],
		},
	}

	d = DagJobDriver()
	first = d.step(payload, {})
	last = d.step(payload, first.new_checkpoint)

	assert last.completed and last.degraded is True and last.failed is False
