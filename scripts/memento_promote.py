#!/usr/bin/env python3
"""Promueve al árbol Memento el resultado de un pase hecho sobre una copia.

Caso de uso: el A/B (o una anotación por partes) corre en `/tmp` para no tocar
el árbol mientras se valida. Si el resultado es bueno y la entrada NO ha
cambiado, se puede adoptar sin volver a llamar al modelo.

Qué copia: `annotate/` (notas, `_parts/`, `_meta.json`) y `cycles.json`.
Qué actualiza: `_session.json` (stage annotate) y el registry (`agentic`).

Seguridad: **verifica el `input_hash`** del `_meta` de la copia contra el
`index.md` real. Si no coincide (la sesión creció), aborta: promover ahí sería
sellar notas de otro contenido.

	uv run python scripts/memento_promote.py --from /tmp/opencode/ab --session opencode:ses_x
	uv run python scripts/memento_promote.py --from /tmp/opencode/ab --session opencode:ses_x --write
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from red_pill.memento import get_memento_root  # noqa: E402
from red_pill.memento.registry import MementoRegistry  # noqa: E402


def _resolve(registry: MementoRegistry, session: str) -> tuple:
	source, _, sid = session.partition(":")
	if not sid:
		source, sid = "", session
	for s, rows in (registry.state.get("registry") or {}).items():
		if source and s != source:
			continue
		for i, entry in rows.items():
			if i == session or i == sid or i.split(":")[-1] == sid:
				return s, i, entry
	raise SystemExit(f"sesión no encontrada: {session}")


def _actual_hash(root: Path, dir_rel: str) -> Optional[str]:
	from red_pill.memento.agentic.annotate import session_input_hash

	h, _src = session_input_hash(root, dir_rel, [])
	return h


def promote(src_root: Path, dst_root: Path, dir_rel: str, *, write: bool) -> Dict[str, Any]:
	"""Copia annotate/ + cycles.json si el hash de entrada coincide. Devuelve el plan."""
	src = src_root / dir_rel
	dst = dst_root / dir_rel
	meta_src = src / "annotate" / "_meta.json"
	if not meta_src.exists():
		raise SystemExit(f"la copia no tiene _meta.json (¿no se cerró?): {meta_src}")
	meta = json.loads(meta_src.read_text(encoding="utf-8"))
	if meta.get("degraded") or meta.get("failed_splits"):
		raise SystemExit("la copia está `degraded`: ciérrala antes de promover (hay splits sin anotar)")

	h_copia = meta.get("input_hash")
	h_real = _actual_hash(dst_root, dir_rel)
	if not h_copia or not h_real:
		raise SystemExit("sin input_hash en alguno de los dos lados: no se puede verificar")
	if h_copia != h_real:
		raise SystemExit(f"la sesión real cambió (hash {h_real[:12]}… ≠ {h_copia[:12]}…): NO se promueve")

	acciones = ["annotate/", "cycles.json"]
	if write:
		if (dst / "annotate").exists():
			shutil.rmtree(dst / "annotate")
		shutil.copytree(src / "annotate", dst / "annotate")
		if (src / "cycles.json").exists():
			shutil.copy2(src / "cycles.json", dst / "cycles.json")
		# `_session.json`: merge del stage annotate (la copia lo escribió).
		src_sess = src / "_session.json"
		if src_sess.exists():
			nuevo = json.loads(src_sess.read_text(encoding="utf-8"))
			actual = {}
			dst_sess = dst / "_session.json"
			if dst_sess.exists():
				actual = json.loads(dst_sess.read_text(encoding="utf-8"))
			stages = {**(actual.get("stages") or {}), **(nuevo.get("stages") or {})}
			actual.update({"stages": stages, "updated_at": nuevo.get("updated_at")})
			dst_sess.write_text(json.dumps(actual, ensure_ascii=False, indent=1), encoding="utf-8")
	return {"dir": dir_rel, "acciones": acciones, "notas": int(meta.get("notas") or 0), "hash": h_copia[:16]}


def main(argv: Optional[Sequence[str]] = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	parser.add_argument("--from", dest="src", type=Path, required=True, help="Raíz de la copia (p. ej. /tmp/opencode/ab)")
	parser.add_argument("--session", required=True, help="source:ses_x")
	parser.add_argument("--root", type=Path, default=None, help="Raíz Memento destino (def: la configurada)")
	parser.add_argument("--write", action="store_true", help="Aplica de verdad (por defecto, solo enseña el plan)")
	args = parser.parse_args(argv)

	dst_root = Path(args.root).expanduser() if args.root else get_memento_root()
	src_root = Path(args.src).expanduser()
	registry = MementoRegistry()
	source, sid, entry = _resolve(registry, args.session)
	dir_rel = entry.get("dir") or ""
	if not dir_rel:
		raise SystemExit("sesión sin dir en el registry")

	plan = promote(src_root, dst_root, dir_rel, write=args.write)
	print(f"  {args.session} · {plan['notas']} notas · hash {plan['hash']}… · copia: {', '.join(plan['acciones'])}")
	if not args.write:
		print("  (dry-run: añade --write para aplicar)")
		return 0

	# Registry: la sesión queda anotada al día con ESTE contenido.
	from datetime import datetime, timezone

	meta = json.loads((dst_root / dir_rel / "annotate" / "_meta.json").read_text(encoding="utf-8"))
	prev = entry.get("agentic") or {}
	entry["agentic"] = {
		**prev,
		"hash": entry.get("memento_hash"),
		"distill_hash": entry.get("memento_hash"),
		"annotate_pending": False,
		"annotate_prompt_version": meta.get("annotate_prompt_version"),
		"annotate_notes": meta.get("notas"),
		"engine_annotate": meta.get("engine"),
		"annotated_at": meta.get("annotated_at") or datetime.now(timezone.utc).isoformat(),
	}
	registry.save()
	print("  registry actualizado (annotate_pending=false)")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
