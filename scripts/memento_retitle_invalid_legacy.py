#!/usr/bin/env python3
"""Retitula con LLM los títulos legacy que caen en anti-patrones (MEM-015 S-06).

Tras sellar los títulos legacy (`legacy-annotate-v1`), quedan unos pocos que el
pase de títulos considera anti-patrón ("Joan me pide…", "Conversación sobre…").
Este script localiza SOLO esas notas (`title_version == SEAL_VERSION` y
`titles._valid_title(title)` falso), las titula con el modelo de la task
`titles` (Bonsai 2-9B) usando `titles._call_batch`/`_write_note` —con su
`title_version` real y renombrado a slug— y no toca el resto de notas de la
sesión. Idempotente: tras la pasada ya no quedan notas en el objetivo.

Uso:
	scripts/memento_retitle_invalid_legacy.py --dry-run
	scripts/memento_retitle_invalid_legacy.py
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from red_pill.memento import get_memento_root  # noqa: E402
from red_pill.memento.agentic import runtime, titles  # noqa: E402

SEAL_VERSION = "legacy-annotate-v1"


def find_invalid_legacy(root: Path) -> List[Dict[str, Any]]:
	"""Notas selladas legacy cuyo título no pasa `_valid_title`."""
	out: List[Dict[str, Any]] = []
	for path in sorted(Path(root).rglob("annotate/[0-9][0-9][0-9]-*.md")):
		try:
			fm, body = titles._split_frontmatter(path.read_text(encoding="utf-8"), path)
		except Exception:  # noqa: BLE001 — nota ilegible, no entra
			continue
		if str(fm.get("title_version") or "").strip() != SEAL_VERSION:
			continue
		title = titles._note_title(fm)
		if titles._valid_title(title):
			continue
		out.append({"path": path, "fm": fm, "text": body.strip(), "hash": titles._text_hash(body)})
	return out


def retitle(root: Path, *, dry_run: bool = True, transport: Optional[runtime.Transport] = None) -> Dict[str, int]:
	notes = find_invalid_legacy(root)
	stats = {"targets": len(notes), "retitled": 0, "pending": 0}
	if dry_run or not notes:
		return stats
	transport = transport or runtime.http_transport
	version = titles.title_prompt_version()
	engine = runtime.served_engine()
	bs = titles.title_batch_size()
	for start in range(0, len(notes), bs):
		batch = notes[start : start + bs]
		got = titles._call_batch(transport, batch)
		for i, note in enumerate(batch):
			title = str(got.get(i) or "").strip()
			if not title:
				stats["pending"] += 1
				continue
			titles._write_note(note["path"], note["fm"], note["text"], title, version, engine)
			stats["retitled"] += 1
	return stats


def main(argv: Optional[List[str]] = None) -> int:
	ap = argparse.ArgumentParser(description="Retitula títulos legacy anti-patrón (MEM-015 S-06)")
	ap.add_argument("--root", type=Path, default=None, help="raíz Memento (def: get_memento_root())")
	ap.add_argument("--dry-run", action="store_true", help="solo lista objetivos; no llama al modelo")
	args = ap.parse_args(argv)
	root = args.root if args.root is not None else Path(get_memento_root())
	stats = retitle(root, dry_run=args.dry_run)
	print(f"objetivos: {stats['targets']} | retituladas: {stats['retitled']} | pendientes: {stats['pending']} | modo: {'DRY-RUN' if args.dry_run else 'ESCRITURA'}")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
