#!/usr/bin/env python3
"""Invariantes de cierre del pase de Memento (MECH-001 g) — solo lectura.

El job cuenta *steps*, no *cobertura*: una sesión puede quedar `success` con
huecos (splits sin nota, parcial huérfano, `annotate/` sin `_meta`). Este checker
mira el árbol y lo dice. No escribe nada, no usa GPU.

	uv run python scripts/memento_invariants.py --job <job_id>
	uv run python scripts/memento_invariants.py --sessions opencode:ses_x,opencode:ses_y
	uv run python scripts/memento_invariants.py --job <id> --json

Salida: 0 = OK · 1 = WARN · 2 = FAIL.

Cobertura: unión de `source_lines` (`memento/index.md#lA-B`) de todas las notas
contra las líneas del index, ignorando el frontmatter YAML (no es anotable).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence

_REPO = Path(__file__).parent.parent
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "src"))

from red_pill.memento import get_memento_root  # noqa: E402
from red_pill.memento.registry import MementoRegistry  # noqa: E402

_LINES = re.compile(r"#l(\d+)-(\d+)")
# Por debajo de este % de cobertura entendemos que la sesión NO está anotada de
# verdad (las notas son de otra versión del index, o hay un hueco grande).
_FAIL_COVERAGE = 50.0
_WARN_COVERAGE = 95.0
# Huecos menores que esto son separadores/cabecera del cuerpo (títulos, líneas
# en blanco, metadatos): no son contenido que se anote. Medido 30-nov: todas las
# sesiones caían al 95-99 % por un tramo de 7 líneas al principio y sueltas.
_GAP_MIN = 10


@dataclass
class SessionReport:
	session_id: str
	notes: int = 0
	coverage: float = 0.0
	gaps: List[str] = field(default_factory=list)
	problems: List[str] = field(default_factory=list)
	warnings: List[str] = field(default_factory=list)


def _frontmatter_lines(index: Path) -> int:
	"""Líneas del frontmatter YAML del index (0 si no hay)."""
	try:
		lines = index.read_text(encoding="utf-8", errors="replace").splitlines()
	except OSError:
		return 0
	if not lines or lines[0].strip() != "---":
		return 0
	for i in range(1, len(lines)):
		if lines[i].strip() == "---":
			return i + 1
	return 0


def _ranges(texto: str) -> Optional[tuple]:
	m = _LINES.search(texto[:800])
	return (int(m.group(1)), int(m.group(2))) if m else None


def audit_session(root: Path, session_id: str, dir_rel: str) -> SessionReport:
	"""Invariantes de una sesión (read-only)."""
	rep = SessionReport(session_id=session_id)
	base = root / dir_rel
	ann = base / "annotate"
	notas = sorted(ann.glob("*.md")) if ann.is_dir() else []
	rep.notes = len(notas)
	meta_path = ann / "_meta.json"

	if not notas and not meta_path.exists():
		return rep  # sesión nunca anotada: no es su problema
	if notas and not meta_path.exists():
		rep.problems.append("notas sin _meta.json (estado inconsistente)")
	# `_meta.notas` es el contador que lee el resto del pase (backlog, deltas).
	# Sólo avisa si va POR DEBAJO de las notas en disco: es la dirección que hace
	# que el siguiente pase repita trabajo (medido 1-dic: 79 declaradas con 82).
	# Un exceso es el artefacto de un cierre antiguo que contó antes de podar un
	# duplicado; no vuelve a procesarse nada.
	if meta_path.exists():
		try:
			declaradas = int((json.loads(meta_path.read_text(encoding="utf-8")) or {}).get("notas") or 0)
		except (OSError, json.JSONDecodeError, ValueError):
			declaradas = -1
		if declaradas >= 0 and declaradas < len(notas):
			rep.warnings.append(f"_meta.notas={declaradas} pero hay {len(notas)} nota(s) en disco (el pase repetirá trabajo)")
	if meta_path.exists():
		try:
			meta = json.loads(meta_path.read_text(encoding="utf-8"))
		except (OSError, json.JSONDecodeError):
			rep.problems.append("_meta.json ilegible")
			meta = {}
		degraded = bool(meta.get("degraded") or meta.get("failed_splits"))
		if degraded:
			rep.warnings.append(f"degraded: {len(meta.get('failed_splits') or {})} split(s) pendientes de reintento")
		missing_pol = meta.get("polaroid_missing") or []
		if notas and missing_pol:
			rep.problems.append(f"notas sin polaroid: {', '.join(map(str, missing_pol[:4]))}")
		if not notas and int(meta.get("notas") or 0) == 0:
			if degraded:
				# 0 notas + splits fallidos = anotación incompleta, no vacío.
				rep.problems.append("0 notas con splits fallidos (anotación incompleta)")
			elif meta.get("empty") and meta.get("empty_reason"):
				if missing_pol:
					rep.problems.append(f"vacío explícito SIN polaroid: {', '.join(map(str, missing_pol[:4]))}")
				# Vacío explícito CON polaroid es una categoría legítima del contrato
				# de 0 notas (P-04): no es anomalía. Avisar aquí hacía que cada noche
				# salieran ~16 avisos benignos y el job se sellara DEGRADED por ellos
				# (1-dic), escondiendo los de verdad.
			else:
				rep.warnings.append("0 notas SIN marcar (¿fallo de extracción o vacío legítimo?)")
		if ann.is_dir() and (ann / "_partial.json").exists():
			rep.warnings.append("parcial huérfano (sesión cerrada con _partial.json)")

	# Cobertura por líneas del index (ignorando el frontmatter).
	index = base / "memento" / "index.md"
	if not index.exists():
		if notas:
			rep.problems.append("notas sin memento/index.md")
		return rep
	cabecera = _frontmatter_lines(index)
	total = len(index.read_text(encoding="utf-8", errors="replace").splitlines())
	cubiertas: set = set()
	for p in notas:
		r = _ranges(p.read_text(encoding="utf-8", errors="replace")[:800])
		if r:
			cubiertas.update(range(r[0], r[1] + 1))
	anotables = total - cabecera
	if anotables > 0:
		cubiertas = {n for n in cubiertas if n > cabecera}
		faltan = sorted(set(range(cabecera + 1, total + 1)) - cubiertas)
		# Agrupa en rangos y descarta los cortos: un hueco de 7 líneas al
		# principio es la cabecera del cuerpo, no material sin anotar.
		tramos: List[str] = []
		material = 0
		if faltan:
			ini = prev = faltan[0]
			for n in faltan[1:]:
				if n == prev + 1:
					prev = n
					continue
				if prev - ini + 1 >= _GAP_MIN:
					tramos.append(f"{ini}-{prev}")
					material += prev - ini + 1
				ini = prev = n
			if prev - ini + 1 >= _GAP_MIN:
				tramos.append(f"{ini}-{prev}")
				material += prev - ini + 1
		# 2-dic-2026: el cociente cuenta MATERIAL, no líneas. Un tramo corto
		# (< _GAP_MIN) ya se descartaba como hueco (cabecera o separador) pero
		# seguía en el denominador: un tramo de 9 líneas hundía una sesión de 20
		# al 55 % para siempre (`06c9bdff`, índice cifrado) y cuatro tramos cortos
		# (12 líneas) otra al 94,2 % (`pi:…2026-10-23`). Con el cociente honesto
		# ambas son 100 % y el WARN que degradaba el DAG desaparece **sin bajar el
		# listón**: un hueco de verdad (≥ _GAP_MIN) sigue avisando y baja el número.
		denominador = len(cubiertas) + material
		rep.coverage = round(100 * len(cubiertas) / denominador, 1) if denominador else 100.0
		rep.gaps = tramos
	else:
		rep.coverage = 100.0
	return rep


def judge(reports: Sequence[SessionReport]) -> tuple:
	"""(nivel, motivos) a partir de los informes. FAIL > WARN > OK."""
	fail: List[str] = []
	warn: List[str] = []
	for r in reports:
		if r.problems:
			fail.extend(f"{r.session_id}: {p}" for p in r.problems)
		if r.warnings:
			warn.extend(f"{r.session_id}: {w}" for w in r.warnings)
		if r.notes and r.coverage and r.coverage < _FAIL_COVERAGE:
			fail.append(f"{r.session_id}: cobertura {r.coverage}% (huecos {', '.join(r.gaps[:3])})")
		elif r.notes and r.coverage < _WARN_COVERAGE:
			detalle = f" (huecos {', '.join(r.gaps[:3])})" if r.gaps else ""
			warn.append(f"{r.session_id}: cobertura {r.coverage}%{detalle}")
	if fail:
		return "fail", fail + warn
	if warn:
		return "warn", warn
	return "ok", []


def _format(reports: Sequence[SessionReport], nivel: str, motivos: List[str]) -> str:
	notas = sum(r.notes for r in reports)
	cob = [r.coverage for r in reports if r.notes]
	cob_txt = f"cobertura min {min(cob):.1f}% · mediana {sorted(cob)[len(cob) // 2]:.1f}%" if cob else "sin notas"
	line = f"invariantes: {len(reports)} ses · {notas:,} notas · {cob_txt} · {nivel.upper()}"
	if motivos:
		line += f" ({len(motivos)} aviso(s))"
	return line


def _recent(root: Path, days: float, registry: MementoRegistry) -> Dict[str, str]:
	"""Sesiones anotadas en los últimos `days` (por `_meta.json.annotated_at`)."""
	from datetime import datetime, timedelta, timezone

	desde = datetime.now(timezone.utc) - timedelta(days=days)
	out: Dict[str, str] = {}
	for source, rows in (registry.state.get("registry") or {}).items():
		for sid, entry in rows.items():
			dir_rel = entry.get("dir")
			if not dir_rel:
				continue
			meta = root / dir_rel / "annotate" / "_meta.json"
			if not meta.exists():
				continue
			try:
				at = datetime.fromisoformat(str(json.loads(meta.read_text(encoding="utf-8")).get("annotated_at")))
			except Exception:
				continue
			if at >= desde:
				out[f"{source}:{sid}"] = dir_rel
	return out


def _targets(job: Optional[str], sessions: Optional[str], registry: MementoRegistry) -> Dict[str, str]:
	"""session_id → dir_rel (del job o de una lista explícita)."""
	if job:
		from scripts.memento_quality_audit import _completed_annotate_items

		wanted = set(_completed_annotate_items(job))
	else:
		wanted = {s.strip() for s in (sessions or "").split(",") if s.strip()}
	out: Dict[str, str] = {}
	for source, rows in (registry.state.get("registry") or {}).items():
		for sid, entry in rows.items():
			if f"{source}:{sid}" in wanted or sid in wanted:
				if entry.get("dir"):
					out[f"{source}:{sid}"] = entry["dir"]
	return out


def main(argv: Optional[Sequence[str]] = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	parser.add_argument("--job", default=None, help="Audita las sesiones que la fase annotate del job completó")
	parser.add_argument("--sessions", default=None, help="CSV de source:ses / ses (alternativa a --job)")
	parser.add_argument("--recent", type=float, default=None, metavar="DIAS", help="Sesiones anotadas en los últimos N días (para el DAG)")
	parser.add_argument("--root", type=Path, default=None, help="Raíz Memento (def: la configurada; para auditar una copia del A/B)")
	parser.add_argument("--json", action="store_true", help="Detalle JSON en stdout")
	parser.add_argument("--quiet", action="store_true", help="Solo la línea de resumen")
	args = parser.parse_args(argv)

	root = Path(args.root).expanduser() if args.root else get_memento_root()
	registry = MementoRegistry()
	if args.recent is not None:
		targets = _recent(root, args.recent, registry)
	else:
		targets = _targets(args.job, args.sessions, registry)
	if not targets:
		parser.error("sin sesiones que auditar (¿--job con annotate completado? ¿--recent demasiado corto?)")

	reports = [audit_session(root, sid, d) for sid, d in sorted(targets.items())]
	nivel, motivos = judge(reports)
	code = {"ok": 0, "warn": 1, "fail": 2}[nivel]

	if args.json:
		print(
			json.dumps(
				{
					"verdict": nivel,
					"reasons": motivos,
					"sessions": [
						{
							"session_id": r.session_id,
							"notes": r.notes,
							"coverage": r.coverage,
							"gaps": r.gaps,
							"problems": r.problems,
							"warnings": r.warnings,
						}
						for r in reports
					],
				},
				ensure_ascii=False,
			)
		)
		return code
	print(_format(reports, nivel, motivos))
	if not args.quiet:
		for m in motivos[:20]:
			print(f"  {m}")
	return code


if __name__ == "__main__":
	raise SystemExit(main())
