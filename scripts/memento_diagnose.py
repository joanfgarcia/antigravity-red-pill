#!/usr/bin/env python3
"""Diagnóstico de una hoja de Memento: por qué falló y qué haría el pase **ahora**.

Nació el 2-dic-2026 cazando el DEGRADED de la noche 2 de T-03: cada herida
obligaba a escribir un script nuevo (reproducir el trozo, mirar el nodo, listar
las bloqueadas). Esto lo junta y **reutiliza el pase real** en vez de imitarlo:
`work_units` → `fragment_view` → `balanced_chunks` → `extract_resilient` y
`close_blockers`, las mismas piezas que corre el nocturno.

Tres lecturas, en orden de coste:

	# 1. Sin GPU: estado de la sesión (heridas, intentos, meta, cierre, frescura)
	uv run python scripts/memento_diagnose.py --session opencode:ses_x

	# 2. Banco entero: tabla de lo que está herido o bloqueado (para el nocturno)
	uv run python scripts/memento_diagnose.py --bank

	# 3. Con GPU: reproduce la extracción trozo a trozo y clasifica cada respuesta
	#    (array / objeto suelto / corte / forma inválida), guardando los crudos
	uv run python scripts/memento_diagnose.py --session opencode:ses_x --probe

La clasificación es la del parser de verdad (`_ideas_or_raise`): lo que aquí sale
`forma-invalida` es exactamente lo que sella una herida. `--repeat N` repite cada
trozo para cazar fallos intermitentes (el caso de K2: 2/2 en una sesión, 0/3 en
otra con el mismo prompt).

Salida: 0 = sin heridas · 1 = heridas o probe con fallos · 2 = cierre bloqueado.
`--json` para máquinas; `--out DIR` deja `report.json` y un `.txt` por respuesta.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import red_pill.config as cfg  # noqa: E402
from red_pill.memento import get_memento_root  # noqa: E402
from red_pill.memento.agentic import prompts, runtime  # noqa: E402
from red_pill.memento.agentic.annotate import close_blockers  # noqa: E402
from red_pill.memento.agentic.annotation_phases import _object_as_ideas, extract_resilient  # noqa: E402
from red_pill.memento.agentic.fragments import balanced_chunks, fragment_view, work_units  # noqa: E402
from red_pill.memento.agentic.runner import annotate_fresh  # noqa: E402
from red_pill.memento.cycles import degraded_parts  # noqa: E402
from red_pill.memento.registry import MementoRegistry  # noqa: E402

_SLUG = re.compile(r"[^a-zA-Z0-9_.-]+")


# ── resolución de la sesión ────────────────────────────────────────────────


def _sesiones(reg: MementoRegistry, pedida: Optional[str]) -> List[Tuple[str, str, str]]:
	"""`[(source, sid, dir_rel)]`. `pedida` acepta `src:ses_x` y `src:src:ses_x`."""
	registro = reg.state.get("registry") or {}
	if not pedida:
		filas = []
		for source, sesiones in registro.items():
			for sid, entry in sesiones.items():
				if entry.get("dir"):
					filas.append((source, sid, str(entry["dir"])))
		return filas
	partes = pedida.split(":", 1)
	if len(partes) < 2:
		raise SystemExit(f"sesión mal formada: {pedida!r} (esperado src:ses_x)")
	source, resto = partes
	# El registro guarda la clave con y sin prefijo del source según quién la
	# creó (`opencode:ses_x` y `opencode:opencode:ses_x` conviven). Se prueban.
	sesiones = registro.get(source) or {}
	claves = [resto, f"{source}:{resto}"]
	sid = next((c for c in claves if (sesiones.get(c) or {}).get("dir")), "")
	if not sid:
		raise SystemExit(f"sesión desconocida en el registro: {pedida}")
	return [(source, sid, str(sesiones[sid]["dir"]))]


def _sid_completo(source: str, sid: str) -> str:
	return f"{source}:{sid}" if sid.startswith(f"{source}:") else f"{source}:{sid}"


# ── 1. estado sin GPU ──────────────────────────────────────────────────────


def _partes(base: Path) -> List[Dict[str, Any]]:
	nodos = []
	for ficha in sorted((base / "annotate" / "_parts").glob("*.json")):
		try:
			nodos.append(json.loads(ficha.read_text(encoding="utf-8")))
		except (OSError, json.JSONDecodeError):
			continue
	return nodos


def _estado_meta(base: Path) -> Dict[str, Any]:
	ann = base / "annotate"
	meta_path = ann / "_meta.json"
	meta: Dict[str, Any] = {}
	if meta_path.exists():
		try:
			meta = json.loads(meta_path.read_text(encoding="utf-8")) or {}
		except (OSError, json.JSONDecodeError):
			meta = {}
	return {
		"notas_disco": len(list(ann.glob("*.md"))) if ann.is_dir() else 0,
		"notas_meta": int(meta.get("notas") or 0),
		"degraded": bool(meta.get("degraded") or meta.get("failed_splits")),
		"parcial": (ann / "_partial.json").exists(),
		"prompt_version": meta.get("annotate_prompt_version"),
		"prompt_versions": meta.get("annotate_prompt_versions") or [],
		"input_hash": meta.get("input_hash"),
		"engine": meta.get("engine"),
	}


def diagnose_session(root: Path, dir_rel: str, source: str, sid: str) -> Dict[str, Any]:
	"""Estado de una sesión sin llamar al modelo y sin escribir nada."""
	base = root / dir_rel
	meta = _estado_meta(base)
	heridas = degraded_parts(root, dir_rel)
	fresh = annotate_fresh(root, dir_rel)
	motivo_fresco = ""
	if not fresh:
		# Mismo orden que `_annotate_fresh`: así el "no" viene con su porqué y no
		# hay que volver a abrir el código para saber qué falta.
		if meta["prompt_version"] != runtime.annotate_prompt_version():
			motivo_fresco = "prompt distinto"
		elif meta["degraded"] or heridas:
			motivo_fresco = "herida"
		else:
			try:
				from red_pill.memento.agentic.annotate import session_input_hash

				actual, _src = session_input_hash(root, dir_rel, [])
				motivo_fresco = "contenido" if meta["input_hash"] and actual != meta["input_hash"] else "sin input_hash"
			except Exception:
				motivo_fresco = "desconocido"
	bloqueo: Optional[Dict[str, Any]] = None
	error_bloqueo = ""
	# Solo tiene sentido en modo parte (mapa + hojas). Una sesión del pase whole
	# no se cierra por aquí y decir "BLOQUEADO" sería mentir.
	if (base / "cycles.json").exists() and (base / "annotate" / "_parts").is_dir():
		try:
			bloqueo = close_blockers(root, dir_rel)
		except RuntimeError as exc:  # mapa ilegible u otra precondición
			error_bloqueo = str(exc)
	partes = _partes(base)
	if not meta["engine"]:
		# Sin `_meta` (hoja herida nunca cerrada), el motor es el del último nodo.
		meta["engine"] = next((p.get("engine") for p in reversed(partes) if p.get("engine")), None)
	con_herida = [p for p in partes if p.get("degraded") or p.get("failed_units")]
	return {
		"session": _sid_completo(source, sid),
		"source": source,
		"dir": dir_rel,
		"meta": meta,
		"fresh": bool(fresh),
		"fresh_reason": motivo_fresco,
		"heridas": heridas,
		"partes": [
			{
				"part": p.get("part"),
				"estado": "herida" if (p.get("degraded") or p.get("failed_units")) else "ok",
				"tries": p.get("tries") or {},
				"failed_units": p.get("failed_units") or [],
				"quarantined": sorted((p.get("quarantined") or {}).keys()),
				"engine": p.get("engine"),
				"prompt": p.get("prompt"),
				"error": (p.get("error") or "")[:400],
			}
			for p in partes
		],
		"cierre": {
			"aplica": bloqueo is not None or bool(error_bloqueo),
			"ok": bool(bloqueo and bloqueo["ok"]),
			"blockers": (bloqueo or {}).get("blockers") or ([error_bloqueo] if error_bloqueo else []),
			"tries": (bloqueo or {}).get("tries") or {},
			"mixed_prompts": bool((bloqueo or {}).get("mixed_prompts")),
		},
		"max_tries": int(getattr(cfg, "MEMENTO_PART_MAX_TRIES", 3)),
		"warnings": _warnings(meta, partes, con_herida),
	}


def _warnings(meta: Dict[str, Any], partes: List[Dict[str, Any]], con_herida: List[Dict[str, Any]]) -> List[str]:
	avisos: List[str] = []
	if meta["notas_disco"] and meta["notas_meta"] < meta["notas_disco"]:
		avisos.append(f"_meta declara {meta['notas_meta']} notas y hay {meta['notas_disco']} en disco (el pase repetirá trabajo)")
	if meta["parcial"] and not con_herida:
		avisos.append("parcial huérfano (`_partial.json` con la sesión cerrada)")
	if len(meta["prompt_versions"]) > 1:
		avisos.append(f"{len(meta['prompt_versions'])} versiones de prompt selladas en el último cierre (procedencia)")
	if len({p.get("engine") for p in partes} - {None, ""}) > 1:
		avisos.append("partes con motores distintos")
	return avisos


# ── 2. probe: el pase real, trozo a trozo ──────────────────────────────────


def _clasificar(raw: str, truncado: bool) -> str:
	"""Qué fue la respuesta, con el criterio del parser (no uno propio)."""
	if truncado:
		return "corte (finish_reason=length)"
	array = runtime._extract_json_array(raw)
	if array is not None:
		return f"array({len(array)})"
	if _object_as_ideas(raw) is not None:
		return "objeto-suelto(1)"
	if runtime.unclosed_json_array(raw):
		return "corte-abierto"
	from red_pill.memento.agentic.annotation_phases import _json_defect

	return f"forma-invalida: {_json_defect(raw)}"


def _prompt_labels(chunk: str) -> Dict[str, str]:
	"""`{user_renderizado: prompt_id}` para saber qué prompt produjo qué respuesta."""
	etiquetas: Dict[str, str] = {}
	ws, ss = runtime.annotate_scopes()
	static = {"identity": prompts.IDENTITY_BIO, "work_scope": ws, "social_scope": ss}
	combinado = runtime.annotate_combined_prompt_id()
	ids = [combinado] if combinado else list(runtime.annotate_extract_prompt_ids())
	for pid in ids:
		if not pid:
			continue
		try:
			etiquetas[prompts.render(pid, static=static, fragment=chunk)] = pid
		except Exception:
			continue
	return etiquetas


def probe_session(
	root: Path,
	dir_rel: str,
	*,
	part: Optional[str] = None,
	repeat: int = 1,
	limit: int = 0,
	out: Optional[Path] = None,
	transport: Optional[runtime.Transport] = None,
) -> Dict[str, Any]:
	"""Reproduce la extracción con el modelo servido y clasifica cada llamada.

	`transport` se inyecta en tests (sin GPU). En producción es
	`runtime.http_transport`, el mismo del nocturno.
	"""
	base = root / dir_rel
	unidades = work_units(base)
	if part:
		mapa = json.loads((base / "cycles.json").read_text(encoding="utf-8"))
		pedidas = {u for c in mapa.get("cycles") or [] for p in c.get("parts") or [] if f"{c['id']}/{p['id']}" == part for u in (p.get("units") or [])}
		if not pedidas:
			raise SystemExit(f"parte desconocida o sin unidades: {part}")
		unidades = [u for u in unidades if u.key in pedidas]
	mode, op, ag = runtime.fragment_view_settings()
	usa_stats = transport is None
	transporte = transport or runtime.http_transport
	llamadas: List[Dict[str, Any]] = []
	chunks_ok = chunks_fail = 0
	if out:
		out.mkdir(parents=True, exist_ok=True)
	contador = 0

	def _grabar(system: str, user: str, max_tokens: int) -> str:
		nonlocal contador
		contador += 1
		inicio = time.monotonic()
		raw = transporte(system, user, max_tokens)
		stats = runtime.last_call_stats() if usa_stats else {}
		truncado = runtime.last_truncated() if usa_stats else False
		etiqueta = etiquetas.get(user, "?")
		veredicto = _clasificar(raw, truncado)
		ficha = {
			"n": contador,
			"prompt": etiqueta,
			"chars_in": len(user),
			"max_tokens": stats.get("max_tokens") or max_tokens,
			"finish_reason": stats.get("finish_reason"),
			"out_tokens": stats.get("completion_tokens"),
			"elapsed_s": stats.get("elapsed_s") or round(time.monotonic() - inicio, 2),
			"chars_out": len(raw),
			"verdict": veredicto,
		}
		if out:
			nombre = _SLUG.sub("-", f"{etiqueta}-{len(llamadas):03d}")[:60]
			(out / f"{nombre}.txt").write_text(raw, encoding="utf-8")
			ficha["raw"] = str(out / f"{nombre}.txt")
		llamadas.append(ficha)
		return raw

	salida: List[Dict[str, Any]] = []
	for unidad in unidades:
		view = fragment_view(unidad.content, mode, op, ag)
		chunks = balanced_chunks(view, runtime.annotate_chunk_chars())
		if limit:
			chunks = chunks[:limit]
		for i, chunk in enumerate(chunks, 1):
			etiquetas = _prompt_labels(chunk)
			for intento in range(max(1, repeat)):
				antes = len(llamadas)
				try:
					ideas = extract_resilient(_grabar, chunk)
					chunks_ok += 1
					resultado = {"ok": True, "ideas": len(ideas)}
				except Exception as exc:  # noqa: BLE001 — el diagnóstico no debe caerse
					chunks_fail += 1
					resultado = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
				salida.append(
					{
						"unit": unidad.key,
						"chunk": i,
						"of": len(chunks),
						"chars": len(chunk),
						"intento": intento + 1,
						"resultado": resultado,
						"llamadas": llamadas[antes:],
					}
				)
	return {
		"session": dir_rel,
		"part": part or "",
		"engine": runtime.served_engine(),
		"chunks_ok": chunks_ok,
		"chunks_fail": chunks_fail,
		"chunks": salida,
	}


# ── CLI ────────────────────────────────────────────────────────────────────


def _pinta_estado(fila: Dict[str, Any]) -> None:
	m = fila["meta"]
	print(f"\n{fila['session']}  ({fila['dir']})")
	print(
		f"  notas {m['notas_disco']} · _meta {m['notas_meta']} · parcial {'sí' if m['parcial'] else 'no'} · "
		f"fresh {'sí' if fila['fresh'] else 'no (' + fila['fresh_reason'] + ')'} · engine {m['engine'] or '?'}"
	)
	for p in fila["partes"]:
		tries = max((int(v or 0) for v in (p["tries"] or {}).values()), default=0)
		marca = "HERIDA" if p["estado"] == "herida" else "ok"
		print(f"  {p['part']:<18} {marca:<6} intentos {tries}/{fila['max_tries']} · prompt {str(p['prompt'])[:14]}")
		if p["error"]:
			print(f"      {p['error'].splitlines()[0][:160]}")
	cierre = fila["cierre"]
	if cierre["aplica"]:
		print("  cierre: " + ("OK" if cierre["ok"] else "BLOQUEADO — " + " | ".join(cierre["blockers"])))
	for aviso in fila["warnings"]:
		print(f"  aviso: {aviso}")


def _tiene_algo(fila: Dict[str, Any]) -> bool:
	return bool(fila["heridas"] or fila["meta"]["degraded"] or fila["warnings"] or (fila["cierre"]["aplica"] and fila["cierre"]["blockers"]))


def _pinta_probe(rep: Dict[str, Any]) -> None:
	print(f"\nprobe {rep['session']}{(' #' + rep['part']) if rep['part'] else ''} · {rep['engine']}")
	for c in rep["chunks"]:
		malas = [ll for ll in c["llamadas"] if not ll["verdict"].startswith("array") and not ll["verdict"].startswith("objeto")]
		marca = "OK " if c["resultado"]["ok"] and not malas else "MAL"
		print(f"  [{marca}] {c['unit']} trozo {c['chunk']}/{c['of']} · {c['chars']} chars · intento {c['intento']}")
		for ll in c["llamadas"]:
			print(
				f"      {ll['prompt']:<24} budget {ll['max_tokens']} · {ll['finish_reason']} · "
				f"{ll['out_tokens']} tok · {ll['elapsed_s']}s · {ll['verdict']}"
			)
		if not c["resultado"]["ok"]:
			print(f"      -> {c['resultado']['error']}")
	print(f"\n  trozos: {rep['chunks_ok']} ok · {rep['chunks_fail']} fallidos")


def main(argv: Optional[Sequence[str]] = None) -> int:
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	grupo = ap.add_mutually_exclusive_group(required=True)
	grupo.add_argument("--session", help="src:ses_x (acepta también src:src:ses_x)")
	grupo.add_argument("--bank", action="store_true", help="todas las sesiones del registro")
	grupo.add_argument("--limbo", action="store_true", help="reporte de limbo de engramas (Qdrant, read-only)")
	grupo.add_argument("--usage", action="store_true", help="panel de uso de engramas (Qdrant, read-only)")
	ap.add_argument("--part", help="limita el probe a una hoja (cycle-001/part-01)")
	ap.add_argument("--probe", action="store_true", help="llama al modelo (GPU) y clasifica cada respuesta")
	ap.add_argument("--repeat", type=int, default=1, help="repite cada trozo N veces (fallos intermitentes)")
	ap.add_argument("--limit", type=int, default=0, help="máximo de trozos por unidad en el probe")
	ap.add_argument("--out", type=Path, default=None, help="dossier para report.json y los crudos")
	ap.add_argument("--full", action="store_true", help="con --bank, imprime también las sesiones limpias")
	ap.add_argument("--json", action="store_true", help="salida máquina")
	args = ap.parse_args(argv)

	if args.limbo:
		from red_pill.cli_limbo import main as limbo_main

		return limbo_main(["--json"] if args.json else [])

	if args.usage:
		from red_pill.cli_usage import main as usage_main

		return usage_main(["--json"] if args.json else [])

	root = get_memento_root()
	reg = MementoRegistry()
	filas = _sesiones(reg, args.session)
	estados = [diagnose_session(root, d, source, sid) for source, sid, d in filas]

	probes: List[Dict[str, Any]] = []
	if args.probe:
		os.environ.setdefault("RP_LLM_TASK", "annotate")
		for source, sid, d in filas:
			probes.append(
				probe_session(root, d, part=args.part, repeat=args.repeat, limit=args.limit, out=args.out)
			)

	if args.json:
		print(json.dumps({"sessions": estados, "probes": probes}, ensure_ascii=False, indent=1))
	else:
		con_algo = [f for f in estados if _tiene_algo(f)]
		for fila in estados if (args.full or not args.bank) else con_algo:
			_pinta_estado(fila)
		for rep in probes:
			_pinta_probe(rep)
		if args.bank:
			print(
				f"\nbanco: {len(estados)} sesiones · {len(con_algo)} con algo que mirar · "
				f"{sum(1 for f in estados if f['heridas'])} con heridas · "
				f"{sum(1 for f in estados if f['cierre']['aplica'] and f['cierre']['blockers'])} con cierre bloqueado"
			)

	if args.out:
		args.out.mkdir(parents=True, exist_ok=True)
		(args.out / "report.json").write_text(
			json.dumps(
				{"generated_at": datetime.now(timezone.utc).isoformat(), "sessions": estados, "probes": probes},
				ensure_ascii=False,
				indent=1,
			),
			encoding="utf-8",
		)

	bloqueadas = [f for f in estados if f["cierre"]["aplica"] and f["cierre"]["blockers"]]
	heridas = [f for f in estados if f["heridas"] or f["meta"]["degraded"]]
	probes_mal = [p for p in probes if p["chunks_fail"]]
	if bloqueadas:
		return 2
	if heridas or probes_mal:
		return 1
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
