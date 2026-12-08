"""Panel de uso de engramas (RFC-RAG-001 §4, F3) — **medida, no política**.

Responde a la pregunta que F3 abrió: ¿la memoria premia lo que se **usa** o
solo lo que se **recupera**? Lee los contadores que escriben `retrieval_stats`
y `mark_used` (`retrieved_count`, `used_count`, `use_ratio`,
`distinct_query_days`) y los cruza con el score y el estado del limbo.

Tres cortes, y un cuarto que es el que importa vigilar:

- **exposición**: `retrieved_count > 0` (se devolvió, no se usó);
- **uso**: `used_count > 0` (se citó o se usó);
- **nunca visto**: `retrieved_count == 0` (no se ha medido todavía);
- **popular-inútil**: expuesto muchas veces y usado **cero**; con exposición
	`0,1×` hacen falta 20 recuperaciones para cruzar el suelo `0,2`, así que el
	cluster que se sostiene solo por exposición es el sesgo a cazar.

El barrido por defecto es **filtrado** (`retrieved_count >= 1` o
`used_count >= 1`): el panel no recorre 18k puntos que nunca se han recuperado.
`full=True` hace el barrido completo para medir también a los nunca vistos.

No escribe en Qdrant. Guardar un snapshot es un fichero JSON gzip en el state
dir, aparte: sirve para comparar la ventana de vigilancia sin tocar la banca.
"""

from __future__ import annotations

import gzip
import json
import math
import re
import statistics
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional

from qdrant_client import models

import red_pill.config as cfg
from red_pill.core.limbo import SCORE_FLOOR, point_state
from red_pill.core.paths import get_state_dir
from red_pill.metabolism.forgetting import (
	DEFAULTS,
	HUB_PHASE,
	LADDER_COLLECTIONS,
	LadderParams,
	read_active_day_clock,
)

DEFAULT_MIN_EXPOSURE = 5
DEFAULT_TOP = 10
COLD_STATES = ("cold", "purgeable")
_PREVIEW_CHARS = 90


def _ts(value: Any) -> Optional[float]:
	if value is None:
		return None
	try:
		return float(value)
	except (TypeError, ValueError):
		return None


def _int(value: Any) -> int:
	try:
		return max(0, int(value or 0))
	except (TypeError, ValueError):
		return 0


def _score(payload: Mapping[str, Any]) -> Optional[float]:
	value = payload.get("reinforcement_score")
	if value is None:
		return None
	try:
		return float(value)
	except (TypeError, ValueError):
		return None


def _is_hub(payload: Mapping[str, Any]) -> bool:
	return payload.get("lazarus_phase") == HUB_PHASE or payload.get("node_type") == HUB_PHASE


def _preview(payload: Mapping[str, Any]) -> str:
	text = re.sub(r"\s+", " ", str(payload.get("content") or "")).strip()
	return text[:_PREVIEW_CHARS] + ("…" if len(text) > _PREVIEW_CHARS else "")


def exposure_increment() -> float:
	"""Mismo cálculo que `MemoryManager.exposure_increment` (una sola verdad)."""
	inc = float(getattr(cfg, "REINFORCEMENT_INCREMENT", 0.1))
	if getattr(cfg, "RAG_USED_SIGNAL_ENABLED", False):
		weight = max(0.0, min(1.0, float(getattr(cfg, "RAG_EXPOSURE_WEIGHT", 0.1))))
		inc *= weight
	return inc


def high_exposure_threshold(inc: Optional[float], floor: float = SCORE_FLOOR) -> Optional[int]:
	"""Recuperaciones necesarias para cruzar el suelo desde 0 con ese incremento."""
	if inc is None or inc <= 0:
		return None
	return max(1, int(math.ceil(floor / inc)))


def point_usage(point_id: Any, payload: Mapping[str, Any], *, state: str = "unknown") -> Dict[str, Any]:
	"""Extrae la fila de uso de un payload. Nunca lanza por un dato raro."""
	retrieved = _int(payload.get("retrieved_count"))
	used = _int(payload.get("used_count"))
	ratio = used / retrieved if retrieved else 0.0
	stored = payload.get("use_ratio")
	drift = False
	if stored is not None and retrieved:
		try:
			drift = abs(float(stored) - ratio) > 0.001
		except (TypeError, ValueError):
			drift = True
	return {
		"id": str(point_id),
		"retrieved": retrieved,
		"used": used,
		"ratio": round(ratio, 4),
		"days": _int(payload.get("distinct_query_days")),
		"last_query_day": payload.get("last_query_day"),
		"last_retrieved_at": _ts(payload.get("last_retrieved_at")),
		"last_used_at": _ts(payload.get("last_used_at")),
		"score": _score(payload),
		"state": state,
		"drift": drift,
	}


def _mean(values: Iterable[float]) -> Optional[float]:
	values = list(values)
	if not values:
		return None
	return round(statistics.fmean(values), 4)


def _histogram(entries: Iterable[Dict[str, Any]]) -> Dict[str, int]:
	hist = {"0": 0, "1": 0, "2-4": 0, "5-9": 0, "10+": 0}
	for entry in entries:
		days = int(entry["days"])
		if days <= 0:
			hist["0"] += 1
		elif days == 1:
			hist["1"] += 1
		elif days < 5:
			hist["2-4"] += 1
		elif days < 10:
			hist["5-9"] += 1
		else:
			hist["10+"] += 1
	return hist


def _metrics(
	entries: List[Dict[str, Any]],
	total: int,
	hubs: int,
	min_exposure: int,
	high_exposure: Optional[int],
) -> Dict[str, Any]:
	exposed = [entry for entry in entries if entry["retrieved"] > 0]
	used = [entry for entry in entries if entry["used"] > 0]
	hub_entries = [entry for entry in entries if entry.get("structural")]
	hub_exposed = [entry for entry in hub_entries if entry["retrieved"] > 0]
	hub_used = [entry for entry in hub_entries if entry["used"] > 0]
	exposure_events = sum(int(entry["retrieved"]) for entry in entries)
	use_events = sum(int(entry["used"]) for entry in entries)
	ratios = [float(entry["ratio"]) for entry in exposed]
	used_scores = [float(entry["score"]) for entry in used if entry["score"] is not None]
	exposed_scores = [float(entry["score"]) for entry in exposed if entry["used"] == 0 and entry["score"] is not None]
	persistent = [entry for entry in exposed if entry["used"] == 0 and entry["retrieved"] >= min_exposure]
	high = [entry for entry in persistent if high_exposure is not None and entry["retrieved"] >= high_exposure]
	used_cold = [entry for entry in used if entry["state"] in COLD_STATES]
	drift = [entry for entry in entries if entry["drift"]]
	score_used = _mean(used_scores)
	score_unused = _mean(exposed_scores)
	gap = None if score_used is None or score_unused is None else round(score_used - score_unused, 4)
	return {
		"total": int(total),
		"engrams": max(0, int(total) - int(hubs)),
		"hubs": int(hubs),
		"exposed": len(exposed),
		"used": len(used),
		"hub_exposed": len(hub_exposed),
		"hub_used": len(hub_used),
		"never_exposed": max(0, int(total) - len(exposed)),
		"exposure_events": exposure_events,
		"use_events": use_events,
		"global_use_ratio": round(use_events / exposure_events, 4) if exposure_events else 0.0,
		"mean_use_ratio": _mean(ratios),
		"median_use_ratio": round(statistics.median(ratios), 4) if ratios else None,
		"persistent_unused": len(persistent),
		"unused_high": len(high),
		"used_cold": len(used_cold),
		"ratio_drift": len(drift),
		"days_histogram": _histogram(exposed),
		"score_used": score_used,
		"score_exposed_unused": score_unused,
		"score_gap": gap,
	}


def _top_used(entries: Iterable[Dict[str, Any]], top: int) -> List[Dict[str, Any]]:
	rows = [entry for entry in entries if entry["used"] > 0]
	rows.sort(key=lambda entry: (-entry["used"], -entry["ratio"], -entry["retrieved"], entry["id"]))
	return rows[:top]


def _top_popular(entries: Iterable[Dict[str, Any]], min_exposure: int, top: int) -> List[Dict[str, Any]]:
	rows = [entry for entry in entries if entry["used"] == 0 and entry["retrieved"] >= min_exposure]
	rows.sort(key=lambda entry: (-entry["retrieved"], -entry["days"], entry["id"]))
	return rows[:top]


def _top_at_risk(entries: Iterable[Dict[str, Any]], top: int) -> List[Dict[str, Any]]:
	rows = [entry for entry in entries if entry["used"] > 0 and entry["state"] in COLD_STATES]
	rows.sort(key=lambda entry: (entry["score"] if entry["score"] is not None else 0.0, -entry["used"], entry["id"]))
	return rows[:top]


def summarize(
	points: Iterable[tuple[str, Mapping[str, Any]]],
	collection: str,
	clock: Optional[Mapping[str, Any]],
	now: Optional[float] = None,
	params: LadderParams = DEFAULTS,
	total: Optional[int] = None,
	hubs: int = 0,
	min_exposure: int = DEFAULT_MIN_EXPOSURE,
	high_exposure: Optional[int] = None,
	top: int = DEFAULT_TOP,
) -> Dict[str, Any]:
	"""Resume una colección. `total` es el conteo real (puede incluir no vistos)."""
	now = time.time() if now is None else now
	entries: List[Dict[str, Any]] = []
	for point_id, payload in points:
		state = point_state(dict(payload), collection, dict(clock) if clock else None, now, params)["state"]
		entry = point_usage(point_id, payload, state=state)
		entry["collection"] = collection
		entry["structural"] = _is_hub(payload)
		entry["preview"] = _preview(payload)
		entries.append(entry)
	if total is None:
		total = len(entries)
	metrics = _metrics(entries, total, hubs, min_exposure, high_exposure)
	return {
		"collection": collection,
		"total": int(total),
		"hubs": int(hubs),
		"entries": entries,
		"metrics": metrics,
		"top_used": _top_used(entries, top),
		"top_popular_useless": _top_popular(entries, min_exposure, top),
		"at_risk": _top_at_risk(entries, top),
	}


def _knobs(min_exposure: int, high_exposure: Optional[int]) -> Dict[str, Any]:
	inc = exposure_increment()
	return {
		"used_signal": bool(getattr(cfg, "RAG_USED_SIGNAL_ENABLED", False)),
		"exposure_weight": float(getattr(cfg, "RAG_EXPOSURE_WEIGHT", 0.1)),
		"exposure_increment": round(inc, 6),
		"guard": str(getattr(cfg, "RAG_USED_GUARD", "strict") or "strict"),
		"scope": str(getattr(cfg, "RAG_USED_SCOPE", "session_ring") or "session_ring"),
		"scope_ttl_min": int(getattr(cfg, "RAG_USED_SCOPE_TTL_MIN", 30) or 30),
		"scope_max_recalls": int(getattr(cfg, "RAG_USED_SCOPE_MAX_RECALLS", 20) or 20),
		"candidate_limit": int(getattr(cfg, "RAG_USED_CANDIDATE_LIMIT", 12) or 12),
		"handle_visibility": str(getattr(cfg, "RAG_USED_HANDLE_VISIBILITY", "rejection") or "rejection"),
		"reinforcement_increment": float(getattr(cfg, "REINFORCEMENT_INCREMENT", 0.1)),
		"score_floor": SCORE_FLOOR,
		"min_exposure": int(min_exposure),
		"high_exposure": high_exposure,
	}


def build_report(
	collections: Mapping[str, Iterable[tuple[str, Mapping[str, Any]]]],
	clock: Optional[Mapping[str, Any]] = None,
	now: Optional[float] = None,
	params: LadderParams = DEFAULTS,
	min_exposure: int = DEFAULT_MIN_EXPOSURE,
	top: int = DEFAULT_TOP,
	counts: Optional[Mapping[str, Mapping[str, int]]] = None,
) -> Dict[str, Any]:
	"""Informe completo. `counts` trae el total real por colección (incluye no vistos)."""
	now = time.time() if now is None else now
	counts = counts or {}
	inc = exposure_increment()
	high_exposure = high_exposure_threshold(inc)
	per_collection: Dict[str, Any] = {}
	all_entries: List[Dict[str, Any]] = []
	total_sum = 0
	hubs_sum = 0
	for name, points in collections.items():
		points = list(points)
		info = counts.get(name) or {}
		total = int(info["total"]) if "total" in info else len(points)
		hubs = int(info.get("hubs", 0))
		total_sum += total
		hubs_sum += hubs
		summary = summarize(
			points,
			name,
			clock,
			now,
			params,
			total=total,
			hubs=hubs,
			min_exposure=min_exposure,
			high_exposure=high_exposure,
			top=top,
		)
		per_collection[name] = summary
		all_entries.extend(summary["entries"])
	return {
		"generated_at": now,
		"knobs": _knobs(min_exposure, high_exposure),
		"score_floor": SCORE_FLOOR,
		"clock_present": clock is not None,
		"collections": per_collection,
		"totals": _metrics(all_entries, total_sum, hubs_sum, min_exposure, high_exposure),
		"hubs_total": hubs_sum,
		"top_used": _top_used(all_entries, top),
		"top_popular_useless": _top_popular(all_entries, min_exposure, top),
		"at_risk": _top_at_risk(all_entries, top),
		"full_scan": False,
	}


def _exposed_filter() -> models.Filter:
	return models.Filter(
		should=[
			models.FieldCondition(key="retrieved_count", range=models.Range(gte=1)),
			models.FieldCondition(key="used_count", range=models.Range(gte=1)),
		]
	)


def _hub_filter() -> models.Filter:
	return models.Filter(
		should=[
			models.FieldCondition(key="lazarus_phase", match=models.MatchValue(value=HUB_PHASE)),
			models.FieldCondition(key="node_type", match=models.MatchValue(value=HUB_PHASE)),
		]
	)


def _scroll(client: Any, collection: str, scroll_filter: Optional[models.Filter] = None) -> Iterator[tuple[str, Dict[str, Any]]]:
	offset = None
	while True:
		batch, offset = client.scroll(
			collection_name=collection,
			scroll_filter=scroll_filter,
			limit=1000,
			offset=offset,
			with_payload=True,
			with_vectors=False,
		)
		for point in batch:
			yield str(point.id), (point.payload or {})
		if offset is None:
			return


def scan(
	memory_manager: Any,
	collections: Optional[Iterable[str]] = None,
	now: Optional[float] = None,
	params: LadderParams = DEFAULTS,
	min_exposure: int = DEFAULT_MIN_EXPOSURE,
	top: int = DEFAULT_TOP,
	clock: Optional[Mapping[str, Any]] = None,
	full: bool = False,
) -> Dict[str, Any]:
	"""Lee la banca (scroll read-only) y devuelve el panel. No escribe nada.

	Por defecto solo trae puntos con exposición o uso (`retrieved_count >= 1`);
	el resto del banco solo necesita contarse. `full=True` recorre todo.
	"""
	clock = read_active_day_clock() if clock is None else clock
	client = memory_manager.client
	names = sorted(collections) if collections else sorted(LADDER_COLLECTIONS)
	data: Dict[str, List[tuple[str, Dict[str, Any]]]] = {}
	counts: Dict[str, Dict[str, int]] = {}
	for name in names:
		if not client.collection_exists(name):
			continue
		total_all = int(client.count(collection_name=name, exact=True).count)
		hubs = int(client.count(collection_name=name, count_filter=_hub_filter(), exact=True).count)
		counts[name] = {"total": total_all, "hubs": hubs}
		filt = None if full else _exposed_filter()
		data[name] = list(_scroll(client, name, filt))
	report = build_report(data, clock, now, params, min_exposure, top, counts)
	report["full_scan"] = full
	return report


def _fmt(value: Optional[float], *, signed: bool = False) -> str:
	if value is None:
		return "—"
	return f"{value:+.3f}" if signed else f"{value:.3f}"


def _short(point_id: Any) -> str:
	text = str(point_id)
	return text if len(text) <= 12 else text[:10] + "…"


def _stamp(value: Any) -> str:
	ts = _ts(value)
	if ts is None:
		return "—"
	return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def render_report(report: Mapping[str, Any], *, now: Optional[float] = None) -> str:
	"""Salida humana: estado, eventos, brecha de score y clusters de riesgo."""
	knobs = report.get("knobs") or {}
	stamp = _stamp(report.get("generated_at") or now)
	flag = "ON" if knobs.get("used_signal") else "OFF"
	inc = knobs.get("exposure_increment")
	inc_txt = f"{float(inc):.4f}" if inc is not None else "—"
	high = knobs.get("high_exposure")
	high_txt = high if high is not None else "—"
	min_exp = knobs.get("min_exposure", DEFAULT_MIN_EXPOSURE)
	floor = float(report.get("score_floor") or SCORE_FLOOR)
	lines = [f"USO {stamp} · señal used {flag} · exposición {inc_txt}/recuperación · suelo {floor:.2f}"]
	if not knobs.get("used_signal"):
		lines.append("  (señal apagada: retrieved/used solo existen si se midieron antes; con flag off no se escriben)")

	for name, coll in (report.get("collections") or {}).items():
		metrics = coll.get("metrics") or {}
		if not coll.get("total") and not metrics.get("exposed") and not metrics.get("used"):
			continue
		lines.append(
			f"  {name}: {metrics.get('total', 0)} puntos · {metrics.get('engrams', 0)} engramas + "
			f"{metrics.get('hubs', 0)} hubs · expuestos {metrics.get('exposed', 0)} · "
			f"usados {metrics.get('used', 0)} · nunca vistos {metrics.get('never_exposed', 0)}"
		)
		lines.append(
			f"    eventos {metrics.get('exposure_events', 0)} rec · {metrics.get('use_events', 0)} usos · "
			f"ratio global {float(metrics.get('global_use_ratio') or 0):.3f} · "
			f"medio {_fmt(metrics.get('mean_use_ratio'))} · mediana {_fmt(metrics.get('median_use_ratio'))}"
		)
		lines.append(f"    hubs: expuestos {metrics.get('hub_exposed', 0)} · usados {metrics.get('hub_used', 0)}")
		lines.append(
			f"    score: usados {_fmt(metrics.get('score_used'))} · "
			f"expuestos sin uso {_fmt(metrics.get('score_exposed_unused'))} · "
			f"brecha {_fmt(metrics.get('score_gap'), signed=True)}"
		)
		lines.append(
			f"    popular-inútil (≥{min_exp} rec, 0 usos): {metrics.get('persistent_unused', 0)}"
			f" · de ellos ≥{high_txt} rec: {metrics.get('unused_high', 0)}"
			f" · usados en frío: {metrics.get('used_cold', 0)} · deriva ratio: {metrics.get('ratio_drift', 0)}"
		)

	totals = report.get("totals") or {}
	lines.append(
		f"  TOTAL: {totals.get('total', 0)} puntos · {totals.get('engrams', 0)} engramas + "
		f"{totals.get('hubs', 0)} hubs · expuestos {totals.get('exposed', 0)} · "
		f"usados {totals.get('used', 0)} · nunca vistos {totals.get('never_exposed', 0)}"
	)
	lines.append(
		f"    eventos {totals.get('exposure_events', 0)} rec · {totals.get('use_events', 0)} usos · "
		f"ratio global {float(totals.get('global_use_ratio') or 0):.3f} · "
		f"medio {_fmt(totals.get('mean_use_ratio'))}"
	)
	lines.append(f"    hubs: expuestos {totals.get('hub_exposed', 0)} · usados {totals.get('hub_used', 0)}")
	lines.append(
		f"    score: usados {_fmt(totals.get('score_used'))} · "
		f"expuestos sin uso {_fmt(totals.get('score_exposed_unused'))} · "
		f"brecha {_fmt(totals.get('score_gap'), signed=True)}"
	)
	lines.append(
		f"    popular-inútil: {totals.get('persistent_unused', 0)} · ≥{high_txt} rec: {totals.get('unused_high', 0)}"
		f" · usados en frío: {totals.get('used_cold', 0)}"
	)

	popular = report.get("top_popular_useless") or []
	if popular:
		lines.append("  popular-inútil (top):")
		for entry in popular[:3]:
			lines.append(
				f"    - {_short(entry['id'])} · {entry['retrieved']} rec · 0 usos · "
				f"score {_fmt(entry['score'])} · {entry['preview']}"
			)
	at_risk = report.get("at_risk") or []
	if at_risk:
		lines.append("  usados en frío (el uso aún no los salva):")
		for entry in at_risk[:3]:
			lines.append(
				f"    - {_short(entry['id'])} · {entry['used']} usos/{entry['retrieved']} rec · "
				f"score {_fmt(entry['score'])} · estado {entry['state']} · {entry['preview']}"
			)
	most_used = report.get("top_used") or []
	if most_used:
		lines.append("  más usados:")
		for entry in most_used[:3]:
			lines.append(
				f"    - {_short(entry['id'])} · {entry['used']} usos/{entry['retrieved']} rec · "
				f"ratio {entry['ratio']:.2f} · score {_fmt(entry['score'])}"
			)

	lines.append(
		f"  hubs totales: {report.get('hubs_total', 0)} (incluidos en el panel, con desglose) · "
		f"barrido: {'completo' if report.get('full_scan') else 'filtrado (retrieved≥1)'}"
	)
	if not report.get("clock_present"):
		lines.append("  (sin reloj de días activos: el estado sale unknown, fail-closed)")
	return "\n".join(lines)


# Snapshots para la ventana de vigilancia: fichero aparte, nunca en Qdrant.


def _snapshot_dir() -> Path:
	path = get_state_dir() / "rag_usage"
	path.mkdir(parents=True, exist_ok=True)
	return path


def snapshot(report: Mapping[str, Any]) -> Dict[str, Any]:
	"""Foto compacta (solo puntos con exposición/uso) para comparar dos momentos."""
	entries: Dict[str, Dict[str, Any]] = {}
	for coll in (report.get("collections") or {}).values():
		for entry in coll.get("entries") or []:
			entries[f"{entry['collection']}:{entry['id']}"] = {
				"r": int(entry["retrieved"]),
				"u": int(entry["used"]),
				"s": entry["score"],
				"st": entry["state"],
			}
	return {
		"version": 1,
		"generated_at": report.get("generated_at"),
		"knobs": report.get("knobs") or {},
		"totals": report.get("totals") or {},
		"entries": entries,
	}


def save_snapshot(report: Mapping[str, Any], path: Optional[Path] = None, now: Optional[float] = None) -> Path:
	if path is None:
		ts = _ts(report.get("generated_at")) or (now or time.time())
		stamp = datetime.fromtimestamp(ts).strftime("%Y%m%d-%H%M%S")
		path = _snapshot_dir() / f"usage-{stamp}.json.gz"
	path = Path(path)
	path.parent.mkdir(parents=True, exist_ok=True)
	with gzip.open(path, "wt", encoding="utf-8") as handle:
		json.dump(snapshot(report), handle, ensure_ascii=False)
	return path


def load_snapshot(path: Path) -> Dict[str, Any]:
	with gzip.open(Path(path), "rt", encoding="utf-8") as handle:
		data = json.load(handle)
	return data if isinstance(data, dict) else {}


def latest_snapshot() -> Optional[Path]:
	paths = sorted(_snapshot_dir().glob("usage-*.json.gz"))
	return paths[-1] if paths else None


def diff_reports(previous: Mapping[str, Any], current: Mapping[str, Any]) -> Dict[str, Any]:
	"""Delta entre dos snapshots: exposición, uso, score de usados y clusters."""
	prev = previous.get("entries") or {}
	cur = current.get("entries") or {}
	knobs = current.get("knobs") or {}
	min_exp = int(knobs.get("min_exposure") or DEFAULT_MIN_EXPOSURE)

	def _ret(entry: Mapping[str, Any]) -> int:
		return int(entry.get("r") or 0)

	def _used(entry: Mapping[str, Any]) -> int:
		return int(entry.get("u") or 0)

	new_exposed = [key for key in cur if key not in prev]
	new_used = [key for key in cur if _used(cur[key]) > _used(prev.get(key) or {})]
	prev_pop = {key for key, entry in prev.items() if _ret(entry) >= min_exp and _used(entry) == 0}
	cur_pop = {key for key, entry in cur.items() if _ret(entry) >= min_exp and _used(entry) == 0}
	deltas = [
		float(cur[key]["s"]) - float(prev[key]["s"])
		for key in prev
		if _used(prev[key]) > 0
		and key in cur
		and prev[key].get("s") is not None
		and cur[key].get("s") is not None
	]
	prev_tot = previous.get("totals") or {}
	cur_tot = current.get("totals") or {}
	start = _ts(previous.get("generated_at"))
	end = _ts(current.get("generated_at"))
	return {
		"from": previous.get("generated_at"),
		"to": current.get("generated_at"),
		"hours": round((end - start) / 3600, 2) if start is not None and end is not None else None,
		"exposure_delta": int(cur_tot.get("exposure_events") or 0) - int(prev_tot.get("exposure_events") or 0),
		"use_delta": int(cur_tot.get("use_events") or 0) - int(prev_tot.get("use_events") or 0),
		"used_points_delta": int(cur_tot.get("used") or 0) - int(prev_tot.get("used") or 0),
		"new_exposed": len(new_exposed),
		"new_used": len(new_used),
		"new_used_ids": sorted(new_used)[:10],
		"became_popular_useless": len(cur_pop - prev_pop),
		"cleared_popular_useless": len(prev_pop - cur_pop),
		"cleared_ids": sorted(prev_pop - cur_pop)[:10],
		"score_delta_used": round(statistics.fmean(deltas), 4) if deltas else None,
		"score_points": len(deltas),
	}


def render_diff(diff: Mapping[str, Any]) -> str:
	"""Salida humana del delta entre snapshots."""
	when = ""
	hours = diff.get("hours")
	if hours is not None:
		when = f" · {float(hours):.1f} h"
	lines = [f"DIFF uso · {_stamp(diff.get('from'))} → {_stamp(diff.get('to'))}{when}"]
	lines.append(
		f"  eventos: {int(diff.get('exposure_delta') or 0):+d} recuperaciones · "
		f"{int(diff.get('use_delta') or 0):+d} usos"
	)
	lines.append(
		f"  puntos: {int(diff.get('new_exposed') or 0)} nuevos expuestos · "
		f"{int(diff.get('new_used') or 0)} nuevos usados · "
		f"usados ahora {int(diff.get('used_points_delta') or 0):+d}"
	)
	lines.append(
		f"  popular-inútil: +{int(diff.get('became_popular_useless') or 0)} entraron · "
		f"-{int(diff.get('cleared_popular_useless') or 0)} salieron"
	)
	score = diff.get("score_delta_used")
	if score is not None:
		lines.append(f"  score de usados: {float(score):+.4f} sobre {int(diff.get('score_points') or 0)} puntos")
	return "\n".join(lines)
