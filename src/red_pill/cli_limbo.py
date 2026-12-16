"""CLI del reporte de limbo (`limbo_report.py`, `memento_diagnose --limbo`).

Uso:
	python -m red_pill.cli_limbo                 # informe humano, read-only
	python -m red_pill.cli_limbo --json          # máquina
	python -m red_pill.cli_limbo --collection work_memories
	python -m red_pill.cli_limbo --backfill      # dry-run: qué escribiría
	python -m red_pill.cli_limbo --backfill --apply  # escribe (opt-in)

El informe no escribe nada. El backfill es un paso aparte y explícito.
"""

from __future__ import annotations

import argparse
import json
from typing import Optional, Sequence


def main(argv: Optional[Sequence[str]] = None) -> int:
	ap = argparse.ArgumentParser(description="Reporte de limbo de engramas (RFC-RAG-001 §3, F2)")
	ap.add_argument("--json", action="store_true", help="salida máquina")
	ap.add_argument("--collection", action="append", default=None, help="limita a una colección (repetible)")
	ap.add_argument("--backfill", action="store_true", help="calcula el backfill de memory_state (dry-run)")
	ap.add_argument("--apply", action="store_true", help="con --backfill, escribe en Qdrant")
	ap.add_argument("--include-purgeable", action="store_true", help="incluye purgeable en el backfill (gracia P-01 pendiente)")
	ap.add_argument("--now", type=float, default=None, help="epoch de referencia (pruebas)")
	args = ap.parse_args(argv)

	if args.apply and not args.backfill:
		ap.error("--apply requiere --backfill")

	from red_pill.core import limbo
	from red_pill.memory import MemoryManager

	mm = MemoryManager()

	if args.backfill:
		result = limbo.backfill(
			mm,
			collections=args.collection,
			now=args.now,
			dry_run=not args.apply,
			include_purgeable=args.include_purgeable,
		)
		if args.json:
			print(json.dumps(result, ensure_ascii=False, indent=2))
			return 0
		mode = "APPLY" if args.apply else "DRY-RUN"
		print(f"LIMBO backfill ({mode})")
		for name, coll in result["collections"].items():
			print(
				f"  {name}: would_update {coll['would_update']} · updated {coll['updated']} · "
				f"unchanged {coll['unchanged']} · unknown {coll['skipped_unknown']} · "
				f"structural {coll['skipped_structural']} · purgeable {coll['skipped_purgeable']}"
			)
		return 0

	report = limbo.scan(mm, collections=args.collection, now=args.now)
	print(limbo.dumps(report) if args.json else limbo.render_report(report))
	return 0 if report.get("clock_present") else 2


if __name__ == "__main__":
	raise SystemExit(main())
