#!/usr/bin/env python3
"""Lista sesiones anotadas con 0 notas para re-anotarlas (o muestrearlas).

Una sesión con `annotate/_meta.json` y `notas == 0` es una categoría: puede ser
un vacío legítimo (`empty` explícito con polaroid) o un fallo de extracción no
marcado (legacy). Este listador es la fuente de fan-out del DAG de re-anotación:
emite SOLO el JSON de items en stdout (contrato `fan_out_from`).

	uv run python scripts/list_memento_zero_note.py --engine k2
	uv run python scripts/list_memento_zero_note.py --engine granite --sample 30 --seed 20261201
	uv run python scripts/list_memento_zero_note.py --engine all --json
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from red_pill.memento import get_memento_root  # noqa: E402
from red_pill.memento.registry import MementoRegistry  # noqa: E402


def main() -> int:
	parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	parser.add_argument("--engine", default="k2", choices=("k2", "granite", "all"), help="Era del meta (no el motor actual)")
	parser.add_argument("--sample", type=int, default=0, help="Tamaño de muestra aleatoria (0 = todas)")
	parser.add_argument("--seed", type=int, default=0, help="Semilla de la muestra")
	parser.add_argument("--limit", type=int, default=0, help="Tope duro tras muestrear")
	parser.add_argument(
		"--unmarked",
		action="store_true",
		help="Solo las que NO están marcadas: 0 notas sin `empty` explícito o degradadas (reintento)",
	)
	parser.add_argument(
		"--add",
		nargs="+",
		default=[],
		metavar="SOURCE:session",
		help="Items extra a re-anotar aunque no salgan del barrido (p. ej. fallos de una muestra)",
	)
	parser.add_argument("--json", action="store_true", help="Incluye detalle por sesión además de items")
	args = parser.parse_args()

	root = get_memento_root()
	registry = MementoRegistry()
	rows = []
	for source, sessions in (registry.state.get("registry") or {}).items():
		for sid, entry in sessions.items():
			dir_rel = entry.get("dir")
			if not dir_rel:
				continue
			try:
				meta = json.loads((root / dir_rel / "annotate" / "_meta.json").read_text(encoding="utf-8"))
			except (OSError, json.JSONDecodeError):
				continue
			if int(meta.get("notas") or 0) != 0:
				continue
			engine = str(meta.get("engine") or "")
			if args.engine == "k2" and not engine.startswith("k2"):
				continue
			if args.engine == "granite" and "granite" not in engine:
				continue
			rows.append(
				{
					"item": f"{source}:{sid}",
					"dir": dir_rel,
					"engine": engine,
					"empty": bool(meta.get("empty")),
					"degraded": bool(meta.get("degraded")),
					"annotated_at": meta.get("annotated_at"),
				}
			)
	rows.sort(key=lambda r: r["item"])
	if args.unmarked:
		# 0 notas sin marcar (ni `empty` explícito ni notas) o degradadas: lo que
		# de verdad hay que reintentar. Las `empty` explícitas ya están resueltas.
		rows = [r for r in rows if r["degraded"] or not r["empty"]]
	if args.sample and args.sample < len(rows):
		random.Random(args.seed).shuffle(rows)
		rows = rows[: args.sample]
	if args.limit:
		rows = rows[: args.limit]
	known = {r["item"] for r in rows}
	extra = [{"item": it, "engine": "extra"} for it in args.add if it not in known]
	rows.extend(extra)
	out = {"items": [r["item"] for r in rows], "total": len(rows)}
	if args.json:
		out["rows"] = rows
	print(json.dumps(out, ensure_ascii=False))
	return 0


if __name__ == "__main__":
	sys.exit(main())
