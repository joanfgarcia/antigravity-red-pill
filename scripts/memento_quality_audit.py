#!/usr/bin/env python3
"""Auditoría de calidad de las notas de annotate (para el vigía del backfill).

Lee las notas ya escritas (`annotate/*.md`) de las sesiones que un job dio por
completadas y comprueba, sin GPU y sin tocar nada, que la calidad se mantiene y
que no hay fugas. Está pensado para una línea del vigilante: `--quiet` imprime
una sola línea y devuelve código 1 si algo se sale de los umbrales.

	uv run python scripts/memento_quality_audit.py --job 7cc29635-1974-4bdc-a7b8-323039019298 --quiet
	uv run python scripts/memento_quality_audit.py --sessions ses_f7df55b2 --json

Umbrales (absolutos, sin deltas complicados):

	FAIL  bio_leaks > 0 (fuga de identidad) · json_leaks > 0 (JSON en el cuerpo)
	WARN  meta_leaks > 1 · dedup_colapsible > 2 % · pct_gt_600 > 3 %
	WARN  p50 fuera de [120, 700] chars · notas/1k chars fuera de [0,7 · 2,6]
	WARN  engine distinto del esperado · notas sin puntuar · coro_leaks > 0
	WARN  deriva de p50 > 30 % frente a la auditoría anterior (solo con ≥200 notas)

`coro_leaks` cuenta notas que arrastran el SOBRE de un mensaje de coro
(`[CORO`, `MENSAJE ENTRE ALMAS`): hoy esos mensajes entran al árbol como rol
`Usuario` (gap conocido en `speaker.py`), así que una nota que los cite es una
atribución al Operador que no lo era. No cuenta menciones a `MinionInbox` ni a
`coro_api`: son nombres de componente que el corpus nombra legítimamente (en las
sesiones de job-manager salen 70 veces sin ser fuga).
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from red_pill.config import get_state_dir
from red_pill.memento import get_memento_root
from red_pill.memento.agentic.annotation_quality import compute_note_metrics
from red_pill.memento.ascension import parse_refine
from red_pill.memento.registry import MementoRegistry

EXPECTED_ENGINE = "k2_horizon_7b"
BASELINE = {"p50": 220.0, "pct_gt_600": 0.6, "dedup_pct": 0.0}

# Cuerpo que EMPIEZA por JSON = volcado, no cita. MECH-001 (f): `[` seguido de
# texto (`[CORO notify] …`) no es JSON; antes contaba como fuga.
_JSON_BODY = re.compile(r"^\s*(?:\[\s*[\{\"\]]|\{\s*[\"\}])")
_META_LEAK = re.compile(r"```|As an AI|I cannot|Lo siento|como modelo de lenguaje", re.I)
# Solo el sobre del mensaje: los nombres de componente (`MinionInbox`, `coro_api`)
# son prosa legítima y generaban WARN falsos en las sesiones de job-manager.
# MECH-001 (f), 2026-11-30: y además el sobre tiene que ABRIR una línea. Citar
# `` `[CORO] 2 cartas` `` o decir «vía CORO notify hilo E-x» es prosa, no un
# sobre arrastrado (los dos falsos positivos del 29-nov).
_CORO = re.compile(r"^\s*(?:\*\*|`)?\s*(?:\[CORO|CORO notify|MENSAJE ENTRE ALMAS)", re.I | re.M)


@dataclass
class NoteAudit:
	session_id: str
	notes: int = 0
	input_chars: int = 0
	p50: float = 0.0
	p90: int = 0
	max: int = 0
	pct_gt_600: float = 0.0
	pct_primera_persona: float = 0.0
	dedup_colapsable: int = 0
	near_dups: int = 0
	bio_leaks: int = 0
	json_leaks: int = 0
	meta_leaks: int = 0
	coro_leaks: int = 0
	empty: int = 0
	no_frontmatter: int = 0
	unscored: int = 0
	engines: List[str] = field(default_factory=list)

	@property
	def notes_per_kchar(self) -> float:
		return round(1000 * self.notes / self.input_chars, 2) if self.input_chars else 0.0


@dataclass
class Verdict:
	level: str  # ok | warn | fail
	reasons: List[str] = field(default_factory=list)

	@property
	def code(self) -> int:
		return {"ok": 0, "warn": 1, "fail": 2}[self.level]


def audit_session(root: Path, entry: Dict[str, Any], *, engine: str = EXPECTED_ENGINE) -> Optional[NoteAudit]:
	"""Métricas de las notas de una sesión ya anotada (sin tocar disco)."""
	import red_pill.config as cfg
	from red_pill.memento.agentic.fragments import work_units

	session_dir = root / entry["dir"]
	annotate_dir = session_dir / "annotate"
	paths = sorted(annotate_dir.glob("*.md"))
	if not paths:
		return None
	notes = [(p, *parse_refine(p.read_text(encoding="utf-8"))) for p in paths]
	anns = [
		{"text": body, "title": fm.get("title"), "work_score": fm.get("work_score"), "social_score": fm.get("social_score")} for _p, fm, body in notes
	]
	th = float(getattr(cfg, "MEMENTO_ANNOTATE_DEDUP_THRESHOLD", 0.6))
	m = compute_note_metrics(anns, dedup_threshold=th)
	lens = [len(body) for _p, _fm, body in notes]
	a = NoteAudit(session_id=str(entry.get("session_id") or entry.get("dir")))
	a.notes = len(notes)
	a.input_chars = sum(len(u.content) for u in work_units(session_dir))
	a.p50 = statistics.median(lens)
	a.p90 = sorted(lens)[min(len(lens) - 1, int(len(lens) * 0.9))]
	a.max = max(lens)
	a.pct_gt_600 = float(m["pct_gt_600"])
	a.pct_primera_persona = float(m["pct_primera_persona"])
	a.dedup_colapsable = int(m["dedup_collapsible"])
	a.near_dups = int(m["near_dups"])
	a.bio_leaks = int(m["bio_leaks"])
	a.engines = sorted({str(fm.get("engine")) for _p, fm, _b in notes})
	for _p, fm, body in notes:
		if _JSON_BODY.search(body):
			a.json_leaks += 1
		if _META_LEAK.search(body):
			a.meta_leaks += 1
		if _CORO.search(body):
			a.coro_leaks += 1
		if len(body) < 40:
			a.empty += 1
		if not fm:
			a.no_frontmatter += 1
		if fm.get("work_score") is None:
			a.unscored += 1
	return a


def judge(audits: Sequence[NoteAudit], previous: Optional[Dict[str, Any]] = None) -> Verdict:
	"""Umbrales absolutos + deriva de p50 sobre la auditoría anterior."""
	notes = sum(a.notes for a in audits)
	in_chars = sum(a.input_chars for a in audits)
	if not notes:
		return Verdict("ok", ["sin notas todavía"])
	p50 = _global_p50(audits)
	gt600 = sum(a.pct_gt_600 * a.notes for a in audits) / notes
	dedup = 100 * sum(a.dedup_colapsable for a in audits) / notes
	fail, warn = [], []
	if sum(a.bio_leaks for a in audits):
		fail.append(f"bio_leaks={sum(a.bio_leaks for a in audits)}")
	if sum(a.json_leaks for a in audits):
		fail.append(f"json_leaks={sum(a.json_leaks for a in audits)}")
	if sum(a.meta_leaks for a in audits) > 1:
		warn.append(f"meta_leaks={sum(a.meta_leaks for a in audits)}")
	if dedup > 2.0:
		warn.append(f"dedup={dedup:.1f}%")
	if gt600 > 3.0:
		warn.append(f">600={gt600:.1f}%")
	if not 120 <= p50 <= 700:
		warn.append(f"p50={p50:.0f}")
	per_k = 1000 * notes / in_chars if in_chars else 0
	if not 0.7 <= per_k <= 2.6:
		warn.append(f"notas/1k={per_k:.2f}")
	if any(e != EXPECTED_ENGINE for a in audits for e in a.engines):
		warn.append(f"engine={sorted({e for a in audits for e in a.engines})}")
	if sum(a.unscored for a in audits):
		warn.append(f"sin_puntuar={sum(a.unscored for a in audits)}")
	if sum(a.coro_leaks for a in audits):
		warn.append(f"coro_leaks={sum(a.coro_leaks for a in audits)}")
	if previous and notes >= 200 and previous.get("p50"):
		drift = abs(p50 - float(previous["p50"])) / float(previous["p50"])
		if drift > 0.30:
			warn.append(f"deriva_p50={100 * drift:.0f}%")
	if fail:
		return Verdict("fail", fail + warn)
	if warn:
		return Verdict("warn", warn)
	return Verdict("ok", [])


def _global_p50(audits: Sequence[NoteAudit]) -> float:
	weighted = [a.p50 for a in audits for _ in range(a.notes)]
	return statistics.median(weighted) if weighted else 0.0


def _completed_annotate_items(job_id: str) -> List[str]:
	"""Items de annotate que el job dio por completados (`source:session_id`)."""
	raw = subprocess.run([".venv/bin/red-pill", "job", "status", job_id], capture_output=True, text=True).stdout
	d = json.loads(raw[raw.find("{") :])
	cp = d.get("checkpoint_data") or {}
	items = (cp.get("fanout_items") or {}).get("memento-annotate", [])
	items = list(items.values()) if isinstance(items, dict) else items
	results = cp.get("results") or {}
	out = []
	for i, item in enumerate(items):
		key = f"memento-annotate/memento-annotate-{i}"
		if key in results and "FAILED" not in str(results[key]):
			out.append(item)
	return out


def _history_path() -> Path:
	path = get_state_dir() / "memento_segments" / "quality_history.jsonl"
	path.parent.mkdir(parents=True, exist_ok=True)
	return path


def _previous_entry() -> Optional[Dict[str, Any]]:
	path = _history_path()
	if not path.exists():
		return None
	lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
	return json.loads(lines[-1]) if lines else None


def _format(audits: Sequence[NoteAudit], verdict: Verdict) -> str:
	notes = sum(a.notes for a in audits)
	in_chars = sum(a.input_chars for a in audits)
	gt600 = sum(a.pct_gt_600 * a.notes for a in audits) / max(1, notes)
	p50 = _global_p50(audits)
	line = (
		f"calidad: {len(audits)} ses · {notes:,} notas · p50 {p50:.0f} · >600 {gt600:.1f}% · "
		f"notas/1k {1000 * notes / max(1, in_chars):.2f} · dup {sum(a.dedup_colapsable for a in audits)} · "
		f"bio {sum(a.bio_leaks for a in audits)} · fugas {sum(a.json_leaks + a.meta_leaks for a in audits)} · "
		f"coro {sum(a.coro_leaks for a in audits)} · {verdict.level.upper()}"
	)
	if verdict.reasons:
		line += " (" + ", ".join(verdict.reasons) + ")"
	return line


def main(argv: Optional[Sequence[str]] = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	parser.add_argument("--job", default=None, help="Job id: audita las sesiones que su fase annotate completó")
	parser.add_argument("--sessions", default=None, help="CSV de sufijos/source:ses (alternativa a --job)")
	parser.add_argument("--json", action="store_true", help="Detalle JSON en stdout")
	parser.add_argument("--quiet", action="store_true", help="Solo la línea del vigilante")
	parser.add_argument("--no-history", action="store_true", help="No escribe la historia de calidad")
	parser.add_argument("--root", type=Path, default=None, help="Raíz Memento (def: la configurada; para auditar una copia)")
	args = parser.parse_args(argv)

	root = Path(args.root).expanduser() if args.root else get_memento_root()
	registry = MementoRegistry()

	if args.job:
		items = _completed_annotate_items(args.job)
	elif args.sessions:
		items = [s.strip() for s in args.sessions.split(",") if s.strip()]
	else:
		parser.error("hace falta --job o --sessions")

	wanted = set(items)
	rows = []
	for source, sessions in (registry.state.get("registry") or {}).items():
		for sid, entry in sessions.items():
			if f"{source}:{sid}" in wanted or sid in wanted:
				rows.append({**entry, "session_id": sid})

	audits: List[NoteAudit] = []
	for entry in rows:
		a = audit_session(root, entry)
		if a is not None:
			audits.append(a)

	previous = None if args.no_history else _previous_entry()
	verdict = judge(audits, previous)
	line = _format(audits, verdict)

	if args.json:
		print(
			json.dumps(
				{
					"verdict": verdict.level,
					"reasons": verdict.reasons,
					"summary": line,
					"sessions": [a.__dict__ for a in audits],
				},
				ensure_ascii=False,
				indent=2,
			)
		)
	else:
		print(
			line
			if args.quiet
			else f"{line}\n"
			+ "\n".join(
				f"  {a.session_id[-14:]:<14} {a.notes:>4} notas · p50 {a.p50:.0f} · >600 {a.pct_gt_600:.1f}% · "
				f"dup {a.dedup_colapsable} · bio {a.bio_leaks} · fugas {a.json_leaks + a.meta_leaks} · 1ªp {a.pct_primera_persona:.0f}%"
				for a in audits
			)
		)

	if not args.no_history and audits:
		notes = sum(a.notes for a in audits)
		entry = {
			"at": datetime.now(timezone.utc).isoformat(),
			"verdict": verdict.level,
			"sessions": len(audits),
			"notes": notes,
			"p50": round(_global_p50(audits), 1),
			"pct_gt_600": round(sum(a.pct_gt_600 * a.notes for a in audits) / max(1, notes), 2),
			"notes_per_kchar": round(1000 * notes / max(1, sum(a.input_chars for a in audits)), 3),
			"dedup": sum(a.dedup_colapsable for a in audits),
			"bio_leaks": sum(a.bio_leaks for a in audits),
			"json_leaks": sum(a.json_leaks for a in audits),
			"meta_leaks": sum(a.meta_leaks for a in audits),
			"coro_leaks": sum(a.coro_leaks for a in audits),
			"reasons": verdict.reasons,
		}
		with _history_path().open("a", encoding="utf-8") as fh:
			fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

	return verdict.code


if __name__ == "__main__":
	raise SystemExit(main())
