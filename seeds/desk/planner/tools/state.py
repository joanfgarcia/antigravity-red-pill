#!/usr/bin/env python3
"""STATE.md — punto de entrada en frío del desk (P2-ARNES-004 §3.2).

Genera un snapshot determinista (sin LLM) que reúne, en un solo sitio:
- el panel activo (fases, prioridades, enlaces) — reutiliza `panel.py`;
- las **decisiones abiertas** del ledger — reutiliza `decisions.py`;
- los ítems **blocked/paused** con su `reason`.

Se **genera** (no se mantiene a mano): regenéralo tras cambios relevantes.
El digest OPEN LOOPS del handshake (kernel) cubre las notas/cola; aquí manda el desk.

Uso: python3 planner/tools/state.py [-o STATE.md]

Escribe SÓLO con `-o`. Sin `-o` imprime por stdout y no toca el disco, para que
inspeccionar el estado no deje ficheros sueltos o pisados por accidente:

    python3 planner/tools/state.py             # imprime (no escribe nada)
    python3 planner/tools/state.py -o STATE.md # escribe donde digas
    python3 planner/tools/state.py -o -        # stdout, explícito
"""

from __future__ import annotations

import argparse
import re
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]

# Reutiliza los parsers del panel (mismo árbol, misma verdad).
import sys  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import panel  # noqa: E402

_FM = re.compile(r"^---\s*\n(.*?)\n---", re.DOTALL | re.MULTILINE)


def _blocked(docs: list) -> list[tuple[str, str, str]]:
	"""(ruta, status, reason) de los ítems blocked/paused."""
	out: list[tuple[str, str, str]] = []
	for d in docs:
		if d.status not in ("blocked", "paused"):
			continue
		try:
			text = d.path.read_text(encoding="utf-8")
			m = _FM.search(text)
			fm = (yaml.safe_load(m.group(1)) if m else {}) or {}
		except Exception:
			fm = {}
		out.append((d.rel, d.status, str(fm.get("reason") or "(sin reason ⚠)")))
	return sorted(out)


def build(root: Path = ROOT) -> str:
	# STATE.md es el derivado: no puede listarse a sí mismo (si no, la primera
	# generación no incluye la fila y la segunda sí -> --check miente).
	docs = [d for d in panel.load_docs(root) if d.path != root / "STATE.md"]
	body = panel.render(docs, {"root": root}).rstrip()
	blocked = _blocked(docs)

	lines = [
		"---",
		"type: index",
		'title: "STATE.md — punto de entrada en frío (generado)"',
		"status: active",
		f"created: {date.today()}",
		"author: \"planner/tools/state.py (generado)\"",
		"project: aleth-core",
		"tags: [state, generado, entrada-fria]",
		"---",
		"",
		"> **Generado por `planner/tools/state.py`** — NO editar a mano; regenéralo.",
		"> El digest `OPEN LOOPS` del handshake cubre notas/cola; esto es el estado del desk.",
		"",
		body,
		"",
		"## 🚧 Bloqueados / paused",
		"",
	]
	if blocked:
		for rel, status, reason in blocked:
			lines.append(f"- `{rel}` · **{status}** — {reason}")
	else:
		lines.append("- (ninguno)")
	lines.append("")
	return "\n".join(lines)


def normalize(text: str) -> str:
	"""Neutraliza las fechas volátiles para comparar contenido."""
	text = re.sub(r"^created: .*$", "created: <date>", text, flags=re.MULTILINE)
	return re.sub(
		r"(_Generado por `planner/tools/panel\.py` · )\d{4}-\d{2}-\d{2}(_)",
		r"\1<date>\2",
		text,
	)


def main() -> int:
	ap = argparse.ArgumentParser(
		description="Genera STATE.md (entrada en frío del desk).",
		epilog=(
			"ESCRIBE SÓLO CON -o: sin -o imprime por stdout y no toca el disco.\n"
			"  state.py                imprime el estado (no escribe nada)\n"
			"  state.py -o STATE.md    lo escribe en ese fichero\n"
			"  state.py -o -           imprime, explícito\n"
			"  state.py --check        exit 1 si STATE.md está desfasado (ignora la fecha)\n"
		),
		formatter_class=argparse.RawDescriptionHelpFormatter,
	)
	ap.add_argument("-o", "--output", metavar="FICHERO", help="Fichero destino; '-' = stdout. Sin -o sólo imprime.")
	ap.add_argument("--root", type=Path, default=ROOT)
	ap.add_argument(
		"--check",
		action="store_true",
		help="Compara con el STATE.md existente (ignora la fecha); exit 1 si está desfasado.",
	)
	args = ap.parse_args()
	if args.check:
		target = Path(args.output) if args.output and args.output != "-" else args.root / "STATE.md"
		if not target.exists():
			print(f"[state] {target} no existe — regenéralo con state.py -o {target}", file=sys.stderr)
			return 1
		if normalize(build(args.root)) != normalize(target.read_text(encoding="utf-8")):
			print(f"[state] {target} está desfasado — regenéralo: python3 planner/tools/state.py -o {target}", file=sys.stderr)
			return 1
		print(f"[state] {target} al día.")
		return 0
	report = build(args.root)
	if args.output and args.output != "-":
		Path(args.output).write_text(report, encoding="utf-8")
		print(f"STATE.md escrito en {args.output}")
	else:
		# Escribir SÓLO con -o: inspeccionar el estado no debe dejar ficheros.
		print(report)
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
