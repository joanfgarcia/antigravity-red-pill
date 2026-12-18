#!/usr/bin/env python3
"""Sella de forma determinista los títulos legacy pre-AD-148 (MEM-015 S-06).

Las notas `annotate/` anteriores a AD-148 ya tienen un `title` no vacío, pero no
llevan `title_version` (campo que el pase de títulos posterior empezó a sellar).
El gate `no_title` de ascensión/reascensión exige ambos y por eso ~15.000 notas
selladas quedan bloqueadas aunque su título exista.

Qué hace (una pasada, idempotente):
- Solo toca notas `annotate/` cuyo frontmatter NO tiene la clave `title_version`
  (legacy pre-AD-148) y cuyo `title` es no vacío.
- Añade `title_version: legacy-annotate-v1` y `title_engine: legacy_annotate`
  al final del frontmatter, sin tocar el cuerpo ni el nombre del fichero.
- No toca las notas nuevas con `title_version: ""` (título provisional; esas las
  debe titular el pase de títulos con LLM).
- Valida el round-trip YAML y que el cuerpo sea byte-idéntico antes de escribir.
- Con `--dry-run` informa sin escribir ni copiar nada; en escritura deja backup
  de cada nota tocada en `--backup-dir` (ruta relativa a la raíz Memento).

Uso:
	scripts/memento_seal_legacy_titles.py --dry-run
	scripts/memento_seal_legacy_titles.py --backup-dir /tmp/opencode/mem015-titles-backup
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

SEAL_VERSION = "legacy-annotate-v1"
SEAL_ENGINE = "legacy_annotate"
DEFAULT_BACKUP = Path("/tmp/opencode/mem015-legacy-titles-backup")


def _split_block(text: str) -> Optional[Tuple[str, str]]:
	"""Devuelve `(raw_frontmatter, cola_desde_el_cierre)` o None si no hay bloque."""
	if not text.startswith("---"):
		return None
	end = text.find("\n---", 3)
	if end < 0:
		return None
	return text[3:end], text[end:]


def plan_note(path: Path) -> Optional[Dict[str, str]]:
	"""Devuelve el texto sellado para una nota legacy, o None si no aplica.

	Lanza ValueError si la nota es legacy elegible pero el YAML no parsea o el
	round-trip no conserva el cuerpo.
	"""
	text = path.read_text(encoding="utf-8")
	split = _split_block(text)
	if split is None:
		return None
	raw_fm, tail = split
	try:
		fm = yaml.safe_load(raw_fm)
	except yaml.YAMLError as exc:
		raise ValueError(f"frontmatter ilegible: {str(exc).splitlines()[0]}") from exc
	if not isinstance(fm, dict):
		raise ValueError("frontmatter no es un mapa")
	if "title_version" in fm:
		return None  # ya sellada, o nueva con "" (provisional: la titula el pase LLM)
	if not str(fm.get("title") or "").strip():
		return None
	new_raw = f"{raw_fm}\ntitle_version: {SEAL_VERSION}\ntitle_engine: {SEAL_ENGINE}"
	try:
		new_fm = yaml.safe_load(new_raw)
	except yaml.YAMLError as exc:
		raise ValueError(f"YAML sellado inválido: {exc}") from exc
	if not isinstance(new_fm, dict) or new_fm.get("title_version") != SEAL_VERSION:
		raise ValueError("round-trip del frontmatter fallido")
	new_text = "---" + new_raw + tail
	if not new_text.endswith(tail) or new_text[len("---") + len(new_raw) :] != tail:
		raise ValueError("round-trip del cuerpo fallido")
	return {"path": str(path), "old": text, "new": new_text}


def seal_tree(root: Path, *, dry_run: bool = True, backup_dir: Path = DEFAULT_BACKUP) -> Dict[str, int]:
	"""Sella las notas legacy bajo `root`; devuelve contadores."""
	root = Path(root)
	stats: Dict[str, int] = {
		"scanned": 0,
		"eligible": 0,
		"would_seal": 0,
		"sealed": 0,
		"already_sealed": 0,
		"provisional_skipped": 0,
		"no_title": 0,
		"corrupt": 0,
	}
	for path in sorted(root.rglob("annotate/[0-9][0-9][0-9]-*.md")):
		stats["scanned"] += 1
		try:
			text = path.read_text(encoding="utf-8")
		except OSError:
			stats["corrupt"] += 1
			continue
		split = _split_block(text)
		if split is None:
			stats["corrupt"] += 1
			continue
		raw_fm, _tail = split
		try:
			fm = yaml.safe_load(raw_fm)
		except yaml.YAMLError:
			stats["corrupt"] += 1
			continue
		if not isinstance(fm, dict):
			stats["corrupt"] += 1
			continue
		if "title_version" in fm:
			if str(fm.get("title_version") or "").strip():
				stats["already_sealed"] += 1
			else:
				stats["provisional_skipped"] += 1
			continue
		if not str(fm.get("title") or "").strip():
			stats["no_title"] += 1
			continue
		stats["eligible"] += 1
		try:
			planned = plan_note(path)
		except ValueError:
			stats["corrupt"] += 1
			continue
		if planned is None:
			continue
		if dry_run:
			stats["would_seal"] += 1
			continue
		if backup_dir is not None:
			dest = Path(backup_dir) / path.relative_to(root)
			dest.parent.mkdir(parents=True, exist_ok=True)
			if not dest.exists():
				shutil.copy2(path, dest)
		tmp = path.with_name(path.name + ".tmp")
		tmp.write_text(planned["new"], encoding="utf-8")
		os.replace(tmp, path)
		stats["sealed"] += 1
	return stats


def main(argv: Optional[List[str]] = None) -> int:
	from red_pill.memento import get_memento_root

	ap = argparse.ArgumentParser(description="Sella títulos legacy pre-AD-148 (MEM-015 S-06)")
	ap.add_argument("--root", type=Path, default=None, help="raíz Memento (def: get_memento_root())")
	ap.add_argument("--dry-run", action="store_true", help="solo informa; no escribe ni copia nada")
	ap.add_argument("--backup-dir", type=Path, default=DEFAULT_BACKUP, help=f"backup de notas tocadas (default {DEFAULT_BACKUP})")
	args = ap.parse_args(argv)
	root = args.root if args.root is not None else Path(get_memento_root())
	if not root.is_dir():
		print(f"ERROR: no existe {root}", file=sys.stderr)
		return 2
	stats = seal_tree(root, dry_run=args.dry_run, backup_dir=args.backup_dir)
	print(f"root: {root} | modo: {'DRY-RUN' if args.dry_run else 'ESCRITURA'}")
	print(
		f"notas: {stats['scanned']} | elegibles: {stats['eligible']} | "
		f"{'a sellar' if args.dry_run else 'selladas'}: {stats['would_seal'] if args.dry_run else stats['sealed']} | "
		f"ya selladas: {stats['already_sealed']} | provisionales intactas: {stats['provisional_skipped']} | "
		f"sin título: {stats['no_title']} | ilegibles: {stats['corrupt']}"
	)
	# Los `corrupt` son notas preexistentes con YAML mal formado (p.ej. título con
	# backtick sin citar, AD-151); se reportan y se saltan, no bloquean el sello.
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
