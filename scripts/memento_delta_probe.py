#!/usr/bin/env python3
"""Sonda de D-02 (S-04): append real sobre una COPIA de una sesión anotada.

Mide el comportamiento de punta a punta de «parte = ventana» sin tocar el árbol
real:

1. copia la sesión a un `--work-root` (misma ruta relativa);
2. opcionalmente fija la regla del mapa (`--soft`); por defecto usa la del mapa:
   las partes viejas conservan su id y su `_parts/`, así que no se re-anotan;
3. añade turnos sintéticos al render (`index.md` + su split);
4. `refresh_map` = el mismo camino que el nocturno: reparte el delta;
5. destila (incremental por unidad) y anota **solo** las partes pendientes;
6. compara: notas viejas y polaroids viejas intactas, notas nuevas sólo del
   delta, y el coste (segundos por fase).

Uso:
	uv run python scripts/memento_delta_probe.py --session opencode:ses_x
	uv run python scripts/memento_delta_probe.py --session opencode:ses_x --chars 6000 --keep
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from red_pill.memento import get_memento_root  # noqa: E402
from red_pill.memento.registry import MementoRegistry  # noqa: E402

_DEFAULT_TEXT = (
	"Revisión del pase por partes tras el cambio de regla: la parte se dimensiona por lo que "
	"ve el modelo y el delta se reparte sin partir unidades. Se comprobó que el destilado es "
	"incremental por unidad (reutiliza el manifiesto) y que la anotación sólo toca las partes "
	"pendientes. La polaroid de la parte nueva cubre el material añadido; las notas anteriores "
	"quedan intactas y la cobertura de turnos sigue siendo contigua."
)


def _sha_dir(d: Path, pattern: str) -> Dict[str, str]:
	return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(d.glob(pattern))}


def _run(cmd: list, timeout: int = 3600) -> Dict[str, Any]:
	t0 = time.time()
	p = subprocess.run([str(c) for c in cmd], cwd=str(REPO), capture_output=True, text=True, timeout=timeout)
	return {
		"rc": p.returncode,
		"secs": round(time.time() - t0, 1),
		"out": (p.stdout or "")[-1500:],
		"err": (p.stderr or "")[-1500:],
	}


def _append_turn(index: Path, chars: int) -> Dict[str, Any]:
	text = (index.read_text(encoding="utf-8").rstrip("\n") + "\n\n"
		+ "## 2026-12-01 15:00:00 — Usuario\n"
		+ (_DEFAULT_TEXT + " ") * max(1, chars // len(_DEFAULT_TEXT))
		+ "\n")
	index.write_text(text, encoding="utf-8")
	from red_pill.memento.cycles import turn_line_ranges

	a, b = turn_line_ranges(text)[-1]
	split = index.parent / f"999-mensajes-{a:04d}-{b:04d}.md"
	split.write_text(f"> [!ref] memento/index.md#l{a}-{b}\n\n" + (_DEFAULT_TEXT + " ") * max(1, chars // len(_DEFAULT_TEXT)) + "\n", encoding="utf-8")
	return {"split": split.name, "lines": [a, b], "chars": split.stat().st_size}


def main(argv=None) -> int:
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	ap.add_argument("--session", required=True, help="SOURCE:ses_x (registrada)")
	ap.add_argument("--work-root", type=Path, default=Path("/tmp/opencode/memento-delta-probe"))
	ap.add_argument(
		"--soft",
		type=int,
		default=0,
		help="Regla soft del mapa en la copia (0 = la del mapa). Cambiarla sólo si sus partes "
		"nacieron con esa regla: una parte multi-unidad se rechaza con una ventana menor y "
		"refresh_map reconstruye (evidencia inválida, 1-dic).",
	)
	ap.add_argument("--chars", type=int, default=4000, help="Tamaño del turno sintético")
	ap.add_argument("--keep", action="store_true", help="No borrar la copia al terminar")
	ap.add_argument("--skip-gpu", action="store_true", help="Sólo el reparto del mapa (sin destilar/anotar)")
	args = ap.parse_args(argv)

	source, _, sid = args.session.partition(":")
	if not source or not sid:
		ap.error("--session debe ser SOURCE:ses_x")
	entry = (MementoRegistry().state.get("registry", {}).get(source) or {}).get(sid) or {}
	dir_rel = entry.get("dir")
	if not dir_rel:
		ap.error(f"sesión no encontrada en el registry: {args.session}")

	real_root = get_memento_root()
	src = real_root / dir_rel
	root = args.work_root.expanduser()
	dst = root / dir_rel
	if dst.exists():
		shutil.rmtree(dst)
	dst.parent.mkdir(parents=True, exist_ok=True)
	shutil.copytree(src, dst)

	# 1) Regla del mapa. `--soft 0` = conservar la del mapa (obligatorio si sus
	# partes viejas son multi-unidad: el validador las rechazaría con una ventana
	# menor). Cambiarla en la copia simula un mapa ya nacido con D-02.
	ciclos = dst / "cycles.json"
	mapa = json.loads(ciclos.read_text(encoding="utf-8"))
	if args.soft:
		mapa.setdefault("rule", {})["soft_chars"] = args.soft
	ciclos.write_text(json.dumps(mapa, ensure_ascii=False), encoding="utf-8")
	partes_antes = [p for c in mapa["cycles"] for p in c["parts"]]

	ann = dst / "annotate"
	notas_antes = _sha_dir(ann, "*.md")
	polaroids_antes = _sha_dir(dst / "distill", "*.md")

	# 2) Append sintético.
	nuevo = _append_turn(dst / "memento" / "index.md", args.chars)

	# 3) El mismo camino que el nocturno.
	t0 = time.time()
	from red_pill.memento.agentic.cycles_pass import refresh_map

	refresh_map(root, source, sid, dir_rel)
	secs_map = round(time.time() - t0, 1)
	mapa2 = json.loads(ciclos.read_text(encoding="utf-8"))
	partes_despues = [p for c in mapa2["cycles"] for p in c["parts"]]

	res = {"sesion": args.session, "turno": nuevo, "partes_antes": len(partes_antes), "partes_despues": len(partes_despues), "mapa_s": secs_map}
	_ref = lambda c, p: f"{c['id']}/{p['id']}"  # noqa: E731
	antes_refs = {_ref(c, p) for c in mapa["cycles"] for p in c["parts"]}
	res["partes_nuevas"] = [
		{"id": _ref(c, p), "chars": p["chars"], "units": p["units"]}
		for c in mapa2["cycles"]
		for p in c["parts"]
		if _ref(c, p) not in antes_refs
	]
	print(json.dumps(res, ensure_ascii=False, indent=1))

	if args.skip_gpu:
		print("[probe] --skip-gpu: sólo reparto del mapa.")
		return 0

	# 4) Destilar (incremental) y anotar (sólo partes pendientes).
	d = _run([sys.executable, "scripts/memento_agentic.py", "--root", root, "--phase", "distill", "--target", args.session, "--force"])
	print(f"[distill] rc={d['rc']} {d['secs']}s")
	if d["rc"] != 0:
		print(d["out"], d["err"])
	a = _run([sys.executable, "scripts/memento_part.py", "--root", root, "--session", args.session, "--all"])
	print(f"[annotate] rc={a['rc']} {a['secs']}s")
	if a["rc"] != 0:
		print(a["out"], a["err"])
	c = _run([sys.executable, "scripts/memento_part.py", "--root", root, "--session", args.session, "--close-from-parts"])
	print(f"[close] rc={c['rc']} {c['secs']}s")
	if c["rc"] != 0:
		print(c["out"], c["err"])

	notas_despues = _sha_dir(ann, "*.md")
	polaroids_despues = _sha_dir(dst / "distill", "*.md")
	meta = json.loads((ann / "_meta.json").read_text(encoding="utf-8")) if (ann / "_meta.json").exists() else {}
	nuevas_notas = sorted(set(notas_despues) - set(notas_antes))
	cambiadas = [k for k in notas_antes if notas_despues.get(k) != notas_antes[k]]
	nuevas_pol = sorted(set(polaroids_despues) - set(polaroids_antes))
	pol_cambiadas = [k for k in polaroids_antes if polaroids_despues.get(k) != polaroids_antes[k]]

	print(json.dumps({
		"notas_antes": len(notas_antes), "notas_despues": len(notas_despues), "notas_nuevas": len(nuevas_notas),
		"notas_viejas_reescritas": cambiadas,
		"polaroids_antes": len(polaroids_antes), "polaroids_nuevas": len(nuevas_pol), "polaroids_reescritas": pol_cambiadas,
		"meta": {k: meta.get(k) for k in ("notas", "empty", "degraded", "polaroid_missing", "max_significance")},
		"coste_s": {"mapa": secs_map, "distill": d["secs"], "annotate": a["secs"], "close": c["secs"]},
	}, ensure_ascii=False, indent=1))

	if not args.keep:
		print(f"[probe] copia en {dst} (se conserva para inspección; --keep no la borra)")
	return 0


if __name__ == "__main__":
	sys.exit(main())
