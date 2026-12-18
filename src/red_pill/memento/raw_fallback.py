"""Fallback de reascensión desde `raw/` (MEM-015 S-04 · HUB_RECALL_002 D-M17/D-M13).

Las notas curadas (`annotate/`, legacy `refine/`) son siempre el camino
normal. El `raw/` verbatim de una sesión es la red de seguridad para sesiones
que el ledger `deep_recall.log` señala como recurrentes pero que no tienen
notas utilizables. Disparadores (D-M17):

- `no_notes`: la sesión no tiene ninguna nota curada y es recurrente (≥3
  recuperaciones / peso ≥3 en el ledger).
- `insufficient_notes`: tiene notas, pero ninguna pasa el filtro de calidad
  (sin título, `dual_route: none`, rechazada o bajo umbral).
- `high_significance`: sesión con significancia ≥0.8 (marcada o inferida).
- `operator_mark`: alguna entrada del ledger lleva `source=operator`.

Si hay notas suficientes y no hay marca ni significancia alta, el fallback NO
dispara: «notas siempre primero». Presupuesto nocturno 1-3 sesiones (D-M13).
Solo se acepta `raw` verbatim (no `reconstructed.md`), se aplica `scrub` de
secretos y el quality gate, y el engrama se marca con
`hub_synthesized_from=memento_raw` y un `point_id` determinista (idempotente).
Dry-run por defecto; nunca resucita una sesión cuyo punto ya está vivo.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from red_pill.memento.ascension import (
	_curated_importance,
	parse_refine,
	refine_point_id,
)
from red_pill.memento.deep_recall import (
	DEFAULT_TAU_DAYS,
	SESSION_GATE,
	aggregate,
	compact_session,
	iter_ledgers,
	read_entries,
)
from red_pill.memento.reascension import _quality_reject
from red_pill.memento.scrub import scrub_secrets

logger = logging.getLogger(__name__)

RAW_BUDGET = 3  # D-M13: 1-3 sesiones desde raw por noche
HIGH_SIGNIFICANCE = 0.8
MIN_RAW_CHARS = 40
DEFAULT_MAX_CHARS = 8000
RAW_SOURCE_LINES = "raw/raw"
RAW_DISCRIMINATOR = "raw_fallback"


def raw_kind(session_dir: Path) -> str:
	"""`verbatim`, `reconstructed` o `missing` (misma semántica que el migrador)."""
	raw_dir = Path(session_dir) / "raw"
	if not raw_dir.is_dir():
		return "missing"
	if (raw_dir / "reconstructed.md").exists():
		return "reconstructed"
	if any(f.is_file() and f.name != "meta.json" for f in raw_dir.iterdir()):
		return "verbatim"
	return "missing"


def raw_point_id(session_id: str) -> str:
	"""UUID5 determinista: reascender dos veces la misma sesión no duplica."""
	return refine_point_id(session_id, RAW_SOURCE_LINES, RAW_DISCRIMINATOR)


def _raw_file(session_dir: Path) -> Optional[Path]:
	raw_dir = Path(session_dir) / "raw"
	if not raw_dir.is_dir():
		return None
	files = [f for f in sorted(raw_dir.iterdir()) if f.is_file() and f.name != "meta.json"]
	if not files:
		return None
	for preferred in ("raw.json", "raw.jsonl"):
		for f in files:
			if f.name == preferred:
				return f
	return files[0]


def _text_parts(value: Any) -> Iterable[str]:
	"""Extrae texto legible de estructuras raw conocidas (sin volcar tool noise)."""
	if isinstance(value, str):
		text = value.strip()
		if text:
			yield text
		return
	if isinstance(value, list):
		for item in value:
			yield from _text_parts(item)
		return
	if not isinstance(value, dict):
		return
	if value.get("type") == "text" and isinstance(value.get("text"), str):
		yield value["text"]
		return
	if isinstance(value.get("content"), str) and not value.get("type"):
		yield value["content"]
		return
	if isinstance(value.get("content"), list):
		for item in value["content"]:
			if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
				yield item["text"]
		return
	for key in ("messages", "items"):
		if isinstance(value.get(key), list):
			yield from _text_parts(value[key])
			return


def extract_raw_text(session_dir: Path, max_chars: int = DEFAULT_MAX_CHARS) -> Tuple[Optional[str], str]:
	"""Devuelve `(texto, fichero)` del raw verbatim, o `(None, motivo)`.

	Para `raw.json` de opencode (`part_rows` de `[msg_id, json]`) extrae solo
	las partes de texto; el resto de formatos se leen como JSON/JSONL/markdown.
	"""
	session_dir = Path(session_dir)
	kind = raw_kind(session_dir)
	if kind == "missing":
		return None, "raw_missing"
	if kind == "reconstructed":
		return None, "raw_reconstructed"
	path = _raw_file(session_dir)
	if path is None:
		return None, "raw_missing"
	try:
		raw_text = path.read_text(encoding="utf-8", errors="replace")
	except OSError as exc:
		logger.warning(f"[RAW_FALLBACK] raw ilegible {path}: {exc}")
		return None, "raw_unreadable"
	chunks: List[str] = []
	if path.suffix == ".json":
		try:
			data = json.loads(raw_text)
		except json.JSONDecodeError:
			return None, "raw_invalid_json"
		if isinstance(data, dict) and isinstance(data.get("part_rows"), list):
			for row in data["part_rows"]:
				payload = row[-1] if isinstance(row, list) and row else row
				if isinstance(payload, str):
					try:
						payload = json.loads(payload)
					except json.JSONDecodeError:
						chunks.append(payload)
						continue
				chunks.extend(_text_parts(payload))
		else:
			chunks.extend(_text_parts(data))
	elif path.suffix == ".jsonl":
		for line in raw_text.splitlines():
			line = line.strip()
			if not line:
				continue
			try:
				item = json.loads(line)
			except json.JSONDecodeError:
				chunks.append(line)
				continue
			chunks.extend(_text_parts(item))
	else:
		chunks.append(raw_text)
	body = "\n\n".join(c.strip() for c in chunks if c and c.strip())
	if not body:
		return None, "raw_empty"
	if max_chars > 0 and len(body) > max_chars:
		body = body[:max_chars].rstrip() + "\n\n[raw truncado]"
	return body, path.name


def _session_notes(session_dir: Path) -> List[Path]:
	"""Notas curadas de la sesión: `annotate/`; legacy `refine/` si no hay annotate."""
	annotate = sorted((session_dir / "annotate").glob("*.md")) if (session_dir / "annotate").is_dir() else []
	if annotate:
		return annotate
	refine = sorted((session_dir / "refine").glob("*.md")) if (session_dir / "refine").is_dir() else []
	return refine


def _session_note_quality(session_dir: Path) -> Tuple[int, Optional[float], bool]:
	"""(nº notas, significancia máxima, hay al menos una nota suficiente)."""
	notes = _session_notes(session_dir)
	max_sig: Optional[float] = None
	sufficient = False
	for path in notes:
		try:
			fm, _body = parse_refine(path.read_text(encoding="utf-8"))
		except Exception:
			continue
		try:
			sig = float(fm.get("significance", 0.0) or 0.0)
		except (TypeError, ValueError):
			sig = 0.0
		max_sig = sig if max_sig is None else max(max_sig, sig)
		if _quality_reject(fm, path, None) is None:
			sufficient = True
	return len(notes), max_sig, sufficient


def _meta_significance(session_dir: Path) -> float:
	try:
		meta = json.loads((session_dir / "raw" / "meta.json").read_text(encoding="utf-8"))
		return float(meta.get("significance", 0.0) or 0.0)
	except Exception:
		return 0.0


def _trigger_reason(
	session_dir: Path,
	entries: List[Dict[str, Any]],
	session_id: str,
	*,
	now: Optional[Any],
	tau_days: float,
	significance_override: Optional[float] = None,
) -> Tuple[Optional[str], Dict[str, Any]]:
	"""Aplica D-M17: devuelve (motivo_disparo o None si no dispara, contexto)."""
	note_count, max_note_sig, sufficient = _session_note_quality(session_dir)
	agg = aggregate(entries, now=now, tau_days=tau_days)
	slot = agg.get("sessions", {}).get(session_id, {"weight": 0.0, "count": 0})
	count = int(slot.get("count", 0) or 0)
	weight = float(slot.get("weight", 0.0) or 0.0)
	operator_mark = any(str(e.get("source") or "") == "operator" for e in entries)
	ctx = {
		"weight": round(weight, 6),
		"count": count,
		"note_count": note_count,
		"sufficient_notes": sufficient,
	}
	significance = significance_override
	if significance is None:
		significance = max_note_sig if max_note_sig is not None else _meta_significance(session_dir)
	ctx["significance"] = round(float(significance or 0.0), 3)
	enough_session = count >= SESSION_GATE or weight >= SESSION_GATE
	if operator_mark:
		return "operator_mark", ctx
	if significance >= HIGH_SIGNIFICANCE:
		return "high_significance", ctx
	if note_count == 0:
		if enough_session:
			return "no_notes", ctx
		return None, ctx
	if not sufficient and enough_session:
		return "insufficient_notes", ctx
	return None, ctx


def plan_raw_fallback(
	root: Path | str,
	*,
	now: Optional[Any] = None,
	tau_days: float = DEFAULT_TAU_DAYS,
	budget: int = RAW_BUDGET,
	session_significance: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
	"""Sesiones recurrentes sin notas suficientes que pueden reascender desde raw."""
	root_p = Path(root)
	stats: Dict[str, Any] = {
		"ledgers": 0,
		"entries": 0,
		"candidates": [],
		"selected": [],
		"skipped": {},
		"budget": max(0, int(budget)),
		"pending_over_budget": 0,
	}
	skipped: Dict[str, int] = {}
	candidates: List[Dict[str, Any]] = []

	def _skip(reason: str) -> None:
		skipped[reason] = skipped.get(reason, 0) + 1

	for ledger in iter_ledgers(root_p):
		stats["ledgers"] += 1
		try:
			entries = read_entries(ledger)
		except Exception as exc:
			logger.warning(f"[RAW_FALLBACK] ledger ilegible {ledger}: {exc}")
			continue
		stats["entries"] += len(entries)
		if not entries:
			continue
		session_dir = ledger.parent
		session_id = str(entries[0].get("session_id") or "").strip()
		if not session_id:
			_skip("missing_session_id")
			continue
		override = None
		if session_significance and session_id in session_significance:
			override = float(session_significance[session_id])
		reason, ctx = _trigger_reason(
			session_dir, entries, session_id, now=now, tau_days=tau_days, significance_override=override
		)
		if reason is None:
			_skip("notes_sufficient" if ctx["sufficient_notes"] else "below_gate")
			continue
		kind = raw_kind(session_dir)
		if kind == "missing":
			_skip("raw_missing")
			continue
		if kind == "reconstructed":
			_skip("raw_reconstructed")
			continue
		candidates.append(
			{
				"session_dir": session_dir,
				"session_id": session_id,
				"reason": reason,
				"weight": ctx["weight"],
				"count": ctx["count"],
				"significance": ctx["significance"],
				"operator_mark": reason == "operator_mark",
			}
		)
	candidates.sort(
		key=lambda c: (0 if c["operator_mark"] else 1, -c["weight"], -c["count"], c["session_id"])
	)
	budget_n = max(0, int(budget))
	selected = candidates[:budget_n]
	stats["candidates"] = candidates
	stats["selected"] = selected
	stats["skipped"] = skipped
	stats["pending_over_budget"] = max(0, len(candidates) - len(selected))
	return stats


def reascend_from_raw(
	session_dir: Path | str,
	session_id: str,
	*,
	significance: float = 0.0,
	reason: str = "",
	memory_manager: Any = None,
	registry: Any = None,
	max_chars: int = DEFAULT_MAX_CHARS,
) -> Dict[str, Any]:
	"""Reasciende una sesión desde su `raw/` verbatim con point_id determinista."""
	session_dir = Path(session_dir)
	body, ref = extract_raw_text(session_dir, max_chars=max_chars)
	if body is None:
		return {"ascended": False, "reason": ref}
	body = scrub_secrets(body).strip()
	if len(body) < MIN_RAW_CHARS:
		return {"ascended": False, "reason": "raw_too_short"}
	from red_pill.utils.telemetry_filter import is_garbage_reason

	gate = is_garbage_reason(body)
	if gate:
		return {"ascended": False, "reason": "gate_rejected", "gate_reason": gate}
	from red_pill.metabolism.categorizer import detect_category_heuristics

	category = detect_category_heuristics(body)
	collection = f"{category}_memories"
	point_id = raw_point_id(session_id)
	if memory_manager is None:
		from red_pill.memory import MemoryManager

		memory_manager = MemoryManager()
	client = getattr(memory_manager, "client", None)
	try:
		if client is not None and client.collection_exists(collection):
			live = client.retrieve(collection, ids=[point_id])
			if live:
				return {
					"ascended": False,
					"reason": "already_live",
					"collection": collection,
					"point_id": point_id,
				}
	except Exception as exc:
		logger.debug(f"[RAW_FALLBACK] no se pudo comprobar {collection}/{point_id}: {exc}")

	try:
		if not memory_manager.client.collection_exists(collection):
			memory_manager._ensure_collection(collection)
	except Exception:
		pass
	source = session_id.split(":", 1)[0] if ":" in session_id else ""
	metadata: Dict[str, Any] = {
		"session_id": session_id,
		"source": source,
		"source_lines": RAW_SOURCE_LINES,
		"significance": float(significance or 0.0),
		"origin": "memento",
		"node_type": "memento_engram",
		"ascended_at": datetime.now(timezone.utc).isoformat(),
		"last_reinforced_at": time.time(),
		"raw_ref": f"raw/{ref}",
		"raw_kind": "verbatim",
		"hub_synthesized_from": "memento_raw",
		"fallback_reason": str(reason or ""),
		"engine": "raw_fallback",
	}
	new_id = memory_manager.add_memory(
		collection=collection,
		text=body,
		importance=_curated_importance(float(significance or 0.0)),
		metadata=metadata,
		point_id=point_id,
		emotion="gray",
		intensity=0.0,
	)
	if not new_id:
		return {"ascended": False, "reason": "rejected", "collection": collection, "point_id": point_id}
	if registry is not None:
		try:
			registry.upsert(
				source,
				session_id,
				{
					"ascended": True,
					"ascended_to": collection,
					"ascended_point_id": point_id,
					"hub_synthesized_from": "memento_raw",
				},
			)
		except Exception:
			pass
	logger.info(f"[RAW_FALLBACK] {session_id} → {collection} (point {point_id[:8]}…, {reason})")
	return {"ascended": True, "reason": "ok", "collection": collection, "point_id": point_id}


def raw_fallback_pass(
	root: Path | str,
	registry: Any,
	*,
	memory_manager: Any = None,
	dry_run: bool = True,
	budget: int = RAW_BUDGET,
	now: Optional[Any] = None,
	tau_days: float = DEFAULT_TAU_DAYS,
	session_significance: Optional[Dict[str, float]] = None,
	compact_ledgers: bool = True,
) -> Dict[str, Any]:
	"""Ejecuta el fallback desde raw; dry-run por defecto (no escribe ni compacta)."""
	plan = plan_raw_fallback(
		root,
		now=now,
		tau_days=tau_days,
		budget=budget,
		session_significance=session_significance,
	)
	stats: Dict[str, Any] = {
		"ledgers": plan["ledgers"],
		"entries": plan["entries"],
		"candidates": len(plan["candidates"]),
		"selected": len(plan["selected"]),
		"pending_over_budget": plan["pending_over_budget"],
		"would_reascend": len(plan["selected"]),
		"reascended": 0,
		"already_live": 0,
		"errores": 0,
		"ledgers_compacted": 0,
		"skipped": plan["skipped"],
		"dry_run": dry_run,
		"selected_detail": [
			{"session_id": c["session_id"], "reason": c["reason"], "count": c["count"], "weight": c["weight"]}
			for c in plan["selected"]
		],
	}
	if dry_run or not plan["selected"]:
		return stats
	if memory_manager is None:
		from red_pill.memory import MemoryManager

		memory_manager = MemoryManager()
	compacted = 0
	for item in plan["selected"]:
		try:
			result = reascend_from_raw(
				item["session_dir"],
				item["session_id"],
				significance=float(item.get("significance", 0.0) or 0.0),
				reason=item["reason"],
				memory_manager=memory_manager,
				registry=registry,
			)
		except Exception as exc:
			stats["errores"] += 1
			logger.warning(f"[RAW_FALLBACK] fallo en {item['session_id']}: {exc}")
			continue
		if result.get("ascended"):
			stats["reascended"] += 1
			if compact_ledgers:
				try:
					entries = read_entries(item["session_dir"])
					notes = {str(e.get("note_ref")) for e in entries if e.get("note_ref")}
					polaroids = {str(e.get("polaroid_ref")) for e in entries if e.get("polaroid_ref")}
					compact_session(
						item["session_dir"],
						now=now,
						tau_days=tau_days,
						resolved_notes=notes,
						resolved_polaroids=polaroids,
					)
					compacted += 1
				except Exception as exc:
					logger.warning(f"[RAW_FALLBACK] no se pudo compactar {item['session_dir']}: {exc}")
		elif result.get("reason") == "already_live":
			stats["already_live"] += 1
		else:
			stats["errores"] += 1
			logger.info(
				f"[RAW_FALLBACK] {item['session_id']} no ascendió: {result.get('reason')}"
			)
	stats["ledgers_compacted"] = compacted
	if stats["reascended"] and registry is not None:
		try:
			registry.save()
		except Exception:
			pass
	return stats
