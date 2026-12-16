#!/usr/bin/env python3
"""deep_recall_mark.py — marca explícita del Operador en el ledger `deep_recall.log` (MEM-015 S-01).

Añade una entrada `source=operator` al ledger de la sesión Memento indicada. Es
la vía para que el Operador pida reascender una nota/polaroid sin esperar a que
recurra por uso. La reascensión la hace la fase `deep_sleep` (S-03); este script
solo escribe el ledger.

USO
	uv run python scripts/deep_recall_mark.py --session-id opencode:ses_x --note-ref annotate/001.md
	uv run python scripts/deep_recall_mark.py --session-id opencode:ses_x --polaroid-ref distill/001.md --query "lo que busqué"
"""

from __future__ import annotations

import argparse
import json
import sys

from red_pill.memento import get_memento_root
from red_pill.memento.deep_recall import mark_operator


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description="Marca una nota/polaroid para reascensión (ledger deep_recall.log).")
	parser.add_argument("--session-id", required=True, help="session_id canónico de Memento (p.ej. opencode:ses_x)")
	parser.add_argument("--note-ref", help="ruta relativa a la sesión: annotate/NNN-*.md (o refine/NNN-*.md legacy)")
	parser.add_argument("--polaroid-ref", help="ruta relativa a la sesión: distill/NNN-*.md")
	parser.add_argument("--query", default="operator-mark", help="texto de contexto (solo se guarda su hash)")
	parser.add_argument("--weight", type=float, default=1.0)
	parser.add_argument("--root", help="raíz Memento (por defecto get_memento_root())")
	args = parser.parse_args(argv)
	if not args.note_ref and not args.polaroid_ref:
		parser.error("indica --note-ref o --polaroid-ref")
	root = args.root or get_memento_root()
	try:
		entry = mark_operator(
			root,
			args.session_id,
			note_ref=args.note_ref,
			polaroid_ref=args.polaroid_ref,
			query=args.query,
			weight=args.weight,
		)
	except ValueError as exc:
		print(f"error: {exc}", file=sys.stderr)
		return 1
	print(json.dumps(entry, ensure_ascii=False))
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
