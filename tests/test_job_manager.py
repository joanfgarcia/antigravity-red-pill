"""Centralized Job Manager F1: ResumableJobDriver + runner integrity rules R1-R5."""

import sqlite3
from typing import Any, Dict

import pytest

from red_pill.cognitive.queue_manager import CognitiveQueueManager
from red_pill.core.queue_worker import process_driver_jobs
from red_pill.jobs.drivers import _REGISTRY, JobDeferred, ResumableJobDriver, StepOutcome, register_driver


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
	"""Keep job reports away from the real MinionInbox during tests."""
	monkeypatch.setattr("red_pill.core.queue_worker._report_job", lambda *a, **kw: None)


class CountingDriver(ResumableJobDriver):
	"""Completes after payload['total'] steps, counting via checkpoint."""

	source = "test_counting"

	def step(self, payload: Dict[str, Any], checkpoint_data: Dict[str, Any]) -> StepOutcome:
		done = checkpoint_data.get("done", 0) + 1
		total = payload.get("total", 3)
		return StepOutcome(
			completed=done >= total,
			new_checkpoint={"done": done},
			summary=f"{done}/{total}",
			progress={"current_step": done, "total_steps": total, "percent": round(100 * done / total)},
		)


def test_schema_migration_preserves_existing_rows(tmp_path):
	"""A pre-F1 database opens clean, gains the new columns and keeps its rows."""
	db_path = tmp_path / "bunker_queue.db"
	with sqlite3.connect(db_path) as conn:
		conn.execute("""
			CREATE TABLE cognitive_tasks (
				id TEXT PRIMARY KEY, source TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 5,
				payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING',
				created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
				attempts INTEGER NOT NULL DEFAULT 0, error_log TEXT
			)
		""")
		conn.execute("INSERT INTO cognitive_tasks (id, source, payload) VALUES ('old-1', 'drive_evaluator', '{}')")

	queue = CognitiveQueueManager(db_path=str(db_path))
	task = queue.pop_next_task()
	assert task is not None and task["id"] == "old-1"
	assert task["checkpoint_data"] == {}


def test_driver_steps_to_completion_with_checkpoints(queue, clean_registry):
	register_driver(CountingDriver)
	job_id = queue.enqueue_task(source="test_counting", payload={"total": 3})

	assert process_driver_jobs(queue) == 1

	task = queue.get_task(job_id)
	assert task["status"] == "COMPLETED"
	assert task["checkpoint_data"] == {"done": 3}
	assert task["progress"]["percent"] == 100


def test_resume_continues_from_exact_checkpoint(queue, clean_registry):
	"""A job interrupted mid-way resumes from its persisted checkpoint, not from zero."""
	register_driver(CountingDriver)
	job_id = queue.enqueue_task(source="test_counting", payload={"total": 5})
	# Simulate a previous partial run: checkpoint at 3/5, back in PENDING.
	queue.save_checkpoint(job_id, {"done": 3}, {"current_step": 3, "total_steps": 5, "percent": 60})

	steps_run = []
	original_step = CountingDriver.step

	def spy_step(self, payload, checkpoint_data):
		steps_run.append(checkpoint_data.get("done", 0))
		return original_step(self, payload, checkpoint_data)

	CountingDriver.step = spy_step
	try:
		process_driver_jobs(queue)
	finally:
		CountingDriver.step = original_step

	assert steps_run == [3, 4]  # resumed at 3 -> steps 4 and 5, never 1-3 again
	assert queue.get_task(job_id)["status"] == "COMPLETED"


def test_pause_wins_mid_job_and_resume_reactivates(queue, clean_registry):
	"""R3: a pause during a running job stops the loop at the next step boundary."""

	class PausingDriver(ResumableJobDriver):
		source = "test_pausing"
		_queue = None
		_job_id = None

		def step(self, payload, checkpoint_data):
			done = checkpoint_data.get("done", 0) + 1
			if done == 2:
				PausingDriver._queue.pause_task(PausingDriver._job_id)  # operator pauses mid-run
			return StepOutcome(completed=done >= 10, new_checkpoint={"done": done})

	register_driver(PausingDriver)
	job_id = queue.enqueue_task(source="test_pausing", payload={})
	PausingDriver._queue, PausingDriver._job_id = queue, job_id

	assert process_driver_jobs(queue) == 0

	task = queue.get_task(job_id)
	assert task["status"] == "PAUSED"
	assert task["checkpoint_data"] == {"done": 2}  # step's progress was preserved

	assert queue.resume_task(job_id)
	assert queue.get_task(job_id)["status"] == "PENDING"


def test_deferral_keeps_attempts_untouched(queue, clean_registry):
	"""R1: environment deferral returns the job to PENDING without feeding the breaker."""

	class DeferringDriver(ResumableJobDriver):
		source = "test_deferring"

		def preflight(self, payload):
			raise JobDeferred("VRAM busy")

		def step(self, payload, checkpoint_data):
			raise AssertionError("step must not run when preflight defers")

	register_driver(DeferringDriver)
	job_id = queue.enqueue_task(source="test_deferring", payload={})

	process_driver_jobs(queue)

	task = queue.get_task(job_id)
	assert task["status"] == "PENDING"
	assert task["attempts"] == 0


def test_deferred_job_excluded_within_same_run(queue, clean_registry):
	"""R2: after a deferral the same top-priority job is not re-popped in this run,
	so lower-priority jobs of other mechanical sources still get processed."""
	preflight_calls = []

	class GpuDriver(ResumableJobDriver):
		source = "test_gpu"

		def preflight(self, payload):
			preflight_calls.append(1)
			raise JobDeferred("VRAM busy")

		def step(self, payload, checkpoint_data):
			raise AssertionError("unreachable")

	register_driver(GpuDriver)
	register_driver(CountingDriver)
	queue.enqueue_task(source="test_gpu", payload={}, priority=10)
	cpu_job = queue.enqueue_task(source="test_counting", payload={"total": 1}, priority=1)

	assert process_driver_jobs(queue) == 1  # the CPU job completed despite the GPU block
	assert len(preflight_calls) == 1  # the deferred job was popped exactly once
	assert queue.get_task(cpu_job)["status"] == "COMPLETED"


def test_real_failure_feeds_the_breaker(queue, clean_registry):
	"""A genuine step failure goes through mark_failed: attempts+1, FRUSTRATED at 3."""

	class FailingDriver(ResumableJobDriver):
		source = "test_failing"

		def step(self, payload, checkpoint_data):
			raise RuntimeError("boom")

	register_driver(FailingDriver)
	job_id = queue.enqueue_task(source="test_failing", payload={})

	for expected_attempts in (1, 2, 3):
		process_driver_jobs(queue)
		task = queue.get_task(job_id)
		assert task["attempts"] == expected_attempts

	assert task["status"] == "FRUSTRATED"


def test_stale_recovery_scoped_to_runner_sources(queue, clean_registry):
	"""R5: orphaned PROCESSING jobs of runner sources recover; cognitive ones stay."""
	register_driver(CountingDriver)
	job_id = queue.enqueue_task(source="test_counting", payload={"total": 1})
	cognitive_id = queue.enqueue_task(source="drive_evaluator", payload={"action": "autonomous_research"})

	# Both get popped (simulating a crash right after) and backdated.
	queue.pop_next_task(allowed_sources=["test_counting"])
	queue.pop_next_task(allowed_sources=["drive_evaluator"])
	with queue._get_connection() as conn:
		conn.execute("UPDATE cognitive_tasks SET updated_at = datetime('now', '-1 hour')")

	recovered = queue.requeue_stale(["test_counting"], older_than_seconds=900)

	assert recovered == 1
	assert queue.get_task(job_id)["status"] == "PENDING"
	assert queue.get_task(job_id)["attempts"] == 1
	assert queue.get_task(cognitive_id)["status"] == "PROCESSING"  # cognitive lane untouched


class _FakeResult:
	def __init__(self, status):
		self.status = status


class _FakeOrchestrator:
	"""Two-step flow; deploy results are scripted per minion."""

	workspace_root = "/tmp"

	def __init__(self, flow, outcomes):
		self._flow = flow
		self._outcomes = outcomes
		self.deployed = []

		class _Engine:
			def get_flow(_self, flow_id, cwd=None):
				return flow if flow_id == "test_flow" else None

		self.flow_engine = _Engine()

	async def deploy_swarm(self, task, minions, trace=True, **kwargs):
		self.deployed.append(minions[0])
		return [_FakeResult(self._outcomes[minions[0]])]


def test_flow_job_driver_checkpoints_per_stage(queue, clean_registry):
	"""F3 pilot: flows become pausable/resumable — checkpoint is the stage index."""
	from red_pill.jobs.drivers.flow import FlowJobDriver

	flow = {"steps": [{"minion": "linter"}, {"minion": "auditor", "on_fail": "stop"}]}
	fake = _FakeOrchestrator(flow, {"linter": "success", "auditor": "success"})

	driver = FlowJobDriver()
	driver._orchestrator = fake

	first = driver.step({"flow_id": "test_flow"}, {})
	assert not first.completed
	assert first.new_checkpoint == {"step_index": 1, "results": ["linter: success"]}
	assert first.progress == {"current_step": 1, "total_steps": 2, "percent": 50}

	second = driver.step({"flow_id": "test_flow"}, first.new_checkpoint)
	assert second.completed
	assert fake.deployed == ["linter", "auditor"]


def test_flow_job_driver_on_fail_stop_raises_with_checkpoint_intact(queue, clean_registry):
	"""A failed stage with on_fail: stop is a real job failure (breaker path),
	and the checkpoint still points at the failed stage for a resumed retry."""
	from red_pill.jobs.drivers.flow import FlowJobDriver

	flow = {"steps": [{"minion": "linter"}, {"minion": "auditor", "on_fail": "stop"}]}
	fake = _FakeOrchestrator(flow, {"linter": "success", "auditor": "failed"})

	driver = FlowJobDriver()
	driver._orchestrator = fake

	checkpoint = driver.step({"flow_id": "test_flow"}, {}).new_checkpoint
	with pytest.raises(RuntimeError, match="stopped at step 1"):
		driver.step({"flow_id": "test_flow"}, checkpoint)
	# The checkpoint the runner persisted before the failure still targets stage 1.
	assert checkpoint["step_index"] == 1


class _FakeBridge:
	def __init__(self, healthy=True, response="done", error=None):
		self._healthy = healthy
		self._response = response
		self._error = error
		self.prompt_calls = []

	def health_check(self):
		return self._healthy

	def prompt(self, text, **kwargs):
		self.prompt_calls.append((text, kwargs))

		class _R:
			response = self._response
			error = self._error
			conversation_id = "conv-1"
			ok = self._error is None

		return _R()


def test_agentic_job_driver_routes_policy_to_bridge(queue, clean_registry, monkeypatch, tmp_path):
	"""D1: payload policy (backend/model/effort/cwd) reaches the bridge untouched."""
	from red_pill.jobs.drivers.agentic import AgenticJobDriver

	fake = _FakeBridge()
	captured = {}

	def fake_create(backend=None, **kw):
		captured["backend"] = backend
		return fake

	monkeypatch.setattr("red_pill.swarm.bridges.factory.create_bridge", fake_create)

	driver = AgenticJobDriver()
	payload = {
		"prompt": "audit the repo",
		"backend": "claude",
		"model": "opus",
		"effort": "high",
		"cwd": str(tmp_path),
	}
	driver.preflight(payload)
	outcome = driver.step(payload, {})

	assert captured["backend"] == "claude"
	text, kwargs = fake.prompt_calls[-1]
	assert text == "audit the repo"
	assert kwargs == {"timeout": 600, "model": "opus", "effort": "high", "cwd": str(tmp_path)}
	assert outcome.completed
	assert outcome.new_checkpoint["conversation_id"] == "conv-1"


def test_bit_training_driver_preflight_and_step(tmp_path, monkeypatch):
	import red_pill.config as cfg
	from red_pill.jobs.drivers.bit_training import BitTrainingDriver

	driver = BitTrainingDriver()

	# Preflight: el unload va al proxy de config, nunca al daemon real (mockeado)
	unloads = []

	def fake_urlopen(req, timeout=None):
		unloads.append((req.full_url, req.get_method()))
		raise OSError("proxy caído (test)")

	monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
	monkeypatch.setattr("red_pill.core.vram_probe.VramProbe.get_free_mb", lambda: 8000)
	driver.preflight({"min_vram_mb": 1000})
	assert unloads == [(f"{str(cfg.DUAL_BIND_PROXY_URL).rstrip('/')}/v1/unload", "POST")]

	# Test step with mock checkpoint file
	fake_fs = tmp_path / "frankenswarm"
	chk_dir = fake_fs / "sto_rage".replace("_", "") / "checkpoints"
	chk_dir.mkdir(parents=True, exist_ok=True)
	chk_file = chk_dir / "sovereign_school_state.json"
	chk_file.write_text('{"last_completed_epoch": 5}')

	def mock_run(cmd, **kw):
		class DummyProc:
			returncode = 0
			stdout = "Step done"
			stderr = ""

		return DummyProc()

	monkeypatch.setattr("subprocess.run", mock_run)

	outcome = driver.step(
		{
			"cwd": str(fake_fs),
			"checkpoint_file": str(chk_file),
			"target_epochs": 10,
		},
		{},
	)

	assert outcome.completed is False
	assert outcome.progress["current"] == 5
	assert outcome.progress["total"] == 10


def test_agentic_job_driver_defers_when_backend_down(queue, clean_registry, monkeypatch):
	"""R1: IDE closed / SIP down is a deferral, never a breaker-feeding failure."""
	from red_pill.jobs.drivers.agentic import AgenticJobDriver

	monkeypatch.setattr("red_pill.swarm.bridges.factory.create_bridge", lambda backend=None, **kw: _FakeBridge(healthy=False))

	driver = AgenticJobDriver()
	with pytest.raises(JobDeferred):
		driver.preflight({"prompt": "x", "backend": "agy"})


def test_agentic_job_driver_cascade_order(queue, clean_registry, monkeypatch):
	"""cascade payload builds BridgeTargets in declared order."""
	from red_pill.jobs.drivers.agentic import AgenticJobDriver

	captured = {}

	def fake_cascade(targets, name="cascade", origin=None):
		captured["targets"] = [(t.backend, t.model, t.effort) for t in targets]
		return _FakeBridge()

	monkeypatch.setattr("red_pill.swarm.bridges.factory.create_cascade_bridge", fake_cascade)

	driver = AgenticJobDriver()
	payload = {
		"prompt": "research",
		"cascade": [
			{"backend": "claude", "model": "opus", "effort": "high"},
			{"backend": "local", "model": "samantha"},
		],
	}
	outcome = driver.step(payload, {})

	assert captured["targets"][0] == ("claude", "opus", "high")
	assert captured["targets"][1][0] == "local"
	assert outcome.completed


def test_job_health_reports_stuck_and_frustrated_scoped(queue, clean_registry):
	"""job_monitor input: stuck/frustrated counts are scoped to runner sources."""
	register_driver(CountingDriver)
	stuck_id = queue.enqueue_task(source="test_counting", payload={})
	queue.enqueue_task(source="drive_evaluator", payload={})

	queue.pop_next_task(allowed_sources=["test_counting"])  # -> PROCESSING
	queue.pop_next_task(allowed_sources=["drive_evaluator"])  # cognitive lane, also PROCESSING
	with queue._get_connection() as conn:
		conn.execute("UPDATE cognitive_tasks SET updated_at = datetime('now', '-1 hour')")
		conn.execute("UPDATE cognitive_tasks SET status = 'FRUSTRATED' WHERE id != ?", (stuck_id,))

	health = queue.job_health(["test_counting"], stuck_after_seconds=1800)

	assert health == {"stuck": 1, "frustrated": 0, "degraded": 0}  # the cognitive lane never counts


def test_runner_flock_second_runner_yields(queue, clean_registry, tmp_path, monkeypatch):
	"""R6: while one runner holds the lock, a concurrent run exits 0 without popping."""
	import fcntl

	from red_pill.core import paths

	state_dir = tmp_path / "state"
	state_dir.mkdir()
	monkeypatch.setattr(paths, "get_state_dir", lambda: state_dir)

	register_driver(CountingDriver)
	job_id = queue.enqueue_task(source="test_counting", payload={"total": 1})

	holder = open(state_dir / "job_runner.lock", "w")
	fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
	try:
		assert process_driver_jobs(queue) == 0
		assert queue.get_task(job_id)["status"] == "PENDING"  # untouched
	finally:
		holder.close()

	assert process_driver_jobs(queue) == 1  # lock released -> normal run


def test_vram_deferral_via_probe(queue, clean_registry, monkeypatch):
	"""A GPU driver defers (checkpoint intact, no attempts) when VramProbe reports no headroom."""
	from red_pill.core.vram_probe import VramProbe

	class GpuStepDriver(ResumableJobDriver):
		source = "test_gpu_step"
		min_vram_mb = 4000

		def step(self, payload, checkpoint_data):
			return StepOutcome(completed=True, new_checkpoint={"ran": True})

	register_driver(GpuStepDriver)
	job_id = queue.enqueue_task(source="test_gpu_step", payload={})
	queue.save_checkpoint(job_id, {"done": 2}, None)

	monkeypatch.setattr(VramProbe, "get_free_mb", staticmethod(lambda: 512))
	assert process_driver_jobs(queue) == 0
	task = queue.get_task(job_id)
	assert task["status"] == "PENDING"
	assert task["attempts"] == 0
	assert task["checkpoint_data"] == {"done": 2}

	monkeypatch.setattr(VramProbe, "get_free_mb", staticmethod(lambda: 8000))
	assert process_driver_jobs(queue) == 1


def test_sleep_cycle_defers_driver_jobs(queue, clean_registry, tmp_path, monkeypatch):
	"""While the metabolic sleep cycle is running (fresh heartbeat), driver jobs
	defer cleanly (R1: PENDING, no attempts). A stale 'running' file (>300s,
	e.g. after a power-off mid-sleep) must NOT defer."""
	import json as _json
	import time as _time

	from red_pill.core import paths

	state_dir = tmp_path / "state"
	state_dir.mkdir()
	monkeypatch.setattr(paths, "get_state_dir", lambda: state_dir)

	register_driver(CountingDriver)
	job_id = queue.enqueue_task(source="test_counting", payload={"total": 1})

	status_file = state_dir / "sleep_phase_status.json"
	status_file.write_text(_json.dumps({"status": "running", "updated_at": _time.time()}))
	assert process_driver_jobs(queue) == 0
	task = queue.get_task(job_id)
	assert task["status"] == "PENDING" and task["attempts"] == 0

	# Stale heartbeat (machine died mid-sleep) -> the job runs normally.
	status_file.write_text(_json.dumps({"status": "running", "updated_at": _time.time() - 3600}))
	assert process_driver_jobs(queue) == 1


def test_resume_task_guards_live_processing(queue, clean_registry):
	"""resume_task recovers stale PROCESSING orphans but never a live job
	(fresh heartbeat) — that would double-execute it."""
	register_driver(CountingDriver)
	job_id = queue.enqueue_task(source="test_counting", payload={"total": 1})
	queue.pop_next_task(allowed_sources=["test_counting"])  # live PROCESSING

	assert queue.resume_task(job_id) is False
	assert queue.get_task(job_id)["status"] == "PROCESSING"

	with queue._get_connection() as conn:
		conn.execute("UPDATE cognitive_tasks SET updated_at = datetime('now', '-1 hour') WHERE id = ?", (job_id,))

	assert queue.resume_task(job_id) is True
	assert queue.get_task(job_id)["status"] == "PENDING"


def test_distill_preflight_resident_bypass_and_cold_boot_gate(monkeypatch):
	"""Resident LLM -> run without probing (free VRAM is low BECAUSE the model is
	loaded). Cold start -> defer unless there is headroom to boot the ephemeral."""
	from red_pill.core.vram_probe import VramProbe
	from red_pill.jobs.drivers.distill import DistillJobDriver
	from red_pill.metabolism import ephemeral_server

	driver = DistillJobDriver()

	monkeypatch.setattr(ephemeral_server, "_check_llm_available", lambda: True)
	monkeypatch.setattr(VramProbe, "get_free_mb", staticmethod(lambda: 100))
	driver.preflight({})  # resident: no probe, no raise

	monkeypatch.setattr(ephemeral_server, "_check_llm_available", lambda: False)
	with pytest.raises(JobDeferred):
		driver.preflight({})  # cold boot with 100MB free -> defer

	monkeypatch.setattr(VramProbe, "get_free_mb", staticmethod(lambda: 8000))
	driver.preflight({})  # cold boot with headroom -> proceed


def test_purge_hygiene_cleans_old_and_marks_stuck(queue, clean_registry):
	"""Nightly janitor hygiene: old COMPLETED/FRUSTRATED rows go away, stale
	PROCESSING becomes FRUSTRATED (dead-letter), and PENDING/PAUSED survive."""
	ids = {}
	for key, source, status, age in (
		("old_completed", "samantha", "COMPLETED", "-10 days"),
		("new_completed", "samantha", "COMPLETED", "-1 hour"),
		("old_frustrated", "drive_evaluator", "FRUSTRATED", "-30 days"),
		("stuck", "samantha", "PROCESSING", "-2 days"),
		("live", "samantha", "PROCESSING", "-1 minute"),
		("pending", "drive_evaluator", "PENDING", "-90 days"),
		("paused", "distill_job", "PAUSED", "-90 days"),
	):
		ids[key] = queue.enqueue_task(source=source, payload={})
		with queue._get_connection() as conn:
			conn.execute(
				"UPDATE cognitive_tasks SET status = ?, updated_at = datetime('now', ?) WHERE id = ?",
				(status, age, ids[key]),
			)

	result = queue.purge_hygiene(completed_days=7, frustrated_days=14, stale_processing_hours=24)

	assert result == {"completed_purged": 1, "superseded_degraded_purged": 0, "frustrated_purged": 1, "stuck_marked": 1}
	assert queue.get_task(ids["old_completed"]) is None
	assert queue.get_task(ids["old_frustrated"]) is None
	assert queue.get_task(ids["new_completed"])["status"] == "COMPLETED"
	stuck = queue.get_task(ids["stuck"])
	assert stuck["status"] == "FRUSTRATED" and "queue_hygiene" in stuck["error_log"]
	assert queue.get_task(ids["live"])["status"] == "PROCESSING"
	assert queue.get_task(ids["pending"])["status"] == "PENDING"
	assert queue.get_task(ids["paused"])["status"] == "PAUSED"


def test_step_boundary_yields_to_higher_priority_job(queue, clean_registry):
	"""La prioridad solo ordena pops: un job de múltiples steps debe CEDER en la
	frontera de step cuando aparece un PENDING de mayor prioridad — el sueño de
	las 03:00 no puede esperar a que un entrenamiento de días complete."""

	class NightlyDriver(ResumableJobDriver):
		source = "test_nightly"

		def step(self, payload, checkpoint_data):
			return StepOutcome(completed=True, new_checkpoint={"ran": True}, summary="ciclo nocturno")

	class TrainingDriver(ResumableJobDriver):
		source = "test_training"
		_queue = None

		def step(self, payload, checkpoint_data):
			done = checkpoint_data.get("done", 0) + 1
			if done == 2:  # a mitad del entrenamiento llegan las 03:00
				TrainingDriver._queue.enqueue_task(source="test_nightly", payload={}, priority=8)
			return StepOutcome(completed=done >= 10, new_checkpoint={"done": done})

	register_driver(NightlyDriver)
	register_driver(TrainingDriver)
	training_id = queue.enqueue_task(source="test_training", payload={}, priority=5)
	TrainingDriver._queue = queue

	assert process_driver_jobs(queue) == 1  # el nocturno completó EN LA MISMA invocación

	training = queue.get_task(training_id)
	assert training["status"] == "PENDING" and training["attempts"] == 0  # cedió sin quemar intentos
	assert training["checkpoint_data"] == {"done": 2}  # en la frontera de step, no a mitad
	assert any(t["source"] == "test_nightly" for t in queue.list_tasks(statuses=["COMPLETED"]))


def test_unrunnable_high_priority_job_does_not_starve_the_queue(queue, clean_registry):
	"""Un job alto que se difiere una y otra vez (GPU externa ocupada) no mata de
	hambre al resto: la cesión se evalúa tras AL MENOS un step, así que cada
	invocación garantiza progreso del job que sí puede correr."""

	class BlockedNightlyDriver(ResumableJobDriver):
		source = "test_blocked_nightly"

		def preflight(self, payload):
			raise JobDeferred("GPU externa ocupada")

		def step(self, payload, checkpoint_data):
			raise AssertionError("step must not run when preflight defers")

	register_driver(BlockedNightlyDriver)
	register_driver(CountingDriver)
	queue.enqueue_task(source="test_blocked_nightly", payload={}, priority=8)
	training_id = queue.enqueue_task(source="test_counting", payload={"total": 3}, priority=5)

	for expected_done in (1, 2):
		process_driver_jobs(queue)
		task = queue.get_task(training_id)
		assert task["checkpoint_data"] == {"done": expected_done} and task["attempts"] == 0

	process_driver_jobs(queue)
	assert queue.get_task(training_id)["status"] == "COMPLETED"


@pytest.mark.parametrize("state", ["active", "activating"])
def test_nightly_unit_active_defers_jobs(queue, clean_registry, monkeypatch, state):
	"""While redpill-sleep/redpill-chronicle systemd units are running the runner
	yields (absolute priority for the 03:00/04:00 cycles), without attempts.

	Las units nocturnas son Type=oneshot: mientras corren reportan "activating",
	nunca "active" — detectar solo rc==0 dejó ciego al runner la madrugada del
	28 jul 2026 (carrera de VRAM contra el sueño → Bit FRUSTRATED).
	"""
	import subprocess as _sp

	class _Running:
		returncode = 0 if state == "active" else 3
		stdout = f"{state}\n"

	monkeypatch.setattr(_sp, "run", lambda *a, **kw: _Running())

	register_driver(CountingDriver)
	job_id = queue.enqueue_task(source="test_counting", payload={"total": 1})

	assert process_driver_jobs(queue) == 0
	task = queue.get_task(job_id)
	assert task["status"] == "PENDING" and task["attempts"] == 0


# ── job purge: el verbo del operador para retirar filas terminales ──────────


def _seed_statuses(queue, rows):
	"""Encola una fila por (key, status) y la fuerza al estado pedido."""
	ids = {}
	for key, status in rows:
		ids[key] = queue.enqueue_task(source="samantha", payload={})
		with queue._get_connection() as conn:
			conn.execute("UPDATE cognitive_tasks SET status = ? WHERE id = ?", (status, ids[key]))
	return ids


def test_purge_task_removes_terminal_rows_only(queue):
	"""FRUSTRATED y COMPLETED se retiran; PENDING/PROCESSING jamás (un job vivo
	se pausa o se abate, nunca se borra debajo del runner)."""
	ids = _seed_statuses(
		queue,
		[
			("frustrated", "FRUSTRATED"),
			("completed", "COMPLETED"),
			("pending", "PENDING"),
			("processing", "PROCESSING"),
		],
	)

	assert queue.purge_task(ids["frustrated"]) is True
	assert queue.purge_task(ids["completed"]) is True
	assert queue.purge_task(ids["pending"]) is False
	assert queue.purge_task(ids["processing"]) is False

	assert queue.get_task(ids["frustrated"]) is None
	assert queue.get_task(ids["completed"]) is None
	assert queue.get_task(ids["pending"])["status"] == "PENDING"
	assert queue.get_task(ids["processing"])["status"] == "PROCESSING"


def test_purge_task_paused_requires_force(queue):
	"""Un PAUSED es trabajo reanudable, no basura: solo cae con force=True."""
	ids = _seed_statuses(queue, [("paused", "PAUSED")])

	assert queue.purge_task(ids["paused"]) is False
	assert queue.get_task(ids["paused"])["status"] == "PAUSED"

	assert queue.purge_task(ids["paused"], force=True) is True
	assert queue.get_task(ids["paused"]) is None


def test_purge_task_force_never_touches_live_rows(queue):
	"""force amplía a PAUSED, no a los vivos: PENDING/PROCESSING siguen intocables."""
	ids = _seed_statuses(queue, [("pending", "PENDING"), ("processing", "PROCESSING")])

	assert queue.purge_task(ids["pending"], force=True) is False
	assert queue.purge_task(ids["processing"], force=True) is False
	assert queue.get_task(ids["pending"]) is not None
	assert queue.get_task(ids["processing"]) is not None


def test_kill_blocked_cancela_limpio_y_en_cascada(queue):
	"""BLOCKED (DAG en espera del padre) se puede cancelar: CANCELLED sin marca
	de kill sucio y con cascada a los hijos BLOCKED (nadie espera a un padre caído)."""
	parent = queue.enqueue_task(source="samantha", payload={})
	child = queue.enqueue_task(source="samantha", payload={}, parent_task_id=parent)
	grand = queue.enqueue_task(source="samantha", payload={}, parent_task_id=child)
	assert queue.get_task(child)["status"] == "BLOCKED"

	assert queue.kill_task(parent, discard=True) is True
	parent_row = queue.get_task(parent)
	assert parent_row["status"] == "CANCELLED"
	assert queue.get_task(child)["status"] == "CANCELLED"
	assert not queue.get_task(child).get("dirty_kill")  # BLOCKED → cancelación limpia
	assert queue.get_task(child)["error_log"] == "parent cancelled"
	assert queue.get_task(grand)["status"] == "CANCELLED"


def test_kill_blocked_sin_discard_queda_paused(queue):
	parent = queue.enqueue_task(source="samantha", payload={})
	child = queue.enqueue_task(source="samantha", payload={}, parent_task_id=parent)

	assert queue.kill_task(child) is True
	assert queue.get_task(child)["status"] == "PAUSED"
	assert not queue.get_task(child).get("dirty_kill")


def test_purge_blocked_requiere_force(queue):
	parent = queue.enqueue_task(source="samantha", payload={})
	child = queue.enqueue_task(source="samantha", payload={}, parent_task_id=parent)

	assert queue.purge_task(child) is False
	assert queue.purge_task(child, force=True) is True
	assert queue.get_task(child) is None


def test_purge_terminal_sweeps_frustrated_and_completed(queue):
	"""El barrido retira todo lo terminal de una vez y respeta el resto de la cola."""
	ids = _seed_statuses(
		queue,
		[
			("f1", "FRUSTRATED"),
			("f2", "FRUSTRATED"),
			("done", "COMPLETED"),
			("pending", "PENDING"),
			("paused", "PAUSED"),
			("blocked", "BLOCKED"),
			("processing", "PROCESSING"),
		],
	)

	assert queue.purge_terminal() == 3

	for key in ("f1", "f2", "done"):
		assert queue.get_task(ids[key]) is None
	for key, status in (("pending", "PENDING"), ("paused", "PAUSED"), ("blocked", "BLOCKED"), ("processing", "PROCESSING")):
		assert queue.get_task(ids[key])["status"] == status

	assert queue.purge_terminal() == 0


# ── Respiradero entre steps (ingesta de memorias durante jobs largos) ──────


def test_step_boundary_callback_breathes_between_steps(queue, clean_registry):
	"""Un entrenamiento continuo retiene process_driver_jobs HORAS en una sola
	invocación: el callback entre steps es el único respiradero de la ingesta
	de memory_queue mientras tanto. Se invoca entre step y step (N-1 veces
	para N steps), nunca tras el último — al completar, el bucle principal
	ya drena por su cuenta."""
	register_driver(CountingDriver)
	queue.enqueue_task(source="test_counting", payload={"total": 4})

	breaths = []
	assert process_driver_jobs(queue, on_step_boundary=lambda: breaths.append(1)) == 1
	assert len(breaths) == 3


def test_step_boundary_callback_failure_never_kills_the_job(queue, clean_registry):
	"""La ingesta de memorias jamás justifica perder un entrenamiento: si el
	respiradero revienta (Qdrant caído), el job sigue stepeando como si nada."""
	register_driver(CountingDriver)
	job_id = queue.enqueue_task(source="test_counting", payload={"total": 3})

	def explosive_drain():
		raise RuntimeError("Qdrant caído")

	assert process_driver_jobs(queue, on_step_boundary=explosive_drain) == 1
	assert queue.get_task(job_id)["status"] == "COMPLETED"


# ── DagJobDriver (RFC_JOB_DAG v0.7: misión como árbol, control transferible) ───


def _dag_payload(workdir: str, mission_id: str = "m1", stages=None):
	"""Payload mínimo válido de dag_job (una misión como árbol de etapas)."""
	if stages is None:
		stages = [{"id": "impl", "type": "agent", "minion": "agent", "model": "opencode-go/deepseek-v4-pro", "prompt": "haz X"}]
	return {
		"mission_id": mission_id,
		"manifest": {"workdir": workdir, "stages": stages},
	}


class _FakeAgentMinion:
	"""Minion agéntico de prueba que registra llamadas y devuelve éxito."""

	def __init__(self):
		self.calls = []

	async def execute(self, task, **kwargs):
		self.calls.append((task, kwargs))
		return {"status": "success", "response": "ok", "summary": "hecho"}


def _patch_dag_agent(monkeypatch):
	"""Sustituye MinionFactory.create (solo 'agent') y _resolve_minion_kind."""
	import red_pill.swarm.factory as fac

	fake = _FakeAgentMinion()
	monkeypatch.setattr(fac.MinionFactory, "create", staticmethod(lambda minion_id, **kw: fake if minion_id == "agent" else None))
	monkeypatch.setattr("red_pill.jobs.drivers.dag_types.base._resolve_minion_kind", lambda mid: "agent" if mid == "agent" else None)
	return fake


def test_dag_job_validate_requires_mission_id():
	from red_pill.jobs.drivers.dag import DagJobDriver

	d = DagJobDriver()
	with pytest.raises(ValueError, match="mission_id"):
		d.validate({"manifest": {"workdir": "/tmp", "stages": [{"id": "a", "type": "agent", "minion": "agent", "model": "m", "prompt": "x"}]}})
	# on_fail inválido / type inválido rechazados en submit
	with pytest.raises(ValueError, match="type"):
		d.validate(_dag_payload("/tmp", stages=[{"id": "impl", "type": "bogus", "minion": "agent", "model": "m", "prompt": "x"}]))
	with pytest.raises(ValueError, match="model"):
		d.validate(_dag_payload("/tmp", stages=[{"id": "impl", "type": "agent", "minion": "agent", "model": "flash", "prompt": "x"}]))
	with pytest.raises(ValueError, match="depends_on"):
		d.validate(
			_dag_payload(
				"/tmp",
				stages=[
					{"id": "impl", "type": "agent", "minion": "agent", "model": "m", "prompt": "x", "depends_on": ["nope"]},
				],
			)
		)


def test_dag_job_steps_to_completion_with_checkpoint(tmp_path, monkeypatch):
	from red_pill.jobs.drivers.dag import DagJobDriver

	ws = tmp_path / "ws"
	(ws / ".cell" / "reports").mkdir(parents=True)
	_patch_dag_agent(monkeypatch)

	d = DagJobDriver()
	payload = _dag_payload(
		str(ws),
		stages=[
			{"id": "impl", "type": "agent", "minion": "agent", "model": "opencode-go/deepseek-v4-pro", "prompt": "impl"},
			{
				"id": "validator",
				"type": "agent",
				"minion": "agent",
				"model": "opencode-go/deepseek-v4-pro",
				"prompt": "valida",
				"depends_on": ["impl"],
			},
		],
	)
	d.preflight(payload)
	o1 = d.step(payload, {})
	assert o1.new_checkpoint["completed_stage_ids"] == ["impl"] and not o1.completed
	assert o1.progress["current"] == 1 and o1.progress["total"] == 2
	o2 = d.step(payload, o1.new_checkpoint)
	assert o2.completed and o2.new_checkpoint["completed_stage_ids"] == ["impl", "validator"]
	# Telemetría pública (espejo, no autoritativa)
	status = (ws / ".cell" / "dag_status.json").read_text()
	assert '"completed": 2' in status and '"status": "completed"' in status
	# Envelopes serializados por el DAG (las etapas agénticas dejan `<id>.json`
	# libre para el reporte de rol que escribe el agente).
	assert (ws / ".cell" / "reports" / "impl.envelope.json").is_file()


def test_dag_job_resume_from_handoff_checkpoint(tmp_path, monkeypatch):
	"""Control transferible: un checkpoint escrito desde fuera (handoff) se respeta."""
	from red_pill.jobs.drivers.dag import DagJobDriver

	ws = tmp_path / "ws"
	(ws / ".cell" / "reports").mkdir(parents=True)
	_patch_dag_agent(monkeypatch)

	d = DagJobDriver()
	payload = _dag_payload(
		str(ws),
		stages=[
			{"id": "a", "type": "agent", "minion": "agent", "model": "opencode-go/deepseek-v4-pro", "prompt": "a"},
			{"id": "b", "type": "agent", "minion": "agent", "model": "opencode-go/deepseek-v4-pro", "prompt": "b", "depends_on": ["a"]},
			{"id": "c", "type": "agent", "minion": "agent", "model": "opencode-go/deepseek-v4-pro", "prompt": "c", "depends_on": ["b"]},
		],
	)

	# El main-loop tomó el control tras la etapa 'a' y ejecutó 'b' inline:
	handoff = {"completed_stage_ids": ["a", "b"], "results": {"a": "hecho", "b": "valido-inline"}}
	o = d.step(payload, handoff)
	assert o.completed
	assert o.new_checkpoint["completed_stage_ids"] == ["a", "b", "c"]
	assert o.new_checkpoint["results"]["b"] == "valido-inline"


def test_dag_job_continue_on_error_warns_not_burns_breaker(tmp_path, monkeypatch):
	from red_pill.jobs.drivers.dag import DagJobDriver

	ws = tmp_path / "ws"
	(ws / ".cell" / "reports").mkdir(parents=True)

	class _Failing(_FakeAgentMinion):
		async def execute(self, task, **kwargs):
			return {"status": "failed", "error": "API down"}

	import red_pill.swarm.factory as fac

	monkeypatch.setattr(fac.MinionFactory, "create", staticmethod(lambda minion_id, **kw: _Failing() if minion_id == "agent" else None))
	monkeypatch.setattr("red_pill.jobs.drivers.dag_types.base._resolve_minion_kind", lambda mid: "agent")
	d = DagJobDriver()
	payload = _dag_payload(
		str(ws),
		stages=[
			{"id": "impl", "type": "agent", "minion": "agent", "model": "opencode-go/deepseek-v4-pro", "prompt": "x", "on_fail": "warn"},
			{"id": "validator", "type": "agent", "minion": "agent", "model": "opencode-go/deepseek-v4-pro", "prompt": "y", "depends_on": ["impl"]},
		],
	)
	o = d.step(payload, {})
	# continue-on-error: avanza y marca FAILED, sin lanzar (no quema attempts)
	assert "FAILED" in o.new_checkpoint["results"]["impl"]
	assert not o.completed


def test_dag_job_on_fail_stop_raises(tmp_path, monkeypatch):
	from red_pill.jobs.drivers.dag import DagJobDriver

	ws = tmp_path / "ws"
	(ws / ".cell" / "reports").mkdir(parents=True)

	class _Failing(_FakeAgentMinion):
		async def execute(self, task, **kwargs):
			return {"status": "failed", "error": "API down"}

	import red_pill.swarm.factory as fac

	monkeypatch.setattr(fac.MinionFactory, "create", staticmethod(lambda minion_id, **kw: _Failing() if minion_id == "agent" else None))
	monkeypatch.setattr("red_pill.jobs.drivers.dag_types.base._resolve_minion_kind", lambda mid: "agent")
	d = DagJobDriver()
	payload = _dag_payload(
		str(ws),
		stages=[
			{"id": "impl", "type": "agent", "minion": "agent", "model": "opencode-go/deepseek-v4-pro", "prompt": "x", "on_fail": "stop"},
		],
	)
	with pytest.raises(RuntimeError, match="on_fail=stop"):
		d.step(payload, {})


def test_job_manager_mission_id_isolation(queue, clean_registry):
	"""Dos misiones en paralelo no se pisan: mission_id filtra jobs y update_checkpoint."""
	register_driver(CountingDriver)
	q = queue
	id_a = q.enqueue_task(source="dag_job", payload=_dag_payload("/tmp", mission_id="A"), mission_id="A")
	id_b = q.enqueue_task(source="dag_job", payload=_dag_payload("/tmp", mission_id="B"), mission_id="B")

	only_a = q.list_tasks(mission_id="A")
	assert [t["id"] for t in only_a] == [id_a]
	assert [t["id"] for t in q.list_tasks(mission_id="B")] == [id_b]
	assert len(q.list_tasks()) == 2

	# update_checkpoint (handoff) solo aplica a jobs no-en-vuelo
	assert q.update_checkpoint(id_a, {"step_index": 5}, {"current": 5, "total": 10, "percent": 50})
	assert q.get_task(id_a)["checkpoint_data"]["step_index"] == 5
	with q._get_connection() as c:
		c.execute("UPDATE cognitive_tasks SET status='PROCESSING' WHERE id=?", (id_b,))
	assert not q.update_checkpoint(id_b, {"step_index": 1})


# ── Guard de padre terminal + cascadas (auditoría adversarial 2026-09-23) ──────


def test_child_of_completed_parent_starts_pending(queue):
	parent = queue.enqueue_task(source="test", payload={"i": 1})
	queue.mark_completed(parent)
	child = queue.enqueue_task(source="test", payload={"i": 2}, parent_task_id=parent)
	assert queue.get_task(child)["status"] == "PENDING"


def test_child_of_frustrated_parent_is_refused(queue):
	parent = queue.enqueue_task(source="test", payload={"i": 1})
	for _ in range(3):
		queue.mark_failed(parent, "boom")
	assert queue.get_task(parent)["status"] == "FRUSTRATED"
	with pytest.raises(ValueError):
		queue.enqueue_task(source="test", payload={"i": 2}, parent_task_id=parent)


def test_child_of_missing_parent_is_refused(queue):
	with pytest.raises(ValueError):
		queue.enqueue_task(source="test", payload={}, parent_task_id="no-such-id")


def test_breaker_failure_cancels_blocked_children(queue):
	parent = queue.enqueue_task(source="test", payload={"i": 1})
	child = queue.enqueue_task(source="test", payload={"i": 2}, parent_task_id=parent)
	grandchild = queue.enqueue_task(source="test", payload={"i": 3}, parent_task_id=child)
	assert queue.get_task(child)["status"] == "BLOCKED"
	for _ in range(3):
		queue.mark_failed(parent, "boom")
	assert queue.get_task(parent)["status"] == "FRUSTRATED"
	assert queue.get_task(child)["status"] == "FRUSTRATED"
	assert queue.get_task(grandchild)["status"] == "FRUSTRATED"


def test_purge_terminal_leaves_no_blocked_orphans(queue):
	parent = queue.enqueue_task(source="test", payload={"i": 1})
	child = queue.enqueue_task(source="test", payload={"i": 2}, parent_task_id=parent)
	with queue._get_connection() as conn:
		conn.execute("UPDATE cognitive_tasks SET status='FRUSTRATED' WHERE id=?", (parent,))
	assert queue.purge_terminal() >= 1
	assert queue.get_task(parent) is None
	assert queue.get_task(child) is None
	with queue._get_connection() as conn:
		blocked = conn.execute("SELECT COUNT(*) FROM cognitive_tasks WHERE status='BLOCKED'").fetchone()[0]
	assert blocked == 0


def test_purge_task_force_cascades_blocked_children(queue):
	parent = queue.enqueue_task(source="test", payload={"i": 1})
	child = queue.enqueue_task(source="test", payload={"i": 2}, parent_task_id=parent)
	with queue._get_connection() as conn:
		conn.execute("UPDATE cognitive_tasks SET status='PAUSED' WHERE id=?", (parent,))
	assert queue.purge_task(parent, force=True) is True
	assert queue.get_task(parent) is None
	assert queue.get_task(child)["status"] == "FRUSTRATED"
