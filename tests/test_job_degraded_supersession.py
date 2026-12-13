"""RFC-JOBDAG-003 — una deuda ya pagada no sostiene el dolor `jobs_degraded`.

Caso real (2026-12-12/13): el nocturno `02158f5b` cerró DEGRADED con 3 etapas de
deuda; el ciclo siguiente, `80aa4fb7`, completó esas mismas etapas y salió
COMPLETED 34/34. `jobs_degraded` siguió doliendo 22 h, citando el job viejo,
porque `job_health`/`degraded_jobs` contaban todo DEGRADED sin ventana ni
supersesión. La fila DEGRADED sigue en el registro (la purga la retira a los 7
días); lo que deja de hacer es SOSTENER el dolor.
"""

import json

import pytest

from red_pill.cognitive.queue_manager import CognitiveQueueManager


@pytest.fixture
def queue(tmp_path):
	return CognitiveQueueManager(db_path=str(tmp_path / "bunker_queue.db"))


def _job(queue, *, mission, status, hours_old, soft_failures=None, source="dag_job", title="Ciclo nocturno"):
	"""Inserta un job terminal con misión, estado y edad controlables."""
	task_id = queue.enqueue_task(
		source=source,
		payload={"title": title, "mission_id": mission} if mission else {"title": title},
		mission_id=mission,
	)
	checkpoint = json.dumps({"soft_failures": soft_failures}) if soft_failures else None
	with queue._get_connection() as conn:
		conn.execute(
			"UPDATE cognitive_tasks SET status = ?, updated_at = datetime('now', ?), checkpoint_data = ? WHERE id = ?",
			(status, f"-{int(hours_old)} hours", checkpoint, task_id),
		)
	return task_id


SOURCES = ["dag_job"]


def test_degraded_superseded_by_later_clean_completed(queue):
	"""La deuda pagada por un COMPLETED limpio posterior deja de contar y de citarse."""
	_job(queue, mission="nightly-cycle", status="DEGRADED", hours_old=22, soft_failures={"chronicle/x": "boom"})
	_job(queue, mission="nightly-cycle", status="COMPLETED", hours_old=6)

	assert queue.job_health(SOURCES)["degraded"] == 0
	assert queue.degraded_jobs(SOURCES) == []


def test_unique_degraded_still_hurts(queue):
	"""Sin un terminal limpio posterior, el DEGRADED es dolor vivo."""
	task_id = _job(queue, mission="nightly-cycle", status="DEGRADED", hours_old=3, soft_failures={"chronicle/x": "boom"})

	assert queue.job_health(SOURCES)["degraded"] == 1
	assert [job["id"] for job in queue.degraded_jobs(SOURCES)] == [task_id]


def test_other_mission_does_not_supersede(queue):
	"""Un COMPLETED de otra misión no paga esta deuda (grupo de aislamiento)."""
	_job(queue, mission="nightly-cycle", status="DEGRADED", hours_old=22, soft_failures={"chronicle/x": "boom"})
	_job(queue, mission="mission:cloud-backup", status="COMPLETED", hours_old=6)

	assert queue.job_health(SOURCES)["degraded"] == 1


def test_earlier_clean_completed_does_not_supersede(queue):
	"""El terminal limpio tiene que ser POSTERIOR: uno anterior no paga la deuda nueva."""
	_job(queue, mission="nightly-cycle", status="COMPLETED", hours_old=30)
	_job(queue, mission="nightly-cycle", status="DEGRADED", hours_old=22, soft_failures={"chronicle/x": "boom"})

	assert queue.job_health(SOURCES)["degraded"] == 1


def test_completed_with_soft_failures_does_not_supersede(queue):
	"""Un COMPLETED que arrastra deuda escondida no es un terminal limpio (anti-enmascaramiento)."""
	_job(queue, mission="nightly-cycle", status="DEGRADED", hours_old=22, soft_failures={"chronicle/x": "boom"})
	_job(queue, mission="nightly-cycle", status="COMPLETED", hours_old=6, soft_failures={"chronicle/y": "otra hoja"})

	assert queue.job_health(SOURCES)["degraded"] == 1


def test_degraded_without_mission_keeps_hurting(queue):
	"""Sin `mission_id` no hay con qué emparejar: el lado seguro es seguir doliendo."""
	_job(queue, mission=None, status="DEGRADED", hours_old=22, soft_failures={"chronicle/x": "boom"})
	_job(queue, mission=None, status="COMPLETED", hours_old=6)

	assert queue.job_health(SOURCES)["degraded"] == 1


def test_other_source_does_not_supersede(queue):
	"""Mismo `mission_id` en otro carril no paga la deuda de este."""
	_job(queue, mission="nightly-cycle", status="DEGRADED", hours_old=22, soft_failures={"chronicle/x": "boom"})
	_job(queue, mission="nightly-cycle", status="COMPLETED", hours_old=6, source="script_job")

	assert queue.job_health(SOURCES)["degraded"] == 1


def test_degraded_row_survives_supersession(queue):
	"""La supersesión es de vigencia, no de historia: la fila sigue en la cola."""
	old = _job(queue, mission="nightly-cycle", status="DEGRADED", hours_old=22, soft_failures={"chronicle/x": "boom"})
	_job(queue, mission="nightly-cycle", status="COMPLETED", hours_old=6)

	with queue._get_connection() as conn:
		row = conn.execute("SELECT status FROM cognitive_tasks WHERE id = ?", (old,)).fetchone()

	assert row["status"] == "DEGRADED"
