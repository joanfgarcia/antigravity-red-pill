"""Guard de `mark_used` (RFC-RAG-001 §9, S-01).

La tool call no lleva la respuesta del modelo, pero el servidor **puede verla**
por el espejo/interceptor cuando el arnés tiene hook. Para no depender de eso,
la cita viaja en la propia tool call y se valida contra el contenido del
engrama; el oráculo del banco (`scripts/rag_usage_probe.py`) comprueba además
que lo declarado está en la respuesta. Así el guard es autocontenido y el banco
mide la atribución.

Reglas (política fija; los valores viven en config):

- El id debe estar en el conjunto de candidatos que esta sesión ha recuperado
  (`RAG_USED_SCOPE=session_ring`; TTL y tope en config).
- La cita debe aparecer literalmente en el engrama (`strict`; `advisory` solo
  para test/dev).
- Un engrama obsoleto no se refuerza nunca.
- `scope` opcional: el candidato debe coincidir en los campos declarados
  (p. ej. `{"project": "Helios"}`).
- `operator_confirmed` no es un bypass: el handler solo lo honra si el canal de
  identidad tiene rol `operator` (el modelo no puede autoconfirmarse).
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# Estados que nunca se refuerzan. Se normalizan a "obsoleto".
OBSOLETE_STATUSES = frozenset(
	{
		"obsolete",
		"obsoleta",
		"obsoleto",
		"superseded",
		"superseded_by",
		"archived",
		"archivado",
		"invalid",
		"invalido",
		"inválido",
		"descartado",
		"descartada",
		"old",
	}
)
ACTIVE_STATUSES = frozenset({"vigente", "active", "current", "useful", "util", "valid", "valido"})
_EMPTY_PROJECT = "?"
_MAX_CONTENT_CHARS = 8000


def normalize_quote(text: str) -> str:
	"""NFC, casefold y espacios colapsados. No borra acentos: la cita es literal."""
	value = unicodedata.normalize("NFC", str(text or "")).replace("\r\n", "\n").replace("\r", "\n")
	return re.sub(r"\s+", " ", value).strip().casefold()


def normalize_scalar(value: Any) -> str:
	return normalize_quote(str(value))


def _listify(value: Any) -> List[str]:
	if value is None:
		return []
	if isinstance(value, (list, tuple, set)):
		return [str(v) for v in value]
	return [str(value)]


def is_uuid(value: Any) -> bool:
	try:
		uuid.UUID(str(value))
		return True
	except (ValueError, AttributeError, TypeError):
		return False


def _status_of(payload: Mapping[str, Any]) -> str:
	raw = str(payload.get("status") or payload.get("state") or "").strip().lower()
	if raw:
		if raw in OBSOLETE_STATUSES:
			return "obsoleto"
		if raw in ACTIVE_STATUSES:
			return "vigente"
		return raw
	kind = str(payload.get("kind") or "").strip().lower()
	if kind == "old":
		return "obsoleto"
	if kind in ("useful", "util"):
		return "vigente"
	if payload.get("superseded_by") or payload.get("superseded_at") or payload.get("invalid_at"):
		return "obsoleto"
	return "?"


def _project_of(payload: Mapping[str, Any]) -> str:
	for key in ("project", "proyecto", "entity", "workspace", "namespace"):
		value = payload.get(key)
		if value:
			return str(value)
	return _EMPTY_PROJECT


def _seal_of(payload: Mapping[str, Any]) -> str:
	for key in ("seal", "sello", "code", "fixture_id"):
		value = payload.get(key)
		if value:
			return str(value)
	return "?"


@dataclass(frozen=True)
class Candidate:
	"""Un candidato recuperado en esta sesión, con lo mínimo para decidir."""

	id: str
	collection: str
	content: str
	project: str
	status: str
	seal: str
	attrs: Mapping[str, Any] = field(default_factory=dict)

	@classmethod
	def from_payload(cls, point_id: str, collection: str, payload: Mapping[str, Any]) -> "Candidate":
		data = dict(payload or {})
		content = str(data.pop("content", "") or "")[:_MAX_CONTENT_CHARS]
		return cls(
			id=str(point_id),
			collection=str(collection),
			content=content,
			project=_project_of(data),
			status=_status_of(data),
			seal=_seal_of(data),
			attrs=data,
		)


@dataclass(frozen=True)
class Rejection:
	id: str
	reason: str
	detail: str = ""

	def render(self) -> str:
		extra = f" ({self.detail})" if self.detail else ""
		return f"id={self.id} reason={self.reason}{extra}"


@dataclass
class _Batch:
	ids: Tuple[str, ...]
	at: float


class SessionRecallRegistry:
	"""Candidatos vistos por sesión y colección, con TTL y tope de recalls."""

	def __init__(self) -> None:
		self._lock = threading.Lock()
		self._batches: Dict[str, Dict[str, List[_Batch]]] = {}
		self._candidates: Dict[str, Dict[str, Dict[str, Candidate]]] = {}

	def register(
		self,
		session: str,
		collection: str,
		candidates: Sequence[Candidate],
		*,
		ttl_min: int = 30,
		max_recalls: int = 20,
		now: Optional[float] = None,
	) -> None:
		if not candidates:
			return
		stamp = time.time() if now is None else float(now)
		key = str(session or "default")
		coll = str(collection)
		with self._lock:
			by_coll = self._batches.setdefault(key, {})
			batches = by_coll.setdefault(coll, [])
			cands = self._candidates.setdefault(key, {}).setdefault(coll, {})
			for candidate in candidates:
				cands[candidate.id] = candidate
			batches.append(_Batch(tuple(c.id for c in candidates), stamp))
			self._prune_locked(key, coll, ttl_min=ttl_min, max_recalls=max_recalls, now=stamp)

	def candidates(self, session: str, collection: str, *, ttl_min: int = 30, now: Optional[float] = None) -> Dict[str, Candidate]:
		stamp = time.time() if now is None else float(now)
		key = str(session or "default")
		coll = str(collection)
		with self._lock:
			self._prune_locked(key, coll, ttl_min=ttl_min, max_recalls=10_000, now=stamp)
			return dict(self._candidates.get(key, {}).get(coll, {}))

	def clear(self, session: Optional[str] = None) -> None:
		with self._lock:
			if session is None:
				self._batches.clear()
				self._candidates.clear()
			else:
				key = str(session)
				self._batches.pop(key, None)
				self._candidates.pop(key, None)

	def _prune_locked(self, session: str, collection: str, *, ttl_min: int, max_recalls: int, now: float) -> None:
		by_coll = self._batches.get(session)
		if not by_coll:
			return
		batches = by_coll.get(collection) or []
		ttl = max(0.0, float(ttl_min)) * 60.0
		cutoff = now - ttl
		if ttl > 0:
			batches = [batch for batch in batches if batch.at >= cutoff]
		if max_recalls > 0 and len(batches) > max_recalls:
			batches = batches[-max_recalls:]
		by_coll[collection] = batches
		alive: set[str] = set()
		for batch in batches:
			alive.update(batch.ids)
		cands = self._candidates.get(session, {}).get(collection, {})
		for point_id in list(cands):
			if point_id not in alive:
				del cands[point_id]
		if not batches:
			by_coll.pop(collection, None)
			self._candidates.get(session, {}).pop(collection, None)


_REGISTRY = SessionRecallRegistry()


def registry() -> SessionRecallRegistry:
	return _REGISTRY


def reset_registry() -> None:
	_REGISTRY.clear()


def session_key(identity: Optional[Mapping[str, Any]]) -> str:
	"""Clave estable de sesión. Sin identidad: `default` (bench de un agente)."""
	ident = identity or {}
	for key in ("continuity_id", "originator"):
		value = str(ident.get(key) or "").strip()
		if value:
			return f"{key}:{value}"
	return "default"


def session_handle(session: str) -> str:
	return "sh_" + hashlib.sha256(str(session or "default").encode("utf-8")).hexdigest()[:10]


def normalize_evidence(raw: Any) -> Dict[str, str]:
	"""Acepta `{id: quote}` o `[{id, quote}]`; devuelve `{id: quote}`."""
	if isinstance(raw, Mapping):
		return {str(k): str(v) for k, v in raw.items()}
	if isinstance(raw, (list, tuple)):
		out: Dict[str, str] = {}
		for item in raw:
			if not isinstance(item, Mapping):
				continue
			point_id = item.get("id") or item.get("point_id")
			if not point_id:
				continue
			out[str(point_id)] = str(item.get("quote") or item.get("evidence") or item.get("text") or "")
		return out
	return {}


def format_candidates(candidates: Sequence[Candidate], *, limit: int = 12, handle: str = "", show_handle: bool = False) -> List[str]:
	"""Bloque copiable para que un modelo pequeño no tenga que recordar el mapa."""
	if not candidates:
		return ["candidatos: (ninguno)"]
	lines = ["candidatos (solo ids de esta sesión; copia el UUID completo):"]
	if show_handle and handle:
		lines.append(f"session_handle={handle}")
	for candidate in candidates[: max(1, int(limit))]:
		lines.append(f"- {candidate.id} · proyecto={candidate.project} · estado={candidate.status} · sello={candidate.seal}")
	return lines


def _scope_matches(candidate: Candidate, scope: Mapping[str, Any]) -> bool:
	fields = {
		"id": candidate.id,
		"project": candidate.project,
		"proyecto": candidate.project,
		"status": candidate.status,
		"estado": candidate.status,
		"seal": candidate.seal,
		"sello": candidate.seal,
	}
	for key, expected in (scope or {}).items():
		actual = candidate.attrs.get(str(key))
		if actual is None:
			actual = fields.get(str(key).lower())
		if actual is None:
			return False
		values = _listify(actual)
		if not any(normalize_scalar(value) == normalize_scalar(expected) for value in values):
			return False
	return True


class UsedGuard:
	"""Valida una llamada a `mark_used` sin depender del modelo."""

	def __init__(
		self,
		*,
		mode: str = "strict",
		ttl_min: int = 30,
		max_recalls: int = 20,
		registry_impl: Optional[SessionRecallRegistry] = None,
	) -> None:
		self.mode = str(mode or "strict").strip().lower()
		self.ttl_min = int(ttl_min)
		self.max_recalls = int(max_recalls)
		self.registry = registry_impl or _REGISTRY

	def complete_from_answer(
		self,
		answer: str,
		*,
		session: str = "default",
		collection: str = "work_memories",
		scope: Optional[Mapping[str, Any]] = None,
	) -> Dict[str, str]:
		"""Ids citados en la respuesta que el modelo no listó (solo vigentes y en target).

		La cita es el `seal` del candidato (texto literal del engrama). Sin `target`
		no se completa: no se inventa alcance. Los obsoletos y los ajenos quedan
		fuera por estado/scope. Devuelve `{id: cita}` para que el handler los añada
		con evidencia.
		"""
		if not str(answer or "").strip() or not scope:
			return {}
		norm_answer = normalize_quote(answer)
		out: Dict[str, str] = {}
		for candidate in self.registry.candidates(session, collection, ttl_min=self.ttl_min).values():
			if normalize_scalar(candidate.status) != "vigente":
				continue
			if not _scope_matches(candidate, scope):
				continue
			seal = str(candidate.seal or "").strip()
			if not seal or seal == "?":
				continue
			if normalize_quote(seal) in norm_answer:
				out[candidate.id] = seal
		return out

	def validate(
		self,
		*,
		ids: Iterable[Any],
		evidence: Optional[Mapping[str, str]] = None,
		scope: Optional[Mapping[str, Any]] = None,
		session: str = "default",
		collection: str = "work_memories",
	) -> Tuple[List[str], List[Rejection]]:
		allowed: List[str] = []
		rejected: List[Rejection] = []
		seen: set[str] = set()
		known = self.registry.candidates(session, collection, ttl_min=self.ttl_min)
		quotes = dict(evidence or {})
		advisory = self.mode != "strict"
		for raw in ids or []:
			point_id = str(raw)
			if point_id in seen:
				continue
			seen.add(point_id)
			if not is_uuid(point_id):
				rejected.append(Rejection(point_id, "invalid_id"))
				continue
			reasons: List[Rejection] = []
			candidate = known.get(point_id)
			if candidate is None:
				reasons.append(Rejection(point_id, "not_in_session_recall"))
			elif normalize_scalar(candidate.status) == "obsoleto":
				reasons.append(Rejection(point_id, "obsolete"))
			elif scope and not _scope_matches(candidate, scope):
				reasons.append(Rejection(point_id, "out_of_scope"))
			elif self.mode == "strict":
				quote = str(quotes.get(point_id) or "").strip()
				if not quote:
					reasons.append(Rejection(point_id, "no_evidence"))
				elif normalize_quote(quote) not in normalize_quote(candidate.content):
					reasons.append(Rejection(point_id, "evidence_mismatch"))
			if reasons:
				rejected.extend(reasons)
				if not advisory:
					continue
			allowed.append(point_id)
		return allowed, rejected


def guard_mode() -> str:
	import red_pill.config as cfg

	return str(getattr(cfg, "RAG_USED_GUARD", "strict") or "strict").strip().lower()


def scope_ttl_min() -> int:
	import red_pill.config as cfg

	try:
		return max(0, int(getattr(cfg, "RAG_USED_SCOPE_TTL_MIN", 30) or 0))
	except (TypeError, ValueError):
		return 30


def scope_max_recalls() -> int:
	import red_pill.config as cfg

	try:
		return max(1, int(getattr(cfg, "RAG_USED_SCOPE_MAX_RECALLS", 20) or 20))
	except (TypeError, ValueError):
		return 20


def handle_visibility() -> str:
	import red_pill.config as cfg

	return str(getattr(cfg, "RAG_USED_HANDLE_VISIBILITY", "rejection") or "rejection").strip().lower()


def candidate_limit() -> int:
	"""Tope del bloque de candidatos (no del conjunto de la sesión)."""
	import red_pill.config as cfg

	try:
		return max(1, int(getattr(cfg, "RAG_USED_CANDIDATE_LIMIT", 12) or 12))
	except (TypeError, ValueError):
		return 12
