#!/usr/bin/env python3
"""Planificación de ciclos y partes de Memento (SESSION-002).

Mide lo que queda pendiente de sintetizar y **prepara la hoja** de cada sesión
antes de tocarla: ciclos (frontera de sueño o la que fije el agente), partes
≤ `max_chars`, rangos de turno, tamaño, notas y tiempo estimados, y el coste
agregado del backlog.

No escribe en el árbol Memento ni ejecuta modelo: el plan vive en el directorio
de estado (`state/memento_cycles/plan/`). Los rangos son *proyectados*: el pase
real los confirma con los datos finales (o los sustituye si el raw creció).

	uv run python scripts/memento_cycles.py plan --pending
	uv run python scripts/memento_cycles.py plan --sessions opencode:ses_x
	uv run python scripts/memento_cycles.py plan --pending --boundaries-file cortes.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

import memento_segments as seg  # noqa: E402


def _part_chars() -> int:
	"""Parte = lo que ve el modelo (D-02). Config, nunca un número disperso."""
	import red_pill.config as cfg

	return int(getattr(cfg, "MEMENTO_CYCLES_PART_CHARS", 8000) or 8000)


DEFAULT_SOFT_CHARS = _part_chars()
DEFAULT_HARD_CHARS = 90_000


def _root() -> Path:
	from red_pill.memento import get_memento_root

	return get_memento_root()


def _state_dir() -> Path:
	from red_pill.core.paths import get_state_dir

	return get_state_dir()


def _hash_turns(turns: Sequence[seg.Turn]) -> str:
	body = seg.blocks_body(turns).encode("utf-8")
	return "sha256:" + hashlib.sha256(body).hexdigest()


def _load_boundaries(path: Optional[Path]) -> Optional[Dict[str, Any]]:
	if not path:
		return None
	data = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
	cycles = data.get("cycles") or data.get("boundaries")
	if not cycles:
		raise SystemExit(f"{path}: falta `cycles`/`boundaries` (lista de [inicio, fin])")
	return data


def build_tree(
	turns: Sequence[seg.Turn],
	*,
	sleep_cut: str = seg.DEFAULT_SLEEP_CUT,
	gap_hours: float = seg.DEFAULT_GAP_HOURS,
	max_chars: int = DEFAULT_SOFT_CHARS,
	hard_chars: int = DEFAULT_HARD_CHARS,
	boundaries: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
	"""Ciclos (frontera de sueño o límites del agente) y sus partes.

	Dos umbrales, como en el resto del pipeline:

	- **soft** (`max_chars`): objetivo. Se cierra la parte cuando añadir el
	siguiente turno lo pasaría.
	- **hard** (`hard_chars`): techo que no se debe cruzar. Solo lo supera un
	**turno indivisible** (`indivisible: true`): nunca se trunca ni se parte un
	mensaje para cumplirlo. El plan lo marca `over_hard` y el pase lo respeta.
	"""
	if boundaries:
		spans = [tuple(int(x) for x in b) for b in (boundaries.get("cycles") or boundaries.get("boundaries") or [])]
		if spans[0][0] != 1 or spans[-1][1] != len(turns):
			raise SystemExit(f"límites no cubren 1..{len(turns)}: {spans[0]} … {spans[-1]}")
		for (a1, b1), (a2, b2) in zip(spans, spans[1:]):
			if b1 + 1 != a2:
				raise SystemExit(f"límites con hueco o solape: {b1} → {a2}")
		groups = [list(turns[a - 1 : b]) for a, b in spans]
		rationale = list(boundaries.get("rationale") or [])
	else:
		groups = [list(s.turns) for s in seg.segment_turns(turns, rule="sleep+gap", gap_hours=gap_hours, sleep_cut=sleep_cut)]
		rationale = []

	out: List[Dict[str, Any]] = []
	for i, group in enumerate(groups, start=1):
		cycle_id = f"cycle-{i:03d}"
		parts = seg._split_by_chars([group], max_chars) if max_chars > 0 else [group]
		node = {
			"id": cycle_id,
			"level": "cycle",
			"turns": [group[0].ordinal, group[-1].ordinal],
			"chars": seg.blocks_chars(group),
			"day": seg.sleep_day(group[0].ts, cut=seg.parse_sleep_cut(sleep_cut)).isoformat(),
			"hash": _hash_turns(group),
			"rationale": rationale[i - 1] if len(rationale) >= i else "",
			"children": [],
		}
		for j, part in enumerate(parts, start=1):
			chars = seg.blocks_chars(part)
			pred = seg.predict(chars)
			indivisible = len(part) == 1 and chars > max_chars > 0
			part_node = {
				"id": f"part-{j:02d}",
				"level": "part",
				"turns": [part[0].ordinal, part[-1].ordinal],
				"chars": chars,
				"hash": _hash_turns(part),
				"indivisible": indivisible,
				"over_hard": chars > hard_chars,
				"est_notes": pred["notes"],
				"est_seconds": round(pred["seconds"], 1),
			}
			node["children"].append(part_node)
		pred_c = seg.predict(node["chars"])
		node["est_notes"] = pred_c["notes"]
		node["est_seconds"] = round(pred_c["seconds"], 1)
		out.append(node)
	return out


def plan_session(
	view: seg.SessionView,
	*,
	max_chars: int,
	hard_chars: int,
	sleep_cut: str,
	gap_hours: float,
	boundaries: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
	cycles = build_tree(
		view.turns,
		sleep_cut=sleep_cut,
		gap_hours=gap_hours,
		max_chars=max_chars,
		hard_chars=hard_chars,
		boundaries=boundaries,
	)
	parts = [p for c in cycles for p in c["children"]]
	sid = view.session_id if view.session_id.startswith(f"{view.source}:") else f"{view.source}:{view.session_id}"
	return {
		"session": sid,
		"dir": view.dir_rel,
		"turns": view.msgs,
		"chars": view.chars,
		"days": view.days,
		"state": "planned",  # provisional: el pase lo confirma con los rangos reales
		"rule": {
			"level1": "agent" if boundaries else "sleep+gap",
			"sleep_cut": sleep_cut,
			"gap_hours": gap_hours,
			"level2": "soft/hard",
			"soft_chars": max_chars,
			"hard_chars": hard_chars,
		},
		"cycles": cycles,
		"totals": {
			"cycles": len(cycles),
			"parts": len(parts),
			"indivisible": sum(1 for p in parts if p["indivisible"]),
			"over_hard": sum(1 for p in parts if p["over_hard"]),
			"est_notes": sum(p["est_notes"] for p in parts),
			"est_seconds": round(sum(p["est_seconds"] for p in parts), 1),
		},
	}


def pending_sessions() -> List[str]:
	"""Selección EXACTA del pase pendiente de annotate (misma que el nocturno)."""
	out = subprocess.run(
		[sys.executable, str(Path(__file__).resolve().parent / "list_memento_agentic_pending.py"), "--select", "annotate"],
		capture_output=True,
		text=True,
		check=True,
	).stdout
	return list(json.loads(out).get("items") or [])


def _fmt_h(hours: float) -> str:
	return f"{hours:.1f} h"


def print_report(plans: Sequence[Dict[str, Any]], top: int = 12) -> None:
	tot_chars = sum(p["chars"] for p in plans)
	tot_parts = sum(p["totals"]["parts"] for p in plans)
	tot_cycles = sum(p["totals"]["cycles"] for p in plans)
	tot_notes = sum(p["totals"]["est_notes"] for p in plans)
	tot_s = sum(p["totals"]["est_seconds"] for p in plans)
	indiv = sum(p["totals"]["indivisible"] for p in plans)
	biggest = max((c["chars"] for p in plans for c in p["cycles"]), default=0)
	print(f"Pendiente de sintetizar: {len(plans)} sesiones · {tot_chars / 1e6:.2f}M chars · {sum(p['turns'] for p in plans):,} turnos")
	print(f"Plan: {tot_cycles} ciclos · {tot_parts} partes · mayor ciclo {biggest / 1e3:.0f}k · indivisibles {indiv}")
	print(f"Estimación: {tot_notes:,} notas · {_fmt_h(tot_s / 3600)} de annotate (11,5 s/1k medido)")
	print()
	print(f"{'chars':>9} {'ciclos':>6} {'partes':>6} {'notas':>7} {'eta':>7}  sesión")
	for p in sorted(plans, key=lambda x: -x["chars"])[:top]:
		print(
			f"{p['chars']:>9,} {p['totals']['cycles']:>6} {p['totals']['parts']:>6} "
			f"{p['totals']['est_notes']:>7,} {_fmt_h(p['totals']['est_seconds'] / 3600):>7}  {p['session'][-14:]}"
		)


def cmd_plan(args: argparse.Namespace) -> int:
	root = Path(args.root).expanduser() if args.root else _root()
	boundaries = _load_boundaries(Path(args.boundaries_file) if args.boundaries_file else None)

	if args.pending:
		wanted = pending_sessions()
	elif args.sessions:
		wanted = [s.strip() for s in args.sessions.split(",") if s.strip()]
	else:
		raise SystemExit("usa --pending o --sessions")

	rows = seg.resolve_sessions(root, wanted)
	if args.limit:
		rows = rows[: args.limit]
	plans: List[Dict[str, Any]] = []
	for source, session_id, dir_rel in rows:
		view = seg.read_view(root, source, session_id, dir_rel)
		if view is None:
			print(f"  sin index.md: {session_id}", file=sys.stderr)
			continue
		plans.append(
			plan_session(
				view,
				max_chars=args.max_chars,
				hard_chars=args.hard_chars,
				sleep_cut=args.sleep_cut,
				gap_hours=args.gap_hours,
				boundaries=boundaries,
			)
		)

	print_report(plans, top=args.top)
	out_dir = Path(args.out).expanduser() if args.out else _state_dir() / "memento_cycles" / "plan"
	out_dir.mkdir(parents=True, exist_ok=True)
	for p in plans:
		slug = p["session"].replace(":", "-").replace("/", "-")
		(out_dir / f"{slug}.json").write_text(json.dumps(p, ensure_ascii=False, indent=2), encoding="utf-8")
	summary = {
		"at": datetime.now(timezone.utc).isoformat(),
		"soft_chars": args.max_chars,
		"hard_chars": args.hard_chars,
		"sleep_cut": args.sleep_cut,
		"sessions": len(plans),
		"chars": sum(p["chars"] for p in plans),
		"cycles": sum(p["totals"]["cycles"] for p in plans),
		"parts": sum(p["totals"]["parts"] for p in plans),
		"est_notes": sum(p["totals"]["est_notes"] for p in plans),
		"est_seconds": round(sum(p["totals"]["est_seconds"] for p in plans), 1),
		"items": [{"session": p["session"], "chars": p["chars"], **p["totals"]} for p in plans],
	}
	(out_dir / "_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
	print(f"\nPlan escrito en {out_dir}", file=sys.stderr)
	return 0


def cmd_show(args: argparse.Namespace) -> int:
	root = Path(args.root).expanduser() if args.root else _root()
	rows = seg.resolve_sessions(root, [args.session])
	source, session_id, dir_rel = rows[0]
	view = seg.read_view(root, source, session_id, dir_rel)
	if view is None:
		raise SystemExit(f"sin index.md: {session_id}")
	plan = plan_session(
		view,
		max_chars=args.max_chars,
		hard_chars=args.hard_chars,
		sleep_cut=args.sleep_cut,
		gap_hours=args.gap_hours,
		boundaries=None,
	)
	print(f"{plan['session']} · {plan['chars']:,} chars · {plan['days']} días · {plan['totals']['cycles']} ciclos")
	for c in plan["cycles"]:
		print(f"\n  {c['id']}  turnos {c['turns'][0]}–{c['turns'][1]}  {c['chars']:,} chars  {c['est_notes']} notas")
		for p in c["children"]:
			flag = ""
			if p["indivisible"]:
				flag = " ⚠ indivisible"
			if p["over_hard"]:
				flag += " ⚠ sobre hard"
			print(f"     {p['id']}  turnos {p['turns'][0]}–{p['turns'][1]}  {p['chars']:,} chars{flag}")
	return 0


def _map_rule(args: argparse.Namespace, boundaries: Optional[Dict[str, Any]]) -> Dict[str, Any]:
	return {
		"frontier": "map|annotated_at|null",
		"level1": "agent" if boundaries else "sleep+gap",
		"sleep_cut": args.sleep_cut,
		"gap_hours": args.gap_hours,
		"level2": "soft/hard",
		"soft_chars": args.max_chars,
		"hard_chars": args.hard_chars,
		"bounds": "all",
	}


def cmd_map(args: argparse.Namespace) -> int:
	"""Genera y valida `cycles.json` v2. Sin GPU; `--write` lo escribe en el árbol."""
	from red_pill.memento.cycles import (
		build_map,
		build_map_from_units,
		canonical_hash,
		coverage,
		to_json,
		turn_line_ranges,
		validate,
	)

	root = Path(args.root).expanduser() if args.root else _root()
	boundaries = _load_boundaries(Path(args.boundaries_file) if args.boundaries_file else None)

	if args.pending:
		wanted = pending_sessions()
	elif args.session:
		wanted = [args.session]
	else:
		raise SystemExit("usa --session SOURCE:ID o --pending")

	out_dir = Path(args.out).expanduser() if args.out else Path("/tmp/opencode/memento-cycles")
	rows = seg.resolve_sessions(root, wanted)
	if not rows:
		raise SystemExit("sin sesiones que mapear")

	total_partes = total_over = 0
	for source, session_id, dir_rel in rows:
		view = seg.read_view(root, source, session_id, dir_rel)
		if view is None:
			print(f"  {session_id}: sin index.md — se salta")
			continue
		tree = build_tree(
			view.turns,
			sleep_cut=args.sleep_cut,
			gap_hours=args.gap_hours,
			max_chars=args.max_chars,
			hard_chars=args.hard_chars,
			boundaries=boundaries,
		)
		sid = session_id if session_id.startswith(f"{source}:") else f"{source}:{session_id}"
		regla = _map_rule(args, boundaries)
		if getattr(args, "align", "units") == "units":
			# D-15: cortes de parte en frontera de unidad (nunca se parte una).
			from red_pill.memento.agentic.fragments import work_units

			index_path = root / dir_rel / "memento" / "index.md"
			turn_ranges = turn_line_ranges(index_path.read_text(encoding="utf-8", errors="replace"))
			mapa = build_map_from_units(
				sid,
				source=source,
				turns_total=len(view.turns),
				units=work_units(root / dir_rel),
				turn_ranges=turn_ranges,
				cycle_spans=[tuple(c["turns"]) for c in tree],
				rule=regla,
			)
		else:
			mapa = build_map(sid, source=source, turns=view.turns, tree=tree, rule=regla)
		# Foto del render: el hash del index sella de qué snapshot es el mapa.
		# `refresh_map` lo compara para no procesar una foto vieja (1-dic).
		from red_pill.memento.render import compute_hash, extract_body

		index_path = root / dir_rel / "memento" / "index.md"
		if index_path.exists():
			_body = extract_body(index_path.read_text(encoding="utf-8", errors="replace"))
			mapa["source"]["index_hash"] = compute_hash(_body)
			# Prefijo anotado del mapa: permite detectar el append aunque el
			# `_meta` no traiga `annotated_body_chars` (metas legacy, 1-dic).
			mapa["source"]["body_chars"] = len(_body)
		errs = validate(mapa)
		if errs:
			for e in errs:
				print(f"  {sid}: {e}")
			return 2
		cov = coverage(mapa)
		total_partes += cov["parts"]
		total_over += cov["over_hard"]
		print(
			f"  {sid} · {cov['cycles']} ciclos · {cov['parts']} partes · {cov['pct']}% cubierto"
			f"{' · ' + str(cov['over_hard']) + ' over_hard' if cov['over_hard'] else ''} · {canonical_hash(mapa)[:20]}…"
		)
		texto = to_json(mapa)
		if args.write:
			dest = root / dir_rel / "cycles.json"
		else:
			out_dir.mkdir(parents=True, exist_ok=True)
			dest = out_dir / f"{sid.replace(':', '_')}.json"
		dest.write_text(texto, encoding="utf-8")
		print(f"     → {dest}")

	print(f"total: {len(rows)} sesiones · {total_partes} partes · {total_over} over_hard")
	return 0


def _load_map_for(root: Path, session: str) -> tuple:
	ref, _, node = session.partition("#")
	rows = seg.resolve_sessions(root, [ref])
	if not rows:
		raise SystemExit(f"sesión no encontrada: {ref}")
	source, session_id, dir_rel = rows[0]
	path = root / dir_rel / "cycles.json"
	if not path.exists():
		raise SystemExit(f"sin cycles.json en {dir_rel}: genera el mapa primero")
	return json.loads(path.read_text(encoding="utf-8")), dir_rel, node


def _drop_derived(root: Path, dir_rel: str, units: Sequence[str], mapa: Dict[str, Any]) -> int:
	"""Borra notas y sellos de las unidades afectadas + `_parts` sin nodo vivo."""
	from red_pill.memento.agentic.fragments import work_units

	vivos = {f"{c['id']}/{p['id']}": p for c in mapa.get("cycles") or [] for p in c.get("parts") or []}
	nnn = {f"{int(u.nnn):03d}" for u in work_units(root / dir_rel) if u.key in set(units)}
	borradas = 0
	ann = root / dir_rel / "annotate"
	for f in ann.glob("*.md"):
		if f.name[:3] in nnn:
			f.unlink()
			borradas += 1
	parts = ann / "_parts"
	if parts.is_dir():
		for f in parts.glob("*.json"):
			try:
				pid = str(json.loads(f.read_text(encoding="utf-8")).get("part") or "")
			except (OSError, json.JSONDecodeError):
				pid = ""
			node = vivos.get(pid)
			if node is None or not node.get("stats"):
				f.unlink()
	return borradas


def _write_map(root: Path, dir_rel: str, mapa: Dict[str, Any], *, dry_run: bool, units: Sequence[str] = ()) -> None:
	from red_pill.memento.cycles import to_json, validate

	errs = validate(mapa)
	if errs:
		raise SystemExit("mapa resultante inválido: " + "; ".join(errs[:5]))
	if dry_run:
		return
	dest = root / dir_rel / "cycles.json"
	if dest.exists():
		tag = datetime.now().strftime("%Y%m%d-%H%M%S")
		(dest.parent / f"cycles.json.bak-{tag}").write_text(dest.read_text(encoding="utf-8"), encoding="utf-8")
	dest.write_text(to_json(mapa), encoding="utf-8")
	if units:
		borradas = _drop_derived(root, dir_rel, units, mapa)
		print(f"  derivados de las unidades afectadas: {borradas} nota(s) borrada(s)")


def _print_stale(mapa: Dict[str, Any]) -> None:
	pend = [f"{c['id']}/{p['id']}" for c in mapa.get("cycles") or [] for p in c.get("parts") or [] if not p.get("stats")]
	if pend:
		print(f"  pendientes de re-sintetizar ({len(pend)}): {', '.join(pend[:8])}{'…' if len(pend) > 8 else ''}")


def cmd_merge(args: argparse.Namespace) -> int:
	from red_pill.memento.cycles import merge_nodes

	root = Path(args.root).expanduser() if args.root else _root()
	mapa, dir_rel, _ = _load_map_for(root, args.nodes[0])
	refs = [n.partition("#")[2] or n for n in args.nodes]
	nuevo = merge_nodes(mapa, refs, into=args.into or "", rationale=args.rationale, by=args.by)
	print(f"merge: {' + '.join(refs)} → {nuevo['id']} · turnos {nuevo['turns'][0]}–{nuevo['turns'][1]} · {nuevo['chars']:,} chars")
	_write_map(root, dir_rel, mapa, dry_run=args.dry_run, units=nuevo.get("units") or [])
	_print_stale(mapa)
	return 0


def cmd_split(args: argparse.Namespace) -> int:
	from red_pill.memento.agentic.fragments import work_units
	from red_pill.memento.cycles import _unit_turns, split_node, turn_line_ranges

	root = Path(args.root).expanduser() if args.root else _root()
	mapa, dir_rel, node = _load_map_for(root, args.node)
	if not node:
		raise SystemExit("split necesita una parte: <ses>#c02.p03")
	index = root / dir_rel / "memento" / "index.md"
	ranges = turn_line_ranges(index.read_text(encoding="utf-8", errors="replace"))
	total = int((mapa.get("source") or {}).get("turns_total") or 0)
	units = work_units(root / dir_rel)
	unit_turns = {u.key: _unit_turns(u, ranges, total) for u in units}
	unit_chars = {u.key: len(u.content) for u in units}
	cortes = []
	for chunk in args.boundaries.split(","):
		a, _, b = chunk.partition("-")
		cortes.append((int(a), int(b)))
	nuevas = split_node(mapa, node, cortes, unit_turns=unit_turns, unit_chars=unit_chars, rationale=args.rationale, by=args.by)
	print("split: " + " · ".join(f"{n['id']} {n['turns'][0]}–{n['turns'][1]}" for n in nuevas))
	_write_map(root, dir_rel, mapa, dry_run=args.dry_run, units=[u for n in nuevas for u in n.get("units") or []])
	_print_stale(mapa)
	return 0


def cmd_unmerge(args: argparse.Namespace) -> int:
	from red_pill.memento.cycles import unmerge_node

	root = Path(args.root).expanduser() if args.root else _root()
	mapa, dir_rel, node = _load_map_for(root, args.node)
	if not node:
		raise SystemExit("unmerge necesita un nodo: <ses>#c02 o <ses>#c02.p03")
	restaurados = unmerge_node(mapa, node, rationale=args.rationale, by=args.by)
	print("unmerge: " + " · ".join(f"{n['id']} {n['turns'][0]}–{n['turns'][1]}" for n in restaurados))
	_write_map(root, dir_rel, mapa, dry_run=args.dry_run, units=[u for n in restaurados for u in n.get("units") or []])
	_print_stale(mapa)
	return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
	parser = argparse.ArgumentParser(description="Ciclos y partes de Memento (planificación)")
	parser.add_argument("--root", type=Path, default=None, help="Raíz Memento (def: la configurada)")
	parser.add_argument("--max-chars", type=int, default=DEFAULT_SOFT_CHARS, help="Tope SOFT por parte (def: MEMENTO_CYCLES_PART_CHARS = 8000)")
	parser.add_argument("--hard-chars", type=int, default=DEFAULT_HARD_CHARS, help="Techo HARD por parte (def: 90000)")
	parser.add_argument("--sleep-cut", default=seg.DEFAULT_SLEEP_CUT, help="Hora local del ciclo de sueño (HH:MM)")
	parser.add_argument("--gap-hours", type=float, default=seg.DEFAULT_GAP_HOURS, help="Hueco de corte (def: 6)")
	sub = parser.add_subparsers(dest="cmd", required=True)

	p_plan = sub.add_parser("plan", help="Prepara la hoja de ciclos/partes de lo pendiente")
	p_plan.add_argument("--pending", action="store_true", help="Lo pendiente de annotate (selección del nocturno)")
	p_plan.add_argument("--sessions", default="", help="CSV de source:ses")
	p_plan.add_argument("--limit", type=int, default=0, help="Máx. sesiones (0 = todas)")
	p_plan.add_argument("--boundaries-file", default=None, help="Límites fijados por el agente (JSON)")
	p_plan.add_argument("--out", type=Path, default=None, help="Directorio del plan (def: state)")
	p_plan.add_argument("--top", type=int, default=12, help="Cuántas sesiones listar por coste")
	p_plan.set_defaults(func=cmd_plan)

	p_map = sub.add_parser("map", help="Genera y valida cycles.json v2 (sin GPU)")
	p_map.add_argument("session", nargs="?", default=None, help="source:ses_x")
	p_map.add_argument("--pending", action="store_true", help="Lo pendiente de annotate")
	p_map.add_argument("--out", type=Path, default=None, help="Destino en seco (def: /tmp/opencode/memento-cycles)")
	p_map.add_argument("--write", action="store_true", help="Escribe cycles.json en el árbol Memento (explícito)")
	p_map.add_argument("--boundaries-file", default=None, help="Límites fijados por el agente (JSON)")
	p_map.add_argument("--align", choices=("units", "turns"), default="units", help="Frontera de parte: unidades (D-15) o turnos (legado)")
	p_map.set_defaults(func=cmd_map)

	p_show = sub.add_parser("show", help="Muestra el árbol planificado de una sesión")
	p_show.add_argument("session", help="source:ses_x")
	p_show.set_defaults(func=cmd_show)

	p_merge = sub.add_parser("merge", help="Fusiona ciclos/partes hermanos contiguos")
	p_merge.add_argument("nodes", nargs="+", help="<ses>#c02 <ses>#c03 (o #c02.p01 …)")
	p_merge.add_argument("--into", default=None, help="Id destino (def: siguiente serial libre)")
	p_merge.add_argument("--rationale", default="", help="Motivo (va al historial)")
	p_merge.add_argument("--by", default="operator", help="Autor de la operación")
	p_merge.add_argument("--dry-run", action="store_true", help="Solo muestra el resultado")
	p_merge.set_defaults(func=cmd_merge)

	p_split = sub.add_parser("split", help="Parte un nodo por fronteras de turno")
	p_split.add_argument("node", help="<ses>#c02.p03")
	p_split.add_argument("--boundaries", required=True, help="Rangos contiguos: 389-400,401-431")
	p_split.add_argument("--rationale", default="", help="Motivo (va al historial)")
	p_split.add_argument("--by", default="operator", help="Autor de la operación")
	p_split.add_argument("--dry-run", action="store_true", help="Solo muestra el resultado")
	p_split.set_defaults(func=cmd_split)

	p_unmerge = sub.add_parser("unmerge", help="Deshace el último merge/split de un nodo")
	p_unmerge.add_argument("node", help="<ses>#c02 (o #c02.p03)")
	p_unmerge.add_argument("--rationale", default="", help="Motivo (va al historial)")
	p_unmerge.add_argument("--by", default="operator", help="Autor de la operación")
	p_unmerge.add_argument("--dry-run", action="store_true", help="Solo muestra el resultado")
	p_unmerge.set_defaults(func=cmd_unmerge)

	args = parser.parse_args(argv)
	return args.func(args)


if __name__ == "__main__":
	raise SystemExit(main())
