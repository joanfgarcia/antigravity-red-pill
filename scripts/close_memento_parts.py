#!/usr/bin/env python3
"""Cierra las sesiones cuyas partes están todas anotadas (T-01).

Tras el fan-out por hojas, las sesiones no tienen `_meta.json` (cada parte se
sella en `_parts/`). Este paso las cierra con `--close-from-parts` sin volver a
llamar al modelo. No toca sesiones frescas ni sesiones con partes fallidas:
esas quedan pendientes y salen por la señal de T-06.

"Fresca" es el criterio canónico de annotate (prompt vigente + `input_hash` del
index), no "existe `_meta.json`": un meta viejo bloqueaba el cierre para siempre
y dejaba la sesión con partes nuevas y meta de una versión anterior (1-dic).

Salida: 0 = nada bloqueado · 1 = hay sesiones con unidades fallidas.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from red_pill.memento import get_memento_root  # noqa: E402
from red_pill.memento.agentic.annotate import close_from_parts  # noqa: E402
from red_pill.memento.agentic.runner import annotate_fresh  # noqa: E402
from red_pill.memento.registry import MementoRegistry  # noqa: E402


def main() -> int:
	root = get_memento_root()
	registry = MementoRegistry()
	closed = fresh = skipped = blocked = 0
	blocked_rows = []
	dirty = False
	for source, sessions in (registry.state.get("registry") or {}).items():
		for sid, entry in sessions.items():
			dir_rel = entry.get("dir")
			if not dir_rel:
				continue
			base = root / dir_rel
			if not (base / "cycles.json").exists() or not (base / "annotate" / "_parts").is_dir():
				continue
			if annotate_fresh(root, dir_rel):
				# Fresca de verdad: nada que cerrar, pero el flag pudo quedarse
				# encendido y reencolaba la sesión cada noche (dd2a82, 1-dic).
				# El hash del `agentic` también se sincroniza: el cierre por
				# partes no lo escribía y el pase general seguía viendo "annotate".
				ag = entry.setdefault("agentic", {}) or {}
				meta = json.loads((base / "annotate" / "_meta.json").read_text(encoding="utf-8"))
				if ag.get("annotate_pending") or ag.get("hash") != meta.get("input_hash"):
					ag["annotate_pending"] = False
					ag["hash"] = meta.get("input_hash")
					ag["annotated_at"] = meta.get("annotated_at")
					entry["agentic"] = ag
					dirty = True
				fresh += 1
				continue
			try:
				close_from_parts(root, dir_rel, f"{source}:{sid}", source)
				closed += 1
				meta = json.loads((base / "annotate" / "_meta.json").read_text(encoding="utf-8"))
				ag = entry.setdefault("agentic", {}) or {}
				ag["hash"] = meta.get("input_hash")
				ag["annotated_at"] = meta.get("annotated_at")
				ag["annotate_pending"] = False
				entry["agentic"] = ag
				dirty = True
			except RuntimeError as exc:
				msg = str(exc)
				if "faltan partes" in msg or "otro render" in msg:
					skipped += 1  # aún anotándose o con delta pendiente
				else:
					blocked += 1
					blocked_rows.append(f"{source}:{sid}: {msg}")
	if dirty and hasattr(registry, "save"):
		registry.save()
	print(
		f"close-parts: {closed} cerrada(s) · {fresh} fresca(s) · "
		f"{skipped} pendiente(s) · {blocked} bloqueada(s)"
	)
	for row in blocked_rows[:10]:
		print(f"  {row}")
	return 1 if blocked else 0


if __name__ == "__main__":
	raise SystemExit(main())
