"""Fase `deep_sleep` (MEM-015 S-03 · HUB_RECALL_002 Fases 2-3, D-M12).

Antes de `consolidation`, el sueño procesa los ledgers `deep_recall.log` de las
sesiones: agrega recurrencias por nota/polaroid/sesión con peso decaído
(`deep_recall.select_reascension`), elige las notas recurrentes dentro del
presupuesto nocturno (D-M13: 20-30) y las reasciende con `ascender(force=True)`
y el mismo `point_id` determinista (`reascension.py`, S-02). Las hojas
reascendidas quedan disponibles para la síntesis y la poda de ramas.

Si no hay nada recurrente, no hace nada: el silencio es una salida válida.
Best-effort: un fallo de una nota no tumba la fase ni el ciclo de sueño.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from red_pill.memento.deep_recall import (
	DEFAULT_TAU_DAYS,
	compact_session,
	iter_ledgers,
	read_entries,
	select_reascension,
)
from red_pill.memento.raw_fallback import raw_fallback_pass
from red_pill.memento.reascension import DEFAULT_BUDGET
from red_pill.metabolism.phases.base import SleepPhase

logger = logging.getLogger(__name__)


def _safe_note_path(session_dir: Path, ref: str) -> Optional[Path]:
	"""Resuelve `ref` dentro de `session_dir`; rechaza absolutas y `..`."""
	ref_s = str(ref or "").strip()
	if not ref_s or ref_s.startswith("/") or ".." in Path(ref_s).parts:
		return None
	path = (session_dir / ref_s).resolve()
	try:
		path.relative_to(session_dir.resolve())
	except ValueError:
		return None
	return path


def plan_deep_sleep(
	root: Path | str,
	*,
	now: Optional[Any] = None,
	tau_days: float = DEFAULT_TAU_DAYS,
	budget: int = DEFAULT_BUDGET,
) -> Dict[str, Any]:
	"""Lee los ledgers y devuelve las notas recurrentes a reascender (sin escribir).

	Orden: peso agregado descendente, empate por nº de lecturas y ruta. El
	presupuesto recorta el total de notas seleccionadas (D-M13).
	"""
	root_p = Path(root)
	stats: Dict[str, Any] = {
		"ledgers": 0,
		"entries": 0,
		"sessions_with_candidates": 0,
		"candidates": [],
		"budget": max(0, int(budget)),
		"selected": [],
		"pending_over_budget": 0,
	}
	candidates: List[Dict[str, Any]] = []
	for ledger in iter_ledgers(root_p):
		stats["ledgers"] += 1
		try:
			entries = read_entries(ledger)
		except Exception as exc:
			logger.warning(f"[DEEP_SLEEP] ledger ilegible {ledger}: {exc}")
			continue
		stats["entries"] += len(entries)
		if not entries:
			continue
		try:
			selected = select_reascension(entries, now=now, tau_days=tau_days)
		except Exception as exc:
			logger.warning(f"[DEEP_SLEEP] no se pudo agregar {ledger}: {exc}")
			continue
		session_dir = ledger.parent
		found_in_session = 0
		for item in selected.get("notes", []):
			ref = str(item.get("ref") or "")
			path = _safe_note_path(session_dir, ref)
			if path is None or not path.is_file():
				continue
			candidates.append(
				{
					"ref": ref,
					"path": path,
					"session_dir": session_dir,
					"weight": float(item.get("weight", 0.0) or 0.0),
					"count": int(item.get("count", 0) or 0),
				}
			)
			found_in_session += 1
		if found_in_session:
			stats["sessions_with_candidates"] += 1
	candidates.sort(key=lambda c: (-c["weight"], -c["count"], c["ref"]))
	budget_n = max(0, int(budget))
	selected_list = candidates[:budget_n]
	stats["candidates"] = candidates
	stats["selected"] = selected_list
	stats["pending_over_budget"] = max(0, len(candidates) - len(selected_list))
	return stats


def deep_sleep_pass(
	root: Path | str,
	registry: Any,
	*,
	memory_manager: Any = None,
	dry_run: bool = True,
	budget: int = DEFAULT_BUDGET,
	now: Optional[Any] = None,
	tau_days: float = DEFAULT_TAU_DAYS,
	compact_ledgers: bool = True,
) -> Dict[str, Any]:
	"""Reasciende las notas recurrentes del ledger y compacta el ledger resuelto.

	`dry_run=True` (default) informa sin escribir Qdrant ni sellar.
	"""
	if memory_manager is None:
		from red_pill.memory import MemoryManager

		memory_manager = MemoryManager()
	from red_pill.memento.ascension import ascender

	plan = plan_deep_sleep(root, now=now, tau_days=tau_days, budget=budget)
	selected = list(plan["selected"])
	stats: Dict[str, Any] = {
		"ledgers": plan["ledgers"],
		"entries": plan["entries"],
		"sessions_with_candidates": plan["sessions_with_candidates"],
		"candidates": len(plan["candidates"]),
		"budget": plan["budget"],
		"selected": len(selected),
		"pending_over_budget": plan["pending_over_budget"],
		"would_reascend": len(selected),
		"reascended": 0,
		"errores": 0,
		"dry_run": dry_run,
		"ledgers_compacted": 0,
	}
	if not dry_run and selected:
		resolved_by_session: Dict[Path, Set[str]] = {}
		for item in selected:
			try:
				result = ascender(
					Path(root),
					registry,
					item["path"],
					force=True,
					memory_manager=memory_manager,
				)
				if result.get("ascended"):
					stats["reascended"] += 1
					resolved_by_session.setdefault(item["session_dir"], set()).add(item["ref"])
				else:
					stats["errores"] += 1
					logger.info(f"[DEEP_SLEEP] {item['ref']} no ascendió: {result.get('reason')}")
			except Exception as exc:
				stats["errores"] += 1
				logger.warning(f"[DEEP_SLEEP] fallo en {item['ref']}: {exc}")

		if stats["reascended"]:
			try:
				registry.save()
			except Exception:
				pass
		if compact_ledgers and resolved_by_session:
			compacted = 0
			for session_dir, refs in resolved_by_session.items():
				try:
					compact_session(session_dir, now=now, tau_days=tau_days, resolved_notes=refs)
					compacted += 1
				except Exception as exc:
					logger.warning(f"[DEEP_SLEEP] no se pudo compactar {session_dir}: {exc}")
			stats["ledgers_compacted"] = compacted

	# S-04 · fallback desde raw (D-M17): solo sesiones sin notas suficientes,
	# marca explícita o significancia alta. Corre después de las notas.
	try:
		raw_stats = raw_fallback_pass(
			root,
			registry,
			memory_manager=memory_manager,
			dry_run=dry_run,
			now=now,
			tau_days=tau_days,
			compact_ledgers=compact_ledgers,
		)
	except Exception as exc:
		logger.warning(f"[DEEP_SLEEP] fallback raw abortado sin tumbar la fase: {exc}")
		raw_stats = {"candidates": 0, "selected": 0, "would_reascend": 0, "reascended": 0, "errores": 0}
	stats["raw"] = raw_stats
	stats["raw_candidates"] = int(raw_stats.get("candidates", 0))
	stats["raw_selected"] = int(raw_stats.get("selected", 0))
	stats["raw_would_reascend"] = int(raw_stats.get("would_reascend", 0))
	stats["raw_reascended"] = int(raw_stats.get("reascended", 0))
	stats["raw_errores"] = int(raw_stats.get("errores", 0))
	return stats


class DeepSleepPhase(SleepPhase):
	"""Fase `deep_sleep`: reascensión guiada por el ledger antes de la síntesis."""

	@property
	def name(self) -> str:
		return "deep_sleep"

	def execute(self, ctx: Any) -> None:
		from red_pill.memento import get_memento_root
		from red_pill.memento.registry import MementoRegistry

		root = get_memento_root()
		try:
			stats = deep_sleep_pass(
				root,
				MementoRegistry(),
				memory_manager=getattr(ctx, "memory_manager", None),
				dry_run=False,
			)
		except Exception as exc:
			logger.error(f"[DEEP_SLEEP] fase abortada sin tumbar el sueño: {exc}")
			return
		ctx.record(
			self.name,
			int(stats.get("reascended", 0)) + int(stats.get("raw_reascended", 0)),
			candidates=int(stats.get("candidates", 0)),
			selected=int(stats.get("selected", 0)),
			errores=int(stats.get("errores", 0)),
			pending_over_budget=int(stats.get("pending_over_budget", 0)),
			raw_candidates=int(stats.get("raw_candidates", 0)),
			raw_reascended=int(stats.get("raw_reascended", 0)),
		)
		if stats.get("reascended") or stats.get("raw_reascended") or stats.get("candidates"):
			logger.info(f"[DEEP_SLEEP] {stats}")
