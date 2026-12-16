#!/usr/bin/env python3
"""Compara corridas del banco RAG-uso (exposición vs uso).

Lee los `*_MANIFEST.json` de `scripts/rag_usage_probe.py` y resume por brazo y
trial: si el trial es válido (ningún turno vacío ni con timeout), el Δscore
medio por recuperación de los puntos que sólo se expusieron, el máximo
alcanzado sin uso y el mínimo de los usados. Si el primero adelanta al segundo,
el peso de exposición está alto.

	python scripts/rag_usage_compare.py scratch/benchmarks/RAG_USO_*_MANIFEST.json
	python scripts/rag_usage_compare.py --json scratch/benchmarks/*_MANIFEST.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional


def load_trial(manifest_path: Path) -> Dict[str, Any]:
	"""Manifiesto + las filas del JSONL hermano (para juzgar si el trial vale)."""
	report = json.loads(manifest_path.read_text(encoding="utf-8"))
	base = str(manifest_path).replace(f"_t{report['trial']}_MANIFEST.json", ".jsonl")
	rows: List[Dict[str, Any]] = []
	jsonl = Path(base)
	if jsonl.exists():
		for line in jsonl.read_text(encoding="utf-8").splitlines():
			line = line.strip()
			if not line:
				continue
			row = json.loads(line)
			if row.get("trial") == report["trial"]:
				rows.append(row)
	return {"report": report, "rows": rows}


def _is_valid(rows: Iterable[Dict[str, Any]]) -> bool:
	for row in rows:
		if not str(row.get("answer") or "").strip():
			return False
		if str(row.get("error") or "").startswith("timeout"):
			return False
	return True


def summarize(manifest_path: Path) -> Dict[str, Any]:
	data = load_trial(manifest_path)
	report, rows = data["report"], data["rows"]
	initial, final = report["initial"], report["final"]
	exposed: List[tuple] = []
	for fid, row in final.items():
		if row.get("used_count", 0) == 0 and row.get("retrieved_count", 0) > 0:
			delta = row["reinforcement_score"] - initial[fid]["reinforcement_score"]
			exposed.append((fid, row["retrieved_count"], delta))
	used = [(fid, row["used_count"], row["reinforcement_score"]) for fid, row in final.items() if row.get("used_count", 0) > 0]
	per_retrieval = [delta / hits for _, hits, delta in exposed if hits]
	max_exposed = max(((fid, initial[fid]["reinforcement_score"] + delta) for fid, _, delta in exposed), key=lambda item: item[1], default=("-", None))
	min_used = min(used, key=lambda item: item[2], default=("-", None, None))
	return {
		"arm": report["arm"],
		"stamp": report["stamp"],
		"seed": report["fixture_seed"],
		"commit": report.get("commit", "")[:8],
		"valid": _is_valid(rows),
		"turns_ok": sum(1 for row in rows if row.get("pass") is True),
		"turns": len(rows),
		"empty": sum(1 for row in rows if not str(row.get("answer") or "").strip()),
		"exposure_per_retrieval": (sum(per_retrieval) / len(per_retrieval)) if per_retrieval else None,
		"max_exposed": max_exposed,
		"min_used": min_used,
		"exposure_beats_use": bool(max_exposed[1] is not None and min_used[2] is not None and max_exposed[1] > min_used[2]),
	}


def _fmt(value: Optional[float], sign: bool = False) -> str:
	if value is None:
		return "—"
	return f"{value:+.4f}" if sign else f"{value:.3f}"


def render(trials: List[Dict[str, Any]]) -> str:
	lines = [
		"| brazo | stamp | seed | commit | válido | turnos | exp/rec | máx sin uso | mín usado | ¿expone > usa? |",
		"|---|---|---:|---|---:|---:|---:|---:|---:|---:|",
	]
	for trial in trials:
		max_exp = trial["max_exposed"]
		min_use = trial["min_used"]
		lines.append(
			f"| {trial['arm']} | {trial['stamp']} | {trial['seed']} | {trial['commit']} | "
			f"{'sí' if trial['valid'] else 'NO'} | {trial['turns_ok']}/{trial['turns']} | "
			f"{_fmt(trial['exposure_per_retrieval'], sign=True)} | "
			f"{max_exp[0]}:{_fmt(max_exp[1])} | {min_use[0]}:{_fmt(min_use[2])} | "
			f"{'sí' if trial['exposure_beats_use'] else 'no'} |"
		)
	lines.append("")
	for arm in ("treatment", "high", "control"):
		group = [t for t in trials if t["arm"] == arm and t["valid"]]
		if not group:
			continue
		per = [t["exposure_per_retrieval"] for t in group if t["exposure_per_retrieval"] is not None]
		beats = sum(1 for t in group if t["exposure_beats_use"])
		median = sorted(per)[len(per) // 2] if per else None
		lines.append(
			f"- **{arm}**: {len(group)} trial(s) válido(s) · exp/rec mediana {_fmt(median, sign=True)} · "
			f"la exposición adelanta al uso en {beats}/{len(group)}"
		)
	return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
	ap = argparse.ArgumentParser(description="Compara manifiestos del banco RAG-uso.")
	ap.add_argument("manifests", nargs="+", type=Path)
	ap.add_argument("--json", action="store_true")
	args = ap.parse_args(argv)

	trials = [summarize(path) for path in args.manifests if path.exists()]
	if not trials:
		print("[rag-uso-compare] no encontré manifiestos", file=sys.stderr)
		return 1
	trials.sort(key=lambda t: (t["arm"], t["stamp"], t["seed"]))
	if args.json:
		print(json.dumps(trials, ensure_ascii=False, indent=1))
		return 0
	print(render(trials))
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
