#!/usr/bin/env python3
"""deep_recall_calibrate.py — sonda read-only de calibración (MEM-015 S-05).

Sin datos de producción todavía (ledger `deep_recall.log` estrenado el
2026-12-17), la calibración se apoya en tres cosas medibles sin escribir nada:

1. Horizonte efectivo del suelo: `tau * ln(peso / floor)` con peso 1.0
   (τ=90d, floor=0.25 → 124.8 días); más allá la entrada se purga al compactar.
2. Sensibilidad de gates sobre las entradas reales del ledger, si las hay.
3. Censo de preparación del fallback raw sobre Memento: sesiones con raw
   verbatim, sin notas o con notas insuficientes, y significancia ≥0.8.

Uso:
	PYTHONPATH=src python scripts/deep_recall_calibrate.py [--root DIR] [--json]
"""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

from red_pill.memento import get_memento_root
from red_pill.memento.deep_recall import (
	DEFAULT_FLOOR,
	DEFAULT_TAU_DAYS,
	DEFAULT_WEIGHT,
	NOTE_GATE,
	POLAROID_GATE,
	SESSION_GATE,
	aggregate,
	entry_weight,
	iter_ledgers,
	read_entries,
)
from red_pill.memento.raw_fallback import (
	HIGH_SIGNIFICANCE,
	RAW_BUDGET,
	_meta_significance,
	_session_note_quality,
	plan_raw_fallback,
	raw_kind,
)


def floor_horizon_days(tau_days: float = DEFAULT_TAU_DAYS, floor: float = DEFAULT_FLOOR, weight: float = DEFAULT_WEIGHT) -> float:
	return tau_days * math.log(max(weight, 1e-9) / max(floor, 1e-9))


def raw_readiness(root: Path) -> Dict[str, Any]:
	dirs = [
		p
		for p in root.glob("*/*/*")
		if p.is_dir()
		and ((p / "raw").is_dir() or (p / "annotate").is_dir() or (p / "refine").is_dir() or (p / "distill").is_dir())
	]
	counts: Counter = Counter()
	high_no_notes = 0
	high_insufficient = 0
	for d in dirs:
		kind = raw_kind(d)
		notes, max_sig, sufficient = _session_note_quality(d)
		sig = max_sig if max_sig is not None else _meta_significance(d)
		counts[f"raw:{kind}"] += 1
		state = "none" if notes == 0 else ("sufficient" if sufficient else "insufficient")
		counts[f"notes:{state}"] += 1
		if kind != "verbatim":
			continue
		if sig >= HIGH_SIGNIFICANCE:
			if notes == 0:
				high_no_notes += 1
			elif not sufficient:
				high_insufficient += 1
	return {
		"sessions": len(dirs),
		"counts": dict(sorted(counts.items())),
		"high_significance_no_notes": high_no_notes,
		"high_significance_insufficient": high_insufficient,
	}


def report(root: Path, *, now: Any = None) -> Dict[str, Any]:
	ledgers = list(iter_ledgers(root))
	entries: List[Dict[str, Any]] = []
	for ledger in ledgers:
		try:
			entries.extend(read_entries(ledger))
		except Exception:
			continue
	weights = [entry_weight(e, now=now) for e in entries]
	kept = [w for w in weights if w >= DEFAULT_FLOOR]
	sensitivity = []
	for tau in (60.0, 90.0, 120.0):
		agg = aggregate(entries, now=now, tau_days=tau, floor=DEFAULT_FLOOR)
		sensitivity.append(
			{
				"tau_days": tau,
				"notes": sum(1 for s in agg["notes"].values() if s["count"] >= 2 or s["weight"] >= NOTE_GATE),
				"polaroids": sum(1 for s in agg["polaroids"].values() if s["count"] >= 2 or s["weight"] >= POLAROID_GATE),
				"sessions": sum(1 for s in agg["sessions"].values() if s["count"] >= 3 or s["weight"] >= SESSION_GATE),
			}
		)
	plan = plan_raw_fallback(root)
	return {
		"defaults": {
			"tau_days": DEFAULT_TAU_DAYS,
			"floor": DEFAULT_FLOOR,
			"floor_horizon_days": round(floor_horizon_days(), 2),
			"note_gate": NOTE_GATE,
			"polaroid_gate": POLAROID_GATE,
			"session_gate": SESSION_GATE,
			"raw_budget": RAW_BUDGET,
			"high_significance": HIGH_SIGNIFICANCE,
		},
		"ledgers": len(ledgers),
		"entries": len(entries),
		"entries_over_floor": len(kept),
		"gate_sensitivity": sensitivity,
		"raw_plan": {
			"candidates": len(plan["candidates"]),
			"selected": len(plan["selected"]),
			"skipped": plan["skipped"],
		},
		"raw_readiness": raw_readiness(root),
	}


def main() -> int:
	parser = argparse.ArgumentParser(description="Sonda read-only de calibración deep-recall (MEM-015 S-05).")
	parser.add_argument("--root", default="", help="Raíz de Memento (default: get_memento_root()).")
	parser.add_argument("--json", action="store_true", help="Salida JSON.")
	args = parser.parse_args()
	root = Path(args.root) if args.root else Path(get_memento_root())
	data = report(root)
	if args.json:
		print(json.dumps(data, ensure_ascii=False, indent=2))
	else:
		print(f"root: {root}")
		print(f"defaults: {json.dumps(data['defaults'], ensure_ascii=False)}")
		print(f"ledgers={data['ledgers']} entries={data['entries']} over_floor={data['entries_over_floor']}")
		print(f"raw_plan: {json.dumps(data['raw_plan'], ensure_ascii=False)}")
		print(f"raw_readiness: {json.dumps(data['raw_readiness'], ensure_ascii=False)}")
		print(f"gate_sensitivity: {json.dumps(data['gate_sensitivity'], ensure_ascii=False)}")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
