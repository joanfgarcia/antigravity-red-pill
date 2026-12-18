"""Mapa de ciclos y partes (`cycles.json` v2) — SESSION-002.

Solo forma: rangos, hashes, stats e historia. **Nunca** contenido, notas ni
embeddings (eso es derivado y se descarta al re-sintetizar).

Unidades
--------
- **sesión** = libro. `cycles[]` en orden de lectura.
- **ciclo** = unidad de pase (frontera de sueño o límites del agente).
- **parte** = unidad de trabajo (`soft`/`hard`), hija de un ciclo.

Seriales permanentes por nivel: `cycle-001…`, `part-01…`. Nunca se renumeran ni
se reutilizan (un merge crea el siguiente serial).

Desviación consciente (A-01): el RFC llama `raw` al rango canónico, pero hoy no
hay mapeo turno→raw fiable (filas de mensaje ≠ turnos del index). El mapa declara
`turns` como canónico y `raw` queda `null` con `raw_source: "turns"`; cuando el
mapeo exista se rellena sin cambiar el resto del esquema.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 2

RE_CYCLE = re.compile(r"^cycle-(\d{3})$")
RE_PART = re.compile(r"^part-(\d{2})$")

LEVELS = ("cycle", "part")


class MapError(ValueError):
	"""El mapa no cumple el esquema o las reglas de cobertura."""


# ── construcción ─────────────────────────────────────────────────────────────


def _sha_range(turns: Sequence[Any], a: int, b: int) -> str:
	"""sha256 del rango de turnos (canónico y estable)."""
	h = hashlib.sha256()
	for t in turns:
		if a <= int(getattr(t, "ordinal")) <= b:
			h.update(str(getattr(t, "role", "")).encode("utf-8"))
			h.update(b"\x1e")
			h.update(str(getattr(t, "text", "")).encode("utf-8"))
			h.update(b"\x1f")
	return "sha256:" + h.hexdigest()


def build_map(
	session: str,
	*,
	source: str,
	turns: Sequence[Any],
	tree: Sequence[Dict[str, Any]],
	rule: Dict[str, Any],
) -> Dict[str, Any]:
	"""Convierte el árbol del planificador en un mapa v2 válido.

	`tree` es la salida de `memento_cycles.build_tree` (ciclos con `children`
	anidados). Los IDs se asignan aquí, en orden de lectura.
	"""
	ciclos: List[Dict[str, Any]] = []
	for i, c in enumerate(tree, 1):
		cid = f"cycle-{i:03d}"
		partes: List[Dict[str, Any]] = []
		for j, p in enumerate(c["children"], 1):
			pid = f"part-{j:02d}"
			partes.append(
				{
					"id": pid,
					"level": "part",
					"parent": cid,
					"raw": None,
					"turns": list(p["turns"]),
					"chars": int(p["chars"]),
					"hash": p.get("hash") or _sha_range(turns, p["turns"][0], p["turns"][1]),
					"indivisible": bool(p.get("indivisible", False)),
					"over_hard": bool(p.get("over_hard", False)),
				}
			)
		ciclos.append(
			{
				"id": cid,
				"level": "cycle",
				"parent": None,
				"raw": None,
				"turns": list(c["turns"]),
				"chars": int(c["chars"]),
				"day": c.get("day"),
				"hash": _sha_range(turns, c["turns"][0], c["turns"][1]),
				"children": [p["id"] for p in partes],
				"parts": partes,
				"stats": {},
			}
		)

	total = len(turns)
	return {
		"version": SCHEMA_VERSION,
		"session": session,
		"source": {
			"raw": None,
			"raw_msgs": None,
			"raw_hash": None,
			"raw_source": "turns",
			"index": "memento/index.md",
			"index_hash": None,
			"source": source,
			"turns_total": total,
		},
		"rule": dict(rule),
		"cycles": ciclos,
		"history": [],
	}


# ── validación ───────────────────────────────────────────────────────────────


def _err(errors: List[str], msg: str) -> None:
	if msg not in errors:
		errors.append(msg)


def validate(mapa: Dict[str, Any]) -> List[str]:
	"""Errores del mapa (lista vacía = válido). No lanza."""
	errs: List[str] = []
	if mapa.get("version") != SCHEMA_VERSION:
		_err(errs, f"version {mapa.get('version')} ≠ {SCHEMA_VERSION}")
	if not mapa.get("session"):
		_err(errs, "falta session")

	src = mapa.get("source") or {}
	total = src.get("turns_total")
	if not isinstance(total, int) or total <= 0:
		_err(errs, "source.turns_total inválido")
		return errs

	ciclos = mapa.get("cycles")
	if not isinstance(ciclos, list) or not ciclos:
		_err(errs, "sin ciclos")
		return errs

	regla = mapa.get("rule") or {}
	soft = int(regla.get("soft_chars") or 0)
	hard = int(regla.get("hard_chars") or 0)
	bounds_all = str(regla.get("bounds") or "all") == "all"

	vistos: set = set()
	prev_fin = 0
	prev_serial = 0
	for i, c in enumerate(ciclos, 1):
		cid = c.get("id")
		# Los seriales son PERMANENTES: una operación (merge/split/unmerge) deja
		# huecos y no reutiliza ids, así que se exige forma + orden creciente,
		# no contigüidad. La contigüidad que importa es la de TURNOS (abajo).
		m = RE_CYCLE.match(str(cid or ""))
		if not m:
			_err(errs, f"serial de ciclo inválido: {cid}")
		elif int(m.group(1)) <= prev_serial:
			_err(errs, f"{cid}: serial no creciente (antes {prev_serial})")
		else:
			prev_serial = int(m.group(1))
		if c.get("level") != "cycle":
			_err(errs, f"{cid}: level ≠ cycle")
		if cid in vistos:
			_err(errs, f"{cid}: id repetido")
		vistos.add(cid)

		rng = c.get("turns")
		if not _range_ok(rng, total):
			_err(errs, f"{cid}: turns inválido {rng}")
			continue
		if rng[0] != prev_fin + 1:
			_err(errs, f"{cid}: hueco/solape en {prev_fin}→{rng[0]}")
		prev_fin = rng[1]
		if not str(c.get("hash") or "").startswith("sha256:"):
			_err(errs, f"{cid}: hash ausente")
		if int(c.get("chars") or 0) <= 0:
			_err(errs, f"{cid}: chars inválido")

		partes = c.get("parts")
		if not isinstance(partes, list) or not partes:
			_err(errs, f"{cid}: sin partes")
			continue
		ids = [p.get("id") for p in partes]
		if c.get("children") != ids:
			_err(errs, f"{cid}: children {c.get('children')} ≠ parts {ids}")
		vistos_p: set = set()
		prev_p = 0
		for pid in ids:
			mp = RE_PART.match(str(pid or ""))
			if not mp:
				_err(errs, f"{cid}: serial de parte inválido: {pid}")
			elif int(mp.group(1)) <= prev_p:
				_err(errs, f"{cid}: {pid} no creciente (antes {prev_p})")
			else:
				prev_p = int(mp.group(1))
			if pid in vistos_p:
				_err(errs, f"{cid}: {pid} repetido")
			vistos_p.add(pid)

		pos = rng[0]
		for p in partes:
			pid = p.get("id")
			if p.get("level") != "part":
				_err(errs, f"{pid}: level ≠ part")
			if p.get("parent") != cid:
				_err(errs, f"{pid}: parent {p.get('parent')} ≠ {cid}")
			prng = p.get("turns")
			if not _range_ok(prng, total):
				_err(errs, f"{pid}: turns inválido {prng}")
				continue
			if prng[0] != pos:
				_err(errs, f"{pid}: hueco/solape en {pos}→{prng[0]}")
			pos = prng[1] + 1
			if not str(p.get("hash") or "").startswith("sha256:"):
				_err(errs, f"{pid}: hash ausente")
			chars = int(p.get("chars") or 0)
			if chars <= 0:
				_err(errs, f"{pid}: chars inválido")
			if soft and chars > soft and not p.get("indivisible"):
				_err(errs, f"{pid}: {chars} > soft {soft} y no es indivisible")
			if hard and chars > hard and not p.get("over_hard"):
				_err(errs, f"{pid}: {chars} > hard {hard} sin over_hard")
			if p.get("over_hard") and not p.get("indivisible"):
				_err(errs, f"{pid}: over_hard sin indivisible")
		if pos != rng[1] + 1:
			_err(errs, f"{cid}: las partes no cubren {rng} (terminan en {pos - 1})")

	if bounds_all and prev_fin != total:
		_err(errs, f"los ciclos no cubren 1..{total} (terminan en {prev_fin})")
	return errs


def _range_ok(rng: Any, total: int) -> bool:
	if not isinstance(rng, (list, tuple)) or len(rng) != 2:
		return False
	a, b = rng
	if not isinstance(a, int) or not isinstance(b, int):
		return False
	return 1 <= a <= b <= total


# ── hash canónico y serialización ────────────────────────────────────────────


def _canonical(mapa: Dict[str, Any]) -> Dict[str, Any]:
	"""Lo que define la forma: cabecera, regla y nodos. Sin telemetría ni historia."""
	out = {k: mapa.get(k) for k in ("version", "session", "source", "rule")}
	ciclos = []
	for c in mapa.get("cycles") or []:
		cc = {k: v for k, v in c.items() if k != "stats"}
		cc["parts"] = [{k: v for k, v in p.items() if k != "stats"} for p in c.get("parts") or []]
		ciclos.append(cc)
	out["cycles"] = ciclos
	return out


def canonical_hash(mapa: Dict[str, Any]) -> str:
	"""sha256 de la forma canónica (stats e history fuera, a propósito)."""
	blob = json.dumps(_canonical(mapa), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
	return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()


def to_json(mapa: Dict[str, Any]) -> str:
	"""Serialización estable (indent 1, claves ordenadas)."""
	return json.dumps(mapa, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def from_json(texto: str) -> Dict[str, Any]:
	data = json.loads(texto)
	if not isinstance(data, dict):
		raise MapError("el mapa no es un objeto JSON")
	errs = validate(data)
	if errs:
		raise MapError("; ".join(errs))
	return data


# ── operaciones de nivel superior (aún sin GPU) ──────────────────────────────


def leaves(mapa: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
	"""Partes hoja en orden de lectura (las unidades de trabajo)."""
	for c in mapa.get("cycles") or []:
		for p in c.get("parts") or []:
			yield p


def coverage(mapa: Dict[str, Any]) -> Dict[str, Any]:
	"""Resumen de cobertura: turnos cubiertos, ciclos, partes, over_hard."""
	partes = list(leaves(mapa))
	cubiertos = sum(p["turns"][1] - p["turns"][0] + 1 for p in partes)
	total = int((mapa.get("source") or {}).get("turns_total") or 0)
	return {
		"turns_total": total,
		"covered": cubiertos,
		"pct": round(100 * cubiertos / total, 2) if total else 0.0,
		"cycles": len(mapa.get("cycles") or []),
		"parts": len(partes),
		"over_hard": sum(1 for p in partes if p.get("over_hard")),
		"indivisible": sum(1 for p in partes if p.get("indivisible")),
	}


def _history_ids(h: Dict[str, Any]) -> set:
	out = set()
	for key in ("nodes", "before", "after"):
		for x in h.get(key) or []:
			if isinstance(x, dict) and x.get("id"):
				out.add(str(x["id"]))
			elif isinstance(x, str):
				out.add(x)
	return out


def next_cycle_id(mapa: Dict[str, Any]) -> str:
	"""Siguiente serial de ciclo (nunca se reutiliza uno usado en history)."""
	usados = {c.get("id") for c in mapa.get("cycles") or []}
	for h in mapa.get("history") or []:
		usados.update(_history_ids(h))
	n = 1
	while f"cycle-{n:03d}" in usados:
		n += 1
	return f"cycle-{n:03d}"


def _next_part_id(ciclo: Dict[str, Any], mapa: Dict[str, Any]) -> str:
	usados = {p.get("id") for p in ciclo.get("parts") or []}
	for h in mapa.get("history") or []:
		usados.update(_history_ids(h))
	n = 1
	while f"part-{n:02d}" in usados:
		n += 1
	return f"part-{n:02d}"


# ── proyección turno ↔ unidades (para el pase por partes) ────────────────────


_TURN_HEAD = re.compile(r"^## .+ — (Usuario|Asistente|Tool|Peer|None)\s*$")
_REF_LINES = re.compile(r"#l(\d+)-(\d+)")


def turn_line_ranges(index_text: str) -> List[tuple]:
	"""Rangos de línea (1-based, inclusivos) de cada turno del `index.md`.

	Sirve para traducir los rangos de turno del mapa a las unidades reales que
	anota el pase (`work_units`, que hablan en líneas). Si el index no tiene
	turnos reconocibles, devuelve [].
	"""
	lines = index_text.splitlines()
	# Saltar el frontmatter: el cuerpo empieza tras el segundo `---`.
	inicio = 0
	if lines and lines[0].strip() == "---":
		for i in range(1, len(lines)):
			if lines[i].strip() == "---":
				inicio = i + 1
				break
	heads = [i for i in range(inicio, len(lines)) if _TURN_HEAD.match(lines[i])]
	if not heads:
		return []
	ranges: List[tuple] = []
	for idx, h in enumerate(heads):
		fin = (heads[idx + 1] - 1) if idx + 1 < len(heads) else len(lines)
		ranges.append((h + 1, fin))  # 1-based
	return ranges


def units_in_turns(units: Sequence[Any], turn_ranges: Sequence[tuple], turns: Sequence[int]) -> List[Any]:
	"""Unidades de `work_units` que caen dentro de los turnos indicados.

	Una unidad entra si TODAS sus líneas están dentro de la unión de los turnos
	pedidos. Las unidades que cruzan una frontera se excluyen (no se puede
	anotar media unidad sin truncar contenido).
	"""
	por_ordinal = {i: rng for i, rng in enumerate(turn_ranges, 1)}
	cubiertas: set = set()
	for t in turns:
		rng = por_ordinal.get(int(t))
		if rng:
			cubiertas.update(range(rng[0], rng[1] + 1))
	out = []
	for u in units:
		m = _REF_LINES.search(str(getattr(u, "ref", "")))
		if not m:
			continue
		a, b = int(m.group(1)), int(m.group(2))
		if all(n in cubiertas for n in range(a, b + 1)):
			out.append(u)
	return out


def _unit_turns(unit: Any, turn_ranges: Sequence[tuple], total: int) -> tuple:
	"""Rango de turnos que solapa una unidad (por sus líneas)."""
	m = _REF_LINES.search(str(getattr(unit, "ref", "")))
	if not m:
		return (1, total)
	a, b = int(m.group(1)), int(m.group(2))
	primer = ultimo = None
	for i, (x, y) in enumerate(turn_ranges, 1):
		if y < a or x > b:
			continue
		primer = i if primer is None else primer
		ultimo = i
	if primer is None:
		return (1, total)
	return (primer, ultimo)


def build_map_from_units(
	session: str,
	*,
	source: str,
	turns_total: int,
	units: Sequence[Any],
	turn_ranges: Sequence[tuple],
	cycle_spans: Sequence[tuple],
	rule: Dict[str, Any],
) -> Dict[str, Any]:
	"""Mapa v2 con cortes de parte en **frontera de unidad** (D-15).

	- Cada unidad se asigna al ciclo que contiene su primer turno.
	- Dentro del ciclo, se agrupan unidades contiguas hasta `soft_chars`; una
	unidad sola por encima del soft es una parte `indivisible` (y `over_hard`
	si pasa el hard).
	- Los rangos declarados son la proyección contigua de lo que cubren las
	unidades: nunca se parte una unidad para cuadrar una frontera.
	"""
	soft = int(rule.get("soft_chars") or 0)
	hard = int(rule.get("hard_chars") or 0)
	spans = [tuple(int(x) for x in s) for s in cycle_spans]
	if not spans:
		spans = [(1, turns_total)]

	def _ciclo_de(t: int) -> int:
		for i, (a, b) in enumerate(spans):
			if a <= t <= b:
				return i
		return 0 if t < spans[0][0] else len(spans) - 1

	por_ciclo: List[List[Any]] = [[] for _ in spans]
	for u in units:
		ini, _fin = _unit_turns(u, turn_ranges, turns_total)
		por_ciclo[_ciclo_de(ini)].append(u)

	ciclos: List[Dict[str, Any]] = []
	pos = 1
	for i, (span, grupo) in enumerate(zip(spans, por_ciclo), 1):
		if not grupo:
			continue  # ciclo sin unidades: no se materializa
		cid = f"{i:03d}"
		# Agrupa unidades contiguas hasta el soft.
		bloques: List[List[Any]] = []
		actual: List[Any] = []
		tam = 0
		for u in grupo:
			n = len(str(getattr(u, "content", "")))
			if actual and soft and tam + n > soft:
				bloques.append(actual)
				actual, tam = [], 0
			actual.append(u)
			tam += n
		if actual:
			bloques.append(actual)

		partes: List[Dict[str, Any]] = []
		for j, bloque in enumerate(bloques, 1):
			chars = sum(len(str(getattr(u, "content", ""))) for u in bloque)
			fin = max(_unit_turns(u, turn_ranges, turns_total)[1] for u in bloque)
			fin = max(fin, pos)
			h = hashlib.sha256()
			for u in bloque:
				h.update(str(getattr(u, "content", "")).encode("utf-8"))
				h.update(b"\x1f")
			partes.append(
				{
					"id": f"part-{j:02d}",
					"level": "part",
					"parent": f"cycle-{cid}",
					"raw": None,
					"turns": [pos, fin],
					"chars": chars,
					"hash": "sha256:" + h.hexdigest(),
					"indivisible": len(bloque) == 1 and soft > 0 and chars > soft,
					"over_hard": bool(hard > 0 and chars > hard),
					"units": [str(getattr(u, "key", "")) for u in bloque],
				}
			)
			pos = fin + 1
		if not partes:
			continue
		hc = hashlib.sha256()
		for p in partes:
			hc.update(p["hash"].encode("utf-8"))
		ciclos.append(
			{
				"id": f"cycle-{cid}",
				"level": "cycle",
				"parent": None,
				"raw": None,
				"turns": [partes[0]["turns"][0], partes[-1]["turns"][1]],
				"chars": sum(p["chars"] for p in partes),
				"day": None,
				"hash": "sha256:" + hc.hexdigest(),
				"children": [p["id"] for p in partes],
				"parts": partes,
				"stats": {},
			}
		)

	# Cobertura declarada 1..N (bounds all): la primera parte empieza en 1 y la
	# última llega al final. Es una proyección, no un recorte de contenido.
	if ciclos:
		ciclos[0]["parts"][0]["turns"][0] = 1
		ciclos[0]["turns"][0] = 1
		ultimo = ciclos[-1]["parts"][-1]
		ultimo["turns"][1] = max(ultimo["turns"][1], turns_total)
		ciclos[-1]["turns"][1] = ultimo["turns"][1]

	# Renumera ciclos si alguno quedó vacío (serie contigua y permanente).
	for i, c in enumerate(ciclos, 1):
		c["id"] = f"cycle-{i:03d}"
		for p in c["parts"]:
			p["parent"] = c["id"]

	return {
		"version": SCHEMA_VERSION,
		"session": session,
		"source": {
			"raw": None,
			"raw_msgs": None,
			"raw_hash": None,
			"raw_source": "units",
			"index": "memento/index.md",
			"index_hash": None,
			"source": source,
			"turns_total": turns_total,
			"units_total": len(units),
		},
		"rule": dict(rule),
		# D-13: huella por unidad. Un append re-renderiza la última unidad sin
		# cambiar su key; sin esto no se puede saber si su contenido cambió.
		"unit_hashes": {u.key: "sha256:" + hashlib.sha256(str(getattr(u, "content", "")).encode("utf-8")).hexdigest() for u in units},
		"cycles": ciclos,
		"history": [],
	}


# ── operaciones de forma (merge / split / unmerge) ───────────────────────────


_RE_REF = re.compile(r"^(?:cycle-(\d{3})|c(\d{1,3}))(?:[./]part-(\d{2})|[./]p(\d{1,2}))?$")


def _node_hash(units: Sequence[str], turns: Sequence[int]) -> str:
	blob = json.dumps({"units": list(units), "turns": list(turns)}, separators=(",", ":"), ensure_ascii=False)
	return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()


def resolve_ref(mapa: Dict[str, Any], ref: str) -> tuple:
	"""Resuelve `c02`, `c02.p03`, `cycle-002` o `cycle-002/part-01` → (ciclo, parte|None)."""
	m = _RE_REF.match(str(ref or "").strip())
	if not m:
		raise MapError(f"referencia inválida: {ref!r} (usa c02 o c02.p03)")
	ciclo_id = f"cycle-{int(m.group(1) or m.group(2)):03d}"
	ciclo = next((c for c in mapa.get("cycles") or [] if c.get("id") == ciclo_id), None)
	if ciclo is None:
		raise MapError(f"ciclo inexistente: {ciclo_id}")
	part_n = m.group(3) or m.group(4)
	if not part_n:
		return ciclo, None
	parte = next((p for p in ciclo.get("parts") or [] if p.get("id") == f"part-{int(part_n):02d}"), None)
	if parte is None:
		raise MapError(f"parte inexistente: {ciclo_id}/part-{int(part_n):02d}")
	return ciclo, parte


def _hist_entry(op, level, before, after, rationale, by) -> Dict[str, Any]:
	from datetime import datetime, timezone

	def _limpio(n: Dict[str, Any]) -> Dict[str, Any]:
		return {k: v for k, v in n.items() if k != "stats"}

	return {
		"at": datetime.now(timezone.utc).isoformat(),
		"by": by or "operator",
		"op": op,
		"level": level,
		"before": [_limpio(n) for n in before],
		"after": [_limpio(n) for n in after],
		"rationale": rationale or "",
	}


def _usados(mapa: Dict[str, Any]) -> set:
	usados: set = set()
	for c in mapa.get("cycles") or []:
		usados.add(str(c.get("id")))
		for p in c.get("parts") or []:
			usados.add(str(p.get("id")))
	for h in mapa.get("history") or []:
		usados.update(_history_ids(h))
	return usados


def merge_nodes(
	mapa: Dict[str, Any],
	refs: Sequence[str],
	*,
	into: str = "",
	rationale: str = "",
	by: str = "operator",
) -> Dict[str, Any]:
	"""Fusiona hermanos contiguos en un nodo nuevo (no reutiliza seriales).

	Muta `mapa` y devuelve el nodo creado. Los derivados de los orígenes y del
	nodo nuevo quedan sin `stats`: su forma cambió y hay que re-sintetizarlos.
	"""
	if len(refs) < 2:
		raise MapError("merge necesita al menos dos nodos")
	resueltos = [resolve_ref(mapa, r) for r in refs]
	niveles = {"part" if p is not None else "cycle" for _c, p in resueltos}
	if len(niveles) != 1:
		raise MapError("no se pueden mezclar ciclos y partes en un merge")
	level = niveles.pop()
	nodos = [p if level == "part" else c for c, p in resueltos]
	nodos.sort(key=lambda n: n["turns"][0])

	if level == "part":
		padres = {n.get("parent") for n in nodos}
		if len(padres) != 1:
			raise MapError("solo se fusionan partes hermanas (mismo ciclo)")
		ciclo, _ = resueltos[0]
		contenedor, contenedor_id = ciclo["parts"], ciclo["id"]
	else:
		contenedor, contenedor_id = mapa["cycles"], None
	# Sin huecos: un merge que deja un turno fuera rompería la cobertura.
	for a, b in zip(nodos, nodos[1:]):
		if b["turns"][0] != a["turns"][1] + 1:
			raise MapError(f"merge no contiguo: {a['id']} termina en {a['turns'][1]} y {b['id']} empieza en {b['turns'][0]}")

	usados = _usados(mapa)
	if into:
		m = RE_CYCLE.match(into) if level == "cycle" else RE_PART.match(into)
		if not m:
			raise MapError(f"id destino inválido: {into}")
		nuevo_id = into
	elif level == "cycle":
		nuevo_id = next_cycle_id(mapa)
	else:
		nuevo_id = _next_part_id(ciclo, mapa)
	if nuevo_id in usados:
		raise MapError(f"serial ya usado: {nuevo_id}")

	turns = [nodos[0]["turns"][0], nodos[-1]["turns"][1]]
	chars = sum(int(n.get("chars") or 0) for n in nodos)
	units = [u for n in nodos for u in (n.get("units") or [])]

	if level == "part":
		regla = mapa.get("rule") or {}
		hard = int(regla.get("hard_chars") or 0)
		nuevo: Dict[str, Any] = {
			"id": nuevo_id,
			"level": "part",
			"parent": contenedor_id,
			"turns": turns,
			"chars": chars,
			"units": units,
			"hash": _node_hash(units, turns),
			"indivisible": True,
			"over_hard": bool(hard and chars > hard),
			"stats": {},
			"raw": None,
		}
		destino = contenedor
	else:
		partes = [p for n in nodos for p in (n.get("parts") or [])]
		for i, p in enumerate(partes, 1):
			p["id"] = f"part-{i:02d}"
			p["parent"] = nuevo_id
			p["stats"] = {}
		nuevo = {
			"id": nuevo_id,
			"level": "cycle",
			"parent": None,
			"turns": turns,
			"chars": chars,
			"units": units,
			"hash": _node_hash(units, turns),
			"parts": partes,
			"children": [p["id"] for p in partes],
			"day": nodos[0].get("day"),
			"stats": {},
			"raw": None,
		}
		destino = mapa["cycles"]

	pos = destino.index(nodos[0])
	for n in nodos:
		destino.remove(n)
	destino.insert(pos, nuevo)
	if level == "part":
		ciclo["children"] = [p["id"] for p in ciclo["parts"]]
	mapa.setdefault("history", []).append(_hist_entry("merge", level, nodos, [nuevo], rationale, by))
	return nuevo


def split_node(
	mapa: Dict[str, Any],
	ref: str,
	boundaries: Sequence[Sequence[int]],
	*,
	unit_turns: Dict[str, Sequence[int]] | None = None,
	unit_chars: Dict[str, int] | None = None,
	rationale: str = "",
	by: str = "operator",
) -> List[Dict[str, Any]]:
	"""Parte un nodo por fronteras de turno (nunca parte una unidad, D-15)."""
	ciclo, parte = resolve_ref(mapa, ref)
	if parte is None:
		raise MapError("split opera sobre una parte (usa c02.p03)")
	cortes = [(int(a), int(b)) for a, b in boundaries]
	if not cortes or cortes[0][0] != parte["turns"][0] or cortes[-1][1] != parte["turns"][1]:
		raise MapError(f"las fronteras deben cubrir {parte['turns']}")
	for (a1, b1), (a2, _b2) in zip(cortes, cortes[1:]):
		if a2 != b1 + 1:
			raise MapError(f"fronteras no contiguas: {b1}→{a2}")
	units = list(parte.get("units") or [])
	asignadas: List[List[str]] = [[] for _ in cortes]
	for u in units:
		rng = (unit_turns or {}).get(u)
		if not rng:
			if len(cortes) > 1:
				raise MapError(f"sin rango de turnos para la unidad {u}: no se puede partir sin partirla")
			asignadas[0].append(u)
			continue
		a, b = int(rng[0]), int(rng[1])
		for ca, cb in cortes[:-1]:
			if a <= cb < b:
				raise MapError(f"la frontera {cb} parte la unidad {u} ({a}-{b})")
		idx = next((i for i, (ca, cb) in enumerate(cortes) if ca <= a <= cb), None)
		if idx is None:
			raise MapError(f"la unidad {u} ({a}-{b}) cae fuera de las fronteras")
		asignadas[idx].append(u)

	nuevas: List[Dict[str, Any]] = []
	for (a, b), us in zip(cortes, asignadas):
		if not us:
			raise MapError(f"la parte {a}-{b} quedaría sin unidades")
		chars = sum(int((unit_chars or {}).get(u) or 0) for u in us) if unit_chars else int(parte.get("chars") or 0) * len(us) // max(1, len(units))
		nuevas.append(
			{
				"id": _next_part_id({**ciclo, "parts": [*ciclo["parts"], *nuevas]}, mapa),
				"level": "part",
				"parent": ciclo["id"],
				"turns": [a, b],
				"chars": max(1, chars),
				"units": us,
				"hash": _node_hash(us, [a, b]),
				"indivisible": False,
				"over_hard": False,
				"stats": {},
				"raw": None,
			}
		)

	pos = ciclo["parts"].index(parte)
	ciclo["parts"].remove(parte)
	for i, n in enumerate(nuevas):
		ciclo["parts"].insert(pos + i, n)
	ciclo["children"] = [p["id"] for p in ciclo["parts"]]
	ciclo["chars"] = sum(int(p.get("chars") or 0) for p in ciclo["parts"])
	mapa.setdefault("history", []).append(_hist_entry("split", "part", [parte], nuevas, rationale, by))
	return nuevas


def unmerge_node(mapa: Dict[str, Any], ref: str, *, rationale: str = "", by: str = "operator") -> List[Dict[str, Any]]:
	"""Deshace el último merge/split de ese nodo restaurando su forma previa."""
	ciclo, parte = resolve_ref(mapa, ref)
	nodo = parte if parte is not None else ciclo
	entry = None
	for h in reversed(mapa.get("history") or []):
		if h.get("op") not in ("merge", "split"):
			continue
		if any(str(n.get("id")) == str(nodo.get("id")) for n in (h.get("after") or []) if isinstance(n, dict)):
			entry = h
			break
	if entry is None:
		raise MapError(f"{nodo['id']} no tiene un merge/split del que deshacer")
	before = [dict(n) for n in entry.get("before") or []]
	for n in before:
		n["stats"] = {}
		if n.get("level") == "cycle":
			for p in n.get("parts") or []:
				p["stats"] = {}
	contendor = mapa["cycles"] if nodo.get("level") == "cycle" else ciclo["parts"]
	# Un split crea VARIOS nodos en `after`: deshacerlo exige quitarlos todos, no
	# solo el que se nombró (dejar hermanos huérfanos rompería la cobertura).
	vivos = {str(n.get("id")) for n in contendor}
	objetivo = [str(n.get("id")) for n in entry.get("after") or [] if isinstance(n, dict)]
	faltan = [i for i in objetivo if i not in vivos]
	if faltan:
		raise MapError(f"no se puede deshacer: faltan nodos de la operación {faltan}")
	pos = min(contendor.index(n) for n in list(contendor) if str(n.get("id")) in objetivo)
	for n in [n for n in list(contendor) if str(n.get("id")) in objetivo]:
		contendor.remove(n)
	for i, n in enumerate(before):
		contendor.insert(pos + i, n)
	if nodo.get("level") != "cycle":
		ciclo["children"] = [p["id"] for p in ciclo["parts"]]
	if nodo.get("level") == "cycle":
		for c in mapa["cycles"]:
			for p in c.get("parts") or []:
				p["parent"] = c["id"]
			c["children"] = [p["id"] for p in c.get("parts") or []]
	mapa.setdefault("history", []).append(_hist_entry("unmerge", nodo.get("level") or "part", [nodo], before, rationale, by))
	return before


def part_done(
	root: Path,
	dir_rel: str,
	part: Dict[str, Any],
	part_id: str,
	*,
	engine: str = "",
	prompt: str = "",
) -> bool:
	"""¿Está hecha esta parte con el MISMO contrato? (idempotencia del pase).

	Una parte con unidades fallidas (`degraded`/`failed_units`) NO está hecha:
	hay que reintentarla. Sin esta condición, `_ya_hecha` la daba por buena y el
	split fallido no se reintentaba nunca.
	"""
	path = Path(root) / dir_rel / "annotate" / "_parts" / (part_id.replace("/", "__") + ".json")
	if not path.exists():
		return False
	files = set(part.get("units") or [])
	if not files:
		return False
	try:
		data = json.loads(path.read_text(encoding="utf-8"))
	except (OSError, json.JSONDecodeError):
		return False
	if set(data.get("units") or []) != files or not data.get("input_hash"):
		return False
	# Un re-render puede cambiar el material sin cambiar las claves de unidad
	# (mismo `index`, distinto contenido): la parte vieja hay que rehacerla. Sin
	# esta comprobación `_ya_hecha` la daba por buena, nadie la re-anotaba y
	# `close_from_parts` se bloqueaba por «unidad cambiada» para siempre
	# (ventana abierta por el arreglo del adaptador opencode, 2026-12-14).
	try:
		from red_pill.memento.agentic.fragments import work_units

		_ahora = {
			u.key: "sha256:" + hashlib.sha256(str(u.content).encode("utf-8")).hexdigest()
			for u in work_units(Path(root) / dir_rel)
		}
	except Exception:
		_ahora = {}
	_guardadas = {str(k): str(v) for k, v in (data.get("unit_hashes") or {}).items()}
	_mapa_uh: Dict[str, str] = {}
	_reconstruido = False
	if len(_guardadas) < len(files):
		# Partes anteriores al contrato de `unit_hashes` (1-dic): la foto del
		# render con el que se anotaron vive en `cycles.json`. Sin este respaldo
		# una parte legacy se daba por hecha para siempre aunque el material
		# hubiera cambiado, y `close_from_parts` la bloqueaba por «unidad
		# cambiada» (ses_dd2a82, 1-dic → 2-dic). El contrato real es el hash de
		# la parte; el mapa solo es respaldo para las unidades que no lo tienen.
		# Si el mapa se reconstruyó (`unit_hashes_prev`), la foto válida para
		# una parte legacy es la del mapa ANTERIOR: la del mapa fresco es el
		# render nuevo y darla por buena la marcaba hecha sin re-anotarla
		# (ses_dd2a82, 17-dic: 3 notas / 7,6 % de cobertura noche tras noche).
		try:
			_mapa = json.loads((Path(root) / dir_rel / "cycles.json").read_text(encoding="utf-8"))
			_reconstruido = "unit_hashes_prev" in _mapa
			_fuente_uh = _mapa.get("unit_hashes_prev") if _reconstruido else _mapa.get("unit_hashes")
			_mapa_uh = {str(k): str(v) for k, v in (_fuente_uh or {}).items()}
		except (OSError, json.JSONDecodeError):
			_mapa_uh = {}
	for unit in files:
		ref = _guardadas.get(str(unit)) or _mapa_uh.get(str(unit))
		if not ref and _reconstruido:
			return False
		if ref and _ahora and _ahora.get(str(unit)) != ref:
			return False
	if not _guardadas and set(files) == {"index"} and data.get("input_hash"):
		# Partes legacy de sesiones whole (`index` es TODO el cuerpo): su
		# `input_hash` de sesión es directamente el hash del material de la
		# parte. Si el index se re-escribió (y el mapa ya se reconstruyó sin
		# `unit_hashes_prev`, como ses_dd2a82 el 17-dic) esto delata la parte
		# vieja igual: las notas de 27 líneas sobre un index de 198 no cubren.
		try:
			from red_pill.memento.agentic.annotate import session_input_hash

			_hoy, _ = session_input_hash(Path(root), dir_rel, [])
		except Exception:
			_hoy = None
		if _hoy and str(data.get("input_hash")) != str(_hoy):
			return False
	if data.get("degraded") or data.get("failed_units"):
		return False
	# El motor y el prompt son PROCEDENCIA, no frescura: una parte anotada con
	# otro motor sigue hecha (re-anotarla por un cambio de motor rehace la sesión
	# entera: 45 notas, medido 1-dic). La diferencia se registra para que no sea
	# silenciosa (la guarda de MECH-001 era contra un pase que se creía K2 y
	# anotaba con granite). `MEMENTO_PART_DONE_STRICT` recupera el contrato
	# estricto para migraciones deliberadas.
	import red_pill.config as cfg

	strict = bool(getattr(cfg, "MEMENTO_PART_DONE_STRICT", False))
	if engine and data.get("engine") and data.get("engine") != engine:
		if strict:
			return False
		logger.warning("[part_done] %s anotada con %s, el pase usa %s: se conserva", part_id, data.get("engine"), engine)
	if prompt and data.get("prompt") and data.get("prompt") != prompt:
		if strict:
			return False
		logger.warning("[part_done] %s anotada con otro prompt: se conserva", part_id)
	return True


def degraded_parts(root: Path, dir_rel: str) -> Dict[str, int]:
	"""Partes con unidades fallidas SIN cuarentena declarada → {part_id: intentos}.

	S-06 (2-dic-2026): en modo parte la verdad de «esta sesión está hecha» vive
	en `_parts/`, no en `_meta.json`. Una `_meta` vieja (o del pase whole) sana
	y una hoja herida convivían sin que nadie mirase la hoja: el nocturno daba
	la sesión por fresca, `close-parts` se bloqueaba con ella cada noche y el
	estado era estable y silencioso (`e87060c6`, 3 bloqueadas por noche).
	`part_done` ya negaba la hoja; faltaba que la sesión volviera a la cola para
	que alguien la emitiera.

	Devuelve también los intentos acumulados de sus unidades fallidas (el
	`tries` que sella el pase) para que el llamante pueda acotar el reintento
	sin inventarse la política: `MEMENTO_PART_MAX_TRIES` decide cuándo parar.
	"""
	partes = Path(root) / dir_rel / "annotate" / "_parts"
	if not partes.is_dir():
		return {}
	salida: Dict[str, int] = {}
	for ficha in partes.glob("*.json"):
		try:
			data = json.loads(ficha.read_text(encoding="utf-8"))
		except (OSError, json.JSONDecodeError):
			continue
		failed = {str(u) for u in (data.get("failed_units") or [])}
		cuarentena = {str(u) for u in (data.get("quarantined") or {})}
		if not (data.get("degraded") or failed):
			continue
		if failed and failed <= cuarentena:
			continue  # hueco declarado, no herida: el cierre lo admite
		tries = data.get("tries") or {}
		intentos = max((int(v or 0) for v in tries.values()), default=0) if isinstance(tries, dict) else 0
		salida[str(data.get("part") or ficha.stem)] = intentos
	return salida
