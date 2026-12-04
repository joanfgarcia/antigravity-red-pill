#!/usr/bin/env python3
"""Muestra aleatoria estratificada de notas para la cata de calidad (T-04).

No juzga: elige N notas con semilla registrada, estratificadas por fuente y
por tamaño (corto/medio/largo, para que las cortas no queden fuera) y escribe
un Markdown + CSV con la nota y su fuente para que alguien la puntúe.

	uv run python scripts/memento_quality_sample.py --n 30 --seed 20261201 \
		--out ../Aleth_Core/planner/pending/MEMENTO-CIERRE-OPERATIVO/cata_20261201.md
"""

from __future__ import annotations

import argparse
import csv
import random
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from red_pill.memento import get_memento_root  # noqa: E402

_LINES = re.compile(r"#l(\d+)-(\d+)")
_FM = re.compile(r"^---\n(.*?)\n---\n?(.*)$", re.S)


def _parse(path: Path) -> Tuple[Dict[str, str], str]:
	text = path.read_text(encoding="utf-8", errors="replace")
	m = _FM.match(text)
	if not m:
		return {}, text.strip()
	fm = {}
	for line in m.group(1).splitlines():
		k, _, v = line.partition(":")
		fm[k.strip()] = v.strip().strip('"')
	return fm, m.group(2).strip()


def _bucket(n: int) -> str:
	return "corta" if n < 200 else ("media" if n < 400 else "larga")


def main() -> int:
	parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	parser.add_argument("--n", type=int, default=30)
	parser.add_argument("--seed", type=int, default=20261201)
	parser.add_argument("--root", type=Path, default=None)
	parser.add_argument("--out", type=Path, required=True)
	args = parser.parse_args()
	root = args.root.expanduser() if args.root else get_memento_root()
	rng = random.Random(args.seed)

	rows = []
	for p in root.glob("*/*/*/annotate/*.md"):
		fm, body = _parse(p)
		session_dir = p.parent.parent
		index = session_dir / "memento" / "index.md"
		ref = fm.get("source_lines") or fm.get("split_ref") or ""
		excerpt = ""
		m = _LINES.search(ref)
		if m and index.exists():
			lines = index.read_text(encoding="utf-8", errors="replace").splitlines()
			a, b = int(m.group(1)), int(m.group(2))
			excerpt = " ".join(lines[a - 1 : min(b, a + 8)])[:500]
		rows.append(
			{
				"path": str(p),
				"session": fm.get("session_id") or "",
				"source": fm.get("source") or p.parts[-4],
				"len": len(body),
				"bucket": _bucket(len(body)),
				"text": body,
				"excerpt": excerpt,
				"engine": fm.get("engine") or "",
			}
		)
	if not rows:
		raise SystemExit("sin notas en el árbol")

	# Estratificación por (fuente, tamaño) con al menos 1 por estrato no vacío.
	grupos: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
	for r in rows:
		grupos[(r["source"], r["bucket"])].append(r)
	total = len(rows)
	asignacion = {}
	for k, v in grupos.items():
		asignacion[k] = max(1, round(args.n * len(v) / total))
	# Ajuste exacto a N: quita de los mayores, añade a los mayores.
	keys = sorted(grupos, key=lambda k: -len(grupos[k]))
	while sum(asignacion.values()) > args.n:
		for k in keys:
			if asignacion[k] > 1 and sum(asignacion.values()) > args.n:
				asignacion[k] -= 1
	while sum(asignacion.values()) < args.n:
		for k in keys:
			if asignacion[k] < len(grupos[k]) and sum(asignacion.values()) < args.n:
				asignacion[k] += 1

	elegidas = []
	for k, cuota in asignacion.items():
		elegidas.extend(rng.sample(grupos[k], min(cuota, len(grupos[k]))))
	rng.shuffle(elegidas)
	elegidas = elegidas[: args.n]

	out = args.out.expanduser()
	out.parent.mkdir(parents=True, exist_ok=True)
	import datetime

	lines = [
		"---",
		"type: audit",
		f'title: "Cata de calidad — muestra aleatoria N={len(elegidas)} (semilla {args.seed})"',
		"status: draft",
		"priority: High",
		f"created: {datetime.date.today().isoformat()}",
		f"updated: {datetime.date.today().isoformat()}",
		'author: "Aleth / Joan García"',
		"project: red-pill",
		"tags: [memento, calidad, cata]",
		"---",
		"",
		f"# Cata de calidad · N={len(elegidas)} · semilla `{args.seed}`",
		"",
		"Puntuar 1-5: **fidelidad** (no inventa), **densidad** (no omite lo esencial),",
		"**autonomía** (se entiende sin contexto), **voz** (1ª persona).",
		"0 invenciones graves toleradas.",
		"",
		"| # | sesión | fuente | chars | fidelidad | densidad | autonomía | voz | nota |",
		"|---|---|---|---|---|---|---|---|---|",
	]
	for i, r in enumerate(elegidas, 1):
		lines.append(f"| {i} | {r['session'][-14:]} | {r['source']} | {r['len']} |  |  |  |  |  |")
	lines += ["", "## Notas y fuente", ""]
	for i, r in enumerate(elegidas, 1):
		lines += [
			f"### {i}. {r['session'][-14:]} · {r['source']} · {r['len']} chars · `{Path(r['path']).name}`",
			"",
			f"> {r['text'].replace(chr(10), ' ')}",
			"",
			f"**Fuente**: {r['excerpt'].replace(chr(10), ' ') or '(sin extracto)'}",
			"",
		]
	out.write_text("\n".join(lines) + "\n", encoding="utf-8")

	csv_path = out.with_suffix(".csv")
	with csv_path.open("w", newline="", encoding="utf-8") as fh:
		w = csv.DictWriter(fh, fieldnames=["n", "session", "source", "len", "bucket", "engine", "text", "excerpt", "path"])
		w.writeheader()
		for i, r in enumerate(elegidas, 1):
			w.writerow({"n": i, **{k: r[k] for k in ("session", "source", "len", "bucket", "engine", "text", "excerpt", "path")}})
	print(f"muestra: {len(elegidas)} notas · semilla {args.seed} · {out}")
	print(f"csv: {csv_path}")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
