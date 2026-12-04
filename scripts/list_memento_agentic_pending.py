#!/usr/bin/env python3
"""Source stage of the nocturnal Memento pass fan-out (delta).

Lists the sessions the nightly agentic pass would process — EXACTLY the same
selection as `memento_agentic.py` WITHOUT `--target`:

	pending = pending_agentic(force=False)   # delta (no re-distill)
	order   = stale first                    # dead line refs first
	cap     = MEMENTO_AGENTIC_NIGHT_LIMIT     # misma política que el pase clásico
	cap_msgs = MEMENTO_AGENTIC_NIGHT_MSG_LIMIT #   (la selección vive en agentic/selection.py)

Emits `{"items": ["source:session_id", ...]}` on stdout (the fan-out source
contract of the dag_job item fan-out, RFC-JOBDAG-001 §4.6). This way EACH session
is a DAG step → the job progress advances per session (RFC-JOBDAG-002) instead of
staying stuck while a single command loops over it internally.

NOT the re-distill `list_memento_pending.py`: that one uses `force=True` and no
cap (reprocesses everything); this one mirrors the daily DELTA.
"""

import argparse
import json
import sys


def select_rows(pending, limit: int, msg_limit: int = 0, registry=None, *, phase=None, root=None, select: str = "all") -> list:
	"""Filas `(source, session_id, reason)` de la selección, filtradas por `select`."""
	from red_pill.memento.agentic.selection import select_targets as _select

	rows = _select(pending, limit, msg_limit=msg_limit, registry=registry, phase=phase, root=root)
	if select == "distill":
		rows = [r for r in rows if r[2] != "annotate"]
	return rows


def select_targets(pending, limit: int, msg_limit: int = 0, registry=None, *, phase=None, root=None, select: str = "all") -> list:
	"""Selección stale-first con DOS topes de coste (fuente: `agentic.selection`).

	Delegado a `red_pill.memento.agentic.selection`: la política vive en UN sitio
	para que el pase clásico (`memento_agentic.py` sin `--target`) no pueda divergir
	del discover — que es exactamente lo que pasaba con el tope por mensajes recién
	añadido (el `discover` lo aplicaba, el pase clásico no). `phase`/`root` habilitan
	el cost model por etapa (NB-001 F5); sin ellos el comportamiento es el de siempre.

	`select` (2026-11-28, rescate manual con `--limit 0`): `distill` deja fuera las
	sesiones que solo esperan notas (su destilado ya está al día; re-destilarlas
	gastaría una pasada entera por nada) y `annotate` las incluye todas — las que
	acaban de destilar y las que ya tenían polaroids. `all` es el contrato de siempre.
	"""
	return [f"{src}:{sid}" for src, sid, _reason in select_rows(pending, limit, msg_limit, registry, phase=phase, root=root, select=select)]


def main() -> int:
	"""Emit the fan-out source item list as JSON on stdout."""
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--limit", type=int, default=None, help="Máx. sesiones (def: MEMENTO_AGENTIC_NIGHT_LIMIT)")
	parser.add_argument(
		"--phase",
		choices=("distill", "annotate"),
		default=None,
		help="Divisa del presupuesto por coste (NB-001 F5): chars en distill, unidades+notas en annotate. Sin este flag, presupuesto por mensajes.",
	)
	parser.add_argument(
		"--select",
		choices=("all", "distill", "annotate"),
		default="all",
		help="Rescate manual: `distill` excluye las sesiones que solo esperan notas; `annotate` las incluye todas. `all` (def) = contrato de siempre.",
	)
	parser.add_argument("--reasons", action="store_true", help="Incluye el motivo por sesión en la salida (diagnóstico).")
	parser.add_argument(
		"--expand-parts",
		action="store_true",
		help="Con MEMENTO_CYCLES_ENABLED, emite hojas pendientes (source:ses#cycle-NNN/part-MM) en vez de sesiones.",
	)
	parser.add_argument(
		"--eta",
		action="store_true",
		help="Añade la predicción de tiempo por sesión y el total (modelo medido: 14,1 s por 1k chars). La tabla va a stderr; el JSON sigue en stdout.",
	)
	args = parser.parse_args()

	import red_pill.config as cfg
	from red_pill.memento import get_memento_root
	from red_pill.memento.agentic import pending_agentic
	from red_pill.memento.registry import MementoRegistry

	registry = MementoRegistry()
	root = get_memento_root()
	pending = pending_agentic(registry, root=root, force=False, redistill_since=None)
	limit = args.limit if args.limit is not None else int(getattr(cfg, "MEMENTO_AGENTIC_NIGHT_LIMIT", 20))
	msg_limit = int(getattr(cfg, "MEMENTO_AGENTIC_NIGHT_MSG_LIMIT", 0))
	rows = select_rows(pending, limit, msg_limit=msg_limit, registry=registry, phase=args.phase, root=root, select=args.select)
	items = [f"{src}:{sid}" for src, sid, _reason in rows]
	if args.expand_parts:
		from red_pill.memento.agentic.cycles_pass import enabled, pending_part_items

		if enabled():
			items = pending_part_items(root, registry, rows)
	out = {"items": items, "total": len(pending), "selected": len(items), "left": max(0, len(pending) - len(items))}
	if args.reasons:
		out["reasons"] = {f"{src}:{sid}": reason for src, sid, reason in rows}
	if args.eta:
		from red_pill.memento.agentic.selection import predict_session_cost, predict_session_seconds

		per_item = {}
		total = 0.0
		lines = []
		for src, sid, _reason in rows:
			entry = (registry.state.get("registry", {}).get(src, {}) or {}).get(sid) or {}
			dir_rel = entry.get("dir") or ""
			chars = int(predict_session_cost(root, dir_rel, "distill").get("chars", 0))
			# Notas desde chars (densidad medida, 1,33/1k), no units×18: la
			# heurística por unidad infla las sesiones pequeñas (1 unidad de 1k
			# chars no da 18 notas).
			eta = predict_session_seconds(chars)
			per_item[f"{src}:{sid}"] = {k: eta[k] for k in ("seconds", "polaroids", "notes")}
			total += eta["seconds"]
			lines.append(
				f"  {sid.replace('-', '')[-14:]:>14}  {chars / 1000:8.1f}k  {eta['polaroids']:>4} pol  {eta['notes']:>5} notas  {eta['seconds'] / 60:6.1f} min"
			)
		out["eta"] = {"total_seconds": round(total, 1), "total_human": f"{total / 3600:.1f} h", "per_item": per_item}
		print(f"ETA con el modelo medido (14,1 s por 1k chars) — {len(rows)} sesiones:", file=sys.stderr)
		print("\n".join(lines), file=sys.stderr)
		print(f"  TOTAL: {total / 3600:.1f} h", file=sys.stderr)
	print(json.dumps(out, ensure_ascii=False))
	return 0


if __name__ == "__main__":
	sys.exit(main())
