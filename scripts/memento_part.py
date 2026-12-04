#!/usr/bin/env python3
"""Anota una sesión **por partes** (SESSION-002 / D-15).

El mapa `cycles.json` (generado con `memento_cycles.py map --write`) dice qué
unidades forman cada parte. Este script anota una parte —solo sus unidades—,
sella su resultado en `annotate/_parts/` y escribe la telemetría en el nodo.
La sesión **no** se cierra (`_meta.json`) hasta que se cierra la última parte
con `--finalize`.

	idempotente: si la parte ya está anotada con el mismo input_hash + prompt +
	engine, no se llama al modelo.

	uv run python scripts/memento_part.py --session opencode:ses_x --list
	uv run python scripts/memento_part.py --session opencode:ses_x --part cycle-001/part-01
	uv run python scripts/memento_part.py --session opencode:ses_x --all
	uv run python scripts/memento_part.py --session opencode:ses_x --finalize
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from red_pill.memento import get_memento_root  # noqa: E402
from red_pill.memento.cycles import leaves, validate  # noqa: E402
from red_pill.memento.record import write_json_atomic  # noqa: E402
from red_pill.memento.registry import MementoRegistry  # noqa: E402


def _load_map(root: Path, dir_rel: str) -> Dict[str, Any]:
	path = root / dir_rel / "cycles.json"
	if not path.exists():
		raise SystemExit(f"sin cycles.json en {dir_rel}: genera el mapa con `memento_cycles.py map --write`")
	data = json.loads(path.read_text(encoding="utf-8"))
	errs = validate(data)
	if errs:
		raise SystemExit("cycles.json inválido: " + "; ".join(errs[:5]))
	return data


def _part_node(mapa: Dict[str, Any], part_id: str) -> Dict[str, Any]:
	for p in leaves(mapa):
		if f"{p['parent']}/{p['id']}" == part_id:
			return p
	raise SystemExit(f"parte desconocida: {part_id}")


def _part_path(root: Path, dir_rel: str, part_id: str) -> Path:
	return root / dir_rel / "annotate" / "_parts" / (part_id.replace("/", "__") + ".json")


def _ya_hecha(root: Path, dir_rel: str, part: Dict[str, Any], part_id: str, *, engine: str = "", prompt: str = "") -> bool:
	from red_pill.memento.cycles import part_done

	return part_done(root, dir_rel, part, part_id, engine=engine, prompt=prompt)


def _annotate(root: Path, dir_rel: str, sid: str, source: str, transport, *, unit_keys=None, part_id=None) -> float:
	from red_pill.memento.agentic.annotate import annotate_session

	return annotate_session(root, dir_rel, sid, source, transport, unit_keys=unit_keys, part_id=part_id)


def _seal_wound(
	root: Path,
	dir_rel: str,
	pid: str,
	units: Sequence[str],
	engine: str,
	prompt: str,
	exc: BaseException,
) -> Dict[str, Any]:
	"""Sella la herida de una parte que abortó y devuelve el nodo escrito.

	`tries` por unidad (1-dic): una herida que no se cura tiene que doler más
	que la primera noche. Sin contador el informe leía 1 para siempre y `stuck`
	nunca avisaba — y el nocturno seguía reintentando en bucle, invisible.
	"""
	from red_pill.memento.agentic.annotate import session_input_hash
	from red_pill.memento.record import write_json_atomic

	h_wound = session_input_hash(root, dir_rel, [])[0]
	prev: Dict[str, Any] = {}
	try:
		prev = json.loads(_part_path(root, dir_rel, pid).read_text(encoding="utf-8"))
	except (OSError, json.JSONDecodeError):
		prev = {}
	prev_tries = prev.get("tries") or {}
	nodo = {
		"part": pid,
		"units": list(units),
		"notas": 0,
		"engine": engine,
		"prompt": prompt,
		"input_hash": h_wound or "",
		"at": datetime.now(timezone.utc).isoformat(),
		"degraded": True,
		"failed_units": list(units),
		"tries": {u: int(prev_tries.get(u) or 0) + 1 for u in units},
		"error": f"{type(exc).__name__}: {str(exc)[:400]}",
	}
	write_json_atomic(_part_path(root, dir_rel, pid), nodo)
	return nodo


def cmd_list(root: Path, dir_rel: str, mapa: Dict[str, Any]) -> int:
	for c in mapa["cycles"]:
		for p in c["parts"]:
			pid = f"{c['id']}/{p['id']}"
			hecha = _ya_hecha(root, dir_rel, p, pid)
			stats = p.get("stats") or {}
			nota = f"{stats.get('notes', '?')} notas" if stats else "sin anotar"
			print(
				f"  {pid:<22} turnos {p['turns'][0]}–{p['turns'][1]:<7} {p['chars']:>7,} chars · {len(p.get('units') or [])} unidades · {'✅' if hecha else '·'} {nota}"
			)
	return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	parser.add_argument("--session", required=True, help="source:ses_x")
	parser.add_argument("--root", type=Path, default=None, help="Raíz Memento (def: la configurada; para A/B sobre una copia)")
	parser.add_argument("--part", default=None, help="cycle-001/part-01")
	parser.add_argument("--all", action="store_true", help="Anota todas las partes pendientes")
	parser.add_argument("--list", action="store_true", help="Lista partes y su estado")
	parser.add_argument("--finalize", action="store_true", help="Cierra la sesión (notas + _meta + poda)")
	parser.add_argument(
		"--close-from-parts",
		action="store_true",
		help="Cierra desde _parts/ sin volver a llamar al modelo (tras un pase por partes)",
	)
	parser.add_argument("--force", action="store_true", help="Re-anota aunque esté hecha")
	args = parser.parse_args(argv)

	root = Path(args.root).expanduser() if args.root else get_memento_root()
	# La task decide el modelo: sin esto el daemon sirve su perfil por defecto
	# (medido: granite_4_2_8b en vez de K2 en el escalón 2).
	os.environ.setdefault("RP_LLM_TASK", "annotate")
	registry = MementoRegistry()
	# Resolución del registro (mismo criterio que el resto del pase).
	source, _, sid = args.session.partition(":")
	if not sid:
		source, sid = "", args.session
	fila = None
	for s, rows in (registry.state.get("registry") or {}).items():
		if source and s != source:
			continue
		for i, entry in rows.items():
			# El registry guarda `source:ses_x` como session_id (a veces con el
			# prefijo duplicado según el exportador): acepta las tres formas.
			if i == args.session or i == sid or i.split(":")[-1] == sid:
				fila = (s, i, entry)
				break
		if fila:
			break
	if fila is None:
		raise SystemExit(f"sesión no encontrada: {args.session}")
	_src, sid_full, entry = fila
	dir_rel = entry["dir"]
	mapa = _load_map(root, dir_rel)

	if args.list:
		return cmd_list(root, dir_rel, mapa)

	from red_pill.memento.agentic import http_transport, llm_available

	if args.close_from_parts:
		from red_pill.memento.agentic.annotate import close_from_parts

		maxsig = close_from_parts(root, dir_rel, sid_full, _src)
		print(f"{args.session}: cerrada desde partes (max_significance={maxsig:.2f})")
		return 0

	if args.finalize:
		if not llm_available():
			raise SystemExit("LLM no disponible")
		_annotate(root, dir_rel, sid_full, _src, http_transport)
		print(f"{args.session}: sesión cerrada (_meta.json + poda)")
		return 0

	partes = list(leaves(mapa))
	if args.part:
		partes = [_part_node(mapa, args.part)]
	elif not args.all:
		raise SystemExit("usa --list, --part, --all o --finalize")

	if not llm_available():
		raise SystemExit("LLM no disponible")

	from red_pill.memento.agentic import runtime as _rt

	engine_vigente = _rt.served_engine()
	prompt_vigente = _rt.annotate_prompt_version()
	hechas = 0
	fallos = 0
	for p in partes:
		pid = f"{p['parent']}/{p['id']}"
		if not args.force and _ya_hecha(root, dir_rel, p, pid, engine=engine_vigente, prompt=prompt_vigente):
			print(f"  {pid}: ya anotada — skip")
			continue
		t0 = time.monotonic()
		try:
			_annotate(root, dir_rel, sid_full, _src, http_transport, unit_keys=p.get("units") or [], part_id=pid)
		except Exception as exc:  # noqa: BLE001 — un cuelgue no puede tumbar el resto
			fallos += 1
			p["stats"] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}", "at": datetime.now(timezone.utc).isoformat()}
			# 1-dic: sin nodo de parte, un fallo de extracción solo vivía en
			# `stats` — el cierre no lo veía y T-06 tampoco. Se sella la herida
			# (degraded + unidades + `tries`) para que se reintente Y se señale.
			_seal_wound(root, dir_rel, pid, list(p.get("units") or []), engine_vigente, prompt_vigente, exc)
			write_json_atomic(root / dir_rel / "cycles.json", mapa)
			print(f"  {pid}: FALLÓ ({type(exc).__name__}) — herida sellada; se reintentará")
			continue
		secs = round(time.monotonic() - t0, 1)
		meta = json.loads(_part_path(root, dir_rel, pid).read_text(encoding="utf-8"))
		degraded = bool(meta.get("degraded") or meta.get("failed_units"))
		p["stats"] = {
			"notes": int(meta.get("notas") or 0),
			"annotate_s": secs,
			"s_per_1k": round(secs / (p["chars"] / 1000), 2) if p.get("chars") else None,
			"engine": meta.get("engine"),
			"prompt": meta.get("prompt"),
			"at": meta.get("at"),
		}
		if degraded:
			# Una parte con un chunk fallido NO está hecha, aunque haya escrito
			# notas de las demás unidades. Sin esto, `--all` decía "0 fallidas" y
			# el cierre era el primero en enterarse (smoke T-01, 1-dic).
			p["stats"]["degraded"] = True
			p["stats"]["failed_units"] = meta.get("failed_units") or []
			fallos += 1
			write_json_atomic(root / dir_rel / "cycles.json", mapa)
			print(f"  {pid}: DEGRADADA ({len(meta.get('failed_units') or [])} unidad(es)) — {p['stats']['notes']} notas; se reintentará")
			continue
		mapa.setdefault("history", []).append({"op": "annotate", "part": pid, "at": meta.get("at"), "seconds": secs})
		write_json_atomic(root / dir_rel / "cycles.json", mapa)
		hechas += 1
		print(f"  {pid}: {p['stats']['notes']} notas en {secs}s")

	print(f"{args.session}: {hechas} parte(s) anotada(s), {fallos} fallida(s)")
	return 1 if fallos else 0


if __name__ == "__main__":
	raise SystemExit(main())
