"""Queue hygiene — autolimpieza nocturna de la cola central (bunker_queue.db).

Borra COMPLETED/FRUSTRATED antiguos y marca como FRUSTRATED (dead-letter, con
señal de dolor `queue_stuck_tasks`) los PROCESSING colgados sin latido. Solo
alcanza a los carriles sin recuperación propia (samantha, cognitivo): el carril
mecánico de drivers se auto-recupera vía requeue_stale a los 15 minutos.
"""

import logging
from typing import Any, Dict

from red_pill.swarm.agents.janitor_plugins.base import JanitorPlugin, bury_signal

logger = logging.getLogger(__name__)


class QueueHygienePlugin(JanitorPlugin):
	@property
	def name(self) -> str:
		return "queue_hygiene"

	async def execute(self, janitor: Any, config_dict: dict, **kwargs) -> Dict[str, Any]:
		janitor.log("[Janitor] Running queue_hygiene plugin...")
		plugin_cfg = config_dict.get("plugins", {}).get(self.name, {})
		# AD-204: tareas de la cola (datos del sistema) envejecen con
		# `SYSTEM_OPS_CLOCK` (system). La detección de PROCESSING colgado sigue
		# siendo un timeout de ejecución/deadline (reloj natural).
		import time
		from datetime import datetime, timezone

		from red_pill.core import activity_clocks as clocks

		clock_name = clocks.resolve_system_ops_clock(plugin_cfg.get("clock"))
		now = time.time()
		completed_days = plugin_cfg.get("completed_days_to_keep", 7)
		frustrated_days = plugin_cfg.get("frustrated_days_to_keep", 14)
		cut_completed = clocks.cutoff_for(clock_name, float(completed_days), now)
		cut_frustrated = clocks.cutoff_for(clock_name, float(frustrated_days), now)

		def _iso(ts, fallback="1970-01-01 00:00:00"):
			if ts is None:
				return fallback
			return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

		from red_pill.cognitive.queue_manager import CognitiveQueueManager

		hygiene = CognitiveQueueManager().purge_hygiene(
			completed_days=completed_days,
			frustrated_days=frustrated_days,
			stale_processing_hours=plugin_cfg.get("stale_processing_hours", 24),
			completed_before=_iso(cut_completed),
			frustrated_before=_iso(cut_frustrated),
		)
		janitor.log(
			f"[Janitor] Queue hygiene: {hygiene['completed_purged']} completed, "
			f"{hygiene.get('superseded_degraded_purged', 0)} degraded superseded y "
			f"{hygiene['frustrated_purged']} frustrated purgados, {hygiene['stuck_marked']} colgados marcados FRUSTRATED."
		)

		if hygiene["stuck_marked"]:
			try:
				from red_pill.memory import MemoryManager

				MemoryManager().inject_signal(
					name="queue_stuck_tasks",
					intensity=6.0,
					signal_type="pain",
					source="Janitor",
					originator=f"queue_hygiene ({hygiene['stuck_marked']} tareas colgadas en PROCESSING)",
				)
			except Exception as sig_err:
				logger.warning(f"[Janitor] Failed to inject queue_stuck_tasks signal: {sig_err}")
		else:
			# El estado cesó: el aviso se entierra (contrato de ciclo de vida).
			bury_signal("queue_stuck_tasks", memory_manager=kwargs.get("memory_manager"))

		return hygiene
