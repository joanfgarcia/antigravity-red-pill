"""CLI del panel de uso (`usage_report.py`, `memento_diagnose --usage`).

Uso:
	python -m red_pill.cli_usage                 # panel humano, read-only
	python -m red_pill.cli_usage --json          # máquina
	python -m red_pill.cli_usage --full          # incluye puntos nunca vistos
	python -m red_pill.cli_usage --save          # guarda snapshot de vigilancia
	python -m red_pill.cli_usage --diff latest   # compara con el último snapshot

El panel no escribe en Qdrant. `--save` deja un JSON gzip en el state dir.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

from red_pill.core import usage


def main(argv: Optional[Sequence[str]] = None) -> int:
	ap = argparse.ArgumentParser(description="Panel de uso de engramas (RFC-RAG-001 §4, F3)")
	ap.add_argument("--json", action="store_true", help="salida máquina")
	ap.add_argument("--collection", action="append", default=None, help="limita a una colección (repetible)")
	ap.add_argument("--min-exposure", type=int, default=usage.DEFAULT_MIN_EXPOSURE, help="mínimo de recuperaciones para el cluster popular-inútil")
	ap.add_argument("--top", type=int, default=usage.DEFAULT_TOP, help="tamaño de las listas top")
	ap.add_argument("--full", action="store_true", help="barrido completo (mide también a los nunca vistos)")
	ap.add_argument("--save", action="store_true", help="guarda un snapshot gzip para comparar después")
	ap.add_argument("--diff", nargs="?", const="latest", default=None, help="compara con un snapshot (ruta o 'latest')")
	ap.add_argument("--now", type=float, default=None, help="epoch de referencia (pruebas)")
	args = ap.parse_args(argv)

	from red_pill.memory import MemoryManager

	report = usage.scan(
		MemoryManager(),
		collections=args.collection,
		now=args.now,
		min_exposure=args.min_exposure,
		top=args.top,
		full=args.full,
	)

	diff = None
	if args.diff:
		path = usage.latest_snapshot() if args.diff == "latest" else Path(args.diff)
		if path is None or not Path(path).exists():
			print(f"[ERROR] snapshot no encontrado: {args.diff}", file=sys.stderr)
			return 2
		diff = usage.diff_reports(usage.load_snapshot(Path(path)), report)
		report["diff"] = diff

	if args.save:
		path = usage.save_snapshot(report, now=args.now)
		report["snapshot_path"] = str(path)

	if args.json:
		print(json.dumps(report, ensure_ascii=False, indent=2))
		return 0

	print(usage.render_report(report))
	if diff:
		print(usage.render_diff(diff))
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
