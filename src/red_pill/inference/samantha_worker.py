"""
SamanthaWorker — Event-driven background thread for local LLM task processing.

Architecture:
- Daemon thread of the IDEWorker (dies with parent, NOT a separate daemon)
- Sleeps via threading.Event.wait() (0 CPU when idle)
- Wakes on signal from worker when tasks are pending
- Processes ALL pending tasks in batch (single Samantha boot)
- Grace period before shutdown to avoid boot-churn
- Watchdog: worker monitors thread health, restarts if stuck

This replaces the synchronous drain_queue() that blocked the worker poll loop.
"""

import logging
import threading
import time
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

# ── Configuration ─────────────────────────────────────────
SAMANTHA_SOURCE = "samantha"
WATCHDOG_TIMEOUT = 120  # seconds — if no heartbeat for this long, worker kills us
# Latido mientras el hilo ESPERA. Sin él, `is_healthy()` medía «hace cuánto que
# no hay trabajo», no «el hilo responde»: un pulse largo (>120 s sin tareas
# Samantha) parecía colgado y el watchdog mataba un hilo sano. Medido el
# 2026-11-18: 13 kills/24 h, siempre `task: None`, todos al final de un
# despertar (336 s, 402 s, 340 s). Debe quedar cómodamente por debajo del tope.
IDLE_HEARTBEAT_SECONDS = max(5, WATCHDOG_TIMEOUT // 3)
DEFAULT_IDLE_TIMEOUT = 60  # seconds — grace period before shutting down ephemeral
STALE_RECOVERY_SECONDS = 900  # huérfanos PROCESSING del carril → PENDING (disyuntor) a los 15 min


# ── Task handlers registry ────────────────────────────────
_HANDLERS: Dict[str, Callable] = {}


def register_handler(action: str):
	"""Decorator to register a Samantha task handler."""

	def decorator(fn):
		_HANDLERS[action] = fn
		return fn

	return decorator


def _prompt(prompt_id: str, **runtime: Any) -> tuple:
	"""Render (user, system) del componente `inference` (PROMPT-001 F5)."""
	from red_pill.core import prompts as core

	return core.render("inference", prompt_id, **runtime), core.system_text("inference", prompt_id) or ""


# ── Built-in handlers ─────────────────────────────────────


@register_handler("compact_session")
def _handle_compact_session(payload: Dict[str, Any], samantha_fn: Callable) -> Dict[str, Any]:
	"""Compacts a Telegram session using Samantha for summarization."""
	history_text = payload.get("history_text", "")

	if not history_text:
		return {"status": "skipped", "reason": "empty history"}

	# Mismo prompt operativo que el compactor B-02 (decisiones, refs, pendientes,
	# blockers, próximo paso). El prompt legacy `samantha_compact_user` no metía
	# el historial de forma fiable y Samantha devolvía "no hay mensajes".
	from red_pill.session.summarizer import compaction_system_prompt, render_compaction_prompt

	prompt = render_compaction_prompt(
		history_text,
		"Compactación de una conversación de Telegram. Resume decisiones, refs, pendientes, blockers y próximo paso.",
	)
	system_prompt = compaction_system_prompt()
	summary = samantha_fn(prompt=prompt, system_prompt=system_prompt, max_tokens=500)

	if not summary:
		return {"status": "error", "reason": "Samantha returned empty"}

	return {"status": "completed", "summary": summary, "session_id": payload.get("session_id", "")}


@register_handler("classify")
def _handle_classify(payload: Dict[str, Any], samantha_fn: Callable) -> Dict[str, Any]:
	"""Classify text into categories using Samantha."""
	text = payload.get("text", "")
	categories = payload.get("categories", [])

	prompt, system_prompt = _prompt("samantha_classify_user", categories=", ".join(categories), text=text)
	result = samantha_fn(prompt=prompt, system_prompt=system_prompt, max_tokens=20)

	return {"status": "completed", "category": result or "unknown"}


@register_handler("summarize")
def _handle_summarize(payload: Dict[str, Any], samantha_fn: Callable) -> Dict[str, Any]:
	"""Generic summarization task."""
	text = payload.get("text", "")
	max_tokens = payload.get("max_tokens", 200)

	prompt, system_prompt = _prompt("samantha_summarize_user", text=text)
	result = samantha_fn(prompt=prompt, system_prompt=system_prompt, max_tokens=max_tokens)

	return {"status": "completed", "summary": result or ""}


# ── Enqueue helper (used by producers) ────────────────────


def enqueue(action: str, payload: Dict[str, Any], priority: int = 5, parent_task_id: Optional[str] = None, mission_id: Optional[str] = None) -> str:
	"""Enqueue a task for Samantha processing.

	Args:
		action: Handler name (e.g. 'compact_session', 'classify', 'summarize')
		payload: Task-specific data
		priority: 1-10, higher = more urgent
		parent_task_id: id del job/DAG padre (trazabilidad JOB-001)
		mission_id: grupo de aislamiento (los hijos heredan el vínculo)

	Returns:
		Task ID
	"""
	from red_pill.cognitive.queue_manager import CognitiveQueueManager

	payload["action"] = action
	qm = CognitiveQueueManager()
	task_id = qm.enqueue_task(source=SAMANTHA_SOURCE, payload=payload, priority=priority, parent_task_id=parent_task_id, mission_id=mission_id)
	logger.info(f"[SamanthaQueue] Enqueued task {task_id}: {action}")
	return task_id


# ── SamanthaWorker Thread ─────────────────────────────────


class SamanthaWorker(threading.Thread):
	"""
	Event-driven daemon thread for processing Samantha (local LLM) tasks.

	Lifecycle:
	1. Sleeps via Event.wait() → 0 CPU
	2. Worker signals wake() → thread wakes
	3. Boots Samantha (on-demand or via Hypervisor)
	4. Drains ALL pending tasks in batch
	5. Grace period (IDLE_TIMEOUT) → if new work arrives, continue
	6. Shutdown Samantha if ephemeral
	7. Back to sleep
	"""

	daemon = True  # Dies with the worker process

	def __init__(self, idle_timeout: int = DEFAULT_IDLE_TIMEOUT):
		super().__init__(name="SamanthaWorker")
		self._wake_event = threading.Event()
		self._running = True
		self._idle_timeout = idle_timeout
		self._health_ts = time.time()
		self._current_task_id: Optional[str] = None
		self._draining = False  # True mientras corre el bucle de drenaje (boot + pop + process)
		self._stats = {"processed": 0, "failed": 0, "boots": 0}

	def wake(self) -> None:
		"""NON-BLOCKING. Signal that there are pending tasks."""
		self._wake_event.set()

	def is_healthy(self, timeout: int = WATCHDOG_TIMEOUT) -> bool:
		"""Watchdog check: has the thread reported health recently?"""
		return (time.time() - self._health_ts) < timeout

	def is_idle(self) -> bool:
		"""True cuando no hay tarea Samantha en vuelo ni pendiente.

		`_draining` cubre la ventana entre el pop (que ya marca PROCESSING y deja
		`has_pending` en False) y la asignación de `_current_task_id`: sin él, un
		observador externo podría creer que el carril está quieto justo cuando
		acaba de arrancar una tarea.
		"""
		if self._draining or self._current_task_id is not None:
			return False
		from red_pill.cognitive.queue_manager import CognitiveQueueManager

		return not CognitiveQueueManager().has_pending(source=SAMANTHA_SOURCE)

	def wait_until_idle(self, timeout: float) -> bool:
		"""Espera acotada a que el carril quede drenado (sin vuelo ni PENDING).

		Pensado para el final del pulse oneshot: al volver del proceso, los hilos
		daemon mueren con él y una tarea en vuelo (p. ej. compactación) quedaría
		huérfana en PROCESSING. Devuelve True si quedó idle antes de `timeout`;
		False si venció o el hilo murió — la recuperación de huérfanos del
		siguiente pulse se encarga de la tarea a medias.
		"""
		deadline = time.monotonic() + timeout
		while time.monotonic() < deadline:
			if not self.is_alive():
				return False
			try:
				if self.is_idle():
					return True
			except Exception as e:
				logger.error(f"[SamanthaWorker] wait_until_idle check failed: {e}")
				return False
			time.sleep(0.25)
		return False

	def get_stats(self) -> Dict[str, Any]:
		"""Return processing statistics."""
		return {**self._stats, "healthy": self.is_healthy(), "alive": self.is_alive()}

	def stop(self) -> None:
		"""Graceful shutdown."""
		self._running = False
		self._wake_event.set()  # Unblock wait

	def run(self) -> None:
		"""Main thread loop."""
		logger.info("[SamanthaWorker] Thread started (event-driven, 0 CPU when idle)")
		while self._running:
			try:
				# Espera ACOTADA: cada caducidad deja un latido. `is_healthy()` mide
				# que el hilo responde, no que tenga trabajo; con `wait()` infinito
				# un idle >WATCHDOG_TIMEOUT se leía como «colgado» (ver constante).
				woke = self._wake_event.wait(timeout=IDLE_HEARTBEAT_SECONDS)
				if not self._running:
					break
				self._health_ts = time.time()
				if not woke:
					continue
				self._wake_event.clear()
				self._drain_cycle()
			except Exception as e:
				logger.error(f"[SamanthaWorker] Cycle error: {e}")
				# Interruptible back-off: the original time.sleep(5) ignored
				# stop() for the full 5s (e.g. transient DB errors like
				# "unable to open database file" delayed teardown and flaked
				# lifecycle tests). Sleep in slices so shutdown stays prompt
				# while a pending wake() is never consumed here.
				deadline = time.monotonic() + 5
				while self._running and time.monotonic() < deadline:
					time.sleep(0.1)

		logger.info(f"[SamanthaWorker] Thread stopped. Stats: {self._stats}")

	def _drain_cycle(self) -> None:
		"""Drena todas las tareas Samantha pendientes vía router."""
		from red_pill.cognitive.queue_manager import CognitiveQueueManager

		qm = CognitiveQueueManager()

		# Peek first — if no work, don't touch the router
		if not qm.has_pending(source=SAMANTHA_SOURCE):
			return

		if not self._boot_samantha():
			self._fail_all_pending(qm, "Samantha boot failed")
			return

		self._draining = True
		try:
			while self._running:
				task = qm.pop_next_task(allowed_sources=[SAMANTHA_SOURCE])
				if not task:
					break

				self._current_task_id = task["id"]
				self._health_ts = time.time()
				self._process_task(qm, task)
				self._current_task_id = None
		finally:
			self._draining = False

	def _boot_samantha(self) -> bool:
		"""Comprueba que el router local responde antes de drenar el carril."""
		try:
			from red_pill.core.inference_client import InferenceClient

			InferenceClient(timeout=3).healthz(timeout=3)
			self._stats["boots"] += 1
			return True
		except Exception as e:
			logger.error(f"[SamanthaWorker] Router local no disponible: {e}")
			return False

	def _process_task(self, qm, task: Dict[str, Any]) -> None:
		"""Process a single task."""
		task_id = task["id"]
		payload = task["payload"]
		action = payload.get("action", "unknown")

		handler = _HANDLERS.get(action)
		if not handler:
			logger.warning(f"[SamanthaWorker] No handler for '{action}'. Marking failed.")
			qm.mark_failed(task_id, f"Unknown action: {action}")
			self._stats["failed"] += 1
			return

		try:
			from red_pill.inference.samantha_on_demand import _call_llm

			def samantha_fn(prompt: str, system_prompt: str = "", max_tokens: int = 300) -> Optional[str]:
				return _call_llm(prompt, system_prompt, max_tokens)

			logger.info(f"[SamanthaWorker] Processing {task_id}: {action}")
			result = handler(payload, samantha_fn)

			if result.get("status") == "completed":
				payload["result"] = result
				qm.mark_completed(task_id)
				self._stats["processed"] += 1
				logger.info(f"[SamanthaWorker] ✓ {task_id} completed")

				# Post-processing callbacks
				self._run_callback(action, payload, result)

			elif result.get("status") == "skipped":
				qm.mark_completed(task_id)
				self._stats["processed"] += 1
				logger.info(f"[SamanthaWorker] ○ {task_id} skipped: {result.get('reason')}")
			else:
				qm.mark_failed(task_id, result.get("reason", "Non-success status"))
				self._stats["failed"] += 1

		except Exception as e:
			logger.error(f"[SamanthaWorker] ✗ {task_id} crashed: {e}")
			qm.mark_failed(task_id, str(e))
			self._stats["failed"] += 1

	def _run_callback(self, action: str, payload: Dict[str, Any], result: Dict[str, Any]) -> None:
		"""Post-processing callbacks after task completion."""
		if action == "compact_session":
			session_id = payload.get("session_id", "")
			summary = result.get("summary", "")
			channel_user_id = payload.get("channel_user_id", "")
			if session_id and summary and channel_user_id:
				try:
					from red_pill.telegram.session import TelegramSessionManager

					tsm = TelegramSessionManager()
					old_session = tsm.get_session(session_id)
					if not old_session:
						logger.error(f"[SamanthaWorker] Compaction callback: old session {session_id[:8]} missing; aborting rotation")
						return

					# The reset must land before we rotate. If it cannot record the
					# handoff, keep the old leg active rather than pointing Telegram
					# at a summary-less session.
					reset = tsm.reset_continuity(old_session, summary)
					if reset is None:
						logger.error(f"[SamanthaWorker] Compaction callback: reset_continuity failed for {session_id[:8]}; aborting rotation")
						return

					new_session = tsm.create_session(
						channel_user_id=channel_user_id,
						title=f"Compacted conversation (from {session_id[:8]})",
					)
					new_id = new_session["id"]
					# The reset already wrote the handoff into session_mirror; do not
					# mirror the Telegram echo again (it would appear twice in context).
					tsm.append_message(new_id, "user", f"[Resumen de la sesión anterior]: {summary}", mirror=False)
					tsm.append_message(
						new_id, "assistant", "Entendido. He archivado el historial en el Bünker y consolidado el contexto. Continuemos."
					)

					# Switch the persistent mapping before the old leg is purged.
					if not tsm.activate_session(channel_user_id, new_id):
						logger.error(f"[SamanthaWorker] Compaction callback: could not activate {new_id[:8]}; keeping old session")
						tsm.mark_for_deletion(new_id)
						return

					# Mark old session for purge (also expires its soul leg).
					tsm.mark_for_deletion(session_id)

					result["new_session_id"] = new_id
					logger.info(f"[SamanthaWorker] Compaction callback: {session_id[:8]} → {new_id}")
				except Exception as e:
					logger.error(f"[SamanthaWorker] Compaction callback failed: {e}")

	def _fail_all_pending(self, qm, reason: str) -> None:
		"""Mark each pending Samantha task failed ONCE (used when boot fails).

		mark_failed re-queues a task to PENDING while attempts < 3, so we must make a
		single pass over distinct ids — otherwise one transient boot failure re-pops and
		burns all 3 retries in this loop, stranding every task as FRUSTRATED with no
		chance to retry on a later wake().
		"""
		# Drain first (pop marks PROCESSING atomically, so tasks won't re-appear), then fail
		# each exactly once — mark_failed re-queues to PENDING while attempts < 3.
		drained = []
		while True:
			task = qm.pop_next_task(allowed_sources=[SAMANTHA_SOURCE])
			if not task:
				break
			drained.append(task["id"])
		for task_id in drained:
			qm.mark_failed(task_id, reason)
			self._stats["failed"] += 1
		logger.warning(f"[SamanthaWorker] {len(drained)} pending task(s) marked failed once: {reason}")
