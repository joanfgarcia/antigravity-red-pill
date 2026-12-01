#!/usr/bin/env python3
"""A/B `whole` vs `cycles` y staging de una sesión grande (SESSION-002).

Todo ocurre sobre una **copia** en disco: el árbol real no se toca hasta
`promote`, que verifica hash + `degraded` + invariantes y hace copia de
seguridad antes de escribir.

	# 1) prepara la copia (borra annotate/ y cycles.json de la copia)
	uv run python scripts/memento_ab.py prepare --session opencode:ses_x --workdir DIR
	# 2) pase clásico de una tirada (sin partes)
	uv run python scripts/memento_ab.py whole --session opencode:ses_x --workdir DIR
	# 3) pase por ciclos/partes (map + all + finalize)
	uv run python scripts/memento_ab.py cycles --session opencode:ses_x --workdir DIR
	# 4) informe comparativo (JSON + Markdown en DIR)
	uv run python scripts/memento_ab.py report --session opencode:ses_x --workdir DIR
	# 5) adopción guardada en el árbol real
	uv run python scripts/memento_ab.py promote --session opencode:ses_x --workdir DIR

Salidas: 0 = OK · 1 = problema · 77 = LLM no disponible (el job lo difiere).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

_REPO = Path(__file__).parent.parent
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "src"))
sys.path.insert(0, str(_REPO / "scripts"))

from red_pill.memento import get_memento_root  # noqa: E402
from red_pill.memento.record import write_json_atomic  # noqa: E402
from red_pill.memento.registry import MementoRegistry  # noqa: E402

DEFER_EXIT = 77
_MIN_FREE_MB = 2048


def _now() -> str:
	return datetime.now(timezone.utc).isoformat()


def _resolve(registry: MementoRegistry, session: str) -> Tuple[str, str, str, Dict[str, Any]]:
	source, _, sid = session.partition(":")
	if not sid:
		source, sid = "", session
	for s, rows in (registry.state.get("registry") or {}).items():
		if source and s != source:
			continue
		for i, entry in rows.items():
			if i == session or i == sid or i.split(":")[-1] == sid:
				return s, i, entry["dir"], entry
	raise SystemExit(f"sesión no encontrada: {session}")


def _state_path(workdir: Path) -> Path:
	return workdir / ".ab_state.json"


def _load_state(workdir: Path) -> Dict[str, Any]:
	path = _state_path(workdir)
	if not path.exists():
		return {}
	try:
		return json.loads(path.read_text(encoding="utf-8"))
	except (OSError, json.JSONDecodeError):
		return {}


def _save_state(workdir: Path, **kw: Any) -> None:
	state = _load_state(workdir)
	state.update(kw)
	state["updated_at"] = _now()
	write_json_atomic(_state_path(workdir), state)


def _input_hash(root: Path, dir_rel: str) -> Optional[str]:
	from red_pill.memento.agentic.annotate import session_input_hash

	h, _src = session_input_hash(root, dir_rel, [])
	return h


def _notes(root: Path, dir_rel: str) -> int:
	ann = root / dir_rel / "annotate"
	return len(list(ann.glob("*.md"))) if ann.is_dir() else 0


def _meta(root: Path, dir_rel: str) -> Dict[str, Any]:
	path = root / dir_rel / "annotate" / "_meta.json"
	try:
		return json.loads(path.read_text(encoding="utf-8"))
	except (OSError, json.JSONDecodeError):
		return {}


def _llm_ok() -> bool:
	from red_pill.memento.agentic import llm_available

	return bool(llm_available())


# ── prepare ────────────────────────────────────────────────────────────────


def _side_root(args: argparse.Namespace) -> Path:
	workdir = Path(args.workdir).expanduser()
	return workdir if not args.mode else workdir / args.mode


def cmd_prepare(args: argparse.Namespace) -> int:
	real = get_memento_root()
	registry = MementoRegistry()
	source, sid, dir_rel, _entry = _resolve(registry, args.session)
	workdir = Path(args.workdir).expanduser()
	dst = _side_root(args) / dir_rel
	workdir.mkdir(parents=True, exist_ok=True)

	free_mb = shutil.disk_usage(workdir).free // (1024 * 1024)
	if free_mb < _MIN_FREE_MB:
		print(f"prepare: solo {free_mb} MB libres (< {_MIN_FREE_MB}) — aborta")
		return 1

	h = _input_hash(real, dir_rel)
	state = _load_state(workdir)
	if not args.force and state.get("prepared_hash") == h and dst.is_dir() and (dst / "memento" / "index.md").exists():
		print(f"prepare: copia ya preparada ({dir_rel}) — skip")
		return 0

	if dst.exists():
		shutil.rmtree(dst)
	dst.parent.mkdir(parents=True, exist_ok=True)
	shutil.copytree(real / dir_rel, dst)
	for junk in ("annotate",):
		shutil.rmtree(dst / junk, ignore_errors=True)
	(dst / "cycles.json").unlink(missing_ok=True)
	state_dir = workdir
	state_dir.mkdir(parents=True, exist_ok=True)
	_save_state(state_dir, session=args.session, session_id=sid, source=source, dir_rel=dir_rel, mode=args.mode, prepared_hash=h, prepared_at=_now())
	print(f"prepare: {dir_rel} → {dst} (input_hash {str(h)[:12]}…)")
	return 0


# ── whole pass ─────────────────────────────────────────────────────────────


def cmd_whole(args: argparse.Namespace) -> int:
	if not _llm_ok():
		print("whole: LLM no disponible — defer")
		return DEFER_EXIT
	os.environ.setdefault("RP_LLM_TASK", "annotate")

	from red_pill.memento.agentic import http_transport
	from red_pill.memento.agentic.annotate import annotate_session

	workdir = Path(args.workdir).expanduser()
	state = _load_state(workdir)
	dir_rel, sid, source = state.get("dir_rel"), state.get("session_id"), state.get("source")
	if not dir_rel or not sid or not source:
		print("whole: sin prepare previo en el workdir")
		return 1
	root = _side_root(args)
	h = _input_hash(root, dir_rel)
	meta = _meta(root, dir_rel)
	if not args.force and meta.get("input_hash") == h and _notes(root, dir_rel):
		print(f"whole: ya anotada ({meta.get('notas')} notas) — skip")
		return 0

	source = source.split(":")[0] if source else sid.split(":")[0]
	t0 = time.monotonic()
	annotate_session(root, dir_rel, sid, source, http_transport)
	secs = round(time.monotonic() - t0, 1)
	meta = _meta(root, dir_rel)
	_save_state(
		workdir,
		whole_seconds=secs,
		whole_engine=meta.get("engine"),
		whole_notes=meta.get("notas"),
		whole_degraded=meta.get("degraded"),
		whole_at=_now(),
	)
	print(f"whole: {meta.get('notas')} notas en {secs}s · engine {meta.get('engine')} · degraded {meta.get('degraded')}")
	return 0 if _notes(root, dir_rel) else 1


# ── cycles pass ────────────────────────────────────────────────────────────


def _run(cmd: list, env: Optional[Dict[str, str]] = None) -> int:
	print("  $", " ".join(cmd))
	proc = subprocess.run(cmd, cwd=_REPO, env={**os.environ, **(env or {})}, check=False)
	return int(proc.returncode)


def cmd_cycles(args: argparse.Namespace) -> int:
	if not _llm_ok():
		print("cycles: LLM no disponible — defer")
		return DEFER_EXIT
	workdir = Path(args.workdir).expanduser()
	state = _load_state(workdir)
	dir_rel, sid = state.get("dir_rel"), state.get("session")
	if not dir_rel or not sid:
		print("cycles: sin prepare previo en el workdir")
		return 1
	root = _side_root(args)
	py = sys.executable
	base = [py, "scripts/memento_cycles.py", "--root", str(root)]
	t0 = time.monotonic()
	rc = _run([*base, "map", sid, "--write"])
	if rc:
		return rc
	rc = _run([py, "scripts/memento_part.py", "--root", str(root), "--session", sid, "--all"])
	if rc:
		return rc
	rc = _run([py, "scripts/memento_part.py", "--root", str(root), "--session", sid, "--finalize"])
	_save_state(workdir, cycles_seconds=round(time.monotonic() - t0, 1), cycles_notes=_notes(root, dir_rel), cycles_at=_now())
	print(f"cycles: {_notes(root, dir_rel)} notas en {round(time.monotonic() - t0, 1)}s")
	return rc


# ── report ─────────────────────────────────────────────────────────────────


def _metrics(root: Path, dir_rel: str, sid: str, entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
	import memento_invariants as inv
	import memento_quality_audit as qual

	if not _notes(root, dir_rel):
		return None
	rep = inv.audit_session(root, sid, dir_rel)
	q = qual.audit_session(root, {**entry, "session_id": sid, "dir": dir_rel})
	meta = _meta(root, dir_rel)
	out = {
		"notes": rep.notes,
		"coverage": rep.coverage,
		"gaps": rep.gaps[:5],
		"problems": rep.problems,
		"warnings": rep.warnings,
		"engine": meta.get("engine"),
		"prompt": meta.get("annotate_prompt_version"),
		"degraded": bool(meta.get("degraded")),
		"failed_splits": len(meta.get("failed_splits") or {}),
		"input_hash": meta.get("input_hash"),
	}
	if q is not None:
		out.update(
			{
				"p50": q.p50,
				"pct_gt_600": q.pct_gt_600,
				"notes_per_1k": q.notes_per_kchar,
				"dup": q.dedup_colapsable,
				"bio": q.bio_leaks,
				"json_fugas": q.json_leaks,
				"meta_fugas": q.meta_leaks,
				"coro": q.coro_leaks,
				"vacia": q.empty,
				"sin_score": q.unscored,
				"primera_persona": q.pct_primera_persona,
			}
		)
	return out


def _verdict(cycles: Optional[Dict[str, Any]], whole: Optional[Dict[str, Any]]) -> Tuple[str, list]:
	"""Compara por partes. No es un oráculo: marca lo que un humano debe mirar."""
	reasons: list = []
	if cycles is None:
		return "fail", ["sin pase cycles en la copia"]
	if whole is None:
		return "incompleto", ["sin pase whole en la copia"]
	if whole.get("degraded"):
		reasons.append("whole degradado (perdió splits) → cycles no necesita ganar por mucho")
	if cycles.get("degraded"):
		reasons.append("cycles degradado: NO promover hasta reintentar los splits")
	if cycles.get("coverage", 0) + 1.0 < whole.get("coverage", 0):
		reasons.append(f"cobertura cycles {cycles.get('coverage')} < whole {whole.get('coverage')} - 1")
	if cycles.get("dup", 0) > whole.get("dup", 0) or cycles.get("bio", 0) > whole.get("bio", 0):
		reasons.append("cycles con más duplicados o fugas bio que whole")
	if cycles.get("coro", 0) or cycles.get("json_fugas", 0) or cycles.get("meta_fugas", 0):
		reasons.append("cycles con fugas de coro/json/meta")
	# Menos notas NO es peor si la cobertura y la calidad aguantan: el pase por
	# partes consolida más. Solo se avisa si además se pierde cobertura.
	if cycles.get("notes", 0) < whole.get("notes", 0) * 0.8 and cycles.get("coverage", 0) < whole.get("coverage", 0) - 0.5:
		reasons.append(f"cycles con {cycles.get('notes')} notas y {cycles.get('coverage')} % frente a {whole.get('notes')}/{whole.get('coverage')} % de whole")
	if cycles.get("problems"):
		reasons.append("invariantes de cycles con problemas")
	if reasons:
		return "warn", reasons
	return "ok", ["cycles ≥ whole en cobertura y calidad; sin degradados ni fugas"]


def cmd_report(args: argparse.Namespace) -> int:
	real = get_memento_root()
	registry = MementoRegistry()
	_source, sid, dir_rel, entry = _resolve(registry, args.session)
	workdir = Path(args.workdir).expanduser()

	whole_root = workdir / "whole"
	cycles_root = workdir / "cycles"
	whole = _metrics(whole_root, dir_rel, sid, entry) if (whole_root / dir_rel).is_dir() else None
	base = _metrics(real, dir_rel, sid, entry)
	# El lado `cycles` puede ser una copia propia o, si ya se promovió, el árbol
	# real: ambos son el mismo pase y el hash lo garantiza.
	cycles = _metrics(cycles_root, dir_rel, sid, entry) if (cycles_root / dir_rel).is_dir() else base
	level, reasons = _verdict(cycles, whole)
	state = _load_state(workdir)
	report = {
		"session": args.session,
		"dir_rel": dir_rel,
		"at": _now(),
		"verdict": level,
		"reasons": reasons,
		"whole": whole,
		"cycles": cycles,
		"cycles_source": "copia" if (cycles_root / dir_rel).is_dir() else "árbol real (ya promovido)",
		"baseline_real": base,
		"timing": {k: v for k, v in state.items() if k.endswith("_seconds") or k.endswith("_notes")},
	}
	write_json_atomic(workdir / "report.json", report)
	(workdir / "report.md").write_text(_render_md(report), encoding="utf-8")
	print(_render_md(report))
	return 0 if level in ("ok", "incompleto") else 1


def _fmt(v: Any, suffix: str = "") -> str:
	return "—" if v is None else f"{v}{suffix}"


def _render_md(r: Dict[str, Any]) -> str:
	rows = [
		("Notas", "notes", ""),
		("Cobertura", "coverage", " %"),
		("p50 (chars)", "p50", ""),
		(">600 chars", "pct_gt_600", " %"),
		("notas/1k", "notes_per_1k", ""),
		("dup", "dup", ""),
		("bio", "bio", ""),
		("fugas json/meta", "fugas", ""),
		("coro", "coro", ""),
		("degraded", "degraded", ""),
		("engine", "engine", ""),
	]
	w, c = r.get("whole") or {}, r.get("cycles") or {}

	def cell(d: Dict[str, Any], key: str) -> Any:
		if key == "fugas":
			return (d.get("json_fugas") or 0) + (d.get("meta_fugas") or 0)
		return d.get(key)

	lines = [
		f"# A/B {r['session']}",
		"",
		f"**Veredicto**: `{r['verdict']}` — " + "; ".join(r["reasons"]),
		"",
		"| Métrica | whole | cycles |",
		"|---|---|---|",
	]
	for label, key, suffix in rows:
		lines.append(f"| {label} | {_fmt(cell(w, key), suffix)} | {_fmt(cell(c, key), suffix)} |")
	t = r.get("timing") or {}
	lines += ["", f"Tiempos: whole {t.get('whole_seconds', '—')} s · cycles {t.get('cycles_seconds', '—')} s"]
	return "\n".join(lines) + "\n"


# ── promote ────────────────────────────────────────────────────────────────


def _backup(real: Path, dir_rel: str, backup_dir: Path) -> Path:
	backup_dir.mkdir(parents=True, exist_ok=True)
	tag = datetime.now().strftime("%Y%m%d-%H%M%S")
	out = backup_dir / f"{tag}-{dir_rel.replace('/', '_')}.tgz"
	with tarfile.open(out, "w:gz") as tf:
		tf.add(real / dir_rel, arcname=dir_rel)
	for reg in (real / "memento_registry.json", real.parent / "memento_registry.json"):
		if reg.exists():
			shutil.copy2(reg, backup_dir / f"{tag}-{reg.name}")
	return out


def cmd_promote(args: argparse.Namespace) -> int:
	real = get_memento_root()
	registry = MementoRegistry()
	_source, sid, dir_rel, _entry = _resolve(registry, args.session)
	root = _side_root(args)
	meta = _meta(root, dir_rel)
	if not _notes(root, dir_rel) or not meta:
		print("promote: la copia no tiene notas/_meta — nada que promover")
		return 1

	guards = []
	h_copy, h_real = meta.get("input_hash"), _input_hash(real, dir_rel)
	if not h_copy or h_copy != h_real:
		guards.append(f"input_hash no coincide (copia {str(h_copy)[:12]}… vs real {str(h_real)[:12]}…)")
	if meta.get("degraded") or meta.get("failed_splits"):
		guards.append(f"copia degraded ({len(meta.get('failed_splits') or {})} splits)")
	if guards:
		print("promote: ABORTA — " + "; ".join(guards))
		return 1

	from memento_invariants import audit_session as inv_audit

	inv = inv_audit(root, sid, dir_rel)
	if inv.problems:
		print("promote: ABORTA — invariantes: " + "; ".join(inv.problems))
		return 1
	if inv.coverage < 90:
		print(f"promote: ABORTA — cobertura {inv.coverage} % < 90 %")
		return 1

	backup = _backup(real, dir_rel, Path(args.backup_dir).expanduser())
	print(f"promote: copia de seguridad → {backup}")

	rc = _run([sys.executable, "scripts/memento_promote.py", "--from", str(root), "--session", args.session, "--write"])
	if rc:
		return rc
	post = inv_audit(real, sid, dir_rel)
	print(f"promote: tras promover, {post.notes} notas · cobertura {post.coverage} %")
	return 0 if not post.problems else 1


# ── cli ────────────────────────────────────────────────────────────────────


def main(argv: Optional[list] = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	parser.add_argument("action", choices=("prepare", "whole", "cycles", "report", "promote"))
	parser.add_argument("--session", required=True, help="source:ses_x")
	parser.add_argument("--workdir", required=True, type=Path, help="Directorio de trabajo del A/B (fuera del árbol real)")
	parser.add_argument("--force", action="store_true", help="Rehacer aunque haya estado previo")
	parser.add_argument("--mode", choices=("whole", "cycles"), default=None, help="Lado del A/B sobre el que operar (prepare/whole/cycles/promote)")
	parser.add_argument("--backup-dir", default="/tmp/opencode/memento-backups", help="Dónde dejar la copia previa al promote")
	args = parser.parse_args(argv)

	if args.action == "prepare":
		return cmd_prepare(args)
	if args.action == "whole":
		return cmd_whole(args)
	if args.action == "cycles":
		return cmd_cycles(args)
	if args.action == "report":
		return cmd_report(args)
	return cmd_promote(args)


if __name__ == "__main__":
	raise SystemExit(main())
