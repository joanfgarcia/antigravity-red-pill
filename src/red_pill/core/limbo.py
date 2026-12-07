"""Reporte de limbo de engramas (RFC-RAG-001 §3, IC F2) — **medida, no purga**.

El limbo nace de dos relojes que no hablan entre sí:

- el motor decide `reinforcement_score` y el recall normal filtra `>= 0.2`;
- la escalera (AD-122) decide el borrado con días activos y recuperaciones.

Un engrama puede llevar hasta 105 días activos por debajo de 0.2: no se
recuerda, pero tampoco se olvida. Este módulo lo hace **visible**: deriva el
estado de cada punto desde el dato existente, sin borrar ni cambiar el gate.

Estados (RFC §3.2): `active`, `cold`, `purgeable`, `archived`, `immune`.
Se añaden dos marcas de diagnóstico, fuera de la máquina de estados:
`structural` (hubs: los juzga el reaper, no la escalera) y `unknown` (dato
ilegible o reloj ausente: fail-closed, se lista como bug).

El backfill de `memory_state` es **opt-in** (`dry_run` por defecto). F2 no
escribe en la banca viva al medir; el estado se deriva en lectura. El estado
persistido es una **caché** para filtros futuros, no la verdad: el reporte
deriva del score y la escalera para no heredar una foto vieja.
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional

import red_pill.config as cfg
from red_pill.metabolism.forgetting import (
	DEFAULTS,
	HUB_PHASE,
	LADDER_COLLECTIONS,
	LadderParams,
	_ts,
	classify,
	read_active_day_clock,
	since_active_days,
)

SCORE_FLOOR = 0.2
STATE_ORDER = ("active", "cold", "purgeable", "archived", "immune", "unknown", "structural")

_NOTES = {
	"active": "score >= suelo y escalera vigente",
	"cold": "score < suelo, aún dentro del escalón",
	"purgeable": "escalón agotado; la rampa decide cuándo",
	"archived": "manifiesto no consultado en F2",
	"immune": "inmune o permastore: nunca caduca",
	"unknown": "dato ilegible o reloj ausente (bug visible)",
	"structural": "hub: lo juzga el reaper, no la escalera",
}


def _score(payload: Dict[str, Any]) -> Optional[float]:
	"""Score de recall; `None` si el campo no existe.

	El filtro normal de Qdrant exige `reinforcement_score >= 0.2`: un punto sin
	el campo **no lo ve el recall normal** (solo `deep_recall`). Tratarlo como
	1.0 lo pintaría de activo y escondería el agujero.
	"""
	if "reinforcement_score" not in payload:
		return None
	value = payload.get("reinforcement_score")
	return float(value) if value is not None else 0.0


def _last_ts(payload: Dict[str, Any]) -> Optional[float]:
	return _ts(payload.get("last_recalled_at")) or _ts(payload.get("created_at"))


def point_state(
	payload: Dict[str, Any],
	collection: str,
	clock: Optional[Dict[str, Any]],
	now: Optional[float] = None,
	params: LadderParams = DEFAULTS,
) -> Dict[str, Any]:
	"""Estado derivado de un punto. Nunca lanza: un payload raro es `unknown`."""
	now = time.time() if now is None else now
	score = _score(payload)
	if not clock or not clock.get("epoch"):
		return {"state": "unknown", "reason": "no_clock", "since_active_days": 0, "score": score}

	if payload.get("lazarus_phase") == HUB_PHASE or payload.get("node_type") == HUB_PHASE:
		return {"state": "structural", "reason": "hub", "since_active_days": 0, "score": score}

	if payload.get("immune") or payload.get("permastore"):
		reason = "permastore" if payload.get("permastore") else "immune"
		return {"state": "immune", "reason": reason, "since_active_days": 0, "score": score}

	if _last_ts(payload) is None:
		return {"state": "unknown", "reason": "no_date", "since_active_days": 0, "score": score}

	if score is None:
		return {"state": "unknown", "reason": "no_score", "since_active_days": 0, "score": None}

	try:
		decision = classify(payload, collection, clock, now, params)
		since = since_active_days(payload, clock, now)
	except Exception as exc:  # un payload raro no puede tumbar el reporte
		return {"state": "unknown", "reason": f"classify_error:{type(exc).__name__}", "since_active_days": 0, "score": score}

	if decision == "delete":
		return {"state": "purgeable", "reason": "rung_exhausted", "since_active_days": since, "score": score}
	if decision == "freeze":
		return {"state": "immune", "reason": "social_permastore", "since_active_days": since, "score": score}
	# La promoción es del escalón, no de la accesibilidad: un punto frío sigue
	# frío aunque el circuito largo lo vaya a conservar.
	if score < SCORE_FLOOR:
		reason = "promote_pending" if decision == "promote" else "below_floor"
		return {"state": "cold", "reason": reason, "since_active_days": since, "score": score}
	if decision == "promote":
		return {"state": "active", "reason": "promote", "since_active_days": since, "score": score}
	return {"state": "active", "reason": "promoted" if payload.get("promoted_at") else "ok", "since_active_days": since, "score": score}


def summarize(
	points: Iterable[tuple[str, Dict[str, Any]]],
	collection: str,
	clock: Optional[Dict[str, Any]],
	now: Optional[float] = None,
	params: LadderParams = DEFAULTS,
	purge_cap: int = 0,
) -> Dict[str, Any]:
	"""Cuenta estados y guarda la evidencia mínima: frío más antiguo, unknown, rampa."""
	now = time.time() if now is None else now
	states = {state: 0 for state in STATE_ORDER}
	oldest_cold: Optional[Dict[str, Any]] = None
	unknown_ids: List[str] = []
	total = 0
	for point_id, payload in points:
		total += 1
		info = point_state(payload, collection, clock, now, params)
		states[info["state"]] += 1
		if info["state"] == "unknown":
			unknown_ids.append(str(point_id))
		elif info["state"] == "cold":
			if oldest_cold is None or info["since_active_days"] > oldest_cold["since_active_days"]:
				oldest_cold = {"id": str(point_id), "since_active_days": info["since_active_days"], "score": info["score"]}
	near_purge = states["purgeable"]
	return {
		"collection": collection,
		"total": total,
		"states": states,
		"oldest_cold": oldest_cold,
		"near_purge": near_purge,
		"purge_cap": purge_cap,
		"over_cap": max(0, near_purge - purge_cap) if purge_cap > 0 else 0,
		"unknown_ids": unknown_ids[:10],
	}


def build_report(
	collections: Mapping[str, Iterable[tuple[str, Dict[str, Any]]]],
	clock: Optional[Dict[str, Any]],
	now: Optional[float] = None,
	params: LadderParams = DEFAULTS,
	purge_cap: int = 0,
) -> Dict[str, Any]:
	"""Informe completo. `collections` puede venir de un scan o de un fixture."""
	now = time.time() if now is None else now
	per_collection = {name: summarize(points, name, clock, now, params, purge_cap) for name, points in collections.items()}
	totals = {state: sum(coll["states"].get(state, 0) for coll in per_collection.values()) for state in STATE_ORDER}
	totals["total"] = sum(coll["total"] for coll in per_collection.values())
	return {
		"generated_at": now,
		"clock": {
			"epoch": int((clock or {}).get("epoch") or 0),
			"days": len((clock or {}).get("days") or []),
			"started_epoch": (clock or {}).get("started_epoch"),
		},
		"score_floor": SCORE_FLOOR,
		"purge_cap": purge_cap,
		"collections": per_collection,
		"totals": totals,
	}


def _scroll(client, collection: str) -> Iterator[tuple[str, Dict[str, Any]]]:
	offset = None
	while True:
		batch, offset = client.scroll(collection_name=collection, limit=1000, offset=offset, with_payload=True, with_vectors=False)
		for point in batch:
			yield str(point.id), (point.payload or {})
		if offset is None:
			return


def scan(
	memory_manager,
	collections: Optional[Iterable[str]] = None,
	now: Optional[float] = None,
	params: LadderParams = DEFAULTS,
	purge_cap: Optional[int] = None,
) -> Dict[str, Any]:
	"""Lee la banca (scroll read-only) y devuelve el informe. No escribe nada."""
	now = time.time() if now is None else now
	cap = int(getattr(cfg, "SW_FORGETTING_MAX_PURGES_PER_CYCLE", 0) or 0) if purge_cap is None else purge_cap
	clock = read_active_day_clock()
	client = memory_manager.client
	names = sorted(collections) if collections else sorted(LADDER_COLLECTIONS)
	data: Dict[str, Iterable[tuple[str, Dict[str, Any]]]] = {}
	for name in names:
		if not client.collection_exists(name):
			continue
		data[name] = _scroll(client, name)
	report = build_report(data, clock, now, params, cap)
	report["clock_present"] = clock is not None
	return report


def render_report(report: Dict[str, Any], *, now: Optional[float] = None) -> str:
	"""Salida humana: estados, frío más antiguo y rampa. Sin ids salvo `unknown`."""
	stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(report.get("generated_at") or (now or time.time())))
	clock = report.get("clock") or {}
	header = f"LIMBO {stamp} · suelo {report.get('score_floor')}"
	if report.get("clock_present"):
		header += f" · reloj epoch {clock.get('epoch')} · {clock.get('days')} días"
	lines = [header]
	if not report.get("clock_present"):
		lines.append("  SIN RELOJ: todo se reporta como unknown (fail-closed); la escalera no decide.")

	totals = report.get("totals") or {}
	for name, coll in (report.get("collections") or {}).items():
		states = coll["states"]
		lines.append(
			f"  {name}: {coll['total']} → "
			f"active {states['active']} · cold {states['cold']} · purgeable {states['purgeable']} · "
			f"immune {states['immune']} · unknown {states['unknown']} · structural {states['structural']}"
		)
		if coll.get("oldest_cold"):
			old = coll["oldest_cold"]
			lines.append(f"    cold más antiguo: {old['id']} · {old['since_active_days']} días activos · score {old['score']:.3f}")
		if coll.get("near_purge"):
			ramp = f" (rampa {coll['purge_cap']}/pasada → {coll['over_cap']} diferidas)" if coll.get("over_cap") else ""
			lines.append(f"    a punto de purgar: {coll['near_purge']}{ramp}")
		if coll.get("unknown_ids"):
			lines.append(f"    unknown (primeros): {', '.join(coll['unknown_ids'])}")

	lines.append(
		f"  TOTAL: {totals.get('total', 0)} → active {totals.get('active', 0)} · cold {totals.get('cold', 0)} · "
		f"purgeable {totals.get('purgeable', 0)} · immune {totals.get('immune', 0)} · "
		f"unknown {totals.get('unknown', 0)} · structural {totals.get('structural', 0)}"
	)
	lines.append(f"  archived: {totals.get('archived', 0)} en Qdrant ({_NOTES['archived']}).")
	return "\n".join(lines)


# Backfill opt-in: F2 mide; escribir el estado es un paso explícito.


def _backfill_payload(info: Dict[str, Any], payload: Dict[str, Any], include_purgeable: bool, now: float) -> Optional[Dict[str, Any]]:
	state = info["state"]
	if state in ("unknown", "structural"):
		return None
	if state == "purgeable" and not include_purgeable:
		return None
	out: Dict[str, Any] = {
		"memory_state": state,
		"revive_on_use": state in ("cold", "purgeable"),
		"state_updated_at": now,
	}
	if state in ("cold", "purgeable"):
		last = _last_ts(payload)
		if last is not None:
			out["cold_since"] = last
			# Procedencia: no es el instante de cruce (no lo conocemos), es la
			# última actividad. La gracia P-01 debe saberlo antes de contar días.
			out["cold_since_source"] = "last_activity"
		out["cold_reason"] = info["reason"]
	else:
		out["cold_since"] = None
		out["cold_since_source"] = None
		out["cold_reason"] = None
	return out


def backfill(
	memory_manager,
	collections: Optional[Iterable[str]] = None,
	now: Optional[float] = None,
	params: LadderParams = DEFAULTS,
	dry_run: bool = True,
	include_purgeable: bool = False,
	batch_size: int = 100,
) -> Dict[str, Any]:
	"""Escribe `memory_state`/`cold_*` de forma idempotente (dry_run por defecto).

	`unknown` y `structural` no se escriben: el primero es un bug que se reporta,
	el segundo no es un engrama. `purgeable` se omite salvo `include_purgeable`
	(la gracia P-01 aún no está implementada; F2 no la finge).
	"""
	now = time.time() if now is None else now
	clock = read_active_day_clock()
	client = memory_manager.client
	names = sorted(collections) if collections else sorted(LADDER_COLLECTIONS)
	result: Dict[str, Any] = {"dry_run": dry_run, "collections": {}}
	for name in names:
		if not client.collection_exists(name):
			continue
		coll = {"would_update": 0, "updated": 0, "unchanged": 0, "skipped_unknown": 0, "skipped_structural": 0, "skipped_purgeable": 0}
		# Agrupamos por payload idéntico: `set_payload` acepta una lista de ids,
		# así que 18k puntos se escriben en decenas de llamadas, no en 18k.
		groups: Dict[str, tuple[Dict[str, Any], List[str]]] = {}
		for point_id, payload in _scroll(client, name):
			info = point_state(payload, name, clock, now, params)
			update = _backfill_payload(info, payload, include_purgeable, now)
			if update is None:
				if info["state"] == "unknown":
					coll["skipped_unknown"] += 1
				elif info["state"] == "structural":
					coll["skipped_structural"] += 1
				elif info["state"] == "purgeable":
					coll["skipped_purgeable"] += 1
				continue
			# `state_updated_at` no entra en la comparación: si el estado no cambió,
			# no se reescribe solo para refrescar la marca (idempotencia real).
			compare = {key: value for key, value in update.items() if key != "state_updated_at"}
			if all(payload.get(key) == value for key, value in compare.items()):
				coll["unchanged"] += 1
				continue
			coll["would_update"] += 1
			if dry_run:
				continue
			key = json.dumps(update, sort_keys=True, default=str)
			if key not in groups:
				groups[key] = (update, [])
			groups[key][1].append(str(point_id))
		if not dry_run:
			for update, ids in groups.values():
				for start in range(0, len(ids), batch_size):
					chunk = ids[start : start + batch_size]
					client.set_payload(collection_name=name, payload=update, points=chunk)
					coll["updated"] += len(chunk)
		result["collections"][name] = coll
	return result


def dumps(report: Dict[str, Any]) -> str:
	return json.dumps(report, ensure_ascii=False, indent=2)
