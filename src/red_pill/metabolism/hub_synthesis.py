"""Hub synthesis sobre engramas EXISTENTES (single-writer D2/D7/D14).

Sustituye la síntesis de hubs que vivía acoplada al drenaje de
`interaction_memories`: ahora agrupa los engramas curados ya presentes en Qdrant
(`node_type="memento_engram"` o `origin="memento"`) por **sesión** y sintetiza un
hub de sesión (reemplaza el `raw_parent` perdido), marcando sus miembros para que
el recall los omita (entran por el hub).

Idempotente: `point_id` determinista por sesión + `hub_input_hash` (si el conjunto
de miembros no cambió, se salta la síntesis — sin coste LLM).

Todo tras `SW_HUBS_ENABLED`. No toca los índices de fase del DAG: se invoca desde
la fase existente.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import red_pill.config as cfg

logger = logging.getLogger(__name__)

_NS = uuid.NAMESPACE_OID
HUB_NODE_TYPE = "synthesis_hub"

# Mínimo de miembros por sesión para que la síntesis escriba hub. Es la ÚNICA
# fuente del umbral: `synthesize_session_hubs` lo aplica al agrupar y
# `sw_observability` lo importa para no volver a mentir con una copia.
HUB_MIN_SESSION_MEMBERS = 2

# Nodo de contenido: ascendido de Memento (o legacy sin node_type). Nunca un hub.
_CONTENT_NODE_TYPES = (None, "memento_engram")

# Versión del algoritmo de síntesis que escribió el hub. Sube cuando cambie el
# contrato (v2 = map-reduce jerárquico; v3 = índice recuperable: hub_title,
# hub_terms, scrub y orden de miembros); sirve para auditar hubs viejos.
HUB_SYNTH_VERSION = 3

# Motivos de bloqueo de migración (metadata, reversible): un hub sin >=2
# miembros no se puede re-sintetizar desde Qdrant. Se marca y se reintenta solo
# cuando una ascensión vuelve a aportar miembros (ver refresh_hub_block_state).
HUB_MIGRATION_BLOCKED_NO_MEMBERS = "no_members"
HUB_MIGRATION_BLOCKED_SINGLETON = "singleton"

# Fallbacks del sintetizador que NO son transitorios: el maestro produjo una
# salida inutilizable para ESTA entrada (JSON inválido, sin summary, eco de
# plantilla). A diferencia de `llm_unavailable`, reintentarlos con el mismo
# `hub_input_hash` paga la misma síntesis para el mismo veredicto, así que
# cuentan intento y la sesión acaba en espera (el mismo agujero del bloque de
# abajo, entrando por otra puerta: medido 2026-11-12, dos hubs con JSON roto).
_BILLABLE_FALLBACK_REASONS = frozenset({"invalid_output", "invalid_output_truncated", "map_reduce_exhausted"})

# Rechazos que YA pagaron una síntesis LLM y no dejaron hub (el input es el
# mismo, la compuerta también): reintentarlos cada ciclo paga el mismo coste
# para el mismo veredicto. Tras `SW_HUB_SYNTH_MAX_REJECTIONS` intentos con el
# mismo `hub_input_hash` la sesión queda EN ESPERA hasta que cambie su entrada
# (miembro nuevo, re-síntesis forzada o ajuste de la compuerta) o CADUQUE la
# espera (`SW_HUB_SYNTH_WAIT_RETRY_DAYS`): una sesión cerrada no cambia de
# entrada nunca, así que sin caducidad no se escribiría jamás. Los fallos
# transitorios (LLM caído) NO cuentan: son baratos y sí cambian solos.
# Marcador por miembro: hash + intentos + motivo + cuándo.


def wait_window_days() -> float:
	"""Ventana de caducidad de la espera, leída en UN solo punto (RULE 4 §3).

	`0` = espera indefinida, la conducta previa a 2026-11-12 (una sesión cerrada
	sin hub para siempre). La leen la compuerta —que decide si se paga otro
	intento— y la cita INFO —que dice cuándo caduca—: si cada una leyera el knob
	por su cuenta, el aviso podría fechar una ventana distinta de la que gobierna
	el pago. `scripts/hub_synth_state.py` la refleja para el instrumento; allí la
	lectura es de diagnóstico y no decide nada.
	"""
	return float(getattr(cfg, "SW_HUB_SYNTH_WAIT_RETRY_DAYS", 7.0) or 0.0)


def hub_point_id(collection: str, session_id: str) -> str:
	"""Id determinista del hub de sesión (idempotencia por upsert)."""
	return str(uuid.uuid5(_NS, f"hub:{collection}:{session_id}"))


def hub_input_hash(member_ids: List[Any]) -> str:
	"""Hash del conjunto de miembros (ids ordenados) → detecta cambios sin LLM."""
	return hashlib.sha256("\x00".join(sorted(str(i) for i in member_ids)).encode("utf-8")).hexdigest()


def is_hub_node(payload: Dict[str, Any]) -> bool:
	"""El punto es un hub de síntesis (marcado por fase Lazarus o por `node_type`)."""
	return payload.get("lazarus_phase") == HUB_NODE_TYPE or payload.get("node_type") == HUB_NODE_TYPE


def is_content_node(payload: Dict[str, Any]) -> bool:
	"""Engrama de contenido agrupable en un hub: Memento o legacy sin `node_type`; nunca un hub.

	Predicado único: lo usan la síntesis (qué se agrupa) y la observabilidad D26
	(sobre qué se mide la cobertura), para que numerador y denominador casen.
	"""
	if is_hub_node(payload):
		return False
	return payload.get("node_type") in _CONTENT_NODE_TYPES or payload.get("origin") == "memento"


def is_groupable(payload: Dict[str, Any]) -> bool:
	"""Contenido que la síntesis PUEDE agrupar: contenido con `session_id`.

	Es el denominador honesto de la cobertura D26: un legacy sin sesión nunca
	entrará en un hub, así que contarlo hundiría la cobertura (falsa alarma).
	"""
	return is_content_node(payload) and bool(payload.get("session_id"))


def _chrono_key(member: Tuple[Any, Dict[str, Any]]) -> Tuple[float, str]:
	"""Orden cronológico de los miembros (created_at; desempate estable por id)."""
	pid, payload = member
	try:
		ts = float((payload or {}).get("created_at") or 0.0)
	except (TypeError, ValueError):
		ts = 0.0
	return (ts, str(pid))


def sort_members_chronologically(members: List[Tuple[Any, Dict[str, Any]]]) -> List[Tuple[Any, Dict[str, Any]]]:
	"""Contrato único de orden hub→miembro (D-15): `created_at`, desempate id.

	Lo usan la síntesis, `hub_members` y `traverse_thread` para que los rangos
	`hub_partition_ranges` y la navegación hablen del mismo orden.
	"""
	return sorted(members, key=_chrono_key)


def group_by_session(points: List[Tuple[Any, Dict[str, Any]]]) -> Dict[str, List[Tuple[Any, Dict[str, Any]]]]:
	"""Agrupa engramas de contenido por `session_id` (excluye hubs y sin sesión).

	Los miembros se devuelven ORDENADOS por `created_at`: el map-reduce trocea
	"fragmentos cronológicos" y los rangos de navegación se calculan sobre ese
	orden, así que el orden de scroll de Qdrant (por id) no sirve.
	"""
	groups: Dict[str, List[Tuple[Any, Dict[str, Any]]]] = {}
	for pid, payload in points:
		payload = payload or {}
		if not is_groupable(payload):
			continue
		groups.setdefault(str(payload["session_id"]), []).append((pid, payload))
	for members in groups.values():
		members.sort(key=_chrono_key)
	return groups


def _members_to_chunks(members: List[Tuple[Any, Dict[str, Any]]]) -> List[Dict[str, Any]]:
	chunks: List[Dict[str, Any]] = []
	for member_index, (_pid, pl) in enumerate(members):
		texture = ""
		if pl.get("texture"):
			texture = str(pl["texture"]).strip()
		elif pl.get("theme") or pl.get("relics"):
			bits: List[str] = []
			if pl.get("theme"):
				bits.append(f"theme: {pl['theme']}")
			if pl.get("relics"):
				bits.append("relics: " + "; ".join(str(r) for r in pl["relics"]))
			texture = " | ".join(bits)
		chunks.append(
			{
				"summary": str(pl.get("content") or ""),
				"emotion": pl.get("emotion", "neutral"),
				"intensity": pl.get("intensity", 0.5),
				"texture": texture or None,
				"relics": pl.get("relics") or [],
				"lang": pl.get("lang"),
				"_member_index": member_index,
			}
		)
	return chunks


def _session_created_at(members: List[Tuple[Any, Dict[str, Any]]]) -> Optional[float]:
	vals = [float(pl["created_at"]) for _pid, pl in members if isinstance(pl.get("created_at"), (int, float))]
	return min(vals) if vals else None


def _rejection_marker(members: List[Tuple[Any, Dict[str, Any]]]) -> Tuple[str, int]:
	"""Último rechazo registrado en los miembros: `(hub_input_hash, intentos)`.

	Se lee del payload que ya se trajo el scroll: cero consultas extra.
	"""
	best_hash, best_count = "", 0
	for _pid, payload in members:
		count = int(payload.get("hub_synth_reject_count") or 0)
		if count > best_count:
			best_hash, best_count = str(payload.get("hub_synth_reject_hash") or ""), count
	return best_hash, best_count


def _rejection_age_days(members: List[Tuple[Any, Dict[str, Any]]]) -> Optional[float]:
	"""Edad del rechazo que sostiene la espera (días), o None si no la trae.

	Se lee del mismo payload del scroll: cero consultas extra. Un marcador sin
	`hub_synth_reject_at` (legacy, anterior al 2026-11-12) no permite saber la
	edad, así que se trata como caducado — cuesta UN intento y a partir de ahí el
	marcador ya lleva fecha.
	"""
	best_count, best_at = 0, 0.0
	for _pid, payload in members:
		count = int(payload.get("hub_synth_reject_count") or 0)
		if count > best_count:
			best_count = count
			try:
				best_at = float(payload.get("hub_synth_reject_at") or 0.0)
			except (TypeError, ValueError):
				best_at = 0.0
	if not best_at:
		return None
	return max(0.0, (time.time() - best_at) / 86400.0)


def _record_rejection(
	memory_manager: Any,
	collection: str,
	session_id: str,
	members: List[Tuple[Any, Dict[str, Any]]],
	ihash: str,
	reason: str,
	detail: Optional[Dict[str, Any]] = None,
) -> None:
	"""Anota en los miembros que ESTA entrada ya fue rechazada.

	Best-effort: si Qdrant no acepta el marcador, el siguiente ciclo vuelve a
	pagar la síntesis — el lado seguro (no se pierde nada, solo se gasta).
	El contador se reinicia cuando cambia el `hub_input_hash`: un miembro nuevo
	es una entrada nueva y merece su intento.

	`detail` (opcional) viaja CON el marcador: sin él, el rechazo solo dice
	«summary_over_hard_limit» y la noche siguiente repite el mismo veredicto
	sin poder distinguir «la compactación no llegó a correr» de «corrió N veces
	y el maestro no bajó». El marcador es el único sitio donde ese dato
	sobrevive: el hub no se escribe, así que no hay payload que lo guarde.
	"""
	prev_hash, prev_count = _rejection_marker(members)
	count = prev_count + 1 if prev_hash == ihash else 1
	ids = [pid for pid, _ in members]
	if not ids:
		return
	try:
		payload: Dict[str, Any] = {
			"hub_synth_reject_hash": ihash,
			"hub_synth_reject_count": count,
			"hub_synth_reject_reason": reason,
			"hub_synth_reject_at": time.time(),
		}
		if detail:
			payload["hub_synth_reject_detail"] = dict(detail)
		memory_manager.client.set_payload(
			collection_name=collection,
			payload=payload,
			points=ids,
		)
		suffix = ""
		if detail:
			suffix = " · " + " ".join(f"{k}={v}" for k, v in detail.items())
		logger.info(f"[HUBS] rechazo #{count} anotado en {collection}:{session_id} ({reason}){suffix}.")
	except Exception as e:
		logger.debug(f"[HUBS] no se pudo anotar el rechazo en {collection}:{session_id}: {e}")


def _synthesize_one(
	memory_manager: Any,
	collection: str,
	session_id: str,
	members: List[Tuple[Any, Dict[str, Any]]],
	synthesizer: Callable,
	affect_fn: Callable,
	force: bool = False,
	failure_reasons: Optional[List[Tuple[str, str]]] = None,
	waiting_notes: Optional[List[Tuple[str, Optional[float]]]] = None,
	point_id: Optional[str] = None,
	hub_role: str = "root",
	part_key: Optional[str] = None,
	progress_tag: str = "",
) -> str:
	"""Escribe (upsert) el hub de un grupo de sesión y marca sus miembros.

	`force=True` salta el atajo de idempotencia: lo usa la re-síntesis de hubs
	truncados (el conjunto de miembros no cambia, pero el algoritmo sí).

	`failure_reasons` (opcional, se muta) recibe `(sesión, motivo)` por cada
	rechazo: el aviso de dolor debe decir POR QUÉ, no solo cuántos — un WARNING
	sin causa no se puede diagnosticar (2026-11-10: 2 hubs caídos, causa
	imposible de reconstruir desde el tablero).

	`waiting_notes` (opcional, se muta) recibe `(sesión, días_hasta_caducidad)`
	por cada sesión EN ESPERA. Va aparte de los fallos a propósito: una espera
	acordada no es una herida, y su canal es INFO (con la fecha de la cita).
	"""

	def _fail(reason: str, billable: bool = False, detail: Optional[Dict[str, Any]] = None) -> str:
		"""Registra el fallo y, si costó una síntesis real, lo cuenta en el miembro.

		`billable=True` solo para rechazos del hub YA sintetizado: el LLM corrió
		y su veredicto no cambia si la entrada no cambia. `detail` se guarda en
		el marcador para que el reintento sepa POR QUÉ falló, no solo que falló.
		"""
		if failure_reasons is not None:
			failure_reasons.append((f"{collection}:{session_id}", reason))
		if billable:
			_record_rejection(memory_manager, collection, session_id, members, ihash, reason, detail)
		return "failed"

	members = sort_members_chronologically(members)
	member_ids = [pid for pid, _ in members]
	# MEM-011: una PARTE se escribe con su propio id (derivado de su primera
	# polaroid) y se marca como hija de la raíz; la raíz conserva el id de sesión.
	hid = point_id or hub_point_id(collection, session_id)
	ihash = hub_input_hash(member_ids)

	# Idempotencia: si el hub ya existe con el mismo input, no se re-sintetiza.
	# Con `SW_HUB_VERSION_INVALIDATION_ENABLED` también invalida al cambiar el
	# contrato (HUB_SYNTH_VERSION). Default OFF: la migración del corpus se
	# decide aparte (D-11) y no se dispara sola en un ciclo de sueño.
	previous_payload: Dict[str, Any] = {}
	try:
		existing = memory_manager.client.retrieve(collection_name=collection, ids=[hid])
		if existing:
			previous_payload = existing[0].payload or {}
	except Exception:
		pass
	if not force and previous_payload:
		if previous_payload.get("hub_input_hash") == ihash:
			prev_version = int(previous_payload.get("hub_synth_version") or 0)
			version_ok = prev_version >= HUB_SYNTH_VERSION or not bool(getattr(cfg, "SW_HUB_VERSION_INVALIDATION_ENABLED", False))
			if version_ok:
				# Reversible: si el hub estaba bloqueado y ahora tiene >=2
				# miembros (p.ej. tras una ascensión), se limpia el bloqueo
				# aunque el input hash no haya cambiado (skip).
				if len(member_ids) >= 2 and (
					bool(previous_payload.get("hub_migration_blocked")) or int(previous_payload.get("hub_members_count") or -1) != len(member_ids)
				):
					try:
						memory_manager.client.set_payload(
							collection_name=collection,
							payload={
								"hub_members_count": len(member_ids),
								"hub_migration_blocked": False,
								"hub_migration_blocked_reason": "",
								"hub_members_checked_at": time.time(),
							},
							points=[hid],
						)
					except Exception as exc:
						logger.debug(f"[HUBS] no se pudo limpiar el bloqueo de {collection}:{session_id}: {exc}")
				_mark_members(memory_manager, collection, members, hid)
				return "skipped"

	# Compuerta de coste (2026-11-10): un input ya rechazado N veces no se
	# vuelve a pagar. Sin esto, un summary que el maestro nunca baja del tope
	# duro re-sintetiza cada ciclo de sueño para siempre: mismo input, mismo
	# veredicto, coste LLM repetido sin ganancia.
	max_rejections = int(getattr(cfg, "SW_HUB_SYNTH_MAX_REJECTIONS", 2) or 0)
	if not force and max_rejections > 0:
		rej_hash, rej_count = _rejection_marker(members)
		if rej_hash == ihash and rej_count >= max_rejections:
			# La espera CADUCA: sin esto, una entrada cuyo hash no vuelve a
			# cambiar (sesión cerrada, miembro nuevo improbable) no se escribe
			# NUNCA y su aviso de dolor no muere jamás — no hay ciclo limpio que
			# lo entierre. Un intento por ventana mantiene el coste acotado.
			window = wait_window_days()
			age = _rejection_age_days(members)
			if not (window > 0 and (age is None or age >= window)):
				logger.info(
					f"[HUBS] {collection}:{session_id} en espera: entrada rechazada {rej_count}× sin cambios; "
					"no se paga otra síntesis (cambia el input o fuerza la re-síntesis)."
				)
				# La espera NO entra en `failure_reasons`: no es un fallo, es una
				# cita. Su aviso es INFO y vive en su propio canal (ver
				# `_emit_hub_waiting_signal`). Mezclarla con los fallos hacía que
				# una espera acordada gritara como WARNING cada noche.
				if waiting_notes is not None:
					remaining = None if window <= 0 else max(0.0, window - (age or 0.0))
					waiting_notes.append((f"{collection}:{session_id}", remaining))
				return "waiting"
			logger.info(
				f"[HUBS] {collection}:{session_id} en espera CADUCADA "
				f"({rej_count}× · {'sin fecha' if age is None else f'{age:.1f} d'} ≥ {window:.0f} d): "
				"un intento más (el fallo re-arma la ventana)."
			)

	from red_pill.metabolism.distiller import HUB_CONTENT_MAX_CHARS, HubBudgetError, _hub_summary_hard_limit

	def _global_overflow(exc: Exception) -> str:
		"""El body no cabe en el ESQUEMA (4.096). No es un rechazo de política.

		Para una PARTE se propaga: `synthesize_parts` la divide en sub-partes.
		Para la raíz se bloquea: no se re-paga el mismo input cada noche.
		"""
		if part_key is not None:
			raise HubBudgetError(str(exc)) from exc
		from red_pill.metabolism.hub_parts import _mark_blocked

		_mark_blocked(collection, session_id, None, "summary_over_global", {"error": str(exc)[:300]})
		logger.warning(f"[HUBS] hub fuera del esquema en {collection}:{session_id}; bloqueado: {exc}")
		return _fail("summary_over_global", billable=False)

	chunks = _members_to_chunks(members)
	# Feedback en vivo: este es el punto donde empieza la llamada LLM (la que
	# tarda minutos); sin esta línea el journal solo enseña escrituras de Qdrant.
	_tag = f"{progress_tag} " if progress_tag else ""
	_part = f" · parte {part_key}" if part_key else ""
	logger.info(
		f"[HUBS] {_tag}sintetizando {collection}:{session_id}{_part} "
		f"({len(members)} miembros, {sum(len(str(c.get('summary') or '')) for c in chunks)} chars)"
	)
	try:
		hub = synthesizer(chunks, cache_namespace=f"{collection}:{session_id}") or {}
	except HubBudgetError as exc:
		return _global_overflow(exc)
	if hub.get("_is_fallback"):
		# El sintetizador cayó al fallback mecánico (LLM caído): NO se escribe un
		# hub-basura ni se marcan miembros (quedarían ocultos sin hub real). Se
		# reintenta cuando el LLM esté disponible.
		#
		# Pero no todo fallback es transitorio (medido 2026-11-12): si el maestro
		# devolvió basura para ESTA entrada (JSON inválido, sin summary, eco de
		# plantilla), el veredicto no cambia solo y reintentarlo cada noche paga
		# la misma síntesis para siempre — el mismo agujero que cerró `_waiting`,
		# por otra puerta. Esos sí cuentan intento; el proveedor caído, no.
		fallback_reason = str(hub.get("_fallback_reason") or "llm_unavailable")
		# Una parte truncada no es un veredicto sobre el CONTENIDO: el modelo
		# agotó `max_tokens`. Se devuelve una señal propia para que
		# `synthesize_parts` la parta en mitades (input la mitad), sin armar el
		# reloj de 7 días de la sesión entera (2026-12-05, `e0ac5dc5`).
		if fallback_reason == "invalid_output_truncated" and part_key is not None:
			logger.warning(
				f"[HUBS] parte {part_key} truncada en {collection}:{session_id}; "
				f"se divide en mitades (no se reintenta el mismo input)."
			)
			return "output_truncated"
		if fallback_reason in _BILLABLE_FALLBACK_REASONS:
			logger.warning(
				f"[HUBS] síntesis descartada en {collection}:{session_id} ({fallback_reason}); se cuenta el intento (misma entrada, mismo veredicto)."
			)
			return _fail(f"sintesis_{fallback_reason}", billable=True)
		# El motivo viaja al aviso: `sintesis_llm_unavailable` (proveedor/VRAM)
		# es distinto de `sintesis_invalid_output` (el modelo sí respondió, mal).
		logger.warning(
			f"[HUBS] síntesis fallback transitorio en {collection}:{session_id} ({fallback_reason}); se omite sin contar intento."
		)
		return _fail(f"sintesis_{fallback_reason}")
	body = str(hub.get("summary") or "")
	# El ESQUEMA es el único techo que rechaza. El tope relativo por ideas
	# (1.000-3.000) es una POLÍTICA de longitud: si el summary cae entre la
	# política y el esquema, se escribe y se marca `hub_summary_over_policy`.
	# Antes se rechazaba y se reintentaba el mismo input cada ciclo, con el
	# mismo veredicto (medido 2026-12-05: 20 sesiones, todas <= 4.096).
	if len(body) > HUB_CONTENT_MAX_CHARS:
		return _global_overflow(
			HubBudgetError(f"summary {len(body)} chars > esquema {HUB_CONTENT_MAX_CHARS}")
		)
	policy_limit = _hub_summary_hard_limit(body)
	over_policy = len(body) > policy_limit
	if over_policy:
		logger.info(
			f"[HUBS] summary {len(body)} > política {policy_limit} en {collection}:{session_id}; "
			f"se escribe dentro del esquema y se marca over-policy "
			f"(compacted={bool(hub.get('summary_compacted'))}, "
			f"hard_compacted={bool(hub.get('summary_hard_compacted'))})."
		)
	if hub.get("summary_lang_mismatch"):
		logger.warning(f"[HUBS] summary en idioma distinto al dominante en {collection}:{session_id}; no se escribe (se reintenta con reescritura)")
		return _fail("summary_lang_mismatch", billable=True)
	title = str(hub.get("title") or "").strip()
	# D-12: el hub puede contener credenciales tecleadas en la sesión; se
	# redactan ANTES del upsert (idempotente, no toca el resto del texto).
	if bool(getattr(cfg, "SW_HUB_SCRUB_ENABLED", True)):
		from red_pill.memento.scrub import scrub_secrets

		body = scrub_secrets(body)
		title = scrub_secrets(title)
	if title:
		body = f"{title}\n{body}"
	emotion, intensity = affect_fn(chunks)

	metadata: Dict[str, Any] = {
		"node_type": HUB_NODE_TYPE,
		"lazarus_phase": HUB_NODE_TYPE,
		"hub_key": f"{collection}:{session_id}:{part_key}" if part_key else f"{collection}:{session_id}",
		"hub_input_hash": ihash,
		"hub_role": hub_role,
		"hub_pointer": False,
		"hub_depth": 1 if hub_role == "part" else 2,
		"session_id": session_id,
		"origin": "memento_hub",
		"hub_members_count": len(member_ids),
		# Estado de migración (reversible): al escribir un hub con >=2 miembros
		# se limpia cualquier bloqueo previo.
		"hub_migration_blocked": False,
		"hub_migration_blocked_reason": "",
		"hub_members_checked_at": time.time(),
		"hub_snapshot_ts": time.time(),
	}
	# MEM-014: un hub sintetizado de una sesión bench/ops hereda la marca de su
	# sesión. El provider es el prefijo del `session_id` calificado (`pi:…`).
	try:
		from red_pill.chronicle_sources.policy import marker_for_session

		_provider = str(session_id).split(":", 1)[0] if ":" in str(session_id) else ""
		metadata.update(marker_for_session(_provider, session_id))
	except Exception as exc:  # la marca nunca debe impedir que se escriba el hub
		logger.debug(f"[HUBS] sin marcador MEM-014 para {session_id}: {exc}")
	if part_key:
		# MEM-011: identidad de la parte (primera polaroid que agrupa). Estable
		# cuando la sesión crece, y el orden de navegación (rango de mensajes).
		metadata["part_key"] = part_key
	# Textura: si cabe, campo canónico; si se partió (síntesis o lossless), la
	# lista `texture_parts` conserva TODO el contenido y `texture` queda vacío.
	texture = str(hub.get("texture") or "").strip()
	if bool(getattr(cfg, "SW_HUB_SCRUB_ENABLED", True)) and texture:
		from red_pill.memento.scrub import scrub_secrets

		texture = scrub_secrets(texture)
	texture_parts = [str(p).strip() for p in (hub.get("texture_parts") or []) if str(p).strip()]
	# F1 (NB-001): guard ANTES de add_memory. Un synthesizer custom puede
	# devolver una textura sin `texture_parts` que excede `MAX_METADATA_STR`; se
	# parte lossless aquí (función ya existente) para no pagar la escritura y que
	# el schema la rechace (incidente 2026-11-09 06:16). Orden de scrub: primero
	# la textura entera (arriba) y después cada parte resultante (abajo).
	guard_split = False
	if texture and not texture_parts and len(texture) > getattr(cfg, "MAX_METADATA_STR", 1024):
		from red_pill.metabolism.distiller import split_text_lossless

		texture_parts = split_text_lossless(texture, getattr(cfg, "MAX_METADATA_STR", 1024))
		texture = ""
		guard_split = True
	if texture:
		metadata["texture"] = texture
	if texture_parts and bool(getattr(cfg, "SW_HUB_SCRUB_ENABLED", True)):
		from red_pill.memento.scrub import scrub_secrets

		texture_parts = [scrub_secrets(p) for p in texture_parts]
	if texture_parts:
		metadata["texture_parts"] = texture_parts
		metadata["hub_texture_split"] = True
	if hub.get("lang"):
		metadata["lang"] = hub["lang"]
	if hub.get("hierarchical"):
		metadata["hub_hierarchical"] = True
		metadata["hub_partition_count"] = int(hub.get("partition_count") or 0)
		# Navegación barata (AD-116): lista plana [from0,to0,from1,to1,...]
		# sobre los miembros ordenados por created_at. Sin texto duplicado.
		flat_ranges: List[int] = []
		for rng in hub.get("partition_ranges") or []:
			if isinstance(rng, (list, tuple)) and len(rng) == 2:
				flat_ranges.extend([int(rng[0]), int(rng[1])])
		if flat_ranges:
			metadata["hub_partition_ranges"] = flat_ranges
		# D-09: títulos de hilo en metadata (≤20, ≤60 chars), nunca en `content`.
		partition_titles: List[str] = []
		for part in (hub.get("partitions") or [])[:20]:
			text = str(part.get("summary") or "").replace("\n", " ").strip()
			if text:
				partition_titles.append(text[:60])
		if partition_titles:
			metadata["hub_partition_titles"] = partition_titles
		metadata["hub_map_reduce_levels"] = int(hub.get("map_reduce_levels") or 0)
	metadata["hub_truncated"] = bool(hub.get("truncated", False))
	metadata["hub_input_chars"] = int(hub.get("input_chars") or 0)
	metadata["hub_summary_compacted"] = bool(hub.get("summary_compacted", False))
	metadata["hub_summary_over_budget"] = bool(hub.get("summary_over_budget", False))
	# Política vs esquema: over_budget es el target; over_policy es el tope
	# relativo. Un hub puede superar la política y ser válido (<= 4.096).
	metadata["hub_summary_over_policy"] = bool(over_policy)
	metadata["hub_summary_policy_limit"] = int(policy_limit)
	metadata["hub_summary_hard_compacted"] = bool(hub.get("summary_hard_compacted", False))
	metadata["hub_summary_language_rewritten"] = bool(hub.get("summary_language_rewritten", False))
	metadata["hub_summary_lang_mismatch"] = bool(hub.get("summary_lang_mismatch", False))
	metadata["hub_title_over_target"] = bool(hub.get("title_over_target", False))
	metadata["hub_texture_over_target"] = bool(hub.get("texture_over_target", False))
	metadata["hub_texture_compacted"] = bool(hub.get("texture_compacted", False))
	metadata["hub_texture_split"] = bool(hub.get("texture_split", False) or texture_parts)
	metadata["hub_texture_split_fallback"] = bool(hub.get("texture_split_fallback", False) or guard_split)
	metadata["hub_output_chars"] = int(hub.get("output_chars") or 0)
	metadata["hub_compaction_calls"] = int(hub.get("compaction_calls") or 0)
	# Traza por campo (COMPACT-TRACE-001): el total suma summary + textura +
	# partición + idioma; el marcador de rechazo cita el del summary.
	metadata["hub_summary_compaction_calls"] = int(hub.get("summary_compaction_calls") or 0)
	metadata["hub_texture_compaction_calls"] = int(hub.get("texture_compaction_calls") or 0)
	metadata["hub_language_rewrite_calls"] = int(hub.get("language_rewrite_calls") or 0)
	metadata["hub_compaction_latency_s"] = float(hub.get("compaction_latency_s") or 0.0)
	metadata["hub_partial_cache_hits"] = int(hub.get("partial_cache_hits") or 0)
	metadata["hub_partial_cache_total"] = int(hub.get("partial_cache_total") or 0)
	# Híbrido (AD-115): modelo/prompt efectivos del maestro en hubs grandes.
	metadata["hub_large_path"] = bool(hub.get("large_path", False))
	metadata["hub_model"] = str(hub.get("model") or "")
	metadata["hub_prompt_file"] = str(hub.get("prompt_file") or "")
	metadata["hub_synth_version"] = HUB_SYNTH_VERSION
	# Índice keyword del hub (HUB-RECALL-001, D-02b): anclas elegidas con
	# presupuesto blando. Se guardan como lista; el content sigue siendo la idea.
	try:
		from red_pill.memento.hub_terms import hub_terms_chars, select_hub_terms

		selected_terms = select_hub_terms(body, title=title)
		metadata["hub_title"] = title
		metadata["hub_terms"] = selected_terms
		metadata["hub_terms_chars"] = hub_terms_chars(selected_terms)
	except Exception as exc:  # nunca impedir que se escriba el hub
		logger.warning(f"[HUBS] no se pudieron calcular hub_terms en {collection}:{session_id}: {exc}")
	try:
		from red_pill.metabolism.distiller import merge_relics

		relics = merge_relics(chunks)
		if relics:
			metadata["relics"] = relics
	except Exception:
		pass

	# Re-síntesis: `add_memory` reemplaza el payload entero. Se conservan los
	# campos FUERA del contrato del hub (cadena macro de Ariadne y asociaciones)
	# para no vaciar `prev/next_session_hub` al migrar (HR-S03).
	for key in ("prev_session_hub", "next_session_hub", "associations"):
		if key not in metadata and previous_payload.get(key):
			metadata[key] = previous_payload[key]

	# 2026-12-03: un hub NO es una captura. El gate de ruido de ingesta
	# (`is_garbage`) se diseñó para turnos crudos y dispara con menciones
	# legítimas de un resumen ("27 tests passed" + "fail-safe" = ci-markers≥2):
	# 64 de los 906 hubs ya escritos contienen "fail" y 20 "pass", así que el
	# gate rechazaba resúmenes válidos de sesiones de desarrollo (670, 430, …)
	# y el elemento moría como `escritura_rechazada` sin motivo visible. El hub
	# es un nodo DERIVADO de miembros que YA pasaron el gate; se escribe como
	# contenido curado y se deja rastro de la firma para poder auditarlo.
	from red_pill.utils.telemetry_filter import is_garbage_reason

	gate_reason = is_garbage_reason(body)
	if gate_reason:
		logger.info(
			f"[HUBS] body con firma del gate de ingesta ({gate_reason}) en {collection}:{session_id}; "
			"se escribe como nodo curado (los miembros ya están en la colección)."
		)
	new_id = memory_manager.add_memory(
		collection=collection,
		text=body,
		metadata=metadata,
		point_id=hid,
		emotion=emotion,
		intensity=intensity,
		created_at=_session_created_at(members),
		content_verified=True,
	)
	if not new_id:
		# Escritura rechazada por el almacén (no por el gate, ya exento): NO
		# marcar miembros (F3). El detalle guarda la firma si la hubiera para
		# que el marcador del miembro diga POR QUÉ, no solo que falló.
		logger.warning(f"[HUBS] hub rechazado al escribir en {collection}:{session_id}; miembros intactos.")
		reject_detail: Dict[str, Any] = {"chars": len(body)}
		if gate_reason:
			reject_detail["gate_reason"] = gate_reason
		return _fail("escritura_rechazada", billable=True, detail=reject_detail)
	# F3: marcar los miembros SOLO tras escribir el hub CON ÉXITO.
	_mark_members(memory_manager, collection, members, hid)
	_clear_rebuild_pending(memory_manager, collection, session_id, hid)
	# El hub real enterró el bloqueo determinista de esta parte/raíz.
	try:
		from red_pill.metabolism.hub_parts import _clear_blocked

		_clear_blocked(collection, session_id, part_key)
	except Exception:
		pass
	return "written"


def _mark_members(memory_manager: Any, collection: str, members: List[Tuple[Any, Dict[str, Any]]], hub_id: str) -> bool:
	"""Marca los miembros como agrupados. Devuelve False si Qdrant lo rechaza.

	No bloquea la escritura del hub (el fallo deja a los miembros recallables,
	que es el lado seguro), pero queda auditado para `hub_index_integrity`.
	"""
	ids = [pid for pid, _ in members]
	if not ids:
		return True
	payload: Dict[str, Any] = {
		"hubbed": True,
		"hub_id": hub_id,
		# El hub real enterró la causa del rechazo: el marcador de espera se
		# borra aquí (sin consulta extra) para no bloquear una entrada nueva.
		"hub_synth_reject_hash": "",
		"hub_synth_reject_count": 0,
		"hub_synth_reject_reason": "",
		"hub_synth_reject_at": 0.0,
	}
	try:
		memory_manager.client.set_payload(collection_name=collection, payload=payload, points=ids)
		return True
	except Exception as e:
		logger.warning(f"[HUBS] no se pudieron marcar miembros en {collection}: {e}")
		return False


def _clear_rebuild_pending(memory_manager: Any, collection: str, session_id: str, hub_id: str) -> None:
	"""Consume el marcador legado `hub_rebuild_pending` al escribir el hub real.

	AD-023 §4: el flag solo se retira cuando existe una síntesis real del hub.
	Es best-effort: si el marcador no existe (caso normal hoy) no hace nada.
	"""
	try:
		from qdrant_client import models as qm

		flt = qm.Filter(
			must=[
				qm.FieldCondition(key="session_id", match=qm.MatchValue(value=session_id)),
				qm.FieldCondition(key="hub_rebuild_pending", match=qm.MatchValue(value=True)),
			]
		)
		points, _ = memory_manager.client.scroll(collection_name=collection, scroll_filter=flt, limit=64, with_payload=False, with_vectors=False)
		ids = [p.id for p in points]
		if ids:
			memory_manager.client.set_payload(
				collection_name=collection, payload={"hub_rebuild_pending": False, "hub_rebuilt_by": hub_id}, points=ids
			)
			logger.info(f"[HUBS] hub_rebuild_pending consumido en {collection}:{session_id} ({len(ids)} punto(s)).")
	except Exception as e:
		logger.debug(f"[HUBS] no se pudo consumir hub_rebuild_pending en {collection}:{session_id}: {e}")


def repair_stale_orphan_markers(
	memory_manager: Any,
	collections: Tuple[str, ...] = ("work_memories", "social_memories"),
	dry_run: bool = False,
) -> Dict[str, Any]:
	"""Borra los marcadores huérfanos que ninguna síntesis podrá resolver (MET-001).

	Una sesión por debajo de `HUB_MIN_SESSION_MEMBERS` nunca tendrá hub, así que
	su `hubbed=True` con un `hub_id` inexistente es residuo de una poda: el
	olvido se llevó a los hermanos (y con ellos el hub) y el flag quedó escrito.
	Dejarlo ahí mantiene el crudo de integridad en rojo para siempre (40 el
	2026-11-18) y enseña a ignorar la lámpara justo cuando llegue una fuga real.

	Idempotente y conservador: solo borra `hubbed`/`hub_id` de marcadores en
	sesiones sin hub posible. NO toca contenido, y un marcador huérfano en una
	sesión agrupable sigue intacto: ese sí es una fuga y debe ringar.
	"""
	stats: Dict[str, Any] = {"enabled": True, "dry_run": bool(dry_run), "cleared": 0, "sessions": 0, "collections": {}}
	for collection in collections:
		try:
			if not memory_manager.client.collection_exists(collection):
				continue
			points: List[Tuple[Any, Dict[str, Any]]] = []
			offset = None
			while True:
				batch, offset = memory_manager.client.scroll(collection, limit=1000, offset=offset, with_payload=True, with_vectors=False)
				points.extend((p.id, p.payload or {}) for p in batch)
				if offset is None:
					break
		except Exception as e:
			logger.warning(f"[HUBS] repair: no se pudo inventariar {collection}: {e}")
			continue
		hub_ids = {str(pid) for pid, pl in points if is_hub_node(pl or {})}
		stale_ids: List[Any] = []
		stale_sessions: Set[str] = set()
		for session_id, members in group_by_session(points).items():
			if len(members) >= HUB_MIN_SESSION_MEMBERS:
				continue
			for pid, pl in members:
				if bool(pl.get("hubbed")) and str(pl.get("hub_id") or "") not in hub_ids:
					stale_ids.append(pid)
					stale_sessions.add(session_id)
		stats["collections"][collection] = len(stale_ids)
		if not stale_ids:
			continue
		if not dry_run:
			try:
				# Misma forma de desmarcar que `restore_hub_payload`: el flag se
				# borra, no se pone a False (un `hubbed` ausente es el estado real).
				memory_manager.client.delete_payload(collection_name=collection, keys=["hubbed", "hub_id"], points=stale_ids)
			except Exception as e:
				logger.warning(f"[HUBS] repair: no se pudieron limpiar {len(stale_ids)} marcador(es) en {collection}: {e}")
				stats["collections"][collection] = 0
				continue
		stats["cleared"] += len(stale_ids)
		stats["sessions"] += len(stale_sessions)
		logger.info(
			f"[HUBS] repair: {len(stale_ids)} marcador(es) residuo limpiados en {collection} ({len(stale_sessions)} sesión(es) sin hub posible)"
		)
	return stats


def synthesize_session_hubs(
	memory_manager: Any,
	collections: Tuple[str, ...] = ("work_memories", "social_memories"),
	limit_sessions: Optional[int] = None,
	synthesizer: Optional[Callable] = None,
	affect_fn: Optional[Callable] = None,
	force_sessions: Optional[Set[str]] = None,
	progress_cb: Optional[Callable[..., None]] = None,
) -> Dict[str, Any]:
	"""Sintetiza hubs de sesión sobre engramas existentes (tras SW_HUBS_ENABLED).

	`force_sessions` re-sintetiza SOLO esas sesiones aunque su `hub_input_hash`
	no haya cambiado (remediación de hubs truncados por el cap viejo).

	`progress_cb` (opcional) recibe `label="hubs <colección>"`, `current`, `total`,
	`session`, `state`/`result` — lo conecta la fase de sueño con el fichero de
	progreso del job para que `job list` no parezca congelado durante horas.
	"""
	if not bool(getattr(cfg, "SW_HUBS_ENABLED", False)):
		return {"hubs_written": 0, "hubs_skipped": 0, "hubs_failed": 0, "sessions": 0, "enabled": False}

	if synthesizer is None or affect_fn is None:
		from red_pill.metabolism.distiller import derive_hub_affect, synthesize_hub_v2

		synthesizer = synthesizer or synthesize_hub_v2
		affect_fn = affect_fn or derive_hub_affect

	stats = {"hubs_written": 0, "hubs_skipped": 0, "hubs_failed": 0, "hubs_waiting": 0, "sessions": 0, "enabled": True}
	failed_sessions: List[str] = []
	waiting_sessions: List[str] = []
	# (sesión, días hasta la caducidad) para la cita: una espera sin fecha no se
	# puede vigilar.
	waiting_notes: List[Tuple[str, Optional[float]]] = []
	# Motivo por sesión caída: viaja al aviso (diagnóstico sin abrir logs).
	failure_reasons: List[Tuple[str, str]] = []
	for collection in collections:
		try:
			if not memory_manager.client.collection_exists(collection):
				continue
			points: List[Tuple[Any, Dict[str, Any]]] = []
			offset = None
			while True:
				batch, offset = memory_manager.client.scroll(collection, limit=1000, offset=offset, with_payload=True, with_vectors=False)
				points.extend((p.id, p.payload) for p in batch)
				if offset is None:
					break
			groups = group_by_session(points)
		except Exception as e:
			logger.error(f"[HUBS] no se pudo inventariar {collection}: {e}")
			continue
		# El tope cuenta sesiones REALMENTE sintetizadas, no la posición en el
		# diccionario: con el índice, un prefijo de sesiones de un solo miembro
		# gastaba el cupo y la cola no se visitaba nunca (RFC-OLV-001, hallazgo
		# lateral del despertar de las 20:00).
		eligible = [(sid, members) for sid, members in groups.items() if len(members) >= HUB_MIN_SESSION_MEMBERS]
		total_sessions = len(eligible)
		before = dict(stats)
		collection_started = time.monotonic()
		logger.info(f"[HUBS] {collection}: {total_sessions} sesión(es) con ≥{HUB_MIN_SESSION_MEMBERS} miembros — revisando/sintetizando")

		def _report(current: int, **extra) -> None:
			if not callable(progress_cb):
				return
			try:
				progress_cb(label=f"hubs {collection}", current=current, total=total_sessions, **extra)
			except Exception:
				pass

		_report(0)
		processed = 0
		_cap = limit_sessions if limit_sessions and limit_sessions > 0 else None
		for session_index, (session_id, members) in enumerate(eligible, 1):
			if _cap is not None and processed >= _cap:
				break
			stats["sessions"] += 1
			_session_label = f"{collection}:{session_id}"
			_report(session_index - 1, session=_session_label, members=len(members), state="start")
			force = bool(force_sessions and session_id in force_sessions)
			# Un bloqueo determinista (body > esquema, sin split posible) no se
			# re-paga cada noche: el input no cambia solo. El Operador puede
			# forzarlo (force_sessions / resynthesize_hubs.py) o limpiar el bloqueo.
			from red_pill.metabolism.hub_parts import _has_blocked_part, _is_blocked

			if not force and (_is_blocked(collection, session_id) or _has_blocked_part(collection, session_id)):
				stats["hubs_skipped"] += 1
				logger.info(f"[HUBS] {collection}:{session_id} bloqueada; se omite (sin reintento determinista).")
				_report(session_index, session=_session_label, result="skipped")
				continue
			# Fail-soft POR SESIÓN: un hub malo no puede abortar la colección
			# (incidente 2026-11-09: una textura fuera de esquema se llevó por
			# delante 7 grupos pendientes).
			session_started = time.monotonic()
			try:
				if bool(getattr(cfg, "SW_HUB_POLAROID_ENABLED", False)):
					from red_pill.metabolism.distiller import hub_budget
					from red_pill.metabolism.hub_parts import synthesize_parts

					parts_result = synthesize_parts(
						memory_manager,
						collection,
						session_id,
						members,
						synthesizer,
						affect_fn,
						budget=hub_budget(),
						force=force,
						failure_reasons=failure_reasons,
						progress_tag=f"{session_index}/{total_sessions}",
					)
					if parts_result != "no_parts":
						result = parts_result
						if result == "written":
							stats["hubs_written"] += 1
						elif result == "failed":
							stats["hubs_failed"] += 1
							failed_sessions.append(_session_label)
						elif result == "skipped":
							stats["hubs_skipped"] += 1
						processed += 1
						if result != "skipped":
							logger.info(
								f"[HUBS] {session_index}/{total_sessions} {_session_label} → {result} "
								f"({time.monotonic() - session_started:.1f}s)"
							)
						_report(session_index, session=_session_label, result=result)
						continue
				result = _synthesize_one(
					memory_manager,
					collection,
					session_id,
					members,
					synthesizer,
					affect_fn,
					force=force,
					failure_reasons=failure_reasons,
					waiting_notes=waiting_notes,
					progress_tag=f"{session_index}/{total_sessions}",
				)
			except Exception as e:
				logger.error(f"[HUBS] fallo sintetizando hub {collection}:{session_id}: {e}")
				stats["hubs_failed"] += 1
				failed_sessions.append(_session_label)
				failure_reasons.append((_session_label, f"exception:{type(e).__name__}"))
				_report(session_index, session=_session_label, result="exception")
				continue
			if result != "skipped":
				# El cupo cuenta trabajo real (escritura/espera/fallo): un skip por
				# `hub_input_hash` no gasta la noche, o el mismo prefijo ya sintetizado
				# se comería el tope siempre (R4-04).
				processed += 1
				logger.info(
					f"[HUBS] {session_index}/{total_sessions} {_session_label} → {result} ({time.monotonic() - session_started:.1f}s)"
				)
			if result == "written":
				stats["hubs_written"] += 1
			elif result == "waiting":
				stats["hubs_waiting"] += 1
				waiting_sessions.append(_session_label)
			elif result == "failed":
				stats["hubs_failed"] += 1
				failed_sessions.append(_session_label)
			else:
				stats["hubs_skipped"] += 1
			_report(session_index, session=_session_label, result=result)
		logger.info(
			f"[HUBS] {collection}: fin — escritos {stats['hubs_written'] - before['hubs_written']} · "
			f"saltados {stats['hubs_skipped'] - before['hubs_skipped']} · "
			f"fallidos {stats['hubs_failed'] - before['hubs_failed']} · "
			f"espera {stats['hubs_waiting'] - before['hubs_waiting']} ({time.monotonic() - collection_started:.1f}s)"
		)
	# Dos canales, dos significados (2026-11-12). El DOLOR es solo del fallo: un
	# hub que no se pudo escribir pide atención. La ESPERA es una cita: invisible
	# como herida, visible como INFO con su fecha de caducidad. Antes compartían
	# canal y una espera acordada gritaba como WARNING cada noche, con la
	# intensidad escalando por edad sobre una causa que ya no cambiaba.
	if stats["hubs_failed"]:
		_emit_hub_failure_signal(memory_manager, stats, failed_sessions, failure_reasons)
	else:
		# La causa murió: el dolor se entierra. Sin este camino, un WARNING de
		# una noche mala sobrevive semanas (dolor huérfano, SIG-001/OBS-005
		# D-01: los emisores no-auditor evaporan POR CONDICIÓN).
		_evaporate_hub_failure_signal(memory_manager)
	if stats["hubs_waiting"]:
		_emit_hub_waiting_signal(memory_manager, stats, waiting_notes)
	else:
		_evaporate_hub_waiting_signal(memory_manager)
	return stats


def _hub_failure_diagnosis(stats: Dict[str, Any], failure_reasons: List[Tuple[str, str]]) -> str:
	"""Huella ESTABLE del fallo (AD-108): los motivos ordenados, sin recuentos.

	El `message` lleva números y sesiones que cambian solas; el `diagnosis` no,
	así que un fallo igual no re-arma el acuse y uno distinto sí.
	"""
	codes = sorted({reason for _, reason in failure_reasons})
	return "hub_synthesis_failed:" + ",".join(codes)


def _describe_failure_reasons(failure_reasons: List[Tuple[str, str]]) -> str:
	"""`motivos: sintesis_llm_unavailable×2, summary_over_hard_limit×1`.

	NO incluye la lista de sesiones: el emisor ya concatena fallidas + en espera
	en un único `· sesiones:`. Hasta el 2026-11-12 también la incluía aquí, así
	que el aviso salía con DOS listas y dos recuentos distintos en la misma
	línea (`sesiones: a,b,c · sesiones: a,b,c,d`): un dolor que se contradice a
	sí mismo no se puede diagnosticar de un vistazo.
	"""
	counts: Dict[str, int] = {}
	for _session, reason in failure_reasons:
		counts[reason] = counts.get(reason, 0) + 1
	motivos = ", ".join(f"{k}×{v}" for k, v in sorted(counts.items()))
	return f"motivos: {motivos or 'desconocido'}"


def _emit_hub_failure_signal(
	memory_manager: Any,
	stats: Dict[str, Any],
	failed_sessions: List[str],
	failure_reasons: Optional[List[Tuple[str, str]]] = None,
) -> None:
	"""Señal de dolor si algún hub no se pudo escribir (antes era invisible).

	Nunca lanza: la fase de sueño debe terminar aunque el aviso falle.

	El aviso lleva el MOTIVO (2026-11-10): antes solo decía cuántos hubs
	habían caído, y la causa solo existía en un `logger.warning` que no se
	persiste en ningún fichero medible — el WARNING era indiagnosticable.
	La señal se re-inyecta si cambia el motivo (`diagnosis`, AD-108), en vez
	de quedarse con el mensaje del primer fallo (`has_signal` → return).

	NO menciona las sesiones en espera: eso es `hub_synthesis_waiting` (INFO).
	Un solo canal por significado — si el dolor hablara de esperas, volvería a
	ser el WARNING que grita por una cita (2026-11-12).
	"""
	try:
		name = "hub_synthesis_failed"
		reasons = list(failure_reasons or [])
		# `inject_signal` es idempotente por nombre y conserva `first_seen_at`;
		# se re-inyecta con `diagnosis` (AD-108) para que el mensaje no se quede
		# congelado en el primer fallo y un motivo nuevo re-arme el acuse.
		diagnosis = _hub_failure_diagnosis(stats, reasons)
		muestra = ", ".join(failed_sessions[:5])
		message = (
			f"{stats['hubs_failed']} hub(s) no se escribieron; sus miembros siguen recallables "
			f"(sin pérdida). {_describe_failure_reasons(reasons)} · sesiones: {muestra}"
		)
		memory_manager.inject_signal(
			name=name,
			intensity=5.0,
			signal_type="pain",
			source="sleep/consolidation",
			criticality="WARNING",
			message=message,
			diagnosis=diagnosis,
		)
	except Exception as e:
		logger.debug(f"[HUBS] no se pudo emitir la señal de fallo: {e}")


HUB_WAIT_SIGNAL_NAME = "hub_synthesis_waiting"


def _emit_hub_waiting_signal(
	memory_manager: Any,
	stats: Dict[str, Any],
	waiting_notes: Optional[List[Tuple[str, Optional[float]]]] = None,
) -> None:
	"""INFO: una sesión EN ESPERA no es una herida, es una cita.

	Existe para que nadie olvide que esa sesión no tiene hub, pero con
	`criticality="INFO"` para que no cuente como dolor: el dolor vuelve cuando la
	espera CADUCA y el intento vuelve a fallar (ese día sí es un fallo nuevo, con
	evidencia nueva). Lleva la fecha de la primera caducidad — una cita sin fecha
	no se puede vigilar.

	Nunca lanza: el sueño no se cae por un aviso.
	"""
	try:
		waiting = int(stats.get("hubs_waiting") or 0)
		notes = list(waiting_notes or [])
		sesiones = ", ".join(session for session, _ in notes[:5])
		window = wait_window_days()
		pending = [remaining for _, remaining in notes if remaining is not None]
		if window <= 0:
			cita = "espera indefinida (ventana 0: solo cambia la entrada)"
		elif pending:
			cita = f"la primera caduca en {min(pending):.1f} d y merece un intento"
		else:
			cita = f"ventana {window:.0f} d"
		memory_manager.inject_signal(
			name=HUB_WAIT_SIGNAL_NAME,
			intensity=2.0,
			signal_type="info",
			source="sleep/consolidation",
			criticality="INFO",
			message=(
				f"{waiting} sesión(es) EN ESPERA de re-síntesis: su entrada ya se rechazó y no se paga "
				f"otra síntesis hasta que cambie o caduque. {cita}. Sesiones: {sesiones}"
			),
		)
	except Exception as e:
		logger.debug(f"[HUBS] no se pudo emitir el aviso de espera: {e}")


def _evaporate_hub_waiting_signal(memory_manager: Any) -> None:
	"""Entierra la cita cuando ya no queda nadie esperando (misma disciplina que
	el dolor: un aviso que sobrevive a su causa es ruido). Nunca lanza."""
	try:
		if not memory_manager.has_signal(HUB_WAIT_SIGNAL_NAME):
			return
		memory_manager.evaporate_signals(HUB_WAIT_SIGNAL_NAME)
		logger.info("[HUBS] aviso hub_synthesis_waiting evaporado: no queda ninguna sesión en espera.")
	except Exception as e:
		logger.debug(f"[HUBS] no se pudo evaporar el aviso de espera: {e}")


def _evaporate_hub_failure_signal(memory_manager: Any) -> None:
	"""Entierra el aviso cuando el ciclo sintetizó sin un solo fallo.

	Nunca lanza (best-effort): el sueño no se cae por un borrado que no pudo ser.
	"""
	try:
		if not memory_manager.has_signal("hub_synthesis_failed"):
			return
		memory_manager.evaporate_signals("hub_synthesis_failed")
		logger.info("[HUBS] aviso hub_synthesis_failed evaporado: el ciclo no tuvo fallos.")
	except Exception as e:
		logger.debug(f"[HUBS] no se pudo evaporar la señal de fallo: {e}")


# ── Remediation: re-síntesis de hubs truncados ───────────────────────────────


def _load_session_members(memory_manager: Any, collection: str, session_id: str) -> List[Tuple[Any, Dict[str, Any]]]:
	"""Miembros agrupables de UNA sesión (scroll filtrado; no barre la colección)."""
	from qdrant_client import models as qm

	flt = qm.Filter(must=[qm.FieldCondition(key="session_id", match=qm.MatchValue(value=session_id))])
	members: List[Tuple[Any, Dict[str, Any]]] = []
	offset = None
	while True:
		batch, offset = memory_manager.client.scroll(
			collection_name=collection,
			scroll_filter=flt,
			limit=1000,
			offset=offset,
			with_payload=True,
			with_vectors=False,
		)
		for p in batch:
			payload = p.payload or {}
			if is_groupable(payload):
				members.append((p.id, payload))
		if offset is None:
			break
	return members


def find_oversized_sessions(
	memory_manager: Any,
	collections: Tuple[str, ...] = ("work_memories", "social_memories"),
	budget: Optional[int] = None,
	only_pending: bool = True,
) -> List[Dict[str, Any]]:
	"""Sesiones cuyo prompt de hub supera el presupuesto actual (inventario).

	Read-only. Reproduce exactamente lo que `synthesize_hub_v2` enviaría hoy:
	sirve para el `--list` del job de re-síntesis y para auditar el sueño.

	`only_pending=True` (default del job) omite las sesiones cuyo hub ya se
	re-sintetizó con la versión vigente y no quedó truncado: el job es
	idempotente y reanudable sin repetir trabajo.
	"""
	from red_pill.metabolism.distiller import hub_budget, render_hub_items
	from red_pill.metabolism.hub_parts import _has_blocked_part, _is_blocked

	limit = int(budget or hub_budget())
	rows: List[Dict[str, Any]] = []
	for collection in collections:
		try:
			if not memory_manager.client.collection_exists(collection):
				continue
		except Exception:
			continue
		points: List[Tuple[Any, Dict[str, Any]]] = []
		offset = None
		while True:
			batch, offset = memory_manager.client.scroll(collection, limit=1000, offset=offset, with_payload=True, with_vectors=False)
			points.extend((p.id, p.payload) for p in batch)
			if offset is None:
				break
		for session_id, members in group_by_session(points).items():
			if len(members) < HUB_MIN_SESSION_MEMBERS:
				continue
			if _is_blocked(collection, session_id) or _has_blocked_part(collection, session_id):
				continue
			chars = len(render_hub_items(_members_to_chunks(members)))
			if chars <= limit:
				continue
			if only_pending:
				try:
					existing = memory_manager.client.retrieve(collection_name=collection, ids=[hub_point_id(collection, session_id)])
					if existing:
						pl = existing[0].payload or {}
						if bool(pl.get("hub_pointer")):
							continue
						if int(pl.get("hub_synth_version") or 0) >= HUB_SYNTH_VERSION and not bool(pl.get("hub_truncated")):
							continue
				except Exception:
					pass
			rows.append(
				{
					"collection": collection,
					"session_id": session_id,
					"members": len(members),
					"input_chars": chars,
					"over_by": chars - limit,
				}
			)
	rows.sort(key=lambda r: r["input_chars"], reverse=True)
	return rows


def is_stale_hub(payload: Dict[str, Any], hard_limit: Optional[int] = None) -> bool:
	"""¿El hub no cumple el contrato vigente? (v<3 o summary sobre el tope DURO).

	OJO: `hub_summary_over_budget` es el flag del TARGET (900), no del tope duro
	(1.000). Un hub v3 con 950 chars está por encima del target pero es válido;
	marcarlo stale lo haría re-sintetizar para siempre. El criterio real es
	versión y `summary_chars > hard_limit`.
	"""
	version = int(payload.get("hub_synth_version") or 0)
	if version < HUB_SYNTH_VERSION:
		return True
	if bool(payload.get("hub_pointer")):
		return False
	content = str(payload.get("content") or "")
	title = str(payload.get("hub_title") or "")
	# `content` = title + "\n" + summary; el hard gate se aplica al summary.
	summary = content[len(title) + 1:] if title and content.startswith(title + "\n") else content
	# Un hub marcado over-policy se escribió a propósito dentro del esquema:
	# no es legacy ni debe re-sintetizarse por superar la política.
	if bool(payload.get("hub_summary_over_policy")):
		from red_pill.metabolism.distiller import HUB_CONTENT_MAX_CHARS

		if len(summary) <= HUB_CONTENT_MAX_CHARS:
			return False
	if hard_limit is not None:
		limit = int(hard_limit)
	else:
		from red_pill.metabolism.distiller import _hub_summary_hard_limit

		limit = _hub_summary_hard_limit(summary)
	return len(summary) > limit


def find_stale_hubs(
	memory_manager: Any,
	collections: Tuple[str, ...] = ("work_memories", "social_memories"),
	hard_limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
	"""Inventario READ-ONLY de hubs fuera del contrato vigente (D-11: listar).

	No re-sintetiza nada. Ordena por antigüedad de versión y tamaño para que el
	Operador vea primero lo que más se aleja del contrato.
	"""
	from qdrant_client.http import models as qm

	from red_pill.metabolism.hub_parts import _is_blocked

	rows: List[Dict[str, Any]] = []
	for collection in collections:
		try:
			if not memory_manager.client.collection_exists(collection):
				continue
		except Exception:
			continue
		offset = None
		while True:
			batch, offset = memory_manager.client.scroll(
				collection,
				scroll_filter=qm.Filter(
					should=[
						qm.FieldCondition(key="node_type", match=qm.MatchValue(value=HUB_NODE_TYPE)),
						qm.FieldCondition(key="lazarus_phase", match=qm.MatchValue(value=HUB_NODE_TYPE)),
					]
				),
				limit=512,
				offset=offset,
				with_payload=True,
				with_vectors=False,
			)
			for point in batch:
				payload = point.payload or {}
				if _is_blocked(collection, str(payload.get("session_id") or "")):
					continue
				if not is_stale_hub(payload, hard_limit=hard_limit):
					continue
				rows.append(
					{
						"collection": collection,
						"hub_id": str(point.id),
						"session_id": payload.get("session_id"),
						"hub_synth_version": int(payload.get("hub_synth_version") or 0),
						"content_chars": len(str(payload.get("content") or "")),
						"summary_over_budget": bool(payload.get("hub_summary_over_budget")),
						"members_count": int(payload.get("hub_members_count") or 0),
						"hub_migration_blocked": bool(payload.get("hub_migration_blocked")),
						"hub_migration_blocked_reason": str(payload.get("hub_migration_blocked_reason") or ""),
					}
				)
			if offset is None:
				break
	rows.sort(key=lambda row: (row["hub_synth_version"], -row["content_chars"]))
	return rows


def _block_state(member_count: int) -> Tuple[bool, str]:
	"""Estado de bloqueo según miembros: <2 bloqueado, con motivo explícito."""
	if member_count >= 2:
		return False, ""
	if member_count == 0:
		return True, HUB_MIGRATION_BLOCKED_NO_MEMBERS
	return True, HUB_MIGRATION_BLOCKED_SINGLETON


def refresh_hub_block_state(
	memory_manager: Any,
	collection: str,
	session_id: str,
	write: bool = True,
) -> Optional[Dict[str, Any]]:
	"""Recalcula si el hub de una sesión está bloqueado y, si cambió, lo marca.

	Reversible por diseño: una ascensión (o cualquier re-promoción) de miembros
	con el mismo `session_id` vuelve a dejar `member_count>=2`, limpia el bloqueo
	y deja el hub listo para que el ciclo de sueño lo re-sintetice.
	Devuelve None si el hub no existe.
	"""
	hid = hub_point_id(collection, session_id)
	try:
		points = memory_manager.client.retrieve(collection_name=collection, ids=[hid], with_payload=True)
	except Exception:
		return None
	if not points:
		return None
	payload = points[0].payload or {}
	members = _load_session_members(memory_manager, collection, session_id)
	count = len(members)
	blocked, reason = _block_state(count)
	was_blocked = bool(payload.get("hub_migration_blocked"))
	previous_count = int(payload.get("hub_members_count") or -1)
	changed = (was_blocked != blocked) or (previous_count != count) or str(payload.get("hub_migration_blocked_reason") or "") != reason
	if write and changed:
		try:
			memory_manager.client.set_payload(
				collection_name=collection,
				payload={
					"hub_members_count": count,
					"hub_migration_blocked": blocked,
					"hub_migration_blocked_reason": reason,
					"hub_members_checked_at": time.time(),
				},
				points=[hid],
			)
		except Exception as exc:
			logger.warning(f"[HUBS] no se pudo actualizar el bloqueo de {collection}:{session_id}: {exc}")
			return None
	return {
		"collection": collection,
		"hub_id": hid,
		"session_id": session_id,
		"members": count,
		"blocked": blocked,
		"reason": reason,
		"was_blocked": was_blocked,
		"changed": changed,
	}


def reconcile_hub_blocks(
	memory_manager: Any,
	collections: Tuple[str, ...] = ("work_memories", "social_memories"),
	apply: bool = True,
) -> List[Dict[str, Any]]:
	"""Reconcilia el estado blocked/count de TODOS los hubs (una pasada por colección).

	Pensado para el ciclo de sueño y para `--mark-blocked`: detecta islas nuevas
	(erosión) y desbloquea las que han recuperado miembros (ascensión). Es
	idempotente y solo escribe cuando el estado cambia.
	"""
	from qdrant_client.http import models as qm

	rows: List[Dict[str, Any]] = []
	hub_filter = qm.Filter(
		should=[
			qm.FieldCondition(key="node_type", match=qm.MatchValue(value=HUB_NODE_TYPE)),
			qm.FieldCondition(key="lazarus_phase", match=qm.MatchValue(value=HUB_NODE_TYPE)),
		]
	)
	for collection in collections:
		try:
			if not memory_manager.client.collection_exists(collection):
				continue
		except Exception:
			continue
		points: List[Tuple[Any, Dict[str, Any]]] = []
		offset = None
		while True:
			batch, offset = memory_manager.client.scroll(collection, limit=1000, offset=offset, with_payload=True, with_vectors=False)
			points.extend((p.id, p.payload or {}) for p in batch)
			if offset is None:
				break
		members_by_session: Dict[str, int] = {}
		for _pid, payload in points:
			if is_groupable(payload):
				sid = str(payload.get("session_id") or "")
				if sid:
					members_by_session[sid] = members_by_session.get(sid, 0) + 1
		hubs: List[Tuple[Any, Dict[str, Any]]] = []
		offset = None
		while True:
			batch, offset = memory_manager.client.scroll(
				collection, scroll_filter=hub_filter, limit=512, offset=offset, with_payload=True, with_vectors=False
			)
			hubs.extend((p.id, p.payload or {}) for p in batch)
			if offset is None:
				break
		for pid, payload in hubs:
			sid = str(payload.get("session_id") or "")
			if not sid:
				continue
			count = members_by_session.get(sid, 0)
			blocked, reason = _block_state(count)
			was_blocked = bool(payload.get("hub_migration_blocked"))
			previous_count = int(payload.get("hub_members_count") or -1)
			changed = (was_blocked != blocked) or (previous_count != count) or str(payload.get("hub_migration_blocked_reason") or "") != reason
			rows.append(
				{
					"collection": collection,
					"hub_id": str(pid),
					"session_id": sid,
					"members": count,
					"blocked": blocked,
					"reason": reason,
					"was_blocked": was_blocked,
					"changed": changed,
				}
			)
			if apply and changed:
				try:
					memory_manager.client.set_payload(
						collection_name=collection,
						payload={
							"hub_members_count": count,
							"hub_migration_blocked": blocked,
							"hub_migration_blocked_reason": reason,
							"hub_members_checked_at": time.time(),
						},
						points=[pid],
					)
				except Exception as exc:
					logger.warning(f"[HUBS] no se pudo reconciliar el hub {collection}:{pid}: {exc}")
	return rows


def promote_compact_hub(
	memory_manager: Any,
	collection: str,
	session_id: str,
	hard_limit: Optional[int] = None,
	apply: bool = True,
	keep_block: bool = False,
) -> str:
	"""Promociona a v3 un hub legacy cuyo `content` YA cumple el tope duro.

	No re-sintetiza ni toca el texto: deriva `hub_title`/`hub_terms` y actualiza
	los contadores. Es la salida para hubs viejos compactos que el LLM no logra
	re-sintetizar por debajo de 1.000 (se quedarían en bucle). Devuelve
	`promoted|already|over_hard|missing`.

	`keep_block=True` conserva `hub_migration_blocked` y su motivo: lo usan los
	hubs huérfanos (fósiles sin miembros), que no pueden re-sintetizarse aunque se
	les dé título y terms — el bloqueo dice la verdad y no debe borrarse.
	"""
	from red_pill.memento.hub_terms import hub_terms_chars, select_hub_terms

	hid = hub_point_id(collection, session_id)
	try:
		points = memory_manager.client.retrieve(collection_name=collection, ids=[hid], with_payload=True)
	except Exception:
		return "missing"
	if not points:
		return "missing"
	payload = points[0].payload or {}
	if int(payload.get("hub_synth_version") or 0) >= HUB_SYNTH_VERSION:
		return "already"
	content = str(payload.get("content") or "")
	title = str(payload.get("hub_title") or "").strip()
	if not title:
		first = content.split("\n", 1)[0].strip()
		title = first if len(first) <= 120 else ""
	limit = int(hard_limit or getattr(cfg, "SLEEP_HUB_SUMMARY_HARD_LIMIT", 1000) or 1000)
	summary_chars = len(content) - (len(title) + 1 if title and content.startswith(title + "\n") else 0)
	if summary_chars > limit:
		return "over_hard"
	members = _load_session_members(memory_manager, collection, session_id)
	terms = select_hub_terms(content, title=title)
	if not apply:
		return "would_promote"
	updates: Dict[str, Any] = {
		"hub_synth_version": HUB_SYNTH_VERSION,
		"hub_title": title,
		"hub_terms": terms,
		"hub_terms_chars": hub_terms_chars(terms),
		"hub_members_count": len(members),
		"hub_members_checked_at": time.time(),
		"hub_promoted_mechanical": True,
	}
	if not keep_block:
		updates["hub_migration_blocked"] = False
		updates["hub_migration_blocked_reason"] = ""
	try:
		memory_manager.client.set_payload(collection_name=collection, payload=updates, points=[hid])
	except Exception as exc:
		logger.warning(f"[HUBS] no se pudo promocionar {collection}:{session_id}: {exc}")
		return "missing"
	_mark_members(memory_manager, collection, members, hid)
	return "promoted"


def compact_legacy_hub(
	memory_manager: Any,
	collection: str,
	session_id: str,
	target: Optional[int] = None,
	apply: bool = True,
	compactor: Optional[Callable[[str], str]] = None,
) -> str:
	"""Reescribe por SÍNTESIS el `content` de un hub legacy que no cabe (AD-116).

	Los hubs pre-v3 anteriores al tope duro pueden superar `SLEEP_HUB_SUMMARY_HARD_LIMIT`
	y, como el límite solo se aplica al escribir, se inyectarían enteros en contexto.
	No tienen miembros (sus engramas se purgaron), así que no se pueden re-sintetizar:
	lo único honesto es compactar el texto que ya existe — por reescritura, NUNCA por
	corte (si el modelo no baja del tope, el hub no se escribe y se reporta).

	Devuelve `compacted|would_compact|already|over_hard|no_compactor|missing`.
	"""
	from red_pill.memento.hub_terms import hub_terms_chars, select_hub_terms

	hid = hub_point_id(collection, session_id)
	try:
		points = memory_manager.client.retrieve(collection_name=collection, ids=[hid], with_payload=True)
	except Exception:
		return "missing"
	if not points:
		return "missing"
	payload = points[0].payload or {}
	if int(payload.get("hub_synth_version") or 0) >= HUB_SYNTH_VERSION:
		return "already"
	content = str(payload.get("content") or "")
	hard = int(getattr(cfg, "SLEEP_HUB_SUMMARY_HARD_LIMIT", 1000) or 1000)
	first = content.split("\n", 1)[0].strip()
	title = first if len(first) <= 120 else ""
	body = content[len(title) + 1 :] if title and content.startswith(title + "\n") else content
	if len(body) <= hard:
		return "already"  # cabe: el camino es promote_compact_hub (mecánico)
	target_chars = int(target or getattr(cfg, "SLEEP_HUB_SUMMARY_TARGET_CHARS", 800) or 800)
	target_chars = min(target_chars, hard)

	if compactor is None:
		compactor = _hub_compactor(target_chars)
		if compactor is None:
			return "no_compactor"

	attempts = max(1, int(getattr(cfg, "SLEEP_HUB_SUMMARY_COMPACT_ATTEMPTS", 2) or 2))
	for _ in range(attempts):
		if len(body) <= target_chars:
			break
		try:
			candidate = str(compactor(body) or "").strip().strip('"').strip()
		except Exception as exc:
			logger.warning(f"[HUBS] compactación legacy falló en {collection}:{session_id}: {exc}")
			break
		if not candidate or len(candidate) >= len(body):
			break
		body = candidate
	if len(body) > hard:
		return "over_hard"
	if not apply:
		return "would_compact"

	new_content = f"{title}\n{body}" if title else body
	members = _load_session_members(memory_manager, collection, session_id)
	terms = select_hub_terms(new_content, title=title)
	backup_hub_payload(memory_manager, collection, session_id)
	updates: Dict[str, Any] = {
		"content": new_content,
		"hub_synth_version": HUB_SYNTH_VERSION,
		"hub_title": title,
		"hub_terms": terms,
		"hub_terms_chars": hub_terms_chars(terms),
		"hub_summary_compacted": True,
		"hub_compacted_from_legacy": True,
		"hub_compaction_task": "hub",
		"hub_members_count": len(members),
		"hub_members_checked_at": time.time(),
	}
	try:
		memory_manager.client.set_payload(collection_name=collection, payload=updates, points=[hid])
	except Exception as exc:
		logger.warning(f"[HUBS] no se pudo compactar {collection}:{session_id}: {exc}")
		return "missing"
	_mark_members(memory_manager, collection, members, hid)
	return "compacted"


def _hub_compactor(target_chars: int) -> Optional[Callable[[str], str]]:
	"""Compactor por defecto: el carril `hub` (granite) con el prompt de compactación."""
	try:
		from red_pill.core.providers import ProviderRegistry
		from red_pill.metabolism.distiller import HUB_SUMMARY_COMPACT_PROMPT, load_prompt_text

		system = load_prompt_text(HUB_SUMMARY_COMPACT_PROMPT, fallback_prompt="")
		if not system:
			return None
		provider = ProviderRegistry.get_inference_provider()
	except Exception as exc:
		logger.warning(f"[HUBS] sin compactor para hubs legacy: {exc}")
		return None
	system = system.replace("{target}", str(target_chars))

	def _compact(text: str) -> str:
		return str(
			provider.generate(
				prompt=text,
				messages=[{"role": "system", "content": system}, {"role": "user", "content": text}],
				temperature=0.1,
				task="hub",
			)
		)

	return _compact


def resynthesize_session(memory_manager: Any, collection: str, session_id: str, force: bool = True) -> str:
	"""Re-sintetiza el hub de UNA sesión (map-reduce). Devuelve written|skipped|failed.

	MEM-011: con `SW_HUB_POLAROID_ENABLED` encendido delega en `synthesize_parts`
	(el mismo camino que el sueño). Sin esto, la re-síntesis escribía una raíz
	monolítica e ignoraba las partes; peor: si ya existían, `_synthesize_one`
	re-parentaba todas las hojas a la raíz y **aplanaba el árbol** (auditoría
	MEM-011 F-2). El flag OFF mantiene el comportamiento de siempre.
	"""
	from red_pill.metabolism.distiller import derive_hub_affect, hub_budget, synthesize_hub_v2

	members = _load_session_members(memory_manager, collection, session_id)
	if len(members) < HUB_MIN_SESSION_MEMBERS:
		return "skipped"
	if bool(getattr(cfg, "SW_HUB_POLAROID_ENABLED", False)):
		from red_pill.metabolism.hub_parts import synthesize_parts

		result = synthesize_parts(
			memory_manager,
			collection,
			session_id,
			members,
			synthesize_hub_v2,
			derive_hub_affect,
			budget=hub_budget(),
			force=force,
		)
		if result != "no_parts":
			return result
		# `no_parts` = la sesión cabe en una sola parte. Aun así necesita su hub:
		# antes salía como éxito sin escribir nada y la sesión reaparecía en
		# `--list` cada ciclo (2026-12-03: 3 sesiones oversized de 24-28 miembros).
	return _synthesize_one(memory_manager, collection, session_id, members, synthesize_hub_v2, derive_hub_affect, force=force)


# Alias públicos para scripts/auditorías (mismo contrato, sin guion bajo).
load_session_members = _load_session_members
members_to_chunks = _members_to_chunks


def _hub_backup_dir() -> Path:
	from red_pill.core.paths import get_state_dir

	return Path(get_state_dir()) / "backups" / f"hub_payloads_{time.strftime('%Y%m%d')}"


def _safe_backup_name(text: str) -> str:
	return re.sub(r"[^A-Za-z0-9_.-]+", "_", text)[:120]


def backup_hub_payload(
	memory_manager: Any,
	collection: str,
	session_id: str,
	backup_dir: Optional[str] = None,
) -> Optional[str]:
	"""Guarda el hub y el estado `hubbed/hub_id` de sus miembros ANTES de migrar.

	Devuelve la ruta del JSON o None si el hub no existe. Es la red de seguridad
	de D-11: `restore_hub_payload` revierte payload, vector y marcas de miembros.
	"""
	hid = hub_point_id(collection, session_id)
	try:
		points = memory_manager.client.retrieve(collection_name=collection, ids=[hid], with_payload=True, with_vectors=True)
	except Exception as exc:
		logger.warning(f"[HUBS] backup: no se pudo leer {collection}:{session_id}: {exc}")
		return None
	if not points:
		return None
	rec = points[0]
	vector = rec.vector if not isinstance(rec.vector, dict) else next(iter(rec.vector.values()), None)
	members = load_session_members(memory_manager, collection, session_id)
	data = {
		"collection": collection,
		"session_id": session_id,
		"point_id": hid,
		"vector": vector,
		"payload": rec.payload or {},
		"members": [{"id": str(pid), "hubbed": bool((pl or {}).get("hubbed")), "hub_id": (pl or {}).get("hub_id")} for pid, pl in members],
		"backed_up_at": time.time(),
	}
	out_dir = Path(backup_dir) if backup_dir else _hub_backup_dir()
	out_dir.mkdir(parents=True, exist_ok=True)
	path = out_dir / f"{_safe_backup_name(collection)}__{_safe_backup_name(session_id)}.json"
	path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
	logger.info(f"[HUBS] backup escrito: {path}")
	return str(path)


def restore_hub_payload(memory_manager: Any, backup_path: str) -> bool:
	"""Revierte un hub desde el JSON de `backup_hub_payload` (payload+vector+marcas)."""
	from qdrant_client.http import models as qm

	data = json.loads(Path(backup_path).read_text(encoding="utf-8"))
	collection = str(data["collection"])
	point_id = str(data["point_id"])
	payload = data.get("payload") or {}
	vector = data.get("vector")
	if vector is None:
		raise ValueError(f"backup sin vector: {backup_path}")
	memory_manager.client.upsert(
		collection_name=collection,
		points=[qm.PointStruct(id=point_id, vector=vector, payload=payload)],
	)
	members = data.get("members") or []
	unmark = [m["id"] for m in members if not m.get("hubbed")]
	if unmark:
		memory_manager.client.delete_payload(collection_name=collection, keys=["hubbed", "hub_id"], points=unmark)
	for member in members:
		if member.get("hubbed"):
			memory_manager.client.set_payload(
				collection_name=collection,
				payload={"hubbed": True, "hub_id": member.get("hub_id")},
				points=[member["id"]],
			)
	logger.info(f"[HUBS] restore aplicado: {backup_path}")
	return True
