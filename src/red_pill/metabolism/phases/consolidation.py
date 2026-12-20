"""Fase `consolidation` = HubSynthesisPhase (single-writer).

Sintetiza **hubs de sesión** + **hilo de Ariadna** sobre los engramas curados ya
presentes en Qdrant. La fuente de `work_memories`/`social_memories` es la
**ascensión de Memento**; la ingesta legacy `interaction_memories → work/social`
(drenaje + staging + distill) fue **retirada en v8.0.0 y eliminada**.

`requires_gpu=True`: el runner difiere la fase (señal benigna `vram_busy`) si la
GPU está comprometida, mientras las fases CPU (mantenimiento) siguen corriendo.
"""

from __future__ import annotations

import logging

import red_pill.config as cfg
from red_pill.metabolism.ephemeral_server import EphemeralServer, _check_llm_available
from red_pill.metabolism.phases.base import SleepContext, SleepPhase

logger = logging.getLogger(__name__)


def _run_hub_and_thread(memory_manager, progress_cb=None) -> tuple[dict, dict]:
	"""Síntesis de hubs + micro-hilo de Ariadna sobre los engramas existentes.

	Ambos trazados con sus propios flags (SW_HUBS_ENABLED / SW_THREAD_ENABLED);
	no-op secuencial si están off. `SW_HUBS_MAX_SESSIONS_PER_CYCLE` acota el
	backfill (0 = sin tope); idempotente por `hub_input_hash`.

	Devuelve (hub_stats, thread_stats) para que la fase reporte su producción
	real (hubs escritos, enlaces de hilo) en vez del contador vestigial.
	`progress_cb` publica avance fino ("hubs <colección> k/N", luego "thread").
	"""
	empty = {"enabled": False}
	try:
		from red_pill.metabolism.hub_synthesis import synthesize_session_hubs
		from red_pill.metabolism.thread_synthesis import weave_member_threads

		_cap = int(getattr(cfg, "SW_HUBS_MAX_SESSIONS_PER_CYCLE", 0) or 0)
		hub_stats = synthesize_session_hubs(memory_manager, limit_sessions=(_cap or None), progress_cb=progress_cb)

		def _report_thread(current: int, total: int = 1) -> None:
			if not callable(progress_cb):
				return
			try:
				progress_cb(label="thread", current=current, total=total)
			except Exception:
				pass

		_report_thread(0)
		thread_stats = weave_member_threads(memory_manager)
		_report_thread(1)
		if hub_stats.get("enabled") or thread_stats.get("enabled"):
			logger.info(f"[SLEEP ENGINE] Hubs: {hub_stats} · Thread: {thread_stats}")
		return hub_stats, thread_stats
	except Exception as e:
		logger.error(f"[SLEEP ENGINE] Hub/thread synthesis failed: {e}")
		return empty, empty


class HubSynthesisPhase(SleepPhase):
	"""Fase del sueño: hubs de sesión + hilo de Ariadna (single-writer).

	El `name` = "consolidation" se conserva como stage-id del DAG (G21).
	"""

	@property
	def name(self) -> str:
		return "consolidation"

	@property
	def requires_gpu(self) -> bool:
		return True

	def execute(self, ctx: SleepContext) -> None:
		memory_manager = ctx.memory_manager
		# La síntesis de hubs necesita el LLM; si está caído, se intenta levantar
		# el servidor efímero (best-effort). Si no hay LLM → se difiere al
		# siguiente ciclo (el runner ya difiere por GPU vía requires_gpu).
		if not _check_llm_available():
			logger.warning("[SLEEP ENGINE] Local LLM offline; levantando servidor efímero para hubs.")
			try:
				if not EphemeralServer().start(memory_manager):
					logger.warning("[SLEEP ENGINE] LLM no disponible; hubs/hilo diferidos al próximo ciclo.")
					ctx.llm_offline = True
					return
			except Exception as e:
				logger.error(f"[SLEEP ENGINE] Failed to start ephemeral server: {e}")
				return
		hub_stats, thread_stats = _run_hub_and_thread(memory_manager, progress_cb=getattr(ctx, "progress_cb", None))
		# Producción real: cada hub es un engrama nuevo; cada enlace es una
		# mutación de payload sobre un miembro (detalle, no unidad).
		hubs = int((hub_stats or {}).get("hubs_written", 0) or 0)
		links = int((thread_stats or {}).get("links", 0) or 0)
		ctx.record(self.name, hubs, hubs=hubs, thread_links=links)
