"""Reascensión de notas selladas ausentes en Qdrant (MEM-015 S-02 · D-M08/D-M11/D-M13).

Una nota curada con `ascended: true` cuyo punto ya no está vivo en Qdrant (la
escalera del olvido AD-122 lo purgó por días activos, o se perdió la colección)
es un cache miss permanente: la nota sigue en Memento pero el recall no la ve.
Este módulo la detecta y la reasciende con `ascender(force=True)`, que reutiliza
el mismo `point_id` determinista (`refine_point_id`) — upsert idempotente, sin
duplicar.

Filtros de calidad (mismos que el ascenso estático):
- `dual_route: none` (ruido/zona muerta, MEM-006) no resucita;
- `validator_approved: false` es terminal;
- nota `annotate/` sin título sellado (AD-148) no asciende;
- `significance` por debajo del umbral de su categoría no gasta presupuesto;
- `replaced_by_annotate: true` (refine legacy sustituido) no vuelve.

El barrido inicial de las sesiones detectadas es decisión del Operador: el CLI
corre siempre con `--dry-run` por defecto y presupuesto explícito (D-M13:
20-30 notas por noche). La reascensión ledger-driven vive en la fase `deep_sleep`
(S-03), que reutiliza `reascend_missing`/`ascender` con los candidatos que elige
`deep_recall.select_reascension`.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from red_pill.memento.ascension import (
	_candidate_category,
	ascender,
	parse_refine,
	refine_point_id,
)

logger = logging.getLogger(__name__)

COLLECTIONS = ("work_memories", "social_memories")
DEFAULT_BUDGET = 25  # D-M13: 20-30 notas/noche
_RETRIEVE_BATCH = 256


def _as_bool(value: Any) -> bool:
	if isinstance(value, bool):
		return value
	return str(value or "").strip().lower() == "true"


def _note_collections(fm: Dict[str, Any], body: str) -> List[str]:
	"""Colección(es) donde puede vivir el punto de una nota curada."""
	dual = str(fm.get("dual_route") or "").strip().lower()
	if dual in ("work", "social"):
		return [f"{dual}_memories"]
	ascended_to = str(fm.get("ascended_to") or "").strip()
	if ascended_to in COLLECTIONS:
		return [ascended_to]
	score = fm.get("category_score")
	if score is None:
		return list(COLLECTIONS)
	try:
		from red_pill.memento.ascension import _category_from_score

		return [f"{_category_from_score(float(score))}_memories"]
	except Exception:
		return list(COLLECTIONS)


def _quality_reject(fm: Dict[str, Any], path: Path, min_significance: Optional[float]) -> Optional[str]:
	"""Motivo de descarte por calidad, o None si la nota es reascendible."""
	if _as_bool(fm.get("replaced_by_annotate")):
		return "replaced_by_annotate"
	if str(fm.get("dual_route") or "").strip().lower() == "none":
		return "dual_route_none"
	if str(fm.get("validator_approved", "")).strip().lower() == "false":
		return "validator_rejected"
	if path.parent.name == "annotate" and (
		not str(fm.get("title") or "").strip() or not str(fm.get("title_version") or "").strip()
	):
		return "no_title"
	try:
		significance = float(fm.get("significance", 0.0) or 0.0)
	except (TypeError, ValueError):
		significance = 0.0
	if min_significance is not None:
		threshold = float(min_significance)
	else:
		import red_pill.config as cfg

		if _candidate_category(fm, "") == "work":
			threshold = float(getattr(cfg, "MEMENTO_GATE_MIN_SIGNIFICANCE_WORK", 0.6))
		else:
			threshold = float(getattr(cfg, "MEMENTO_GATE_MIN_SIGNIFICANCE_SOCIAL", 0.5))
	if significance < threshold:
		return "below_threshold"
	return None


def _candidate_notes(root: Path, include_refine: bool = False) -> List[Path]:
	"""Notas curadas del árbol: `annotate/` siempre; `refine/` solo legacy sin annotate."""
	root = Path(root)
	annotated_sessions = {p.parent.parent for p in root.rglob("annotate/*.md")}
	paths = sorted(root.rglob("annotate/*.md"))
	if include_refine:
		for p in sorted(root.rglob("refine/*.md")):
			if p.parent.parent not in annotated_sessions:
				paths.append(p)
	return paths


def _existing_points(
	memory_manager: Any, ids_by_collection: Dict[str, Set[str]]
) -> Tuple[Set[Tuple[str, str]], Set[Tuple[str, str]]]:
	"""Ids presentes en Qdrant y ids de lectura fallida (fail-closed: un error de
	lectura nunca se interpreta como ausencia)."""
	existing: Set[Tuple[str, str]] = set()
	failed: Set[Tuple[str, str]] = set()
	for coll, ids in ids_by_collection.items():
		ordered = sorted(ids)
		if not ordered:
			continue
		try:
			exists = memory_manager.client.collection_exists(coll)
		except Exception as exc:  # pragma: no cover - cliente real
			logger.warning(f"[REASCENSION] collection_exists({coll}) falló: {exc}")
			failed.update((coll, pid) for pid in ordered)
			continue
		if not exists:
			continue
		for i in range(0, len(ordered), _RETRIEVE_BATCH):
			batch = ordered[i : i + _RETRIEVE_BATCH]
			try:
				pts = memory_manager.client.retrieve(
					collection_name=coll, ids=batch, with_payload=False, with_vectors=False
				)
			except Exception as exc:
				logger.warning(f"[REASCENSION] retrieve({coll}) falló para {len(batch)} ids: {exc}")
				failed.update((coll, pid) for pid in batch)
				continue
			for pt in pts:
				existing.add((coll, str(pt.id)))
	return existing, failed


def detect_missing_sealed(
	root: Path,
	memory_manager: Any,
	*,
	include_refine: bool = False,
	min_significance: Optional[float] = None,
	sessions: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
	"""Notas `ascended: true` sin punto vivo en Qdrant, con filtros de calidad.

	Devuelve `missing` ordenado por significancia descendente (empate: ruta) y
	contadores de lo escaneado, vivo, ausente y descartado por motivo.
	"""
	root = Path(root)
	session_filter = {str(s) for s in sessions} if sessions else None
	stats: Dict[str, Any] = {
		"scanned": 0,
		"sealed": 0,
		"live": 0,
		"missing": 0,
		"sessions_missing": 0,
		"unknown_errors": 0,
		"unknown": 0,
		"filtered": {},
	}
	sealed: List[Dict[str, Any]] = []
	for path in _candidate_notes(root, include_refine=include_refine):
		try:
			fm, body = parse_refine(path.read_text(encoding="utf-8", errors="replace"))
		except Exception:
			continue
		stats["scanned"] += 1
		if not _as_bool(fm.get("ascended")) or not body:
			continue
		stats["sealed"] += 1
		sid = str(fm.get("session_id") or "")
		if session_filter is not None and sid not in session_filter:
			continue
		reason = _quality_reject(fm, path, min_significance)
		if reason is not None:
			stats["filtered"][reason] = stats["filtered"].get(reason, 0) + 1
			continue
		computed_id = refine_point_id(sid, str(fm.get("source_lines") or ""), path.stem)
		stored_id = str(fm.get("ascended_point_id") or "").strip()
		ids = {computed_id}
		if stored_id:
			ids.add(stored_id)
		collections = _note_collections(fm, body)
		try:
			significance = float(fm.get("significance", 0.0) or 0.0)
		except (TypeError, ValueError):
			significance = 0.0
		sealed.append(
			{
				"path": path,
				"session_id": sid,
				"point_id": computed_id,
				"ids": ids,
				"collections": collections,
				"significance": significance,
			}
		)

	ids_by_collection: Dict[str, Set[str]] = {}
	for item in sealed:
		for coll in item["collections"]:
			ids_by_collection.setdefault(coll, set()).update(item["ids"])
	existing, failed = _existing_points(memory_manager, ids_by_collection)
	stats["unknown_errors"] = len(failed)

	missing: List[Dict[str, Any]] = []
	for item in sealed:
		keys = [(coll, pid) for coll in item["collections"] for pid in item["ids"]]
		if any(k in existing for k in keys):
			stats["live"] += 1
			continue
		if any(k in failed for k in keys):
			stats["unknown"] += 1
			continue
		missing.append(
			{
				"path": str(item["path"].relative_to(root)) if item["path"].is_relative_to(root) else str(item["path"]),
				"_path": item["path"],
				"session_id": item["session_id"],
				"point_id": item["point_id"],
				"collections": item["collections"],
				"significance": item["significance"],
			}
		)
	missing.sort(key=lambda m: (-m["significance"], m["path"]))
	stats["missing"] = len(missing)
	stats["sessions_missing"] = len({m["session_id"] for m in missing if m["session_id"]})
	stats["candidates"] = missing
	return stats


def reascend_missing(
	root: Path,
	registry: Any,
	*,
	memory_manager: Any = None,
	dry_run: bool = True,
	budget: int = DEFAULT_BUDGET,
	min_significance: Optional[float] = None,
	sessions: Optional[Iterable[str]] = None,
	include_refine: bool = False,
	compact_ledgers: bool = True,
) -> Dict[str, Any]:
	"""Detecta notas selladas ausentes y las reasciende con el mismo `point_id`.

	`dry_run=True` (default) informa sin escribir Qdrant ni sellar. El presupuesto
	recorta por significancia descendente. Tras reascender, compacta el ledger
	`deep_recall.log` de la sesión marcando la nota como resuelta (S-01).
	"""
	if memory_manager is None:
		from red_pill.memory import MemoryManager

		memory_manager = MemoryManager()

	detection = detect_missing_sealed(
		root,
		memory_manager,
		include_refine=include_refine,
		min_significance=min_significance,
		sessions=sessions,
	)
	candidates = list(detection.get("candidates") or [])
	budget_n = max(0, int(budget))
	selected = candidates[:budget_n]
	stats: Dict[str, Any] = {
		"scanned": detection["scanned"],
		"sealed": detection["sealed"],
		"live": detection["live"],
		"missing": detection["missing"],
		"sessions_missing": detection["sessions_missing"],
		"filtered": detection["filtered"],
		"unknown_errors": detection["unknown_errors"],
		"unknown": detection.get("unknown", 0),
		"budget": budget_n,
		"pending_over_budget": max(0, len(candidates) - len(selected)),
		"would_reascend": len(selected),
		"reascended": 0,
		"errores": 0,
		"dry_run": dry_run,
		"selected": [c["path"] for c in selected],
	}
	if dry_run or not selected:
		return stats

	resolved_by_session: Dict[Path, Set[str]] = {}
	for item in selected:
		path: Path = item["_path"]
		try:
			result = ascender(
				Path(root), registry, path, force=True, memory_manager=memory_manager
			)
			if result.get("ascended"):
				stats["reascended"] += 1
				session_dir = path.parent.parent
				note_ref = path.relative_to(session_dir).as_posix()
				resolved_by_session.setdefault(session_dir, set()).add(note_ref)
			else:
				stats["errores"] += 1
				logger.warning(f"[REASCENSION] {item['path']} no ascendió: {result.get('reason')}")
		except Exception as exc:
			stats["errores"] += 1
			logger.warning(f"[REASCENSION] fallo en {item['path']}: {exc}")

	if stats["reascended"]:
		try:
			registry.save()
		except Exception:
			pass
	if compact_ledgers and resolved_by_session:
		from red_pill.memento.deep_recall import compact_session

		compacted = []
		for session_dir, notes in resolved_by_session.items():
			try:
				compacted.append(compact_session(session_dir, resolved_notes=notes))
			except Exception as exc:
				logger.warning(f"[REASCENSION] no se pudo compactar {session_dir}: {exc}")
		stats["ledgers_compacted"] = len(compacted)
	logger.info(f"[REASCENSION] {stats}")
	return stats
