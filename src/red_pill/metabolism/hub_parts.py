"""Planes de partes por polaroid (MEM-011 · F1).

Un **plan** dice, para una sesión, en cuántas partes se divide y qué hojas van en
cada una. Es puro: no escribe nada. La escritura (upsert de la parte y marcado de
sus hojas) es F2 y solo ocurre después de que la parte exista, para no dejar hojas
apuntando a un padre inexistente (invariante I-01).

Regla (contrato MEM-011):
- La unidad es la **polaroid** (unidad renderizada de Memento; la sesión entera si
	no se partió).
- Se fusionan polaroids adyacentes hasta el presupuesto; ninguna se reparte.
- `partes = 1` ⇒ no hay partes: la raíz es el único nodo.
- `engrama → polaroid` por el rango de líneas de `source_lines`; `→ parte` por el
	plan. Sin LLM y sin heurística.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import red_pill.config as cfg
from red_pill.memento.agentic.fragments import work_units
from red_pill.memento.polaroid_pack import (
	oversized_polaroids,
	pack_polaroids,
)

_REF_RE = re.compile(r"#l(\d+)-(\d+)")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PolaroidRange:
	"""Una polaroid: clave estable (rango de mensajes) y rango de líneas."""

	key: str
	lo: Optional[int]
	hi: Optional[int]


@dataclass
class PartPlan:
	"""Una parte planificada: qué polaroids agrupa y qué hojas lleva."""

	index: int
	polaroid_keys: List[str]
	members: List[Tuple[Any, Dict[str, Any]]] = field(default_factory=list)
	chars: int = 0

	@property
	def part_key(self) -> str:
		"""Identidad estable de la parte: primera polaroid que contiene.

		Estable cuando la sesión crece: una polaroid nueva se añade al final, así
		que las partes anteriores conservan su clave (y su id).
		"""
		return self.polaroid_keys[0] if self.polaroid_keys else "index"


def part_point_id(collection: str, session_id: str, part_key: str) -> str:
	"""Id determinista de la parte (uuid5). Cambia con `part_key`, no con el cuerpo."""
	return str(uuid.uuid5(uuid.NAMESPACE_URL, f"hub-part:{collection}:{session_id}:{part_key}"))


def _write_root_pointer(
	memory_manager: Any,
	collection: str,
	session_id: str,
	parts: Sequence["PartPlan"],
	*,
	point_id: Optional[str] = None,
) -> str:
	"""Raíz = índice mecánico de partes (sin LLM, ≤1.000, vector cero).

	2026-12-03: el root free-summary de una sesión partida no cabe en el hard
	(20 ideas/4.973 en `ses_ec840…`). El root no es una idea: es el nodo que
	navega las partes. `content` = título + `Partes: [keys]`; las partes son los
	hubs buscables; el root entra con vector cero (no compite en recall).
	"""
	from qdrant_client.http import models

	from red_pill.metabolism.hub_synthesis import HUB_NODE_TYPE, hub_input_hash, hub_point_id

	keys = [part.part_key for part in parts]
	title = f"Sesión {session_id} — {len(keys)} partes"
	content = f"{title}\nPartes: " + ", ".join(keys[:5]) + (" …" if len(keys) > 5 else "")
	content = content[:1000]
	now = time.time()
	pid = point_id or hub_point_id(collection, session_id)
	part_ids = [part_point_id(collection, session_id, key) for key in keys]
	ihash = hub_input_hash(part_ids)
	payload: Dict[str, Any] = {
		"node_type": HUB_NODE_TYPE,
		"lazarus_phase": HUB_NODE_TYPE,
		"hub_key": f"{collection}:{session_id}",
		"hub_input_hash": ihash,
		"hub_role": "root",
		"hub_pointer": True,
		"hub_depth": 2,
		"session_id": session_id,
		"origin": "memento_hub",
		"hub_title": title,
		"content": content,
		"hub_members_count": len(keys),
		"hub_partitions": keys,
		"hub_partition_count": len(keys),
		"hub_hierarchical": True,
		"hub_input_chars": sum(int(part.chars) for part in parts),
		"hub_migration_blocked": False,
		"hub_migration_blocked_reason": "",
		"hub_members_checked_at": now,
		"hub_snapshot_ts": now,
		"hub_truncated": False,
		"hub_summary_compacted": False,
		"hub_summary_over_budget": False,
		"hub_summary_language_rewritten": False,
		"hub_summary_lang_mismatch": False,
		"hub_title_over_target": False,
		"hub_texture_over_target": False,
		"hub_texture_compacted": False,
		"hub_texture_split": False,
		"hub_texture_split_fallback": False,
		"hub_output_chars": len(content),
		"hub_compaction_calls": 0,
		"hub_summary_compaction_calls": 0,
		"hub_texture_compaction_calls": 0,
		"hub_language_rewrite_calls": 0,
		"hub_compaction_latency_s": 0.0,
		"hub_partial_cache_hits": 0,
		"hub_partial_cache_total": 0,
		"hub_large_path": False,
		"hub_model": "",
		"hub_prompt_file": "",
		"hub_synth_version": 3,
	}
	vector = [0.0] * int(getattr(cfg, "VECTOR_SIZE", 384) or 384)
	memory_manager.client.upsert(
		collection_name=collection,
		points=[models.PointStruct(id=pid, vector=vector, payload=payload)],
		wait=True,
	)
	return "written"


def _blocked_path() -> Path:
	from red_pill.core.paths import get_state_dir

	return Path(get_state_dir()) / "hub_synthesis_blocked.json"


def _load_blocked() -> Dict[str, Any]:
	try:
		data = json.loads(_blocked_path().read_text(encoding="utf-8"))
		return data if isinstance(data, dict) else {}
	except Exception:
		return {}


def _save_blocked(data: Dict[str, Any]) -> None:
	try:
		path = _blocked_path()
		path.parent.mkdir(parents=True, exist_ok=True)
		tmp = path.with_suffix(".tmp")
		tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
		tmp.replace(path)
	except Exception as exc:  # noqa: BLE001 — best-effort, nunca tumba el sueño
		logger.debug(f"[HUBS] no se pudo guardar blocked: {exc}")


def _mark_blocked(collection: str, session_id: str, part_key: Optional[str], reason: str, detail: Optional[Dict[str, Any]] = None) -> None:
	data = _load_blocked()
	key = f"{collection}:{session_id}" + (f":{part_key}" if part_key else "")
	data[key] = {"collection": collection, "session_id": session_id, "part_key": part_key, "reason": reason, "detail": detail or {}, "at": time.time()}
	_save_blocked(data)
	logger.warning(f"[HUBS] BLOCKED {key}: {reason}")


def _is_blocked(collection: str, session_id: str, part_key: Optional[str] = None) -> bool:
	data = _load_blocked()
	if f"{collection}:{session_id}" in data:
		return True
	if part_key is not None and f"{collection}:{session_id}:{part_key}" in data:
		return True
	return False


def _clear_blocked(collection: str, session_id: str, part_key: Optional[str] = None) -> None:
	"""El hub real enterró la causa: el bloqueo determinista deja de aplicar.

	Con `part_key=None` (raíz escrita) se limpian también las partes de la
	sesión: el árbol está completo. Best-effort, nunca tumba la síntesis.
	"""
	try:
		data = _load_blocked()
		if not data:
			return
		root = f"{collection}:{session_id}"
		keys = [root + (f":{part_key}" if part_key else "")]
		removed = False
		for key in list(data):
			if key in keys or (part_key is None and key.startswith(root + ":")):
				data.pop(key, None)
				removed = True
		if removed:
			_save_blocked(data)
	except Exception as exc:  # noqa: BLE001 — best-effort
		logger.debug(f"[HUBS] no se pudo limpiar el bloqueo: {exc}")


def _has_blocked_part(collection: str, session_id: str) -> bool:
	"""True si CUALQUIER parte de la sesión está bloqueada.

	Una parte bloqueada por el global impide cerrar la raíz: reintentar la
	sesión paga la misma síntesis para el mismo veredicto. El bloqueo es
	reversible (fichero de estado), pero mientras viva el inventario la salta.
	"""
	prefix = f"{collection}:{session_id}:"
	return any(key.startswith(prefix) for key in _load_blocked())


def polaroids_for_session(session_id: str, root: Optional[Path] = None) -> List[PolaroidRange]:
	"""Polaroids de la sesión según Memento; lista vacía si no se puede resolver.

	La sesión sin split devuelve **una** polaroid implícita (la sesión entera).
	"""
	session_dir = _session_dir(session_id, root)
	if session_dir is None:
		return []
	units = work_units(session_dir)
	if not units:
		return [PolaroidRange(key="index", lo=None, hi=None)]
	out: List[PolaroidRange] = []
	for unit in units:
		m = _REF_RE.search(unit.ref or "")
		out.append(
			PolaroidRange(
				key=unit.key,
				lo=int(m.group(1)) if m else None,
				hi=int(m.group(2)) if m else None,
			)
		)
	return out


def _session_dir(session_id: str, root: Optional[Path] = None) -> Optional[Path]:
	"""Resuelve el directorio de la sesión vía registry (`entry["dir"]`)."""
	from red_pill.memento import get_memento_root
	from red_pill.memento.registry import MementoRegistry

	base = Path(root) if root is not None else get_memento_root()
	source, _, raw = str(session_id).partition(":")
	if not raw:
		source, raw = "", str(session_id)
	registry = MementoRegistry()
	for candidate_source in ([source] if source else []) + list((registry.state.get("registry") or {}).keys()):
		for key in (raw, f"{candidate_source}:{raw}"):
			entry = registry.sessions_of(candidate_source).get(key)
			if entry and entry.get("dir"):
				path = base / str(entry["dir"])
				if (path / "memento").is_dir():
					return path
	return None


def polaroid_index_of(source_lines: str, polaroids: Sequence[PolaroidRange]) -> Optional[int]:
	"""Índice de la polaroid que contiene un rango de `source_lines`."""
	m = _REF_RE.search(str(source_lines or ""))
	if not m:
		return 0 if len(polaroids) == 1 else None
	lo, hi = int(m.group(1)), int(m.group(2))
	for idx, pol in enumerate(polaroids):
		if pol.lo is None or pol.hi is None:
			continue
		if not (hi < pol.lo or lo > pol.hi):
			return idx
	# Una sola polaroid (la sesión sin split) contiene cualquier rango por definición.
	return 0 if len(polaroids) == 1 else None


def plan_session_parts(
	session_id: str,
	members: Sequence[Tuple[Any, Dict[str, Any]]],
	budget: int,
	root: Optional[Path] = None,
) -> Dict[str, Any]:
	"""Plan de partes de una sesión (puro, sin escrituras).

	Devuelve `{"polaroids": n, "parts": [...], "unmapped": k, "oversized": [...],
	"needs_parts": bool}`. Con `needs_parts=False` la raíz es el único nodo y no
	hay que escribir ninguna parte (caso mayoritario).
	"""
	polaroids = polaroids_for_session(session_id, root)
	if not polaroids:
		return {
			"polaroids": 0,
			"parts": [],
			"unmapped": len(members),
			"oversized": [],
			"needs_parts": False,
		}
	chars: List[int] = [0] * len(polaroids)
	buckets: List[List[Tuple[Any, Dict[str, Any]]]] = [[] for _ in polaroids]
	unmapped = 0
	for point_id, payload in members:
		idx = polaroid_index_of(str((payload or {}).get("source_lines") or ""), polaroids)
		if idx is None:
			unmapped += 1
			continue
		buckets[idx].append((point_id, payload))
		chars[idx] += len(str((payload or {}).get("content") or ""))

	packed = pack_polaroids(chars, budget)
	plans: List[PartPlan] = []
	for index, part in enumerate(packed):
		plan = PartPlan(
			index=index,
			polaroid_keys=[polaroids[i].key for i in range(part.start, part.end + 1)],
			chars=sum(chars[part.start : part.end + 1]),
		)
		for i in range(part.start, part.end + 1):
			plan.members.extend(buckets[i])
		plans.append(plan)
	return {
		"polaroids": len(polaroids),
		"parts": plans,
		"unmapped": unmapped,
		"oversized": oversized_polaroids(chars, budget),
		"needs_parts": len(plans) > 1,
	}


def _half_split_index(members: Sequence[Tuple[Any, Dict[str, Any]]]) -> int:
	"""Frontera de miembros más cercana al 50% del CONTENIDO.

	La unidad es el miembro (engrama/polaroid completo): **nunca se corta un
	texto ni una frase**. Se elige el corte que deja las dos mitades más
	equilibradas en caracteres (no en número de miembros: uno puede ser enorme
	y los demás diminutos). Devuelve siempre ``1 <= i <= n-1``.
	"""
	weights = [len(str((p or {}).get("content") or "")) for _, p in members]
	total = sum(weights)
	if total <= 0:
		return len(members) // 2
	target = total / 2.0
	best_i = len(members) // 2
	best_diff: Optional[float] = None
	left = 0
	for i in range(1, len(members)):
		left += weights[i - 1]
		diff = abs(left - target)
		if best_diff is None or diff < best_diff:
			best_i, best_diff = i, diff
	return best_i


def _split_part(
	memory_manager: Any,
	collection: str,
	session_id: str,
	part: PartPlan,
	synthesizer: Any,
	affect_fn: Any,
	force: bool,
	failure_reasons: Optional[List[Tuple[str, str]]],
	depth: int = 0,
) -> Optional[List[PartPlan]]:
	"""Parte una parte que no cabe en el esquema en dos mitades, recursivamente.

	No es un reintento: el input cambia (mitad del contenido, en frontera de
	miembro — ninguna frase se corta) y cada sub-parte se sintetiza con su
	propia identidad. Si una sola hoja no cabe, devuelve None y el llamante
	bloquea la parte (sin reloj de 7 días).
	"""
	from red_pill.metabolism.distiller import HubBudgetError
	from red_pill.metabolism.hub_synthesis import _synthesize_one

	if depth >= 3 or len(part.members) < 2:
		return None
	mid = _half_split_index(part.members)
	out: List[PartPlan] = []
	for idx, members in enumerate((part.members[:mid], part.members[mid:])):
		if not members:
			continue
		key = f"{part.part_key}~{depth + 1}.{idx + 1}"
		sub = PartPlan(
			index=part.index,
			polaroid_keys=[key],
			members=list(members),
			chars=sum(len(str((p or {}).get("content") or "")) for _, p in members),
		)
		pid = part_point_id(collection, session_id, key)
		try:
			result = _synthesize_one(
				memory_manager,
				collection,
				session_id,
				sub.members,
				synthesizer,
				affect_fn,
				force=force,
				failure_reasons=failure_reasons,
				point_id=pid,
				hub_role="part",
				part_key=key,
			)
		except HubBudgetError:
			result = "summary_over_global"
		if result in ("summary_over_global", "output_truncated"):
			deeper = _split_part(
				memory_manager, collection, session_id, sub, synthesizer, affect_fn, force, failure_reasons, depth + 1
			)
			if deeper is None:
				return None
			out.extend(deeper)
		elif result in ("failed", "waiting"):
			return None
		else:
			out.append(sub)
	_clear_blocked(collection, session_id, part.part_key)
	return out


def synthesize_parts(
	memory_manager: Any,
	collection: str,
	session_id: str,
	members: Sequence[Tuple[Any, Dict[str, Any]]],
	synthesizer: Any,
	affect_fn: Any,
	budget: int,
	force: bool = False,
	failure_reasons: Optional[List[Tuple[str, str]]] = None,
	progress_tag: str = "",
) -> str:
	"""Escribe las partes y luego la raíz (MEM-011 F2). Devuelve el veredicto.

	- `no_parts`: la sesión cabe en una sola parte; el llamante sigue su camino
		normal (comportamiento de hoy).
	- `written` / `skipped` / `failed`: veredicto de la raíz.

	Fail-soft (IC): si una parte no se escribe, **no se escribe la raíz** y las
	partes ya escritas se quedan. Una parte que supera el esquema se divide en
	sub-partes (no se reintenta el mismo input); si no se puede dividir, se
	bloquea con motivo y no se re-paga cada noche. Nunca se marca una hoja con
	un padre que no existe.
	"""
	from red_pill.metabolism.distiller import HubBudgetError
	from red_pill.metabolism.hub_synthesis import _synthesize_one

	plan = plan_session_parts(session_id, members, budget)
	if not plan["needs_parts"]:
		return "no_parts"

	written: List[PartPlan] = []
	for part in plan["parts"]:
		if not part.members:
			continue
		pid = part_point_id(collection, session_id, part.part_key)
		try:
			result = _synthesize_one(
				memory_manager,
				collection,
				session_id,
				part.members,
				synthesizer,
				affect_fn,
				force=force,
				failure_reasons=failure_reasons,
				point_id=pid,
				hub_role="part",
				part_key=part.part_key,
				progress_tag=progress_tag,
			)
		except HubBudgetError:
			result = "summary_over_global"
		# `summary_over_global` = no cabe en el esquema; `output_truncated` =
		# el modelo agotó `max_tokens` a mitad del JSON. Ambos se resuelven
		# partiendo el INPUT (no reintentando el mismo): las mitades piden
		# menos y el veredicto cambia de verdad.
		if result in ("summary_over_global", "output_truncated"):
			subparts = _split_part(
				memory_manager, collection, session_id, part, synthesizer, affect_fn, force, failure_reasons
			)
			if subparts is None:
				_mark_blocked(
					collection,
					session_id,
					part.part_key,
					str(result),
					{"members": len(part.members)},
				)
				logger.warning(
					f"[HUBS] parte {part.part_key} bloqueada en {collection}:{session_id}: "
					f"{result} ni partida ({len(part.members)} miembros)."
				)
				return "failed"
			written.extend(subparts)
			continue
		if result in ("failed", "waiting"):
			return "failed"
		written.append(part)
	if len(written) < 2:
		return "no_parts"
	return _write_root_pointer(memory_manager, collection, session_id, written)
