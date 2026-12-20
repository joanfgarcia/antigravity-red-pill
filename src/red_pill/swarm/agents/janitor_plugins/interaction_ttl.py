"""TTL backstop de `interaction_memories` (RFC-002 §4.4 / S3, Fase 3).

El Sleep ya auto-drena el buffer al consolidar; esto solo barre lo que el
drenaje deja atrás (failed_ids que hoy quedan para siempre, noches con la
VRAM llena). El almacenamiento raw duradero es Memento — Qdrant conserva solo
la ventana caliente.

Aviso y tope duro se miden en **días activos** del reloj `BUFFER_CLOCK`
(`agent` por defecto: los datos de este buffer los genera la interacción del
agente, por su cuenta o con el Operador). Una ausencia de ambos no cobra edad.
Sin reloj legible, fail-closed: no se decide nada.

Guardarraíl: el TTL debe superar la ventana del pre-heating
(PRE_HEATING_LOOKBACK_HOURS, única fuente de verdad desde que el hardcode 48h
del tier-2 de 11_pre_heating.py se alineó a la config) — si no, el plugin se
niega a purgar. Los puntos llevan el epoch en `timestamp` (memory.py:513); se
filtra también `created_at` por si generaciones antiguas lo usaron.
"""

import logging
import time
from typing import Any, Dict, List, Optional

from red_pill.swarm.agents.janitor_plugins.base import JanitorPlugin, bury_signal

logger = logging.getLogger(__name__)


def _read_buffer_day_clock(plugin_cfg: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
	"""Snapshot del reloj del buffer (`BUFFER_CLOCK`, override `clock` del plugin)."""
	from red_pill.core import activity_clocks as clocks

	return clocks.read_clock(clocks.resolve_buffer_clock((plugin_cfg or {}).get("clock")))


def _active_day_cutoff(days: List[float], active_days: int) -> Optional[float]:
	"""Timestamp de corte para `active_days` días activos transcurridos.

	`days` es la lista ordenada de inicios de día activos del reloj de olvido.
	Un punto con `ts < days[-N]` tiene al menos N días activos encima; si aún no
	hay N días en el reloj no puede haber nada tan viejo (None).
	"""
	if active_days <= 0 or len(days) < active_days:
		return None
	return days[-active_days]


class InteractionTTLPlugin(JanitorPlugin):
	@property
	def name(self) -> str:
		return "interaction_ttl"

	async def execute(self, janitor: Any, config_dict: dict, **kwargs) -> Dict[str, Any]:
		from qdrant_client.http import models

		import red_pill.config as cfg
		from red_pill.memory import MemoryManager

		plugin_cfg = config_dict.get("plugins", {}).get(self.name, {})
		ttl_hours = int(plugin_cfg.get("ttl_hours", getattr(cfg, "INTERACTION_MEMORIES_TTL_HOURS", 72)))
		floor = int(getattr(cfg, "PRE_HEATING_LOOKBACK_HOURS", 48))
		if ttl_hours <= floor:
			janitor.log(f"[Janitor] interaction_ttl SKIPPED: TTL {ttl_hours}h no supera la ventana del pre-heating ({floor}h).")
			return {"purged": 0, "skipped": "ttl_below_preheating_window"}

		mem = kwargs.get("memory_manager") or MemoryManager()
		collection = "interaction_memories"
		if not mem.client.collection_exists(collection):
			return {"purged": 0}

		# Purge gate (SW_PURGE_GATE_ENABLED): once Sleep no longer drains the buffer,
		# this TTL is the SOLE purger. Purge by age alone would drop raw turns whose
		# session was never rendered into Memento (chronicle down/late). Gate: only
		# purge points whose session is present in `memento_registry`. Points without
		# `session_id` are NOT purged (can't verify) — the max-age backstop handles them.
		if bool(getattr(cfg, "SW_PURGE_GATE_ENABLED", False)):
			from red_pill.core import activity_clocks as clocks
			from red_pill.memento.registry import MementoRegistry, registry_session_aliases

			now = time.time()
			clock = _read_buffer_day_clock(plugin_cfg)
			# AD-204: también la ventana caliente del gate envejece con el reloj del
			# buffer (`BUFFER_CLOCK`): una ausencia sin actividad no purga copias
			# renderizadas por el mero paso del calendario. Sin reloj, fail-closed.
			cutoff = clocks.cutoff_from_snapshot(clock, ttl_hours / 24.0, now)
			registry_path = kwargs.get("registry_path")
			registry = MementoRegistry(path=registry_path) if registry_path else MementoRegistry()
			# state["registry"] es anidado: {source: {session_id: entry}}, con claves
			# con prefijo de fuente y compuestas en `pi` (`pi:<cwd>/<ts>_<uuid>`); el
			# buffer guarda el id crudo. Los alias normalizan ambos lados.
			rendered = registry_session_aliases(registry.state)

			to_delete: set = set()
			if cutoff is None:
				janitor.log("[Janitor] interaction_ttl: sin reloj de buffer legible; purga de ventana caliente omitida (fail-closed).")
			else:
				stale_filter = models.Filter(
					should=[
						models.FieldCondition(key="timestamp", range=models.Range(lt=cutoff)),
						models.FieldCondition(key="created_at", range=models.Range(lt=cutoff)),
					]
				)
				offset = None
				while True:
					points, offset = mem.client.scroll(collection, scroll_filter=stale_filter, limit=500, offset=offset, with_payload=True)
					for p in points:
						meta = (p.payload or {}).get("metadata") or {}
						sid = meta.get("session_id")
						if sid and str(sid) in rendered:
							to_delete.add(p.id)
					if offset is None:
						break

			# Nunca purgar en silencio (2026-11-02): antes del tope duro, avisa de lo
			# que está a punto de perderse, con desglose por origen. Los turnos sin
			# `session_id` (legacy) no se pueden renderizar: su pérdida es definitiva
			# y hasta ahora ocurría sin que nadie se enterara (6 turnos el 00:22).
			#
			# Edad en DÍAS ACTIVOS del mismo reloj del buffer: una ausencia no cobra
			# edad ni dispara purgas al volver. Sin reloj legible, fail-closed.
			warn_days = int(getattr(cfg, "INTERACTION_WARN_BEFORE_DAYS", 7))
			max_age_days = int(getattr(cfg, "INTERACTION_MAX_AGE_DAYS", 30))
			days: List[float] = []
			if isinstance(clock, dict):
				days = sorted(float(d) for d in (clock.get("days") or []) if isinstance(d, (int, float)))
			orphaned = 0
			if not days:
				janitor.log("[Janitor] interaction_ttl: sin reloj de días activos; aviso y tope duro omitidos (fail-closed).")
			else:
				total = 0
				if warn_days > 0 and max_age_days > warn_days:
					warn_cutoff = _active_day_cutoff(days, max_age_days - warn_days)
					por_origen: Dict[str, int] = {}
					if warn_cutoff is not None:
						expiring = models.Filter(
							should=[
								models.FieldCondition(key="timestamp", range=models.Range(lt=warn_cutoff)),
								models.FieldCondition(key="created_at", range=models.Range(lt=warn_cutoff)),
							]
						)
						offset = None
						while True:
							points, offset = mem.client.scroll(collection, scroll_filter=expiring, limit=500, offset=offset, with_payload=True)
							for p in points:
								meta = (p.payload or {}).get("metadata") or {}
								sid = meta.get("session_id")
								if sid and str(sid) in rendered:
									continue  # ya vive en Memento: el buffer puede soltarlo
								origen = str(meta.get("originator") or "desconocido").split(":")[0]
								por_origen[origen] = por_origen.get(origen, 0) + 1
							if offset is None:
								break
						total = sum(por_origen.values())
					if total:
						detalle = ", ".join(f"{k} {v}" for k, v in sorted(por_origen.items(), key=lambda kv: -kv[1]))
						mem.inject_signal(
							name="interaction_expiring_soon",
							intensity=5.0,
							signal_type="pain",
							source="Janitor",
							message=(
								f"{total} turno(s) sin renderizar caducan en <= {warn_days} días activos y se pierden para siempre "
								f"(origen: {detalle})."
							),
						)
						janitor.log(f"[Janitor] interaction_ttl: {total} turno(s) a punto de caducar ({detalle}).")
					else:
						mem.evaporate_signals("interaction_expiring_soon")

				# Tope duro de edad (D18/F4): lo NO renderizado más viejo que el cap
				# de días activos se purga igualmente (el buffer no puede crecer sin
				# fin), y se emite una señal de dolor para que el operador sepa que el
				# chronicle va atrasado.
				hard_cutoff = _active_day_cutoff(days, max_age_days)
				if hard_cutoff is not None:
					hard_filter = models.Filter(
						should=[
							models.FieldCondition(key="timestamp", range=models.Range(lt=hard_cutoff)),
							models.FieldCondition(key="created_at", range=models.Range(lt=hard_cutoff)),
						]
					)
					offset = None
					while True:
						points, offset = mem.client.scroll(collection, scroll_filter=hard_filter, limit=500, offset=offset, with_payload=True)
						for p in points:
							sid = ((p.payload or {}).get("metadata") or {}).get("session_id")
							if not (sid and str(sid) in rendered):
								orphaned += 1
							to_delete.add(p.id)
						if offset is None:
							break

				if orphaned:
					try:
						mem.inject_signal(
							name="interaction_unrendered_purged",
							intensity=4.0,
							signal_type="pain",
							source="Janitor",
							message=f"{orphaned} turnos sin renderizar purgados por el tope de {max_age_days} días activos (chronicle atrasado).",
						)
					except Exception as _e:
						logger.debug(f"interaction_ttl: señal no inyectada: {_e}")
				else:
					# El chronicle volvió a ir al día: no se está perdiendo nada, así que
					# el aviso se entierra. Es ESTADO (¿está el chronicle perdiendo
					# turnos?), no un evento: mientras pierda, duele; cuando no, calla.
					bury_signal("interaction_unrendered_purged")
			ids = list(to_delete)
			if ids:
				mem.client.delete(collection, points_selector=models.PointIdsList(points=ids), wait=True)
			janitor.log(f"[Janitor] interaction_ttl (gated): {len(ids)} purgados ({orphaned} sin renderizar).")
			return {"purged": len(ids), "orphaned": orphaned, "ttl_hours": ttl_hours, "gate": True}

		# Sin gate (modo legacy): TTL de calendario del buffer.
		cutoff = time.time() - ttl_hours * 3600
		stale_filter = models.Filter(
			should=[
				models.FieldCondition(key="timestamp", range=models.Range(lt=cutoff)),
				models.FieldCondition(key="created_at", range=models.Range(lt=cutoff)),
			]
		)
		stale = mem.client.count(collection, count_filter=stale_filter, exact=True).count
		if stale:
			mem.client.delete(collection, points_selector=models.FilterSelector(filter=stale_filter), wait=True)
		janitor.log(f"[Janitor] interaction_ttl: {stale} punto(s) más viejos de {ttl_hours}h purgados del buffer.")
		return {"purged": stale, "ttl_hours": ttl_hours}
