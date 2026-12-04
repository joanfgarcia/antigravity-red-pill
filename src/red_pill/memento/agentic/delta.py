"""Delta de una sesión que crece (D-13/D-14).

Una sesión ya anotada puede recibir turnos nuevos. No se re-destila ni se
re-anota entera: se detecta el **append puro** (el cuerpo nuevo empieza por el
anotado, comprobado por hash) y se añade al mapa una **parte nueva** con las
unidades nuevas. Las unidades viejas no se tocan.

Un rewrite (el prefijo cambió, p. ej. una unidad re-renderizada) no se puede
tratar como append: se marca `rewritten` y el caller reconstruye el mapa y
re-anota solo lo que cambió (las hojas con mismas unidades se saltan por
`_ya_hecha`).
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from red_pill.memento.cycles import (
	_next_part_id,
	next_cycle_id,
	to_json,
	validate,
)

logger = logging.getLogger(__name__)

POLAROID_UNCHANGED_UNITS = 5


def _meta(root: Path, dir_rel: str) -> Dict[str, Any]:
	try:
		data = json.loads((root / dir_rel / "annotate" / "_meta.json").read_text(encoding="utf-8"))
		return data if isinstance(data, dict) else {}
	except (OSError, json.JSONDecodeError):
		return {}


def _mapa(root: Path, dir_rel: str) -> Optional[Dict[str, Any]]:
	try:
		data = json.loads((root / dir_rel / "cycles.json").read_text(encoding="utf-8"))
		return data if isinstance(data, dict) else None
	except (OSError, json.JSONDecodeError):
		return None


def _body(root: Path, dir_rel: str) -> Optional[str]:
	try:
		from red_pill.memento.render import extract_body

		return extract_body((root / dir_rel / "memento" / "index.md").read_text(encoding="utf-8"))
	except OSError:
		return None


def _sha(text: str) -> str:
	return hashlib.sha256(text.encode("utf-8")).hexdigest()


def plan(root: Path, dir_rel: str) -> Dict[str, Any]:
	"""Qué ha pasado con la entrada desde el último cierre.

	- `fresh`: mismo cuerpo (no hay delta).
	- `append`: prefijo idéntico + unidades nuevas.
	- `rewritten`: el prefijo cambió (rewind/edición/unidad re-renderizada).
	- `unknown`: sin mapa o sin forma de saberlo (ni meta ni mapa lo dicen).

	**Meta legacy** (sin `annotated_body_chars`): no se puede verificar el
	prefijo. Si el render ha crecido en turnos se trata como **append sin
	verificar** (`legacy: true`) — parte nueva y polaroid nueva— en vez de
	reconstruir el mapa y re-anotar la sesión entera. El historial del mapa lo
	marca. Decisión del Operador (1-dic): las sesiones muy antiguas casi nunca
	crecen; curarse en salud es más barato que 3,9 h de re-anotación.
	"""
	meta = _meta(root, dir_rel)
	if not meta:
		return {"kind": "none"}
	mapa = _mapa(root, dir_rel)
	if not mapa:
		return {"kind": "unknown"}
	body = _body(root, dir_rel)
	if body is None:
		return {"kind": "unknown"}
	old_len, old_hash = meta.get("annotated_body_chars"), meta.get("input_hash")
	if old_len is None:
		# El mapa aprendió a guardar los chars del cuerpo (1-dic); si lo tiene,
		# sirve de prefijo anotado sin depender del meta.
		old_len = (mapa.get("source") or {}).get("body_chars")
	if old_len is None or not old_hash:
		return _plan_legacy(root, dir_rel, mapa, body)
	if len(body) < old_len or _sha(body[:old_len]) != old_hash:
		return {"kind": "rewritten", "reason": "el prefijo anotado cambió"}
	if len(body) == old_len:
		return {"kind": "fresh"}
	old_hashes = mapa.get("unit_hashes") or {}
	from red_pill.memento.agentic.fragments import work_units
	from red_pill.memento.cycles import _unit_turns, turn_line_ranges

	index_text = (root / dir_rel / "memento" / "index.md").read_text(encoding="utf-8", errors="replace")
	ranges = turn_line_ranges(index_text)
	total = int((mapa.get("source") or {}).get("turns_total") or 0)
	old_turns = int(meta.get("turns_total") or total or 0)
	units = work_units(root / dir_rel)
	nuevas: List[Any] = []
	extendidas: List[Any] = []
	for u in units:
		actual = "sha256:" + _sha(u.content)
		if u.key not in old_hashes:
			ini, _fin = _unit_turns(u, ranges, total)
			(nuevas if ini > old_turns else extendidas).append(u)
		elif old_hashes[u.key] != actual:
			extendidas.append(u)
	if extendidas:
		return {"kind": "rewritten", "reason": f"{len(extendidas)} unidad(es) re-renderizada(s)"}
	if not nuevas:
		return {"kind": "unknown", "reason": "hash distinto sin unidades nuevas"}
	return {"kind": "append", "units": nuevas, "old_turns": old_turns, "delta_chars": len(body) - old_len}


def _plan_legacy(root: Path, dir_rel: str, mapa: Dict[str, Any], body: str) -> Dict[str, Any]:
	"""Append SIN verificar para metas legacy (sin `annotated_body_chars`).

	No hay prefijo que comparar, así que se usa el `turns_total` del mapa como
	frontera: las unidades que empiezan después son nuevas. Un rewrite no se
	detecta en este caso —se acepta a cambio de no re-anotar la sesión entera—
	y el historial del mapa lo deja marcado.
	"""
	old_turns = int((mapa.get("source") or {}).get("turns_total") or 0)
	if not old_turns:
		return {"kind": "unknown", "reason": "mapa sin turns_total"}
	from red_pill.memento.agentic.fragments import work_units
	from red_pill.memento.cycles import _unit_turns, turn_line_ranges

	index_text = (root / dir_rel / "memento" / "index.md").read_text(encoding="utf-8", errors="replace")
	ranges = turn_line_ranges(index_text)
	if len(ranges) <= old_turns:
		return {"kind": "fresh"}
	nuevas = []
	for u in work_units(root / dir_rel):
		ini, _fin = _unit_turns(u, ranges, len(ranges))
		if ini > old_turns:
			nuevas.append(u)
	if not nuevas:
		return {"kind": "unknown", "reason": "creció sin unidades nuevas"}
	return {"kind": "append", "legacy": True, "units": nuevas, "old_turns": old_turns, "delta_chars": len(body)}


def append_part(root: Path, dir_rel: str, plan_info: Dict[str, Any]) -> str:
	"""Reparte el delta en partes del tamaño de UNA VENTANA (D-02, 1-dic).

	La parte se dimensiona por lo que ve el modelo (`soft_chars` del mapa, hoy
	`MEMENTO_CYCLES_PART_CHARS`), no por el `hard` del ciclo.

	- Si la última parte tiene hueco y **no está anotada**, se rellena con las
		unidades enteras que quepan (nunca se parte una unidad, D-15).
	- El resto abre partes nuevas de hasta `soft`; si el ciclo se pasaría del
		`hard`, la parte abre ciclo nuevo.
	- Una unidad mayor que `soft` va sola en su parte (`indivisible`).

	Una parte **ya anotada** jamás recibe unidades: sus notas quedarían colgando
	de un material que no cubren. En ese caso el delta abre parte nueva (lo que
	en la práctica pasa siempre: las unidades de opencode rondan los 12k).
	"""
	mapa = _mapa(root, dir_rel)
	if not mapa:
		raise RuntimeError("append_part: sin cycles.json")
	units = list(plan_info.get("units") or [])
	if not units:
		raise RuntimeError("append_part: delta sin unidades")
	from red_pill.memento.cycles import _node_hash, _unit_turns, turn_line_ranges

	index_text = (root / dir_rel / "memento" / "index.md").read_text(encoding="utf-8", errors="replace")
	ranges = turn_line_ranges(index_text)
	total = int((mapa.get("source") or {}).get("turns_total") or 0)
	pendientes = []
	for u in units:
		a, b = _unit_turns(u, ranges, total)
		pendientes.append((u, a, b))
	regla = mapa.get("rule") or {}
	soft = int(regla.get("soft_chars") or 0)
	hard = int(regla.get("hard_chars") or 0)
	ultimo = mapa["cycles"][-1]
	partes_dir = root / dir_rel / "annotate" / "_parts"
	tocados: List[str] = []

	def _anotada(ciclo: Dict[str, Any], parte: Dict[str, Any]) -> bool:
		return (partes_dir / f"{ciclo['id']}__{parte['id']}.json").exists()

	def _nuevo_ciclo(grupo: List[tuple]) -> Dict[str, Any]:
		claves = [g[0].key for g in grupo]
		turnos = [min(g[1] for g in grupo), max(g[2] for g in grupo)]
		chars = sum(len(getattr(g[0], "content", "")) for g in grupo)
		ciclo: Dict[str, Any] = {
			"id": next_cycle_id(mapa),
			"level": "cycle",
			"parent": None,
			"turns": turnos,
			"chars": chars,
			"units": claves,
			"hash": _node_hash(claves, turnos),
			"parts": [],
			"children": [],
			"day": None,
			"stats": {},
			"raw": None,
		}
		mapa["cycles"].append(ciclo)
		return ciclo

	# 1) Hueco de la última parte: solo si no está anotada.
	if soft and ultimo.get("parts"):
		last = ultimo["parts"][-1]
		if not _anotada(ultimo, last):
			hueco = soft - int(last.get("chars") or 0)
			toma: List[tuple] = []
			while pendientes and hueco > 0:
				u, a, b = pendientes[0]
				n = len(getattr(u, "content", ""))
				if n > hueco:
					break
				toma.append(pendientes.pop(0))
				hueco -= n
			if toma:
				last["units"] = list(last.get("units") or []) + [t[0].key for t in toma]
				last["chars"] = int(last.get("chars") or 0) + sum(len(t[0].content) for t in toma)
				last["turns"] = [min(last["turns"][0], min(t[1] for t in toma)), max(last["turns"][1], max(t[2] for t in toma))]
				last["hash"] = _node_hash(last["units"], last["turns"])
				last["over_hard"] = bool(hard and int(last["chars"]) > hard)
				tocados.append(f"{ultimo['id']}/{last['id']}")

	# 2) El resto, en partes nuevas de hasta `soft` (unidad entera o sola).
	while pendientes:
		grupo: List[tuple] = []
		chars = 0
		while pendientes:
			u, a, b = pendientes[0]
			n = len(getattr(u, "content", ""))
			if grupo and soft and chars + n > soft:
				break
			grupo.append(pendientes.pop(0))
			chars += n
			if soft and n > soft:
				break
		if not grupo:
			break
		if hard and int(ultimo.get("chars") or 0) + chars > hard:
			ultimo = _nuevo_ciclo(grupo)
		ciclo = ultimo
		pid = _next_part_id(ciclo, mapa)
		claves = [g[0].key for g in grupo]
		turnos = [min(g[1] for g in grupo), max(g[2] for g in grupo)]
		parte = {
			"id": pid,
			"level": "part",
			"parent": ciclo["id"],
			"turns": turnos,
			"chars": chars,
			"units": claves,
			"hash": _node_hash(claves, turnos),
			"indivisible": bool(soft and chars > soft),
			"over_hard": bool(hard and chars > hard),
			"stats": {},
			"raw": None,
		}
		ciclo["parts"].append(parte)
		tocados.append(f"{ciclo['id']}/{pid}")

	# 3) Agregados de los ciclos tocados.
	for ciclo in mapa["cycles"]:
		ids = [f"{ciclo['id']}/{p['id']}" for p in ciclo.get("parts") or []]
		if not any(i in tocados for i in ids):
			continue
		ciclo["children"] = [p["id"] for p in ciclo["parts"]]
		ciclo["turns"] = [
			min(int(p["turns"][0]) for p in ciclo["parts"]),
			max(int(p["turns"][1]) for p in ciclo["parts"]),
		]
		ciclo["chars"] = sum(int(p.get("chars") or 0) for p in ciclo["parts"])
		ciclo["units"] = [u for p in ciclo["parts"] for u in (p.get("units") or [])]
		ciclo["hash"] = _node_hash(ciclo["units"], ciclo["turns"])

	uh = dict(mapa.get("unit_hashes") or {})
	if not uh:
		# Mapa legacy: se rellenan TODOS los hashes (no sólo los del delta), o
		# `map_matches` seguiría fallando y el siguiente pase reconstruiría.
		from red_pill.memento.agentic.fragments import work_units

		for _u in work_units(root / dir_rel):
			uh[_u.key] = "sha256:" + _sha(getattr(_u, "content", ""))
	for u in units:
		uh[u.key] = "sha256:" + _sha(getattr(u, "content", ""))
	mapa["unit_hashes"] = uh
	mapa["source"]["turns_total"] = max(
		int(mapa["source"].get("turns_total") or 0),
		max((int(g[2]) for g in pendientes), default=0),
		max((int(p["turns"][1]) for c in mapa["cycles"] for p in c.get("parts") or []), default=0),
	)
	from red_pill.memento.render import compute_hash, extract_body

	# La foto avanza con el append: el hash del index que el mapa describe.
	_body = extract_body(index_text)
	mapa["source"]["index_hash"] = compute_hash(_body)
	mapa["source"]["body_chars"] = len(_body)
	por_id = {f"{c['id']}/{p['id']}": (c, p) for c in mapa["cycles"] for p in c.get("parts") or []}
	after = []
	for ref in tocados:
		c, p = por_id[ref]
		after.append({"id": ref, "turns": p["turns"], "units": p["units"]})
	mapa.setdefault("history", []).append(
		{
			"at": datetime.now(timezone.utc).isoformat(),
			"by": "delta",
			"op": "delta",
			"level": "part",
			"before": [],
			"after": after,
			"rationale": ("append D-02 (ventana, meta legacy sin verificar)" if plan_info.get("legacy") else "append D-02 (ventana)"),
		}
	)
	errs = validate(mapa)
	if errs:
		raise RuntimeError("append_part: mapa inválido: " + "; ".join(errs[:4]))
	dest = root / dir_rel / "cycles.json"
	tag = datetime.now().strftime("%Y%m%d-%H%M%S")
	(dest.parent / f"cycles.json.bak-{tag}").write_text(dest.read_text(encoding="utf-8"), encoding="utf-8")
	dest.write_text(to_json(mapa), encoding="utf-8")
	logger.info("[delta] %s: +%s (%d chars, %d parte(s))", dir_rel, ", ".join(tocados), sum(len(getattr(u, "content", "")) for u in units), len(tocados))
	return tocados[-1] if tocados else ""


def mark_polaroid_unchanged(registry: Any, source: str, sid: str, root: Path, dir_rel: str, *, units: int) -> bool:
	"""D-14: delta pequeño → la polaroid no se re-sintetiza (se sella el hash).

	**Superado por D-02 (1-dic)**: el pase ya NO la usa —con la parte = ventana,
	la polaroid tiene que cubrir lo que ha entrado—, pero se conserva porque el
	contrato (sellar `distill_hash` sin tocar la polaroid) sigue siendo válido y
	probado para quien lo necesite.

	Devuelve True si se marcó. El caller debe guardar el registry.
	"""
	if units >= POLAROID_UNCHANGED_UNITS:
		return False
	try:
		entry = registry.get(source, sid) or {}
		agentic = dict(entry.get("agentic") or {})
	except Exception:
		return False
	if not agentic:
		return False
	h = entry.get("memento_hash")
	if not h:
		return False
	agentic["distill_hash"] = h
	agentic["polaroid_unchanged"] = True
	agentic["polaroid_unchanged_at"] = datetime.now(timezone.utc).isoformat()
	entry["agentic"] = agentic
	registry.upsert(source, sid, entry)
	return True
