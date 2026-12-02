#!/usr/bin/env python3
"""Aplica un tejido (TIS-NNN) a una parte y deja el registro en `_tis.jsonl`.

Un tejido es una acción mínima sobre una herida (`failed_splits`): ajustar el
presupuesto de extracción, el timeout, etc. **Nunca** edita notas ni el raw.
Cada aplicación se registra —cure o no— con la foto completa de parámetros
efectivos, porque sin ella no se puede reproducir la nota ni decidir el
siguiente tejido.

	uv run python scripts/memento_tissue.py apply --session opencode:ses_x \
		--part cycle-002/part-01 --tis TIS-001 \
		--param MEMENTO_ANNOTATE_CHUNK_CHARS=4000
	uv run python scripts/memento_tissue.py history --session opencode:ses_x

El ledger vive en `<dir>/annotate/_tis.jsonl` y viaja con `promote`.
Idempotencia: `params` NO entra en el contrato de frescura; re-anotar con otra
foto es `--force` explícito sobre la parte (lo hace este comando).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_REPO = Path(__file__).parent.parent
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "src"))

from red_pill.memento import get_memento_root  # noqa: E402
from red_pill.memento.cycles import leaves  # noqa: E402
from red_pill.memento.registry import MementoRegistry  # noqa: E402

# Claves que se fotografían con cada tejido (las que pueden cambiar el resultado).
# El chunk (8.000) es CONTRATO, no una palanca de tejido: entra en la firma del
# pase y una parte con otro chunk no se puede cerrar con las demás. El fallo de
# la gigante era de SALIDA (finish_reason=length), no de entrada.
_FORBIDDEN_PARAMS = {"MEMENTO_ANNOTATE_CHUNK_CHARS"}

_PARAM_KEYS = (
	"MEMENTO_ANNOTATE_CHUNK_CHARS",
	"MEMENTO_ANNOTATE_MAX_TOKENS_CEILING",
	"MEMENTO_ANNOTATE_MAX_TOKENS_FLOOR",
	"MEMENTO_LLM_TIMEOUT",
	"MEMENTO_ANNOTATE_REPEAT_PENALTY",
	"MEMENTO_ANNOTATE_REPEAT_LAST_N",
)


def _now() -> str:
	return datetime.now(timezone.utc).isoformat()


def _resolve(registry: MementoRegistry, session: str) -> Tuple[str, str, str]:
	source, _, sid = session.partition(":")
	if not sid:
		source, sid = "", session
	for s, rows in (registry.state.get("registry") or {}).items():
		if source and s != source:
			continue
		for i, entry in rows.items():
			if i == session or i == sid or i.split(":")[-1] == sid:
				return s, i, entry["dir"]
	raise SystemExit(f"sesión no encontrada: {session}")


def _defaults() -> Dict[str, Any]:
	from red_pill.config import RedPillConfig

	fields = RedPillConfig.model_fields
	return {k: fields[k].default for k in _PARAM_KEYS}


def _n_ctx() -> Optional[int]:
	try:
		from red_pill.core import model_runtime as mr

		return int(mr.resolve({"task": "annotate"}).n_ctx or 0) or None
	except Exception:
		return None


def _snapshot(overrides: Dict[str, Any], part: Dict[str, Any]) -> Dict[str, Any]:
	base = _defaults()
	eff: Dict[str, Any] = {}
	for k in _PARAM_KEYS:
		raw = overrides.get(k, os.getenv(k, base.get(k)))
		ref = base.get(k)
		try:
			if isinstance(ref, bool):
				eff[k] = str(raw).strip().lower() in ("1", "true", "yes", "on")
			elif isinstance(ref, int):
				eff[k] = int(raw)
			elif isinstance(ref, float):
				eff[k] = float(raw)
			else:
				eff[k] = raw if raw is None else str(raw)
		except (TypeError, ValueError):
			eff[k] = raw
	eff["n_ctx"] = _n_ctx()
	eff["over_hard"] = bool(part.get("over_hard"))
	return eff


def _params_hash(snapshot: Dict[str, Any]) -> str:
	blob = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
	return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _error_fp(units: Sequence[str], error: str) -> str:
	blob = ",".join(sorted(units)) + "|" + (error or "")[:300]
	return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _ledger_path(root: Path, dir_rel: str) -> Path:
	return root / dir_rel / "annotate" / "_tis.jsonl"


def _append(path: Path, entry: Dict[str, Any]) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	with path.open("a", encoding="utf-8") as fh:
		fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _read_ledger(path: Path) -> List[Dict[str, Any]]:
	if not path.exists():
		return []
	out = []
	for line in path.read_text(encoding="utf-8").splitlines():
		line = line.strip()
		if not line:
			continue
		try:
			out.append(json.loads(line))
		except json.JSONDecodeError:
			continue
	return out


def _part_failed(part: Dict[str, Any], units: Sequence[str]) -> bool:
	"""¿La parte quedó herida? El nodo de la parte es la fuente, no `_meta`.

	`_meta` solo se actualiza al finalizar el pase; una parte recién fallida
	deja su `degraded`/`failed_units` en `_parts/<cycle>__<part>.json`. Cuando
	no existe `_partial.json`, leer `_meta` vieja sellaba `healed` una parte
	que el propio pase acababa de marcar como fallida (2-dic, `e87060c6`).
	"""
	if part.get("degraded"):
		return True
	return bool(set(part.get("failed_units") or ()) & set(units))


def _part_by_id(root: Path, dir_rel: str, part_id: str) -> Dict[str, Any]:
	path = root / dir_rel / "cycles.json"
	if not path.exists():
		raise SystemExit(f"sin cycles.json en {dir_rel}")
	mapa = json.loads(path.read_text(encoding="utf-8"))
	for p in leaves(mapa):
		if f"{p['parent']}/{p['id']}" == part_id:
			return p
	raise SystemExit(f"parte desconocida: {part_id}")


def _meta(root: Path, dir_rel: str) -> Dict[str, Any]:
	try:
		return json.loads((root / dir_rel / "annotate" / "_meta.json").read_text(encoding="utf-8"))
	except (OSError, json.JSONDecodeError):
		return {}


def _overrides(base: Dict[str, Any], snap: Dict[str, Any]) -> Dict[str, Any]:
	"""Solo lo que difiere del default (el default no se apunta nunca)."""
	out = {}
	for k, v in snap.items():
		if k in ("n_ctx", "over_hard", "env"):
			continue
		if v is not None and base.get(k) is not None and v != base.get(k):
			out[k] = v
	return out


def _parse_params(raw_params: Sequence[str]) -> Dict[str, str]:
	out: Dict[str, str] = {}
	for raw in raw_params:
		k, _, v = raw.partition("=")
		k = k.strip()
		if k in _FORBIDDEN_PARAMS:
			raise SystemExit(
				f"{k} es contrato (8.000 chars), no tejido: el modelo debe cumplir con esa entrada. "
				"El truncado es de SALIDA — usa el techo de tokens, el prompt o un reintento."
			)
		if k not in _PARAM_KEYS:
			raise SystemExit(f"parámetro no soportado por un tejido: {k} (usa {', '.join(_PARAM_KEYS)})")
		out[k] = v.strip()
	return out


def cmd_apply(args: argparse.Namespace) -> int:
	overrides = _parse_params(getattr(args, "param", None) or [])
	root = Path(args.root).expanduser() if args.root else get_memento_root()
	registry = MementoRegistry()
	_source, sid, dir_rel = _resolve(registry, args.session)
	part = _part_by_id(root, dir_rel, args.part)
	part_units = list(part.get("units") or [])
	# La herida es la UNIDAD, no la parte: si `_meta` ya dice qué split falló, el
	# error_fp se calcula sobre esa unidad (si no, dos heridas distintas de la
	# misma parte compartirían huella).
	meta_prev = _meta(root, dir_rel)
	failed_prev = meta_prev.get("failed_splits") or {}
	units = [u for u in part_units if u in failed_prev] or part_units
	err_prev = "; ".join(str((failed_prev.get(u) or {}).get("error") or "") for u in units if u in failed_prev)

	overrides: Dict[str, str] = _parse_params(getattr(args, "param", None) or [])

	env_over: Dict[str, str] = {}
	for raw in getattr(args, "env", None) or []:
		k, _, v = raw.partition("=")
		if not k.strip():
			continue
		env_over[k.strip()] = v.strip()

	snap = _snapshot(overrides, part)
	if env_over:
		snap["env"] = dict(sorted(env_over.items()))
	base = _defaults()
	diff = _overrides(base, snap)
	if not diff and not args.force_defaults:
		print("tejido: no hay overrides respecto al default; nada que registrar/aplicar (usa --force-defaults para forzar)")
		return 0

	tis_id = f"tis-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
	ledger = _ledger_path(root, dir_rel)
	entry = {
		"id": tis_id,
		"state": "attempt",
		"at": _now(),
		"tis": args.tis,
		"session": sid,
		"part": args.part,
		"units": units,
		"part_units": part_units,
		"params": snap,
		"overrides": diff,
		"params_hash": _params_hash(snap),
		"engine": _meta(root, dir_rel).get("engine"),
		"prompt": _meta(root, dir_rel).get("annotate_prompt_version"),
		"input_hash": _meta(root, dir_rel).get("input_hash"),
		"error": err_prev or args.error or "",
		"error_fp": _error_fp(units, err_prev or args.error or ""),
	}
	changes = {k: v for k, v in diff.items()}
	entry["changed"] = changes
	if args.dry_run:
		print(json.dumps({k: entry[k] for k in ("id", "tis", "part", "overrides", "params_hash")}, indent=1, ensure_ascii=False))
		print("dry-run: no se escribe ledger ni se llama al modelo")
		return 0
	_append(ledger, entry)

	env = {**os.environ, **{k: str(v) for k, v in overrides.items()}, **env_over, "RP_LLM_TASK": "annotate"}
	cmd = [sys.executable, "scripts/memento_part.py", "--root", str(root), "--session", sid, "--part", args.part, "--force"]
	t0 = time.monotonic()
	proc = subprocess.run(cmd, cwd=_REPO, env=env, check=False)
	secs = round(time.monotonic() - t0, 1)

	# En modo PARTE, `_meta` NO se actualiza hasta `--finalize`: la verdad del
	# intento está en el parcial (failed_splits) y en el nodo de la parte.
	partial_path = root / dir_rel / "annotate" / "_partial.json"
	failed_units: set = set()
	try:
		partial = json.loads(partial_path.read_text(encoding="utf-8"))
		failed_units = set((partial.get("failed_splits") or {}).keys())
	except (OSError, json.JSONDecodeError):
		pass
	meta = _meta(root, dir_rel)
	pj = root / dir_rel / "annotate" / "_parts" / (args.part.replace("/", "__") + ".json")
	data: Optional[Dict[str, Any]] = None
	try:
		data = json.loads(pj.read_text(encoding="utf-8"))
	except (OSError, json.JSONDecodeError):
		data = None
	# El nodo de la parte es la verdad del intento en modo parte: `_meta` solo
	# se actualiza al finalizar y el parcial puede no existir. Mirar `_meta`
	# vieja sellaba `healed` una parte que acababa de fallar (2-dic).
	if data is not None:
		failed = _part_failed(data, units)
	elif partial_path.exists():
		failed = any(u in failed_units for u in units)
	else:
		failed = bool(meta.get("degraded") or meta.get("failed_splits"))
	notas = 0
	if data is not None:
		notas = int(data.get("notas") or 0)
		if diff:
			data["params"] = snap
			data["params_hash"] = _params_hash(snap)
		else:
			# Vuelta a defaults: el nodo no puede conservar la foto anterior.
			data.pop("params", None)
			data.pop("params_hash", None)
		try:
			pj.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
		except OSError:
			pass

	_append(
		ledger,
		{
			"id": tis_id,
			"state": "result",
			"at": _now(),
			"tis": args.tis,
			"part": args.part,
			"units": units,
			"outcome": "failed" if failed else "healed",
			"degraded": failed,
			"notes": notas,
			"seconds": secs,
			"returncode": int(proc.returncode),
		},
	)
	print(f"{args.tis}: {'FALLÓ' if failed else 'curó'} · {notas} notas · {secs}s · ledger {ledger}")
	return 0 if not failed else 1


def cmd_quarantine(args: argparse.Namespace) -> int:
	"""Declara una unidad no anotable por el modelo actual (hueco explícito)."""
	root = Path(args.root).expanduser() if args.root else get_memento_root()
	registry = MementoRegistry()
	_source, sid, dir_rel = _resolve(registry, args.session)
	part = _part_by_id(root, dir_rel, args.part)
	part_units = list(part.get("units") or [])
	meta_prev = _meta(root, dir_rel)
	failed_prev = meta_prev.get("failed_splits") or {}
	units = list(args.unit or []) or [u for u in part_units if u in failed_prev]
	if not units:
		raise SystemExit("quarantine: no hay unidades heridas; usa --unit")
	pj = root / dir_rel / "annotate" / "_parts" / (args.part.replace("/", "__") + ".json")
	if not pj.exists():
		raise SystemExit(f"quarantine: no existe el nodo de la parte {args.part}")
	data = json.loads(pj.read_text(encoding="utf-8"))
	q = dict(data.get("quarantined") or {})
	err_prev = "; ".join(str((failed_prev.get(u) or {}).get("error") or "") for u in units)
	for u in units:
		q[u] = {
			"reason": args.reason,
			"at": _now(),
			"engine": data.get("engine") or _meta(root, dir_rel).get("engine"),
			"error_fp": _error_fp([u], err_prev),
			"error": err_prev[:200],
		}
	data["quarantined"] = q
	pj.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
	ledger = _ledger_path(root, dir_rel)
	tis_id = f"tis-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
	_append(ledger, {"id": tis_id, "state": "attempt", "at": _now(), "tis": "TIS-999", "session": sid, "part": args.part, "units": units, "error": err_prev[:200]})
	_append(ledger, {"id": tis_id, "state": "result", "at": _now(), "tis": "TIS-999", "part": args.part, "units": units, "outcome": "quarantined", "reason": args.reason})
	print(f"cuarentena: {', '.join(units)} en {args.part} — hueco declarado ({args.reason})")
	return 0


def cmd_history(args: argparse.Namespace) -> int:
	root = Path(args.root).expanduser() if args.root else get_memento_root()
	registry = MementoRegistry()
	_source, sid, dir_rel = _resolve(registry, args.session)
	rows = _read_ledger(_ledger_path(root, dir_rel))
	if args.json:
		print(json.dumps(rows, ensure_ascii=False, indent=2))
		return 0
	if not rows:
		print(f"sin tejidos registrados en {dir_rel}")
		return 0
	print(f"{'id':<28} {'tis':<10} {'parte':<22} {'estado':<9} notas  s")
	for e in rows:
		if e.get("state") != "result":
			continue
		print(
			f"{e.get('id'):<28} {e.get('tis'):<10} {e.get('part', ''):<22} {e.get('outcome', ''):<9} {e.get('notes', 0):>5}  {e.get('seconds', 0):>5}"
		)
	return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	sub = parser.add_subparsers(dest="cmd", required=True)
	for name in ("apply", "history", "quarantine"):
		p = sub.add_parser(name)
		p.add_argument("--session", required=True, help="source:ses_x")
		p.add_argument("--root", type=Path, default=None, help="Raíz Memento (def: la configurada)")
		if name == "apply":
			p.add_argument("--part", required=True, help="cycle-NNN/part-MM")
			p.add_argument("--tis", required=True, help="TIS-001…")
			p.add_argument("--param", action="append", default=[], help="KEY=VALUE de config (repetible)")
			p.add_argument("--env", action="append", default=[], help="KEY=VALUE de entorno (p.ej. RP_NO_THINK=1)")
			p.add_argument("--error", default="", help="Texto del error que se está tratando (para error_fp)")
			p.add_argument("--force-defaults", action="store_true", help="Permitir un TIS sin overrides (raro)")
			p.add_argument("--dry-run", action="store_true")
			p.set_defaults(func=cmd_apply)
		elif name == "quarantine":
			p.add_argument("--part", required=True, help="cycle-NNN/part-MM")
			p.add_argument("--unit", action="append", default=[], help="unidad (def: failed_splits de la parte)")
			p.add_argument("--reason", required=True, help="por qué no es anotable por el modelo actual")
			p.set_defaults(func=cmd_quarantine)
		else:
			p.add_argument("--json", action="store_true")
			p.set_defaults(func=cmd_history)
	args = parser.parse_args(argv)
	return args.func(args)


if __name__ == "__main__":
	raise SystemExit(main())
