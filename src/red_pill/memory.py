import hashlib
import logging
import os
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from qdrant_client.http import models

try:
	from fastembed import TextEmbedding
except ImportError:
	TextEmbedding = Any  # type: ignore

import red_pill.config as cfg
from red_pill.affect import get_memory_engine
from red_pill.core.speaker import render_turn
from red_pill.events import MemoryAddedEvent, RecallEvent, get_event_bus
from red_pill.hive import HiveMind
from red_pill.schemas import CreateEngramRequest, EngramPayload, normalize_associations
from red_pill.utils.affect import (
	calculate_fsrs_initial_parameters,
)
from red_pill.utils.emotion import get_chroma_for_emotion, get_emotion, get_emotions
from red_pill.utils.fragmentation import synaptic_split
from red_pill.utils.pulse import get_current_session, record_interaction

# Backward compatibility alias for tests
synaptic_split = synaptic_split

logger = logging.getLogger(__name__)

# RFC-OLV-001 F2: cuántas recuperaciones se conservan por engrama.
_RECALL_STAMPS_MAX = 5


def _mask_pii_exception(e: Exception) -> str:
	"""Truncates exception strings to prevent payload PII leaks."""
	msg = str(e)
	return msg if len(msg) < 150 else msg[:150] + "... [TRUNCATED]"


def retrieval_stats(payload: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
	"""Contadores de exposición (F3): recuperado ≠ usado.

	`distinct_query_days` cuenta días con al menos una consulta que devolvió el
	engrama, no recuperaciones: dos consultas el mismo día no inflan el conteo.
	"""
	now = time.time() if now is None else now
	retrieved = int(payload.get("retrieved_count") or 0) + 1
	used = int(payload.get("used_count") or 0)
	day = time.strftime("%Y-%m-%d", time.localtime(now))
	days = int(payload.get("distinct_query_days") or 0)
	if payload.get("last_query_day") != day:
		days += 1
	return {
		"retrieved_count": retrieved,
		"last_retrieved_at": now,
		"last_query_day": day,
		"distinct_query_days": days,
		"use_ratio": round(used / retrieved, 4) if retrieved else 0.0,
	}


class PointUpdate:
	"""Internal helper for point updates."""

	def __init__(self, id: Any, payload: Dict[str, Any]):
		self.id = id
		self.payload = payload


class BayesianInferenceEngine:
	"""
	B-Utility Kernel: Beta Distribution Inferred Reliability.
	Calculates the expected utility E[theta] = alpha / (alpha + beta).
	Used for technical and directive collections.
	"""

	@staticmethod
	def calculate_utility(alpha: float, beta: float) -> float:
		"""Returns the expected value of the beta distribution."""
		if alpha <= 0 or beta <= 0:
			return 0.5
		return alpha / (alpha + beta)

	@staticmethod
	def normalize_to_reinforcement_score(utility: float) -> float:
		"""Maps utility [0, 1] to reinforcement_score [0, 10]."""
		return round(utility * 10.0, 2)

	@staticmethod
	def calculate_erosion(beta: float, time_passed_days: float, kappa: Optional[float] = None) -> float:
		"""Accumulates uncertainty (beta) based on elapsed time."""
		if kappa is None:
			kappa = cfg.BAYESIAN_STABILITY_KAPPA  # fallback for standalone use
		# MEM-001: Uncertainty grows linearly with time but is capped to prevent infinite compounding
		raw_beta = beta + (time_passed_days * kappa)
		max_beta = getattr(cfg, "BAYESIAN_MAX_BETA", 20.0)
		return min(raw_beta, max_beta)


class MemoryManager:
	"""B760-Adaptive memory engine."""

	def __init__(
		self,
		url: str = cfg.QDRANT_URL,
		config=None,
		hive=None,
	):
		self.cfg = config if config else cfg

		# Facade Pattern: Delegate to core engines
		from red_pill.core.embeddings import EmbeddingEngine
		from red_pill.core.metabolism import MetabolismKernel
		from red_pill.core.storage import StorageEngine

		self.storage = StorageEngine(url=url, config=self.cfg)
		self.client = self.storage.client  # Retained for direct access/backward compat
		self.embeddings = EmbeddingEngine(config=self.cfg)
		self.metabolism = MetabolismKernel(storage_engine=self.storage, config=self.cfg)

		self._reinforce_lock = threading.Lock()

		# HiveMind: injectable for Enterprise/Community (e.g. no-op, custom backend)
		self.hive = hive if hive is not None else HiveMind()

		# ---------------------------------------------------------------
		# Enterprise Extension Point: Protocolo Sueño hooks
		# Enterprise/Community modules register callbacks here at boot.
		# Callbacks signature: (summary: dict) -> None
		# The Foundation fires them after a sleep cycle completes.
		# ---------------------------------------------------------------
		self._sleep_hooks: List[Any] = []

	def register_sleep_hook(self, callback) -> None:
		"""
		Register a callback to be fired after each sleep/consolidation cycle.
		Enterprise uses this to upload the nightly synthesis to Cerberus.
		Community uses this to share anonymized learning summaries.

		callback(summary: dict) -> None
			summary keys: 'processed_count', 'collection', 'timestamp'
		"""
		self._sleep_hooks.append(callback)
		logger.debug(f"[DI] Registered sleep hook: {callback.__name__ if hasattr(callback, '__name__') else repr(callback)}")

	def fire_sleep_hooks(self, summary: dict) -> None:
		"""Called by perform_sleep_cycle (or Enterprise wrapper) after consolidation."""
		for hook in self._sleep_hooks:
			try:
				hook(summary)
			except Exception as e:
				logger.warning(f"[DI] Sleep hook {hook!r} raised an exception: {e}")

	def _parse_payload(self, payload: Dict[str, Any], strict: bool = True) -> Dict[str, Any]:
		"""
		Phase O.2 & O.3: Pydantic Schema Migration.
		If strict=True, pipes payload through EngramPayload to enforce presence of fields
		and hydrate missing FSRS dimensions (difficulty/stability).
		If strict=False (Raw Read Mode), bypasses validation to allow emergency maintenance.
		"""
		if not payload:
			return payload
		if not strict:
			return payload
		try:
			# Trace logging to verify immunity flag persistence (P0 debugging)
			is_immune = payload.get("immune", "MISSING")
			logger.debug(f"[_parse_payload] Incoming payload immune flag: {is_immune}")

			validated = EngramPayload.model_validate(payload)

			logger.debug(f"[_parse_payload] Validated object immune flag: {validated.immune}")

			# Convert back to dict for Qdrant client compatibility downstream
			return validated.model_dump()
		except Exception as e:
			logger.warning(f"Payload strict validation failed (Original Sin detected). Returning raw payload. Error: {_mask_pii_exception(e)}")
			return payload

	def _ensure_collection(self, collection_name: str) -> None:
		self.storage.ensure_collection(collection_name)

	def _get_vector(self, text: str) -> List[float]:
		return self.embeddings.get_vector(text)

	def add_memory(
		self,
		collection: str,
		text: str,
		importance: float = 1.0,
		metadata: Optional[Dict[str, Any]] = None,
		point_id: Optional[str] = None,
		color: str = cfg.DEFAULT_COLOR,
		emotion: str = cfg.DEFAULT_EMOTION,
		intensity: float = 1.0,
		force_immune: bool = False,
		content_verified: bool = False,
		recursion_depth: int = 0,
		created_at: Optional[float] = None,
	) -> str:
		"""Stores a new engram with B760 validation and emotional chroma.

		`created_at` permite fijar la fecha REAL de origen (p.ej. la sesión de
		Memento al ascender), en vez de "ahora". Es un RESERVED_KEY (no entra por
		metadata), de ahí el parámetro explícito.
		"""
		# 2026-09-14: la fragmentación automática por chars quedó ELIMINADA.
		# `synaptic_split` cortaba por separadores mecánicos (sin criterio) y
		# producía `_is_fragment` que quedan EXCLUIDOS del recall (ruido muerto).
		# La curaduría debe fragmentar CON CRITERIO (LLM, p.ej. el distill
		# fragmentado del pase Memento §5.4.1), jamás un corte ciego. El texto
		# largo se guarda completo; el embedding trunca a su ventana.
		metadata = (metadata or {}).copy()

		# v6.3.8: Ingestion Quality Gate (Cortex Isolation)
		# Prevent noise and garbage from entering long-term collections.
		# `content_verified` (MEM-006): exención quirúrgica para notas CUradas que un
		# validador LLM revisó y aprobó — salta SOLO este filtro, nunca `immune`.
		if not force_immune and not content_verified and collection in ["work_memories", "social_memories"]:
			from red_pill.utils.telemetry_filter import is_garbage_reason

			# El motivo viaja en el log: antes era `debug` y un rechazo se veía
			# como un `add_memory` que devolvía "" sin causa (2026-12-03: hubs
			# morían como `escritura_rechazada` sin poder saber qué firma saltó).
			gate_reason = is_garbage_reason(text)
			if gate_reason:
				logger.warning(f"[QUALITY_GATE] Rejected engram for '{collection}': {gate_reason} ({len(text)} chars, {len(text.split())} words).")
				return ""

		# SEC-001 & SEC-008: Validation via Pydantic schema
		# SEC-001: Strip reserved keys before validation to ensure robustness
		for key in CreateEngramRequest.RESERVED_KEYS:
			metadata.pop(key, None)

		# v5.4.0: Temporal Pulse Detection
		# Usa el session_id del contexto actual si no se pasa explícitamente.
		pulse = record_interaction(session_id=get_current_session())
		metadata["pulse_status"] = pulse["status"]
		metadata["pulse_delta"] = pulse["delta_seconds"]

		# v5.4.0: Advanced Multi-Emotion Profile
		emotional_profile = []
		os_detect = os.getenv("EMOTION_AUTO_DETECT", "True").lower() == "true"
		if os_detect:
			if self.cfg.MULTI_EMOTION_INFERENCE:
				emotional_profile = get_emotions(text)

			if emotional_profile and emotion == self.cfg.DEFAULT_EMOTION:
				emotion = emotional_profile[0]["label"]
				if color == self.cfg.DEFAULT_COLOR:
					color = get_chroma_for_emotion(emotion)
			elif os_detect and emotion == self.cfg.DEFAULT_EMOTION:
				# Fallback to single if multi is disabled but detect is on
				detected = get_emotion(text)
				if detected:
					emotion = detected
					if color == self.cfg.DEFAULT_COLOR:
						color = get_chroma_for_emotion(emotion)

		if emotional_profile:
			metadata["emotional_profile"] = emotional_profile

		# v6.0: Automated Linguistic Marker Extraction
		import re

		markers = set()
		# 1. Quoted terms: "term" (max 3 words to prevent sentence capture)
		quotes = re.findall(r"\"([^\"]+)\"", text)
		for q in quotes:
			if len(q.split()) <= 3:
				markers.add(q)
		# 2. Absolute Keywords (canónicas + extras del puesto + nombres de instancia)
		kw_prop = getattr(self.cfg, "absolute_keywords", None)
		keywords = list(kw_prop) if isinstance(kw_prop, list) else list(getattr(self.cfg, "ABSOLUTE_KEYWORDS", ["Bünker", "770", "skin"]))
		for kw in keywords:
			if kw.lower() in text.lower():
				markers.add(kw)
		# All-caps regex removed to avoid noise like 'JSON', 'API', 'USP'.
		linguistic_markers = list(markers)

		try:
			validated_request = CreateEngramRequest(
				content=text,
				importance=importance,
				color=color,  # type: ignore
				emotion=emotion,  # type: ignore
				intensity=intensity,
				metadata=metadata,
				linguistic_markers=linguistic_markers,
			)
		except Exception as e:
			raise ValueError(f"Invalid engram data: {e}")

		text = validated_request.content
		importance = validated_request.importance
		clean_metadata = validated_request.metadata

		actual_id = point_id if point_id else str(uuid.uuid4())
		try:
			# El texto que se embebe puede no ser el que se guarda: los engramas de
			# Memento embeben `tema · reliquias · cuerpo` (MEMENTO_EMBED_ENRICHED).
			from red_pill.memento.embed_text import embedding_text_for

			vector = self._get_vector(embedding_text_for(text, clean_metadata))

			for key in CreateEngramRequest.RESERVED_KEYS:
				clean_metadata.pop(key, None)

			# Emotional Seed Score (B760-Native Emotional Seed Scoring, v4.2.1)
			_emotion = validated_request.emotion
			_intensity = validated_request.intensity
			_color = validated_request.color
			if _emotion != "neutral" and _intensity > 1.0:
				_color_mult = self.cfg.EMOTIONAL_DECAY_MULTIPLIERS.get(_color, 1.0)
				_bonus = (_intensity / 10.0) * _color_mult * self.cfg.EMOTIONAL_SEED_FACTOR
				_initial_score = importance * (1.0 + _bonus)
			else:
				_initial_score = importance
			_initial_score = round(min(_initial_score, self.cfg.IMMUNITY_THRESHOLD * 0.9), 2)

			if force_immune:
				_initial_score = self.cfg.IMMUNITY_THRESHOLD

			# Phase O.5: FSRS Initialization
			emotions = [e["label"] for e in emotional_profile] if emotional_profile else [validated_request.emotion]
			fsrs_diff, fsrs_stab = calculate_fsrs_initial_parameters(emotions, validated_request.intensity)

			# Phase B.1: Bayesian Utility Priors
			_is_bayesian = collection.strip() in self.cfg.BAYESIAN_COLLECTIONS
			if _is_bayesian:
				# Seed alpha from importance: higher importance = stronger initial belief
				_utility_alpha = max(1.0, importance)
				_utility_beta = 1.0
				_utility = BayesianInferenceEngine.calculate_utility(_utility_alpha, _utility_beta)
				_initial_score = BayesianInferenceEngine.normalize_to_reinforcement_score(_utility)
			else:
				_utility_alpha = 1.0
				_utility_beta = 1.0

			payload = {
				"content": text,
				"importance": importance,
				"reinforcement_score": _initial_score,
				"created_at": created_at if created_at is not None else time.time(),
				"last_recalled_at": time.time(),
				"immune": force_immune,
				"color": validated_request.color,
				"emotion": validated_request.emotion,
				"intensity": validated_request.intensity,
				"schema_version": self.cfg.CURRENT_SCHEMA_VERSION,
				"difficulty": fsrs_diff,
				"stability": fsrs_stab,
				"utility_alpha": _utility_alpha,
				"utility_beta": _utility_beta,
				"linguistic_markers": validated_request.linguistic_markers,
				"originator": clean_metadata.pop("originator", None),
				**clean_metadata,
			}

			self.client.upsert(collection_name=collection, points=[models.PointStruct(id=actual_id, vector=vector, payload=payload)])

			# Hive Mind Transmission (v5.0.0)
			if not force_immune and collection in ["work_memories", "social_memories"]:
				try:
					self.hive.transmit_experience(
						collection_name=f"hive_{collection}",
						content=text,
						vector=vector,
						metadata={"importance": importance, "agent_id": os.getenv("AGENT_ID", "standalone")},
					)
				except Exception as he:
					logger.warning(f"Hive transmission failed, but local memory retained: {he}")

			if self.cfg.METABOLISM_ENABLED:
				self._trigger_metabolism()

			# EventBus: notify Enterprise/Community layers
			get_event_bus().emit(
				MemoryAddedEvent(
					collection=collection,
					engram_id=actual_id,
					importance=importance,
					emotion=validated_request.emotion,
					color=validated_request.color,
				)
			)
			return actual_id
		except Exception as e:
			logger.error(f"Failed to add memory: {_mask_pii_exception(e)}")
			return ""

	def update_memory(
		self,
		collection: str,
		point_id: str,
		color: Optional[str] = None,
		emotion: Optional[str] = None,
		intensity: Optional[float] = None,
	) -> bool:
		"""Updates engram attributes without re-embedding."""
		try:
			points = self.client.retrieve(collection_name=collection, ids=[point_id], with_payload=True, with_vectors=False)
			if not points:
				logger.warning(f"Memory {point_id} not found in {collection}")
				return False

			p = points[0]
			if p.payload is None:
				return False

			update_payload: dict[str, Any] = {}
			if color:
				update_payload["color"] = color
			if emotion:
				update_payload["emotion"] = emotion
			if intensity is not None:
				update_payload["intensity"] = intensity

			if update_payload:
				self.client.set_payload(collection_name=collection, payload=update_payload, points=[point_id])
			return True
		except Exception as e:
			logger.error(f"Failed to update memory {point_id}: {e}")
			return False

	def _trigger_metabolism(self) -> None:
		self.metabolism.trigger()

	def purge_dead_memories(self, collection: str) -> None:
		self.metabolism.purge_dead_memories(collection)

	def exposure_increment(self) -> float:
		"""Refuerzo por exposición (F3): 1.0× si `used` está apagado; si no, el peso.

		El peso es una fracción del incremento unitario, no un score absoluto:
		con `REINFORCEMENT_INCREMENT=0.1` y `RAG_EXPOSURE_WEIGHT=0.1`, son 0.01.
		"""
		weight = 1.0
		if getattr(self.cfg, "RAG_USED_SIGNAL_ENABLED", False):
			weight = max(0.0, min(1.0, float(getattr(self.cfg, "RAG_EXPOSURE_WEIGHT", 0.1))))
		return float(self.cfg.REINFORCEMENT_INCREMENT) * weight

	def _reinforce_points(
		self,
		collection: str,
		point_ids: List[str],
		increments: Dict[str, float],
		extra_updates: Optional[Dict[str, Dict[str, Any]]] = None,
		touch_recall_history: bool = True,
	) -> List[Any]:
		if not point_ids:
			return []

		valid_ids = []
		for pid in point_ids:
			if isinstance(pid, int):
				valid_ids.append(pid)
			else:
				try:
					uuid.UUID(str(pid))
					valid_ids.append(pid)
				except (ValueError, AttributeError):
					continue

		try:
			points = self.client.retrieve(collection_name=collection, ids=valid_ids, with_payload=True, with_vectors=False)
		except Exception as e:
			logger.error(f"Reinforcement retrieval failed: {_mask_pii_exception(e)}")
			return []

		updated_points = []
		update_operations = []

		engine_type = self.cfg.MEMORY_ENGINES.get(collection.strip(), "fsrs_real")
		engine = get_memory_engine(engine_type)

		# D-16: el reloj se lee UNA vez por recuperación, no una por punto (R3-C-03:
		# era una conexión SQLite y un SELECT DISTINCT por engrama, bajo el lock).
		# Si el reloj no es fiable (`None`), no se escribe contador: un 0 falso
		# marcaría el recuerdo recién usado como el más viejo posible (R3-C-02).
		_active_epoch = None
		_active_clock = None
		try:
			from red_pill.metabolism.forgetting import active_clock_name, active_day_clock

			_clock = active_day_clock()
			if _clock:
				_active_epoch = int(_clock.get("epoch") or 0)
				_active_clock = active_clock_name()
		except Exception:
			_active_epoch = None

		with self._reinforce_lock:
			for p in points:
				if p.payload is None or p.payload.get("immune"):
					continue

				# Ensure we have FSRS fields ready
				p.payload = self._parse_payload(p.payload, strict=True)

				p_id_str = str(p.id)
				inc = increments.get(p_id_str, self.cfg.REINFORCEMENT_INCREMENT)

				# Calculate reinforcement using the engine
				reinforced_updates = engine.calculate_reinforcement(p.payload, increment=inc)
				if extra_updates and p_id_str in extra_updates:
					reinforced_updates.update(extra_updates[p_id_str])

				if reinforced_updates:
					p.payload.update(reinforced_updates)
					if touch_recall_history:
						# Also explicitly bump the frequency timestamp
						p.payload["last_recalled_at"] = time.time()
						p.payload["recall_count"] = p.payload.get("recall_count", 0) + 1

						# Ensure updates are included for the batch operation
						reinforced_updates["last_recalled_at"] = p.payload["last_recalled_at"]
						reinforced_updates["recall_count"] = p.payload["recall_count"]
						# RFC-OLV-001 F2: historia de recuperaciones (ring de 5). Es lo
						# que permite exigir DOS recuperaciones en DÍAS ACTIVOS distintos
						# (D-06) en vez de dos golpes en el mismo turno: el espaciado es
						# lo que consolida (Bjork & Bjork, 1992).
						_stamps = list(p.payload.get("recall_stamps") or [])[-(_RECALL_STAMPS_MAX - 1) :]
						_stamps.append(p.payload["last_recalled_at"])
						p.payload["recall_stamps"] = _stamps
						reinforced_updates["recall_stamps"] = _stamps
						# D-16: epoch de días activos en el momento de la recuperación.
						# Un día sin actividad no cobra olvido, y la migración no purga.
						if _active_epoch is not None and _active_epoch > 0:
							p.payload["active_days_at_recall"] = _active_epoch
							reinforced_updates["active_days_at_recall"] = _active_epoch
							if _active_clock:
								p.payload["active_days_clock"] = _active_clock
								reinforced_updates["active_days_clock"] = _active_clock
						# RFC-OLV-001 D-21: `last_reinforced_at` era una copia literal de
						# `last_recalled_at` y su único lector era el demote retirado.

					updated_points.append(p)
					update_operations.append(
						models.SetPayloadOperation(set_payload=models.SetPayload(payload=reinforced_updates, points=[p.id]))  # type: ignore
					)

		if update_operations:
			try:
				self.client.batch_update_points(collection_name=collection, update_operations=update_operations)
			except Exception as e:
				logger.error(f"Reinforcement batch update failed: {_mask_pii_exception(e)}")
				return []

		return updated_points

	def mark_used(self, collection: str, point_ids: List[str], operator_confirmed: bool = False) -> List[Any]:
		"""Refuerzo por USO real (F3): no toca `recall_count`/`recall_stamps`.

		La escalera del olvido (AD-122) sigue leyendo recuperaciones; D-03b la
		cambiará a `used` tras E3. Aquí solo se escriben `used_*`, `use_ratio` y
		el score, y se propaga un salto a 0.25× solo desde lo usado.
		"""
		if not point_ids:
			return []
		# Un id mal formado (el modelo transcribe UUIDs a mano) hacía fallar el
		# `retrieve` entero y devolvía 0 actualizaciones: se ignoran los inválidos
		# y se refuerza el resto (medido en Dokimé, 2026-12-07: `[USED] 0/6` con
		# 2 ids válidos y 4 corruptos).
		valid_ids: List[str] = []
		for raw in point_ids:
			pid = str(raw)
			try:
				uuid.UUID(pid)
			except (ValueError, AttributeError):
				logger.warning(f"mark_used: id inválido ignorado ({pid[:36]!r})")
				continue
			if pid not in valid_ids:
				valid_ids.append(pid)
		if not valid_ids:
			return []
		try:
			points = self.client.retrieve(collection_name=collection, ids=valid_ids, with_payload=True, with_vectors=False)
		except Exception as e:
			logger.error(f"mark_used retrieval failed: {_mask_pii_exception(e)}")
			return []

		now = time.time()
		multiplier = 1.5 if operator_confirmed else 1.0
		increments: Dict[str, float] = {}
		extra: Dict[str, Dict[str, Any]] = {}
		for p in points:
			if not p.payload or p.payload.get("immune"):
				continue
			pid = str(p.id)
			increments[pid] = float(self.cfg.REINFORCEMENT_INCREMENT) * multiplier
			used = int(p.payload.get("used_count") or 0) + 1
			retrieved = int(p.payload.get("retrieved_count") or 0)
			extra[pid] = {
				"used_count": used,
				"last_used_at": now,
				"use_ratio": round(used / retrieved, 4) if retrieved else 0.0,
			}
		if not increments:
			return []

		updated = self._reinforce_points(collection, list(increments), increments, extra_updates=extra, touch_recall_history=False)

		# Propagación de un salto: solo desde lo USADO, a 0.25× del incremento.
		prop: Dict[str, float] = {}
		cap = int(getattr(self.cfg, "MAX_PROPAGATION_POINTS", 20))
		for p in updated:
			for axon in normalize_associations((p.payload or {}).get("associations", [])):
				if axon.is_cross(collection):
					continue
				aid = str(axon.id)
				if aid in increments:
					continue
				prop[aid] = prop.get(aid, 0.0) + float(self.cfg.REINFORCEMENT_INCREMENT) * 0.25
				if len(prop) >= cap:
					break
			if len(prop) >= cap:
				break
		if prop:
			self._reinforce_points(collection, list(prop), prop, touch_recall_history=False)
		return updated

	def record_interaction_pair(
		self,
		prompt: str,
		response: str,
		role: str = "assistant",
		category: str = "mixed",
		model: Optional[str] = None,
		originator: Optional[str] = None,
		session_id: Optional[str] = None,
		affinity: Optional[List[str]] = None,
	) -> str:
		"""
		Lazarus Phase 1: Encoding (Fast Memory Buffer).
		Saves raw interaction history directly into the `interaction_memories` collection.
		This bypasses traditional FSRS math as it is assumed to be short-term 'noise'
		until the Sleep (Consolidation) cycle distills it.

		Args:
			category: 'work', 'social', or 'mixed'. Classified by the LLM at write-time.
			originator: where the turn was captured (claude_code, opencode, antigravity,
				telegram...). The queue has carried this field for a long time and it
				used to die here; without it an engram cannot say which surface it
				came from.
		"""
		collection = "interaction_memories"
		uid = str(uuid.uuid4())
		timestamp = int(time.time())

		# Structure the payload simply for the raw buffer.
		# El prefijo NO es siempre `USER:`: un mensaje entre almas o un volcado de
		# herramienta atribuidos al Operador fabrican autoridad y firman datos
		# falsos (ver `red_pill/core/speaker.py`).
		text = render_turn(prompt, response, role)
		payload = {
			"content": text,
			"importance": 5.0,  # Neutral baseline
			"timestamp": timestamp,
			"last_recalled_at": timestamp,
			"recall_count": 0,
			"associations": [],
			"associated_weight": 0.0,
			"color": "gray",  # Unprocessed color
			"difficulty": 5.0,  # Default FSRS D
			"stability": 2.0,  # Default FSRS S (Low stability for volatile memory)
			"metadata": {
				"type": "raw_interaction",
				"role": role,
				"category": category,
				"model": model or "unknown",
				"originator": originator or "unknown",
				"session_id": session_id,
				"affinity": affinity or [],
			},
		}

		vector = self._get_vector(text)

		try:
			self._ensure_collection(collection)
			self.client.upsert(
				collection_name=collection,
				points=[
					models.PointStruct(
						id=uid,
						payload=payload,
						vector=vector,
					)
				],
			)
			logger.debug(f"[ENCODING] Interaction recorded in fast buffer: {uid}")
			return uid
		except Exception as e:
			logger.error(f"Failed to record interaction pair: {e}")
			return ""

	def record_interaction_turn(
		self,
		prompt: str,
		response: str,
		role: str = "assistant",
		category: str = "mixed",
		model: Optional[str] = None,
		originator: Optional[str] = None,
		session_id: Optional[str] = None,
		affinity: Optional[List[str]] = None,
	) -> tuple[str, str]:
		"""Dos engramas por turno: uno del Operador y otro del agente (2026-11-20).

		Un turno no tiene un ánimo: tiene dos. El del Operador sale de lo que
		escribe él; el del agente, de lo que responde. Con un solo punto por par
		el etiquetador tenía que inventar una media de las dos voces, y el ánimo
		del Operador quedaba contaminado por su propio agente.

		Se escribe el texto limpio de cada lado (sin tooling: el filtro corre
		antes, en el drenaje) y `metadata.author` dice de quién es cada engrama.
		Devuelve `(uid_operador, uid_agente)`; cadena vacía en el lado que no
		tenía nada que decir.
		"""
		collection = "interaction_memories"
		timestamp = int(time.time())
		uids: list[str] = []
		lados = (
			("operator", "user", prompt),
			("agent", role, response),
		)
		try:
			self._ensure_collection(collection)
		except Exception as e:  # noqa: BLE001
			logger.error(f"Failed to ensure interaction collection: {e}")
			return ("", "")
		points = []
		for author, autor_role, text in lados:
			if not (text or "").strip():
				uids.append("")
				continue
			uid = str(uuid.uuid4())
			prefijo = "USER" if author == "operator" else autor_role.upper()
			contenido = f"{prefijo}: {text}"
			payload = {
				"content": contenido,
				"importance": 5.0,
				"timestamp": timestamp,
				"last_recalled_at": timestamp,
				"recall_count": 0,
				"associations": [],
				"associated_weight": 0.0,
				"color": "gray",
				"difficulty": 5.0,
				"stability": 2.0,
				"metadata": {
					"type": "raw_interaction",
					"author": author,
					"role": autor_role,
					"category": category,
					"model": model or "unknown",
					"originator": originator or "unknown",
					"session_id": session_id,
					"affinity": affinity or [],
				},
			}
			points.append(models.PointStruct(id=uid, payload=payload, vector=self._get_vector(contenido)))
			uids.append(uid)
		if not points:
			return ("", "")
		try:
			self.client.upsert(collection_name=collection, points=points)
			return (uids[0], uids[1])
		except Exception as e:  # noqa: BLE001
			logger.error(f"Failed to record interaction turn: {e}")
			return ("", "")

	def search_and_reinforce(
		self,
		collection: str,
		query: str,
		limit: int = 3,
		deep_recall: bool = False,
		strict: bool = True,
		caller: str = "unknown",
		search_space: str = "summary",
		hybrid: bool = False,
	) -> List[Any]:
		"""Single exit point: run the search, then emit a lightweight recall metric.

		search_space: 'summary' (default) searches the factual space as always;
		'texture' searches the resonance space (T5) — texture_shadow points —
		and resolves each match back to its parent engram.
		hybrid: el llamante pide recall híbrido (semántico + palabras clave sobre
		Memento); solo actúa si `MEMORY_HYBRID_RECALL_ENABLED`. Decisión 2026-10-04: el
		hot path (RAG del handshake por turno, vía la action MCP `recall`) SÍ lo pide;
		ver RFC-002 §4.7.1.
		"""
		if search_space == "texture":
			results = self._search_texture_space(collection, query, limit=limit, strict=strict)
		else:
			results = self._search_and_reinforce_impl(collection, query, limit=limit, deep_recall=deep_recall, strict=strict, hybrid=hybrid)
		try:
			top_score = getattr(results[0], "score", None) if results else None
			get_event_bus().emit(RecallEvent(collection=collection, caller=caller, query_len=len(query), hits=len(results), top_score=top_score))
			logger.info(f"[RECALL] caller={caller} collection={collection} hits={len(results)} top_score={top_score}")
		except Exception as e:
			logger.debug(f"[RECALL] telemetry emit failed: {e}")
		return results

	def add_texture_shadow(self, collection: str, parent_id: str, texture: str, created_at: Optional[float] = None) -> str:
		"""T5: persist a texture_shadow point — the hub's atmosphere, searchable.

		Same collection, own vector (embedding of the texture), excluded from the
		factual search by lazarus_phase. No collection recreation needed (the
		named-vector alternative would require migrating every point).
		"""
		import uuid as uuid_lib

		shadow_id = str(uuid_lib.uuid5(uuid_lib.NAMESPACE_OID, f"texture_shadow:{parent_id}"))  # idempotent per parent
		vector = self._get_vector(texture)
		payload = {
			"content": texture,
			"lazarus_phase": "texture_shadow",
			"parent_id": str(parent_id),
			"created_at": created_at if created_at is not None else time.time(),
			"immune": False,
			"category_reviewed_at": time.time(),  # never a revision candidate
		}
		self.client.upsert(
			collection_name=collection,
			points=[models.PointStruct(id=shadow_id, vector=vector, payload=payload)],
		)
		return shadow_id

	def _search_texture_space(self, collection: str, query: str, limit: int = 3, strict: bool = True) -> List[Any]:
		"""T5: evocation by resonance — search HOW it felt, resolve WHAT it was.

		Queries texture_shadow points and returns their parent engrams tagged with
		`_texture_score` and `_texture_match` (the matching atmosphere text).
		Parents get standard reinforcement: being remembered by resonance is a
		recall like any other.
		"""
		vector = self._get_vector(query)
		try:
			shadows = self.client.query_points(
				collection_name=collection,
				query=vector,
				query_filter=models.Filter(must=[models.FieldCondition(key="lazarus_phase", match=models.MatchValue(value="texture_shadow"))]),
				limit=limit,
				with_payload=True,
				with_vectors=False,
			).points
		except Exception as e:
			logger.error(f"Texture-space query failed: {_mask_pii_exception(e)}")
			return []

		parent_meta = {}
		for shadow in shadows:
			shadow_payload = shadow.payload or {}
			parent_id = str(shadow_payload.get("parent_id", ""))
			if parent_id and parent_id not in parent_meta:
				parent_meta[parent_id] = {"score": float(shadow.score), "texture": str(shadow_payload.get("content", ""))}

		if not parent_meta:
			return []
		try:
			parents = self.client.retrieve(collection_name=collection, ids=list(parent_meta.keys()), with_payload=True, with_vectors=False)
		except Exception as e:
			logger.error(f"Texture-space parent resolution failed: {_mask_pii_exception(e)}")
			return []

		results = []
		increments: Dict[str, float] = {}
		for p in parents:
			if not p.payload:
				continue
			p.payload = self._parse_payload(p.payload, strict=strict)
			meta = parent_meta[str(p.id)]
			p.payload["_texture_score"] = meta["score"]
			p.payload["_texture_match"] = meta["texture"]
			results.append(p)
			increments[str(p.id)] = self.cfg.REINFORCEMENT_INCREMENT
		if increments:
			try:
				self._reinforce_points(collection, list(increments.keys()), increments)
			except Exception as e:
				logger.debug(f"Texture-space reinforcement failed: {e}")
		results.sort(key=lambda r: (r.payload or {}).get("_texture_score", 0.0), reverse=True)
		return results

	def _live_hub_ids(self, collection: str) -> set:
		"""Ids de los hubs que EXISTEN (caché de 60 s).

		Es la única forma honesta de decidir qué miembros ocultar al recall: el
		nodo, no el flag. Si el conjunto supera `MEMORY_LIVE_HUB_IDS_MAX`
		(colecciones enormes), se devuelve vacío y el llamante cae al
		comportamiento por flag — pero se avisa: el silencio convertía un techo de
		seguridad en una ceguera invisible (el flag es justo lo que miente).
		"""
		now = time.time()
		cached: dict[str, "tuple[float, set]"] = getattr(self, "_hub_ids_cache", None) or {}
		hit = cached.get(collection)
		if hit and now - hit[0] < 60:
			return hit[1]
		try:
			from qdrant_client import models as _qm

			flt = _qm.Filter(
				should=[
					_qm.FieldCondition(key="lazarus_phase", match=_qm.MatchValue(value="synthesis_hub")),
					_qm.FieldCondition(key="node_type", match=_qm.MatchValue(value="synthesis_hub")),
				]
			)
			ids: set = set()
			cap = int(getattr(self.cfg, "MEMORY_LIVE_HUB_IDS_MAX", 2000) or 2000)
			offset = None
			while True:
				batch, offset = self.client.scroll(
					collection_name=collection, scroll_filter=flt, limit=1000, offset=offset, with_payload=False, with_vectors=False
				)
				ids.update(str(p.id) for p in batch)
				# El techo se mira en CADA página: comprobarlo tras el corte de
				# `offset is None` lo hacía inalcanzable en colecciones de una sola
				# página (el techo nunca mordía donde se suponía que protegía).
				if len(ids) > cap:
					logger.warning(
						f"[RECALL] {collection}: más de {cap} hubs vivos (MEMORY_LIVE_HUB_IDS_MAX); "
						"se cae al flag `hubbed` y el enrutado por hoja queda inerte"
					)
					ids = set()
					break
				if offset is None:
					break
		except Exception as exc:
			logger.debug(f"[RECALL] No se pudieron leer los hubs de {collection}: {exc}")
			ids = set()
		cached[collection] = (now, ids)
		self._hub_ids_cache = cached
		return ids

	def _search_and_reinforce_impl(
		self, collection: str, query: str, limit: int = 3, deep_recall: bool = False, strict: bool = True, hybrid: bool = False
	) -> List[Any]:
		if not deep_recall:
			import re as regex_lib

			for phrase in self.cfg.DEEP_RECALL_TRIGGERS:
				pattern = rf"\b{regex_lib.escape(phrase)}\b"
				if regex_lib.search(pattern, query, regex_lib.IGNORECASE):
					deep_recall = True
					break

		vector = self._get_vector(query)

		# Structural exclusions: raw material never competes with distilled hubs.
		# raw_parent = verbatim turn, sequence_chunk = pre-synthesis chunk,
		# _is_fragment = oversized-engram shrapnel. All bury the real hubs.
		structural_exclusions = [
			models.FieldCondition(key="lazarus_phase", match=models.MatchValue(value="raw_parent")),
			models.FieldCondition(key="lazarus_phase", match=models.MatchValue(value="sequence_chunk")),
			models.FieldCondition(key="lazarus_phase", match=models.MatchValue(value="texture_shadow")),
			models.FieldCondition(key="_is_fragment", match=models.MatchValue(value=True)),
		]
		# Miembros ya agrupados en un hub de sesión (D14): el recall entra por el
		# hub, no por cada idea. SOLO cuando los hubs están activos — apagar
		# SW_HUBS_ENABLED devuelve los miembros al recall (reversibilidad, RULE 4).
		#
		# RFC-OLV-001 §1.3.5: se excluye por `hub_id` EXISTENTE, no por el flag.
		# El flag `hubbed` miente (1.962 marcadores apuntaban a un padre borrado) y
		# usarlo como filtro convertía el error en ceguera: esos engramas no se
		# podían recuperar ni reforzar, así que su `recall_count` se quedaba a 0.
		if getattr(cfg, "SW_HUBS_ENABLED", False):
			_live = self._live_hub_ids(collection)
			if _live:
				structural_exclusions.append(models.FieldCondition(key="hub_id", match=models.MatchAny(any=sorted(_live))))
			else:  # sin hubs legibles, el comportamiento previo (reversible)
				structural_exclusions.append(models.FieldCondition(key="hubbed", match=models.MatchValue(value=True)))

		if not deep_recall:
			search_filter = models.Filter(
				must=[models.FieldCondition(key="reinforcement_score", range=models.Range(gte=0.2))],
				must_not=list(structural_exclusions),
			)
		else:
			search_filter = models.Filter(must_not=list(structural_exclusions))

		use_hybrid = bool(hybrid and getattr(self.cfg, "MEMORY_HYBRID_RECALL_ENABLED", False) and collection in ("work_memories", "social_memories"))
		use_mmr = bool(getattr(self.cfg, "MEMORY_RECALL_MMR_ENABLED", False))
		use_hub_index = bool(getattr(self.cfg, "SW_HUB_KEYWORD_ENABLED", False) or getattr(self.cfg, "SW_HUB_BOOST_ENABLED", False))
		fetch = limit * max(1, int(getattr(self.cfg, "MEMORY_RECALL_CANDIDATES_FACTOR", 4))) if (use_hybrid or use_mmr or use_hub_index) else limit
		# Enrutado por hoja (2026-11-17): las hojas son más afiladas que el resumen
		# del hub (medido: 0,737 contra 0,491 para la misma consulta). Se busca en
		# TODO el espacio, se agrega cada hoja a su raíz y se devuelve la RAÍZ con
		# la mejor evidencia. El llamante sigue viendo hubs; la hoja solo enruta.
		leaf_routed: List[Any] = []
		if bool(getattr(self.cfg, "SW_RECALL_LEAF_ROUTING_ENABLED", False)):
			leaf_routed = self._route_by_leaf(collection, vector, limit=max(fetch, limit * 6))
			if leaf_routed:
				use_hybrid = use_mmr = use_hub_index = False
		if leaf_routed:
			# El enrutado por hoja busca con holgura (limit*6) para agregar hojas a
			# su raíz, pero el contrato del llamante sigue siendo `limit`. Sin este
			# corte se devolvían 7-10 fragmentos con limit=3 (Oracle, 2026-11-26).
			results = leaf_routed[:limit]
		else:
			try:
				results = self.client.query_points(
					collection_name=collection,
					query=vector,
					query_filter=search_filter,
					limit=fetch,
					with_payload=True,
					with_vectors=use_hybrid or use_mmr,
				).points
			except Exception as e:
				logger.error(f"Query failed: {_mask_pii_exception(e)}")
				return []
		if use_hybrid or use_mmr or use_hub_index:
			results = self._rerank_hybrid_mmr(
				collection, query, vector, results, limit, use_hybrid, use_mmr, deep_recall, structural_exclusions, use_hub_index=use_hub_index
			)

		increment_map: Dict[str, float] = {}
		exposure_increment = self.exposure_increment()
		extra_updates: Dict[str, Dict[str, Any]] = {}
		now = time.time()
		decayed_results = []
		update_operations = []

		for hit in results:
			if hit.payload is None:
				continue

			hit.payload = self._parse_payload(hit.payload, strict=strict)

			_is_permanent = collection.strip() in self.cfg.PERMANENT_COLLECTIONS
			if self.cfg.METABOLISM_STRATEGY == "LAZY" and not _is_permanent and not hit.payload.get("immune"):
				# Phase 2: Pluggable Memory Engine
				engine_type = self.cfg.MEMORY_ENGINES.get(collection.strip(), "fsrs_real")
				engine = get_memory_engine(engine_type)

				# Execute engine
				decay_updates = engine.calculate_lazy_decay(hit.payload, current_time=time.time())

				if decay_updates.get("_delete"):
					# Eroded below the engine's threshold. Forgetting is the sleep
					# cycle's job, not a read's: keep the hit, demote it in ranking,
					# and let the reinforcement below rehabilitate it organically.
					# Hiding it here starves it of reinforcement forever (death spiral).
					# RFC-OLV-001 D-19: la lectura tampoco BORRA (única ruta: la
					# escalera). El borrado opcional se retira; `_eroded` se queda.
					hit.payload["_eroded"] = True
					decay_updates = {}

				if decay_updates:
					hit.payload.update(decay_updates)
					update_operations.append(
						models.SetPayloadOperation(
							set_payload=models.SetPayload(
								payload=decay_updates,
								points=[hit.id],
							)
						)
					)

			decayed_results.append(hit)
			increment_map[str(hit.id)] = exposure_increment
			if getattr(self.cfg, "RAG_USED_SIGNAL_ENABLED", False):
				extra_updates[str(hit.id)] = retrieval_stats(hit.payload, now=now)

		if update_operations:
			try:
				# Apply grouped lazy decay batch update
				self.client.batch_update_points(collection_name=collection, update_operations=update_operations)
			except Exception:
				pass

		# Healthy hits outrank eroded ones; the stable sort preserves similarity order within each group.
		decayed_results.sort(key=lambda h: bool((h.payload or {}).get("_eroded")))

		current_hop_ids = [str(hit.id) for hit in decayed_results]
		visited_ids = set(current_hop_ids)
		current_increment = self.cfg.REINFORCEMENT_INCREMENT * self.cfg.PROPAGATION_FACTOR

		for depth in range(1, self.cfg.PROPAGATION_DEPTH + 1):
			if getattr(self.cfg, "RAG_USED_SIGNAL_ENABLED", False):
				break  # F3: la propagación sigue al USO (mark_used), no a la exposición
			next_hop_ids = set()
			if depth == 1:
				for hit in decayed_results:
					if hit.payload:
						for axon in normalize_associations(hit.payload.get("associations", [])):
							if axon.is_cross(collection):
								continue  # typed cross axons reinforce on traversal (W·β, ADR §3.2), never via blind propagation
							a_id_str = axon.id
							increment_map[a_id_str] = increment_map.get(a_id_str, 0.0) + current_increment
							if a_id_str not in visited_ids:
								next_hop_ids.add(a_id_str)
			else:
				try:
					if current_hop_ids:
						points = self.client.retrieve(collection_name=collection, ids=current_hop_ids, with_payload=True, with_vectors=False)
						for p in points:
							if p.payload:
								for axon in normalize_associations(p.payload.get("associations", [])):
									if axon.is_cross(collection):
										continue
									a_id_str = axon.id
									increment_map[a_id_str] = increment_map.get(a_id_str, 0.0) + current_increment
									if a_id_str not in visited_ids:
										next_hop_ids.add(a_id_str)
				except Exception:
					break

			visited_ids.update(next_hop_ids)
			current_hop_ids = list(next_hop_ids)
			current_increment *= self.cfg.PROPAGATION_DECAY
			if len(increment_map) >= self.cfg.MAX_PROPAGATION_POINTS or not current_hop_ids:
				break

		if not increment_map:
			return decayed_results

		points_to_update = self._reinforce_points(collection, list(increment_map.keys()), increment_map, extra_updates=extra_updates or None)
		if points_to_update:
			update_map = {str(p.id): p.payload for p in points_to_update}
			for hit in decayed_results:
				hit_id_str = str(hit.id)
				if hit_id_str in update_map and hit.payload is not None:
					hit.payload.update(update_map[hit_id_str])

		# --- v6.0: Sovereign Evocative Cascade (Hybrid Vector-Graph) ---
		MAX_EVOKED = 3
		MAX_CROSS_PER_HIT = 2  # ADR-AXON-001 §6: top axons by weight, per direct hit
		evoked_ids: set[str] = set()
		visited_ids = set(str(h.id) for h in decayed_results)
		cross_selected: Dict[str, Dict[str, float]] = {}  # target_collection -> {id: weight}

		# 1. Harvest `a_ids` (synapses forged organically by Sovereign Oneiromancy)
		for hit in decayed_results:
			if hit.payload:
				axons = normalize_associations(hit.payload.get("associations", []))
				for axon in axons:
					if axon.is_cross(collection):
						continue  # typed cross axons handled below (or dormant while AXON_READ_ENABLED is off)
					str_id = axon.id
					if str_id not in visited_ids and len(evoked_ids) < MAX_EVOKED:
						evoked_ids.add(str_id)
						visited_ids.add(str_id)
				if self.cfg.AXON_READ_ENABLED:
					cross = sorted((a for a in axons if a.is_cross(collection)), key=lambda a: a.weight, reverse=True)
					for axon in cross[:MAX_CROSS_PER_HIT]:
						if axon.id not in visited_ids and axon.target_collection:
							cross_selected.setdefault(axon.target_collection, {})[axon.id] = axon.weight
							visited_ids.add(axon.id)

		cascade_results = []
		if evoked_ids:
			try:
				# 2. Ephemeral Fetch (Pulling the actual memories into context)
				points = self.client.retrieve(collection_name=collection, ids=list(evoked_ids), with_payload=True, with_vectors=False)
				retrieved_ids = set()
				for p in points:
					if p.payload:
						# Mark it as evoked for LLM context/parsing
						p.payload["_is_evoked"] = True
						cascade_results.append(p)
						retrieved_ids.add(str(p.id))

				# Cross-collection resolution for associated engrams split across collections
				opposite_col = "social_memories" if collection == "work_memories" else "work_memories" if collection == "social_memories" else None
				if opposite_col:
					missing_ids = [eid for eid in evoked_ids if eid not in retrieved_ids]
					if missing_ids:
						opposite_points = self.client.retrieve(collection_name=opposite_col, ids=missing_ids, with_payload=True, with_vectors=False)
						for p in opposite_points:
							if p.payload:
								p.payload["_is_evoked"] = True
								cascade_results.append(p)
			except Exception as e:
				logger.error(f"Evocative Cascade lookup failed: {e}")

		# 2b. Typed cross-collection traversal (ADR-AXON-001 §6, P4)
		for target_col, weight_by_id in cross_selected.items():
			try:
				points = self.client.retrieve(collection_name=target_col, ids=list(weight_by_id.keys()), with_payload=True, with_vectors=False)
			except Exception as e:
				logger.error(f"Axon traversal retrieve failed for '{target_col}': {e}")
				continue
			found_ids = {str(p.id) for p in points}
			orphans = set(weight_by_id.keys()) - found_ids
			if orphans:
				# Target eroded away: the weaver's repair pass GCs the axon next cycle.
				logger.info(f"[AXON TRAVERSAL] {len(orphans)} dangling axon target(s) in '{target_col}' skipped.")

			traversal_increments: Dict[str, float] = {}
			for p in points:
				if not p.payload:
					continue
				p.payload = self._parse_payload(p.payload, strict=strict)
				# Activation check: never inject context the target's own engine considers
				# eroded. Immune engrams are exempt — they cannot erode.
				if not p.payload.get("immune"):
					engine_type = self.cfg.MEMORY_ENGINES.get(target_col.strip(), "fsrs_real")
					engine = get_memory_engine(engine_type)
					if engine.calculate_lazy_decay(p.payload, current_time=time.time()).get("_delete"):
						continue
				p.payload["_is_evoked"] = True
				p.payload["_axon_weight"] = weight_by_id[str(p.id)]
				cascade_results.append(p)
				# Traversal reinforcement: synthetic review of W·β on the destination (ADR §3.2).
				traversal_increments[str(p.id)] = weight_by_id[str(p.id)] * self.cfg.AXON_BETA
			if traversal_increments:
				try:
					self._reinforce_points(target_col, list(traversal_increments.keys()), traversal_increments)
				except Exception as e:
					logger.debug(f"Axon traversal reinforcement failed for '{target_col}': {e}")
			try:
				from red_pill.events import AxonTraversalEvent

				get_event_bus().emit(
					AxonTraversalEvent(
						source_collection=collection,
						target_collection=target_col,
						traversed=len(traversal_increments),
						orphans=len(orphans),
					)
				)
			except Exception as e:
				logger.debug(f"Axon traversal telemetry emit failed: {e}")

		# 3. Unified Stream (Direct Hits + Branching Memories)
		return decayed_results + cascade_results

	def _rerank_hybrid_mmr(
		self,
		collection: str,
		query: str,
		vector: List[float],
		semantic: List[Any],
		limit: int,
		use_hybrid: bool,
		use_mmr: bool,
		deep_recall: bool,
		structural_exclusions: List[Any],
		use_hub_index: bool = False,
	) -> List[Any]:
		"""Fusión RRF semántico + palabras clave (Memento + hubs) y MMR del top-k.

		Los candidatos por palabra clave pasan los mismos filtros que la consulta
		semántica (exclusiones estructurales y `reinforcement_score` sin deep recall).
		`use_hub_index` añade la pata keyword de hubs (`hub_title`/`hub_terms`); es
		independiente de `use_hybrid` (D-13). Nunca rompe el recall: cualquier
		fallo devuelve el top semántico.
		"""
		import numpy as np

		from red_pill.memento import hybrid as hy

		try:
			candidates = {str(h.id): h for h in semantic}
			ranking_sem = [str(h.id) for h in semantic]
			rankings = [ranking_sem]
			if use_hybrid:
				kw = hy.memento_keyword_hits(query, collection, limit=len(semantic) or limit * 4)
				missing = [pid for pid, _ in kw if pid not in candidates]
				if missing:
					q = np.asarray(vector, dtype=float)
					qn = float(np.linalg.norm(q)) or 1.0
					for rec in self.client.retrieve(collection_name=collection, ids=missing, with_payload=True, with_vectors=True):
						pl = rec.payload or {}
						# El rescate por keyword es preciso (IDF sobre el memento): un hit directo
						# debe alcanzar su engrama aunque sea miembro de un hub (D14);
						# `hubbed` solo excluye en la pata semantica (los miembros entierran hubs).
						rescue_exclusions = [e for e in structural_exclusions if getattr(e, "key", "") != "hubbed"]
						if self._excluded_by(pl, rescue_exclusions) or (not deep_recall and float(pl.get("reinforcement_score", 1.0) or 0.0) < 0.2):
							continue
						vec: Any = rec.vector if not isinstance(rec.vector, dict) else next(iter(rec.vector.values()), None)
						v = np.asarray(vec, dtype=float) if vec is not None else None
						score = float(v @ q / ((float(np.linalg.norm(v)) or 1.0) * qn)) if v is not None else 0.0
						candidates[str(rec.id)] = models.ScoredPoint(id=rec.id, version=0, score=score, payload=pl, vector=vec)
				rankings.append([pid for pid, _ in kw if pid in candidates])
			if use_hub_index:
				hub_kw = self._hub_keyword_hits(query, collection, limit=len(semantic) or limit * 4)
				missing_hubs = [pid for pid, _ in hub_kw if pid not in candidates]
				if missing_hubs:
					q = np.asarray(vector, dtype=float)
					qn = float(np.linalg.norm(q)) or 1.0
					for rec in self.client.retrieve(collection_name=collection, ids=missing_hubs, with_payload=True, with_vectors=use_mmr):
						pl = rec.payload or {}
						if self._excluded_by(pl, structural_exclusions):
							continue
						if not deep_recall and float(pl.get("reinforcement_score", 1.0) or 0.0) < 0.2:
							continue
						vec = rec.vector if not isinstance(rec.vector, dict) else next(iter(rec.vector.values()), None)
						score = 0.0
						if vec is not None:
							v = np.asarray(vec, dtype=float)
							score = float(v @ q / ((float(np.linalg.norm(v)) or 1.0) * qn))
						candidates[str(rec.id)] = models.ScoredPoint(id=rec.id, version=0, score=score, payload=pl, vector=vec)
				rankings.append([pid for pid, _ in hub_kw if pid in candidates])
			fused = [(pid, sc) for pid, sc in hy.rrf_scores(rankings) if pid in candidates]
			if bool(getattr(self.cfg, "SW_HUB_BOOST_ENABLED", False)):
				fused = self._boost_hubs(query, fused, candidates)
			ordered = [candidates[pid] for pid, _ in fused]
			if use_mmr:
				lam = float(getattr(self.cfg, "MEMORY_RECALL_MMR_LAMBDA", 0.7))
				ordered = hy.mmr_select(vector, ordered, [h.vector for h in ordered], limit, lam=lam, relevance=[sc for _, sc in fused])
			else:
				ordered = ordered[:limit]
			for h in ordered:
				h.vector = None  # no arrastrar vectores fuera del recall
			return ordered
		except Exception as e:
			logger.warning(f"[RECALL] rerank híbrido/MMR falló, uso el top semántico: {e}")
			for h in semantic:
				h.vector = None
			return semantic[:limit]

	def _hub_keyword_hits(self, query: str, collection: str, limit: int = 50) -> List[Tuple[str, float]]:
		"""Ranking keyword de hubs (título + anclas) con IDF sobre el corpus escaneado.

		Read-only y acotado a `MEMORY_HUB_KEYWORD_MAX_HUBS`. Los hubs viejos sin
		`hub_terms` caen a su `content`, así que siguen siendo recuperables sin
		migrarlos (D-11). Cualquier fallo devuelve [] y no rompe el recall.

		MEM-011: las PARTES (`hub_role=part`) quedan fuera del corpus. Solo la raíz
		entra en el primario (D-SH-01/I-08); además, contarlas inflaba el IDF de la
		pata keyword al triplicar los documentos con los mismos términos.
		"""
		if not bool(getattr(self.cfg, "SW_HUB_KEYWORD_ENABLED", False)):
			return []
		try:
			from qdrant_client.http import models as qm

			from red_pill.memento import hub_terms
			from red_pill.memento.hybrid import salient_terms

			query_terms: List[str] = []
			seen_terms: set = set()
			policy = hub_terms.load_policy()
			for term in list(salient_terms(query, max_terms=8)) + hub_terms.tokenize(query):
				low = term.lower()
				if low in seen_terms or hub_terms.is_stopword(term, policy):
					continue
				if len(term) < int(policy.get("min_term_chars", 4)) and not hub_terms.is_anchor(term):
					continue
				seen_terms.add(low)
				query_terms.append(term)
			if not query_terms:
				return []
			max_hubs = max(1, int(getattr(self.cfg, "MEMORY_HUB_KEYWORD_MAX_HUBS", 500) or 500))
			docs: List[Tuple[str, str, set, str]] = []
			offset = None
			while len(docs) < max_hubs:
				batch, offset = self.client.scroll(
					collection,
					scroll_filter=qm.Filter(
						should=[
							qm.FieldCondition(key="node_type", match=qm.MatchValue(value="synthesis_hub")),
							qm.FieldCondition(key="lazarus_phase", match=qm.MatchValue(value="synthesis_hub")),
						],
						# MEM-011: una parte no es una raíz y no compite en el primario.
						must_not=[qm.FieldCondition(key="hub_role", match=qm.MatchValue(value="part"))],
					),
					limit=min(256, max_hubs - len(docs)),
					offset=offset,
					with_payload=True,
					with_vectors=False,
				)
				for point in batch:
					payload = point.payload or {}
					text = hub_terms.hub_search_text(payload).lower()
					terms = {str(t).lower() for t in (payload.get("hub_terms") or [])}
					docs.append((str(point.id), text, terms, str(payload.get("hub_title") or "").lower()))
				if offset is None:
					break
			if not docs:
				return []
			doc_freq: Dict[str, int] = {}
			for term in query_terms:
				low = term.lower()
				doc_freq[low] = sum(1 for _pid, text, terms, _title in docs if low in terms or low in text)
			scored: List[Tuple[str, float]] = []
			for pid, text, terms, title in docs:
				score = 0.0
				for term in query_terms:
					low = term.lower()
					if low in terms:
						weight = 1.5
					elif low in title:
						weight = 1.2
					elif low in text:
						weight = 0.8
					else:
						continue
					idf = hub_terms.term_idf(len(docs), doc_freq.get(low, 0))
					score += idf * weight * (1.5 if hub_terms.is_anchor(term) else 1.0)
				if score > 0:
					scored.append((pid, score))
			scored.sort(key=lambda item: (-item[1], item[0]))
			return scored[:limit]
		except Exception as e:
			logger.warning(f"[HUB-KW] ranking keyword de hubs falló: {e}")
			return []

	def _boost_hubs(self, query: str, fused: List[Tuple[str, float]], candidates: Dict[str, Any]) -> List[Tuple[str, float]]:
		"""Reordena hubs YA presentes en el top semántico por solape de anclas.

		Nunca inventa candidatos ni mete un hub ausente: solo sube (hasta +0.20)
		a los hubs del top-N cuyo `hub_title`/`hub_terms` solapan la consulta.
		Flag `SW_HUB_BOOST_ENABLED` (default OFF).
		"""
		try:
			from red_pill.memento import hub_terms
			from red_pill.memento.hybrid import salient_terms

			terms = [t.lower() for t in salient_terms(query, max_terms=8)]
			if not terms:
				return fused
			top_n = 5
			top_ids = {pid for pid, _ in fused[:top_n]}
			boosted: List[Tuple[str, float]] = []
			for pid, score in fused:
				hit = candidates.get(pid)
				payload = getattr(hit, "payload", {}) or {}
				is_hub = payload.get("node_type") == "synthesis_hub" or payload.get("lazarus_phase") == "synthesis_hub"
				if pid in top_ids and is_hub:
					text = hub_terms.hub_search_text(payload).lower()
					overlap = sum(1 for term in terms if term in text)
					if overlap:
						score += 0.05 * min(4, overlap)
				boosted.append((pid, score))
			boosted.sort(key=lambda item: (-item[1], item[0]))
			return boosted
		except Exception as e:
			logger.warning(f"[HUB-BOOST] no aplicado: {e}")
			return fused

	def _route_by_leaf(self, collection: str, vector: List[float], limit: int = 60) -> List[Any]:
		"""Enruta por hoja: busca en todo el espacio y agrega cada hoja a su raíz.

		Devuelve los **hubs** (raíces) con `score` = mejor similitud de sus hojas,
		y un campo efímero `_entry_leaf` (id + `source_lines`) para que el llamante
		pueda abrir la evidencia. Las hojas no se devuelven: solo enrutan.

		Sin hubs vivos (o sin `hub_id` en las hojas) devuelve `[]` y el llamante
		cae al camino de siempre (reversible).
		"""
		try:
			points = self.client.query_points(collection_name=collection, query=vector, limit=limit, with_payload=True, with_vectors=False).points
		except Exception as e:
			logger.warning(f"[LEAF-ROUTING] consulta fallida: {e}")
			return []
		live = self._live_hub_ids(collection)
		if not live:
			return []
		live_set = set(live)
		best: Dict[str, Dict[str, Any]] = {}
		for point in points:
			payload = point.payload or {}
			if payload.get("node_type") == "synthesis_hub" or payload.get("lazarus_phase") == "synthesis_hub":
				root = str(point.id)
				if root not in live_set:
					continue
				if root not in best or point.score > best[root]["score"]:
					best[root] = {"score": float(point.score), "payload": payload, "leaf": None}
				continue
			root = str(payload.get("hub_id") or "")
			if not root or root not in live_set:
				continue
			if root not in best or point.score > best[root]["score"]:
				best[root] = {
					"score": float(point.score),
					"payload": None,
					"leaf": {"id": str(point.id), "source_lines": payload.get("source_lines")},
				}
		if not best:
			return []
		ordered = sorted(best.items(), key=lambda kv: -kv[1]["score"])[:limit]
		try:
			hub_points = self.client.retrieve(collection_name=collection, ids=[rid for rid, _ in ordered], with_payload=True, with_vectors=False)
		except Exception as e:
			logger.warning(f"[LEAF-ROUTING] no se pudieron leer las raíces: {e}")
			return []
		by_id = {str(p.id): p for p in hub_points}
		out: List[Any] = []
		for rid, info in ordered:
			hub = by_id.get(rid)
			if hub is None:
				continue
			payload = dict(hub.payload or {})
			if info.get("leaf"):
				payload["_entry_leaf"] = info["leaf"]
			out.append(models.ScoredPoint(id=hub.id, version=0, score=info["score"], payload=payload, vector=None))
		return out

	@staticmethod
	def _excluded_by(payload: Dict[str, Any], exclusions: List[Any]) -> bool:
		"""¿El payload cae en alguna exclusión estructural?

		Soporta `MatchValue` y `MatchAny`. Antes solo miraba `cond.match.value`, así
		que una exclusión `MatchAny` (la de miembros por `hub_id`, la más caliente)
		lanzaba `AttributeError`, se saltaba en silencio y NO excluía nada: el rescate
		por palabras clave podía devolver miembros ya agrupados (auditoría MEM-011,
		DG-06/AC-04).
		"""
		for cond in exclusions:
			match = getattr(cond, "match", None)
			if match is None:
				continue
			values = getattr(match, "any", None)
			if values is not None:
				if payload.get(cond.key) in values:
					return True
				continue
			if payload.get(cond.key) == getattr(match, "value", None):
				return True
		return False

	def dream(self, collection: str, limit: int = 10) -> Dict[str, Any]:
		# PERF-01: Prevent O(N) sequential vector search blowup (Sound of Silence formatting)
		max_dreams = getattr(self.cfg, "MAX_DREAM_QUERIES", 10)
		if limit > max_dreams:
			logger.warning(f"Capping dream limit {limit} to MAX_DREAM_QUERIES ({max_dreams})")
			limit = max_dreams

		logger.info(f"Oneiromancy: Dream sequence for '{collection}'...")
		try:
			response = self.client.scroll(
				collection_name=collection,
				scroll_filter=models.Filter(
					must_not=[
						models.FieldCondition(key="immune", match=models.MatchValue(value=True)),
						models.FieldCondition(key="lazarus_phase", match=models.MatchValue(value="raw_parent")),
					]
				),
				limit=limit,
				with_payload=True,
				with_vectors=True,
			)
		except Exception as e:
			return {"status": "error", "message": str(e)}

		points, _ = response
		if not points:
			return {"status": "empty", "message": "No non-immune memories."}

		synapses_created = 0
		for p in points:
			if not p.payload or p.vector is None:
				continue
			try:
				from typing import cast

				results = self.client.query_points(
					collection_name=collection,
					query=cast(list[float], list(p.vector)) if p.vector is not None else [0.0],
					limit=5,
					with_payload=True,
					query_filter=models.Filter(
						must_not=[
							models.HasIdCondition(has_id=[p.id]),
							models.FieldCondition(key="lazarus_phase", match=models.MatchValue(value="raw_parent")),
						]
					),
				).points
			except Exception:
				continue

			for hit in results:
				if hit.score > 0.85:
					assocs = p.payload.get("associations", [])
					hit_id_str = str(hit.id)
					existing_ids = {a.id for a in normalize_associations(assocs)}
					if hit_id_str not in existing_ids:
						assocs.append(hit_id_str)
						if len(assocs) > self.cfg.MAX_AXONS:
							assocs = self._symmetric_axons_eviction(collection, assocs)
						try:
							self.client.set_payload(collection_name=collection, payload={"associations": assocs}, points=[p.id])
							synapses_created += 1
						except Exception as e:
							logger.debug(f"Dream association update failed: {e}")

		return {"status": "ok", "synapses": synapses_created}

	def _symmetric_axons_eviction(self, collection: str, assocs: List[Any]) -> List[Any]:
		"""
		ARCH-002: Hub-Aware Synaptic Pruning (Symmetric Eviction).
		Prevents the "Hub Problem" encountered in dense graph datasets by evaluating
		the absolute significance (reinforcement * importance) of the target node,
		instead of relying solely on edge age.
		"""
		import math

		if len(assocs) <= self.cfg.MAX_AXONS:
			return assocs

		try:
			# P5: resolve target significance in each axon's OWN collection — scoring a
			# cross axon against the local collection would misread it as a dead link
			# (0.1) and evict the bridges first.
			ids_by_collection: Dict[str, List[str]] = {}
			for axon in normalize_associations(assocs):
				target_col = axon.target_collection or collection
				ids_by_collection.setdefault(target_col, []).append(axon.id)

			hub_scores = {}
			for target_col, ids in ids_by_collection.items():
				try:
					records = self.client.retrieve(collection_name=target_col, ids=ids, with_payload=["importance", "reinforcement_score"])
				except Exception:
					continue
				for r in records:
					payload = r.payload or {}
					imp = max(0.1, float(payload.get("importance", 1.0)))
					reinf = max(0.1, float(payload.get("reinforcement_score", 1.0)))
					hub_scores[str(r.id)] = imp * reinf

			eviction_scores = {}
			for i, assoc in enumerate(assocs):
				a_id = assoc["id"] if isinstance(assoc, dict) else str(assoc)
				h_score = hub_scores.get(a_id, 0.1)  # 0.1 for missing nodes (dead links)
				# Age penalty: older items (lower index) get a tiny log penalty
				e_score = h_score * math.log(i + 2)
				eviction_scores[a_id] = e_score

			num_to_evict = len(assocs) - self.cfg.MAX_AXONS
			sorted_by_weakness = sorted(assocs, key=lambda x: eviction_scores[x["id"] if isinstance(x, dict) else str(x)])
			victim_ids = {v["id"] if isinstance(v, dict) else str(v) for v in sorted_by_weakness[:num_to_evict]}

			return [a for a in assocs if (a["id"] if isinstance(a, dict) else str(a)) not in victim_ids]

		except Exception as e:
			logger.warning(f"Symmetric eviction failed, falling back to chronological FIFO: {e}")
			return assocs[-self.cfg.MAX_AXONS :]

	def _calculate_decay(self, current_score: float, rate: float) -> float:
		if self.cfg.DECAY_STRATEGY.lower() == "exponential":
			new_score = current_score * (1.0 - rate)
			if round(new_score, 2) >= round(current_score, 2) and current_score > 0:
				new_score = current_score - 0.01
		else:
			new_score = current_score - rate
		return float(round(max(new_score, 0.0), 2))

	def _calculate_lazy_decay(self, payload: Dict[str, Any], collection: str) -> float:
		if payload.get("immune"):
			return float(payload.get("reinforcement_score", self.cfg.IMMUNITY_THRESHOLD))

		# Pluggable Engine Logic
		engine_type = self.cfg.MEMORY_ENGINES.get(collection.strip(), "fsrs_real")
		engine = get_memory_engine(engine_type)

		# We use the engine to calculate what the decay *would be* right now
		decay_updates = engine.calculate_lazy_decay(payload, current_time=time.time())

		if decay_updates.get("_delete"):
			return 0.0

		if "reinforcement_score" in decay_updates:
			return float(decay_updates["reinforcement_score"])

		return float(payload.get("reinforcement_score", 1.0))

	def apply_erosion(self, collection: str, rate: Optional[float] = None) -> None:
		self.metabolism.apply_erosion(collection, rate)

	def count_erosion_candidates(self, collection: str, rate: Optional[float] = None) -> dict:
		"""Recuento en seco de la erosión manual (RFC-OLV-001)."""
		return self.metabolism.count_erosion_candidates(collection, rate)

	def sanitize(self, collection: str, dry_run: bool = False, strict: bool = True) -> Dict[str, Any]:
		"""Sanitizes a collection: removes duplicates, heals schemas, and refracts oversized legacy engrams."""
		offset = None
		seen_content: Dict[str, str] = {}
		duplicates: List[Any] = []
		migrated_count = 0
		refracted_count = 0
		match_count = 0
		while True:
			match_count += 1
			if match_count > 1000:  # Safety break
				break
			try:
				response = self.client.scroll(collection_name=collection, limit=100, offset=offset, with_payload=True, with_vectors=False)
			except Exception as e:
				logger.error(f"Sanitize scroll failed: {_mask_pii_exception(e)}")
				break
			update_operations = []
			for hit in response[0]:
				if hit.payload is None:
					continue
				content = str(hit.payload.get("content", ""))
				content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
				if content_hash in seen_content:
					duplicates.append(str(hit.id))
					continue
				seen_content[content_hash] = str(hit.id)

				# Guard estructural (incidente 2026-09-14): la refracción legacy y
				# la re-fragmentación de oversized NO deben tocar el ecosistema del
				# sueño (raw_parent/sequence_chunk/synthesis_hub/texture_shadow y
				# fragmentos) — esas son material estructural excluido del recall.
				# Antes, sanitize refractaba TODO: los nodos crudos generados por la
				# refracción entraban al recall como ruido y el count crecía (1→N).
				# El dedup (arriba) SÍ aplica a todo; la refracción, solo a 'normal'.
				lazarus = hit.payload.get("lazarus_phase")
				if hit.payload.get("_is_fragment") or lazarus in ("raw_parent", "sequence_chunk", "synthesis_hub", "texture_shadow"):
					continue

				# v6.1: Biological Refraction (Refract legacy monolithic Prompts/Responses)
				if content.startswith("USER: "):
					import re

					# Catch polymorphic responses from Swarm Agents even if newlines were stripped
					match = re.search(r"\b(ASSISTANT|TOOL|ORCHESTRATOR|MINION|SMITH|KEYMAKER|COMPRESSOR):\s(.*)", content, flags=re.DOTALL)
					if match:
						role = match.group(1)
						refracted_count += 1
						if not dry_run:
							try:
								importance = float(hit.payload.get("reinforcement_score", 1.0))
								color = hit.payload.get("color", self.cfg.DEFAULT_COLOR)
								emotion = hit.payload.get("emotion", self.cfg.DEFAULT_EMOTION)
								intensity = float(hit.payload.get("intensity", 1.0))
								immune = bool(hit.payload.get("immune", False))

								self.client.delete(collection_name=collection, points_selector=models.PointIdsList(points=[hit.id]))

								p_text = content[: match.start()].replace("USER: ", "", 1).strip()
								r_text = match.group(2).strip()

								prev_id = None
								if p_text:
									prev_id = self.add_memory(
										collection,
										f"Operator Prompt: {p_text}",
										importance,
										color=color,
										emotion=emotion,
										intensity=intensity,
										force_immune=immune,
									)
								if r_text:
									node_prefix = "AI" if role == "ASSISTANT" else role.capitalize()
									r_id = self.add_memory(
										collection,
										f"{node_prefix} Response Node: {r_text}",
										importance,
										color=color,
										emotion=emotion,
										intensity=intensity,
										force_immune=immune,
									)
									if prev_id and r_id:
										self.client.set_payload(collection_name=collection, payload={"associations": [prev_id]}, points=[r_id])

								logger.info(f"Refracted polymorphic legacy engram ({role}): {str(hit.id)[:8]}...")
							except Exception as e:
								logger.error(f"Biological Refraction failed for {hit.id}: {e}")
						continue

				# v5.6.3: Fragmentation Guard (Refract oversized legacy engrams)
				# If an engram exceeds the current high-purity limits (e.g. leftovers from v5.6.2),
				# we delete and re-add it to trigger the synaptic_split logic.
				# Incidente 2026-09-14: la re-fragmentación degrada los 'normal' legítimos
				# de memoria de trabajo (los convierte en _is_fragment, excluidos del recall).
				# Solo aplica a legacy políglota (USER:/ASSISTANT:), nunca a curados largos.
				if len(content) > self.cfg.CHUNK_THRESHOLD and (content.startswith("USER: ") or content.startswith("ASSISTANT: ")):
					refracted_count += 1
					if not dry_run:
						try:
							# Extract core metadata for re-entry
							importance = float(hit.payload.get("reinforcement_score", 1.0))
							color = hit.payload.get("color", self.cfg.DEFAULT_COLOR)
							emotion = hit.payload.get("emotion", self.cfg.DEFAULT_EMOTION)
							intensity = float(hit.payload.get("intensity", 1.0))
							immune = bool(hit.payload.get("immune", False))

							# Delete original
							self.client.delete(collection_name=collection, points_selector=models.PointIdsList(points=[hit.id]))

							# Re-add (will trigger chunking automatically)
							self.add_memory(
								collection=collection,
								text=content,
								importance=importance,
								color=color,
								emotion=emotion,
								intensity=intensity,
								force_immune=immune,
							)
							logger.info(f"Refracted oversized legacy engram: {str(hit.id)[:8]}...")
						except Exception as e:
							logger.error(f"Fragmentation Guard failed for {hit.id}: {e}")
					continue

				update_payload = self._parse_payload(hit.payload, strict=strict)
				needs_migration = update_payload != hit.payload

				if needs_migration:
					migrated_count += 1
					if not dry_run:
						update_operations.append(models.SetPayloadOperation(set_payload=models.SetPayload(payload=update_payload, points=[hit.id])))
			if update_operations and not dry_run:
				try:
					self.client.batch_update_points(collection_name=collection, update_operations=update_operations)
				except Exception as e:
					logger.error(f"Sanitize migration failed: {_mask_pii_exception(e)}")
			offset = response[1]
			if offset is None:
				break
		if duplicates and not dry_run:
			try:
				self.client.delete(collection_name=collection, points_selector=models.PointIdsList(points=duplicates))
			except Exception as e:
				logger.error(f"Sanitize duplicate deletion failed: {_mask_pii_exception(e)}")
		return {
			"collection": collection,
			"duplicates_found": len(duplicates),
			"migrated_records": migrated_count,
			"refracted_records": refracted_count,
			"dry_run": dry_run,
		}

	def get_stats(self, collection: str) -> Dict[str, Any]:
		try:
			info = self.client.get_collection(collection_name=collection)
			return {
				"status": getattr(info, "status", "unknown"),
				"points_count": getattr(info, "points_count", 0),
				"segments_count": getattr(info, "segments_count", 0),
			}
		except Exception as e:
			logger.error(f"Failed to get collection stats: {_mask_pii_exception(e)}")
			return {"status": "error", "error": str(e), "points_count": 0, "segments_count": 0}

	def purge_identity(self) -> None:
		"""
		PRIV-GDPR: Art. 17 Right to be Forgotten.
		Drops all local collections from Qdrant and wipes the local ~/.agent/ context
		as well as standard XDG configuration, data, state, and cache directories.
		"""
		logger.warning("Initiating GDPR Article 17 Purge (Right to be Forgotten).")

		# 1. Drop Qdrant Collections
		from red_pill.config import METABOLISM_AUTO_COLLECTIONS

		for coll in METABOLISM_AUTO_COLLECTIONS:
			try:
				if self.client.collection_exists(coll):
					self.client.delete_collection(collection_name=coll)
					logger.info(f"Dropped collection: {coll}")
			except Exception as e:
				logger.error(f"Failed to drop collection {coll}: {e}")

		# 2. Wipe agéntico and XDG paths
		import shutil

		from red_pill.core.paths import (
			get_agent_dir,
			get_config_dir,
			get_daemon_dir,
			get_daemon_persistent_dir,
			get_data_dir,
			get_log_dir,
			get_state_dir,
		)

		paths_to_wipe = [
			get_agent_dir(),
			get_config_dir(),
			get_data_dir(),
			get_state_dir(),
			get_log_dir(),
			get_daemon_dir(),
			get_daemon_persistent_dir(),
		]

		for path in paths_to_wipe:
			if path.exists():
				try:
					if path.is_dir():
						shutil.rmtree(path)
					else:
						path.unlink()
					logger.info(f"Wiped path: {path}")
				except Exception as e:
					logger.error(f"Failed to wipe {path}: {e}")

		# 3. Wipe generic metabolism state file
		from red_pill.core.paths import get_metabolism_flag_path

		metabolism_file = str(get_metabolism_flag_path())
		if os.path.exists(metabolism_file):
			try:
				os.remove(metabolism_file)
			except Exception as e:
				logger.error(f"Failed to wipe {metabolism_file}: {e}")

		logger.warning("Identity purge complete.")

	def create_bunker_snapshot(self, collections: Optional[List[str]] = None) -> Dict[str, str]:
		"""
		Creates a full backup snapshot of the specified collections.
		If collections is None, uses all METABOLISM_AUTO_COLLECTIONS.
		Returns a dict mapping collection names to snapshot names.
		"""
		if collections is None:
			collections = self.cfg.METABOLISM_AUTO_COLLECTIONS

		snapshots_created = {}
		for coll in collections:
			coll = coll.strip()
			if not self.client.collection_exists(coll):
				logger.warning(f"Cannot create snapshot for non-existent collection: {coll}")
				continue
			try:
				logger.info(f"Creating snapshot for collection: {coll}...")
				snapshot_desc = self.client.create_snapshot(collection_name=coll)
				# snapshot_desc is a SnapshotDescription object with 'name', 'creation_time', 'size'
				if snapshot_desc:  # Add truthiness check
					snapshots_created[coll] = snapshot_desc.name
					logger.info(f"Snapshot created successfully: {snapshot_desc.name}")
				else:
					logger.error(f"Snapshot creation returned an empty descriptor for {coll}")
					snapshots_created[coll] = "ERROR: Empty snapshot descriptor"
			except Exception as e:
				logger.error(f"Failed to create snapshot for {coll}: {_mask_pii_exception(e)}")
				snapshots_created[coll] = f"ERROR: {str(e)}"

		return snapshots_created

	def inject_signal(
		self,
		name: str,
		intensity: float,
		signal_type: str,
		source: str,
		muted: bool = False,
		originator: Optional[str] = None,
		criticality: str = "WARNING",
		message: Optional[str] = None,
		diagnosis: Optional[str] = None,
		restore_first_seen_at: Optional[str] = None,
		restore_acked_at: Optional[str] = None,
		restore_acked_intensity: Optional[float] = None,
		meta: Optional[Dict[str, Any]] = None,
		reset_age_on_new_diagnosis: bool = False,
	) -> None:
		"""
		Injects a biological/somatic signal into the immune dashboard.
		If muted=True, the signal is written to the MinionInbox (SQLite) instead of Qdrant (Zero Context Bloat).

		`diagnosis` es la huella ESTABLE del problema (p. ej. los ids de los jobs que
		sostienen el dolor, AD-108): si cambia, se re-arma el acuse. El `message`
		no sirve para eso — lleva edades y rutas que cambian solas.

		`reset_age_on_new_diagnosis`: si la huella cambia, el reloj vuelve a cero
		(el fallo es NUEVO, no hereda la gravedad del anterior). `meta`: campos
		extra del payload (unidad, `error_fp`, `nights`…), sin pisar los canónicos.
		"""
		try:
			from red_pill.core.inbox import MinionInbox

			if muted:
				inbox = MinionInbox()
				inbox.drop_report(
					event_id=f"signal_{name}",
					source=source,
					status=signal_type,
					content=message or f"Muted Signal: {name} (Intensity: {intensity})",
					originator=originator,
				)
				logger.info(f"Injected muted signal '{name}' to SQLite MinionInbox")
				return

			import hashlib
			import uuid
			from datetime import datetime, timezone

			from qdrant_client.http import models

			from red_pill.metabolism.signal_profiles import ACK_FREEZE, ACK_NONE, ACK_SILENCE, compute_intensity, load_catalog

			sig_hash = hashlib.sha256(name.encode("utf-8")).hexdigest()
			point_id = str(uuid.UUID(sig_hash[:32]))

			# Estado previo del punto: la edad manda (AD-108), no el número de ticks.
			previous: dict = {}
			try:
				existing = self.client.retrieve(collection_name="signal_memories", ids=[point_id])
				if existing:
					previous = dict(existing[0].payload or {})
			except Exception:
				previous = {}

			now = datetime.now(timezone.utc)
			diagnosis_hash = hashlib.sha256(diagnosis.encode("utf-8")).hexdigest() if diagnosis else None
			# Un diagnóstico NUEVO no hereda la edad del anterior: si el error
			# cambió, el reloj vuelve a cero (D-03, 1-dic).
			fp_changed = bool(
				reset_age_on_new_diagnosis and diagnosis_hash and previous.get("diagnosis_hash") and diagnosis_hash != previous.get("diagnosis_hash")
			)
			# `restore_*`: una señal que vuelve dentro de la ventana de gracia
			# (RFC-OBS-005 §4.4) recupera su edad y su acuse; sin esto, evaporar y
			# reinyectar la reinicia el reloj y borra lo que el Operador ya vio.
			first_seen_iso = (
				now.isoformat()
				if fp_changed
				else previous.get("first_seen_at") or previous.get("created_at") or restore_first_seen_at or now.isoformat()
			)
			try:
				first_seen_ts = datetime.fromisoformat(str(first_seen_iso).replace("Z", "+00:00")).timestamp()
			except ValueError:
				first_seen_ts = now.timestamp()
			age_hours = max(0.0, (now.timestamp() - first_seen_ts) / 3600.0)

			acked_at = previous.get("acked_at") or restore_acked_at
			# Diagnóstico nuevo ⇒ se re-arma el acuse: lo reconocido era el ruido anterior.
			if acked_at and diagnosis_hash and previous.get("diagnosis_hash") and diagnosis_hash != previous.get("diagnosis_hash"):
				acked_at = None

			signal_class = previous.get("signal_class")
			stage = previous.get("stage") or "info"
			ack_mode = None
			if signal_type == "pain":
				catalog = load_catalog()
				profile, overrides = catalog.profile_for(name)
				if overrides.get("cliff_hours") not in (None, "", 0):
					from dataclasses import replace

					profile = replace(profile, cliff_hours=float(overrides["cliff_hours"]))
				base = float(intensity) if intensity is not None else profile.base
				intensity, stage = compute_intensity(profile, base, age_hours)
				signal_class = profile.name
				ack_mode = profile.ack_mode
				if acked_at:
					if profile.ack_mode == ACK_FREEZE:
						# Sin acantilado: el acuse para el reloj.
						frozen = previous.get("acked_intensity")
						if frozen is not None:
							intensity = min(float(frozen), profile.ceiling)
							stage = catalog.stage_for(intensity)
					elif profile.ack_mode == ACK_SILENCE:
						# Con acantilado solo silencia: la edad sigue corriendo.
						pass
			else:
				from red_pill.metabolism.signal_profiles import stage_for

				stage = stage_for(float(intensity))

			acknowledged = bool(acked_at) and ack_mode != ACK_NONE
			payload = {
				"name": name,
				"content": message or f"[{signal_type.upper()}] {name}",
				"signal_type": signal_type,
				"signal_source": source,
				"intensity": intensity,
				"stage": stage,
				"criticality": criticality,
				"created_at": first_seen_iso,
				"updated_at": now.isoformat(),
				"first_seen_at": first_seen_iso,
				"age_hours": round(age_hours, 2),
				"originator": originator or "Legacy (Pre-Audit)",
			}
			if meta:
				# Campos declarativos del emisor (unidad, error_fp, nights…). Los
				# canónicos del payload no se pisan: `intensity`/`stage` mandan.
				for _k, _v in meta.items():
					payload.setdefault(_k, _v)
			if signal_class:
				payload["signal_class"] = signal_class
			if diagnosis_hash:
				payload["diagnosis_hash"] = diagnosis_hash
			if acked_at:
				payload["acked_at"] = acked_at
				payload["acknowledged"] = acknowledged
				if ack_mode:
					payload["ack_mode"] = ack_mode
				restored_intensity = previous.get("acked_intensity")
				if restored_intensity is None:
					restored_intensity = restore_acked_intensity
				if restored_intensity is not None:
					payload["acked_intensity"] = restored_intensity

			# Zero vector for purely semantic/flag signals
			vector = [0.0] * self.cfg.VECTOR_SIZE

			self.client.upsert(collection_name="signal_memories", points=[models.PointStruct(id=point_id, vector=vector, payload=payload)])
			logger.info(f"Injected signal '{name}' [{stage}] (Intensity: {intensity:.1f}, age {age_hours:.1f}h)")
		except Exception as e:
			logger.error(f"Failed to inject signal '{name}': {e}")

	def ack_signal(self, name: str) -> dict:
		"""Reconoce un dolor activo (AD-108): el Operador lo ha visto.

		`ack_mode: freeze` (clases sin acantilado) para el reloj: la intensidad se
		congela donde estaba. `ack_mode: silence` (con acantilado) solo silencia el
		aviso: la edad sigue corriendo y al cruzar el acantilado vuelve a 10.
		`ack_mode: none` (eventos) no se reconoce: ya ocurrió.
		"""
		import hashlib
		import uuid
		from datetime import datetime, timezone

		from qdrant_client.http import models

		from red_pill.metabolism.signal_profiles import ACK_NONE, load_catalog

		sig_hash = hashlib.sha256(name.encode("utf-8")).hexdigest()
		point_id = str(uuid.UUID(sig_hash[:32]))
		try:
			existing = self.client.retrieve(collection_name="signal_memories", ids=[point_id])
		except Exception as exc:
			return {"status": "error", "name": name, "detail": str(exc)}
		if not existing:
			return {"status": "missing", "name": name}

		profile = load_catalog().class_for(name)
		if profile.ack_mode == ACK_NONE:
			return {"status": "not_ackable", "name": name, "class": profile.name}

		payload = dict(existing[0].payload or {})
		payload["acked_at"] = datetime.now(timezone.utc).isoformat()
		payload["acked_intensity"] = payload.get("intensity")
		payload["acknowledged"] = True
		payload["ack_mode"] = profile.ack_mode
		self.client.upsert(
			collection_name="signal_memories",
			points=[models.PointStruct(id=point_id, vector=[0.0] * self.cfg.VECTOR_SIZE, payload=payload)],
		)
		logger.info(f"Acknowledged signal '{name}' ({profile.ack_mode}, frozen at {payload['acked_intensity']})")
		return {
			"status": "acked",
			"name": name,
			"class": profile.name,
			"ack_mode": profile.ack_mode,
			"frozen_intensity": payload.get("acked_intensity"),
		}

	def has_signal(self, name: str) -> bool:
		"""
		Checks if a specific signal already exists in the cortex (Fast-Fail for Sentinels).
		"""
		try:
			import hashlib
			import uuid

			sig_hash = hashlib.sha256(name.encode("utf-8")).hexdigest()
			point_id = str(uuid.UUID(sig_hash[:32]))
			existing = self.client.retrieve(collection_name="signal_memories", ids=[point_id])
			return bool(existing and len(existing) > 0)
		except Exception:
			return False

	def signals_by_source(self, source: str) -> list[dict]:
		"""Señales activas emitidas por `source` (payload completo).

		La propiedad por emisor es la guarda de la reconciliación (RFC-OBS-005 §4.5):
		sin esto, un barrido por nombre podría tocar el dolor de otro.
		"""
		from qdrant_client.http import models

		try:
			points, _ = self.client.scroll(
				collection_name="signal_memories",
				scroll_filter=models.Filter(must=[models.FieldCondition(key="signal_source", match=models.MatchValue(value=source))]),
				limit=200,
				with_payload=True,
			)
			return [dict(p.payload or {}) for p in points]
		except Exception as exc:
			logger.warning(f"No se pudieron leer las señales de '{source}': {exc}")
			return []

	def evaporate_signals(self, name: Optional[str] = None) -> int:
		"""Evaporates a specific biological signal by name (curing the pain).

		If name is None, clears ALL signals (Neural Reset).
		Devuelve cuántos puntos borró de verdad: un log no prueba un borrado
		(RFC-OBS-005 §8), y la reconciliación aborta si pidió borrar y borró 0.
		"""
		try:
			from qdrant_client.http import models

			if not name:
				# `wait=True`: un delete sin esperar es un «aceptado», no un borrado
				# aplicado; si el proceso muere o Qdrant reinicia (replay de WAL),
				# el dolor resucita con updated_at == created_at (medido 5-dic).
				self.client.delete(
					collection_name="signal_memories",
					points_selector=models.Filter(must_not=[models.HasIdCondition(has_id=[])]),
					wait=True,
				)
				logger.debug("Neural Reset: All signals evaporated.")
				return 1

			import hashlib
			import uuid

			sig_hash = hashlib.sha256(name.encode("utf-8")).hexdigest()
			point_id = str(uuid.UUID(sig_hash[:32]))

			existed = bool(self.client.retrieve(collection_name="signal_memories", ids=[point_id]) or [])
			if not existed:
				return 0
			self.client.delete(collection_name="signal_memories", points_selector=models.PointIdsList(points=[point_id]), wait=True)
			remaining = bool(self.client.retrieve(collection_name="signal_memories", ids=[point_id]) or [])
			if remaining:
				logger.warning(f"Signal '{name}' still present after delete (wait=True); not claiming a cure.")
				return 0
			logger.debug(f"Evaporated signal '{name}'")
			return 1
		except Exception as e:
			logger.warning(f"Failed to evaporate signal '{name}': {e}")
			return 0

	def retrieve_parent_context(self, child_id: str) -> Optional[Dict[str, Any]]:
		"""
		Retrieves the parent engram payload for a given child engram.
		Scans both work_memories and social_memories to locate the child,
		gets its parent_id, and then fetches the parent engram from either collection.
		"""
		collections = ["work_memories", "social_memories"]
		parent_id = None

		# 1. Retrieve the child to find parent_id
		for col in collections:
			try:
				points = self.client.retrieve(collection_name=col, ids=[child_id], with_payload=True, with_vectors=False)
				if points and points[0].payload:
					payload = points[0].payload
					parent_id = payload.get("parent_id")
					if parent_id:
						break
			except Exception as e:
				logger.error(f"Failed to retrieve child {child_id} in {col}: {e}")

		if not parent_id:
			logger.debug(f"Parent ID not found for child {child_id}")
			return None

		# 2. Retrieve the parent engram
		for col in collections:
			try:
				points = self.client.retrieve(collection_name=col, ids=[parent_id], with_payload=True, with_vectors=False)
				if points and points[0].payload:
					return self._parse_payload(points[0].payload, strict=True)
			except Exception as e:
				logger.error(f"Failed to retrieve parent {parent_id} in {col}: {e}")

		return None
