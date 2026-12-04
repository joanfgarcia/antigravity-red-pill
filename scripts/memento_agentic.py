#!/usr/bin/env python3
"""
memento_agentic.py — Pase agéntico Distill → Refine sobre el árbol Memento (RFC-002 §4.5, Fase 3.5).

Procesa sesiones renderizadas sin destilar (o con distill stale tras un
re-render) usando el LLM local (Samantha vía EdgeEngine). El gate de curación
corre EN SOMBRA (§4.6): calcula would-ingest, sella `significance` y lo cuenta
en el registry — el archivo Qdrant no cambia hasta la Fase 4.

Usage:
	uv run python scripts/memento_agentic.py                  # delta nocturno (límite de config)
	uv run python scripts/memento_agentic.py --limit 5        # acotar el lote
	uv run python scripts/memento_agentic.py --heal-stale     # solo sesiones stale (rama del Healer)
	uv run python scripts/memento_agentic.py --shadow-report  # resumen del gate en sombra
"""

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Optional

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("memento_agentic")

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from red_pill.memento.agentic.selection import select_targets  # noqa: E402  (tras insertar src en sys.path)


def _fresh_target(pending, source: str, sid: str, phase: Optional[str], force: bool = False) -> bool:
	"""MECH-001 (b): ¿este `--target` ya está al día para la fase pedida?

	`pending` es la salida de `pending_agentic` (misma política que el nocturno
	y el `discover` del DAG). Si la sesión no está en ella, no hay nada que
	hacer: ni GPU ni escritura.

	`--force` es explícito: re-procesa aunque no esté pendiente. Antes el guard
	se lo saltaba y una sesión sin `agentic` (memory_queue legacy) quedaba
	"ok" sin tocar (1-dic: 6 de 42).
	"""
	if force:
		return False
	if phase == "titles":
		return False
	# El registry mezcla `ses_x` y `opencode:ses_x` como clave. Se compara el id
	# completo sin el prefijo de fuente: por el último segmento, las sesiones
	# `memory_queue:…:<fecha>` compartían clave y el guard saltaba la equivocada.
	wanted = _sid_key(source, sid)
	return not any(s == source and _sid_key(source, i) == wanted for s, i, _reason in pending)


def _sid_key(source: str, sid: str) -> str:
	"""Sid normalizado: sin el prefijo de fuente y en minúsculas.

	El registry mezcla `ses_x` y `opencode:ses_x` como clave, pero hay fuentes
	con `:` DENTRO del id (`memory_queue:mcp:pi:<uuid>:<fecha>`). Comparar por el
	último segmento hacía que las 6 `memory_queue` del job de re-anotación
	canonicalizaran al MISMO id (`2026-10-23`, el primero del dict): el step
	"procesaba" otra sesión ya anotada, salía 0 y la pedida quedaba intacta
	(1-dic, 6/6). Se compara el id completo, quitando solo el prefijo de fuente.
	"""
	low = sid.lower()
	prefix = f"{source.lower()}:"
	return low[len(prefix) :] if low.startswith(prefix) else low


def _resolve_target_key(rows: dict, source: str, sid: str):
	"""Clave real del registry para el sid de un `--target` (None si no existe)."""
	if sid in rows:
		return sid
	wanted = _sid_key(source, sid)
	for key in rows:
		if _sid_key(source, key) == wanted:
			return key
	return None


def _drop_deltas(pending, registry, root, version: str):
	"""MECH-001 (b)/D-13: aparta las sesiones con turnos nuevos sin pase incremental.

	Un append a una sesión ya destilada no puede re-destilarla entera (993k, 3,9 h)
	mientras SESSION-002 no sepa fusionar el delta. Se apartan con aviso: ni
	pérdida silenciosa ni coste desproporcionado. `--force` es explícito y las
	deja pasar.
	"""
	from red_pill.memento.agentic.runner import annotate_delta_pending

	kept, dropped = [], []
	for src, sid, reason in pending:
		dir_rel = (registry.get(src, sid) or {}).get("dir") or ""
		if dir_rel and annotate_delta_pending(root, dir_rel, version):
			dropped.append((src, sid))
			continue
		kept.append((src, sid, reason))
	for src, sid in dropped:
		logger.warning(f"[delta] {src}:{sid} tiene turnos nuevos sin soporte incremental (D-13): se salta hasta SESSION-002.")
	if dropped:
		logger.warning(f"[delta] {len(dropped)} sesión(es) apartadas de esta pasada; el resto sigue.")
	return kept, len(dropped)


def _shadow_report(registry) -> str:
	entries = [
		(source, session_id, entry["agentic"])
		for source, sessions in registry.state["registry"].items()
		for session_id, entry in sessions.items()
		if entry.get("agentic")
	]
	if not entries:
		return "Gate en sombra: sin sesiones destiladas aún."
	would = sum(1 for _s, _i, a in entries if a.get("gate_would_ingest"))
	lines = [
		f"Gate en sombra (§4.6): {len(entries)} sesiones destiladas, would-ingest {would} ({would * 100 // len(entries)}%).",
		"Por fuente:",
	]
	per_source = {}
	for source, _sid, agentic in entries:
		total, ingest = per_source.get(source, (0, 0))
		per_source[source] = (total + 1, ingest + int(agentic.get("gate_would_ingest", False)))
	for source, (total, ingest) in sorted(per_source.items()):
		lines.append(f"  {source}: {ingest}/{total}")
	return "\n".join(lines)


def _checkpoint_path() -> Optional[Path]:
	"""Checkpoint del modo bounded: lo inyecta el ScriptJobDriver como RP_CHECKPOINT_FILE."""
	raw = os.environ.get("RP_CHECKPOINT_FILE")
	return Path(raw) if raw else None


def _write_run_state(stats: dict) -> None:
	"""Persiste la producción del pase agéntico (best-effort).

	El `sleep/finalize` del nightly lee `static_ascended` de aquí para que el
	resumen del ciclo no oculte lo que Memento SÍ ingresó (las ascensiones
	estáticas no pasan por las fases de metabolismo). Sin fichero o ilegible, el
	finalize simplemente lo omite.
	"""
	try:
		from red_pill.core.paths import get_state_dir

		payload = {
			"ran_at": time.time(),
			"processed": int(stats.get("processed", 0) or 0),
			"failed": int(stats.get("failed", 0) or 0),
			"would_ingest": int(stats.get("would_ingest", 0) or 0),
			"static_ascended": int(stats.get("static_ascended", 0) or 0),
		}
		# 2026-11-27: el estado era la única evidencia del pase y decía
		# `failed: 0` tras 60 pasos fallidos por VRAM. Si el pase se difiere, el
		# motivo viaja aquí (y al log); el finalize del sueño no oculta el porqué.
		if stats.get("aborted_llm_down"):
			payload["deferred"] = True
			payload["reason"] = str(stats.get("defer_reason") or "llm_unavailable")[:500]
		elif int(stats.get("failed", 0) or 0) > 0:
			payload["deferred"] = False
			payload["reason"] = f"{stats['failed']} fallo(s) no ambientales"
		path = get_state_dir() / "memento_agentic_state.json"
		tmp = path.with_suffix(path.suffix + ".tmp")
		tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
		tmp.replace(path)
	except Exception as e:  # nunca romper el pase por telemetría
		logger.warning(f"No se pudo escribir el estado del pase agéntico: {e}")


def main() -> None:
	parser = argparse.ArgumentParser(description="Memento agentic pass: Distill → Refine (shadow gate)")
	parser.add_argument("--limit", type=int, default=None, help="Max sessions this run (default: MEMENTO_AGENTIC_NIGHT_LIMIT)")
	parser.add_argument("--heal-stale", action="store_true", help="Process only stale sessions (Healer branch, no limit)")
	parser.add_argument("--force", action="store_true", help="Re-process sessions already distilled on disk (ignore the crash-recovery mark)")
	parser.add_argument("--root", type=Path, default=None, help="Raíz Memento (def: la configurada; para probar/A-B sobre una copia)")
	parser.add_argument(
		"--only-long",
		type=int,
		default=None,
		metavar="CHARS",
		help="Re-distill only sessions whose largest work unit exceeds CHARS (re-process sessions truncated by the old model window; use with --force)",
	)
	parser.add_argument(
		"--redistill-round",
		type=str,
		default=None,
		metavar="ISO",
		help="Inicio de la ronda de re-destilación (ISO): con --force, SOLO reprocesa las sesiones con distilled_at anterior a la ronda — reanudación sin repetir lo ya re-procesado (watchdog, 2026-09-15)",
	)
	parser.add_argument(
		"--phase",
		choices=("distill", "annotate", "titles"),
		default=None,
		help="Ejecutar SOLO una fase del pase (2026-10-30; `titles` desde AD-148). Cada fase puede servirse de un modelo distinto (task distill / annotate): intercaladas por sesión cuestan DOS cambios de modelo por sesión; por fases, dos por corrida. Sin este flag, el pase hace las dos por sesión (comportamiento histórico). `annotate` exige MEMENTO_ANNOTATE_FROM_RAW=true (con OFF no hay fase de notas; se rechaza en arranque).",
	)
	parser.add_argument("--shadow-report", action="store_true", help="Print the shadow-gate summary and exit")
	parser.add_argument(
		"--target",
		metavar="SOURCE:ID",
		help="Procesar UNA sesión concreta (SOURCE:session_id), ignorando pending_agentic. Sin checkpoint global (el progreso lo lleva el job DAG fan-out).",
	)
	args = parser.parse_args()

	import red_pill.config as cfg
	from red_pill.memento import get_memento_root
	from red_pill.memento.agentic import http_transport, llm_available, pending_agentic, run_agentic
	from red_pill.memento.registry import MementoRegistry

	# E-97e9d2 (2026-11-19): la fase de notas ES la rama annotate; con el flag OFF
	# no hay nada que correr (refine legacy exige destilar en la misma corrida).
	# Antes el proceso arrancaba, "procesaba" cada sesión sin escribir nota y sin
	# fallar — un nocturno podía completar el ciclo entero sin producir memoria.
	if args.phase == "annotate" and not bool(getattr(cfg, "MEMENTO_ANNOTATE_FROM_RAW", False)):
		parser.error(
			"--phase annotate requiere MEMENTO_ANNOTATE_FROM_RAW=true: con OFF no hay fase de "
			"notas (refine legacy solo corre sin --phase, con las secciones destiladas en la "
			"misma corrida)."
		)

	registry = MementoRegistry()
	if args.shadow_report:
		print(_shadow_report(registry))
		return

	root = Path(args.root).expanduser() if getattr(args, "root", None) else get_memento_root()
	pending = pending_agentic(registry, root=root, force=args.force, redistill_since=args.redistill_round, phase=args.phase)
	# --only-long: quedarse solo con las sesiones cuyo work unit más largo excede
	# el umbral (las truncadas por la ventana del modelo anterior). Requiere --force
	# para que pending_agentic incluya las ya destiladas.
	if args.only_long is not None:
		from red_pill.memento.agentic import session_max_work_unit_chars

		before = len(pending)
		pending = [
			(src, sid, r) for src, sid, r in pending if session_max_work_unit_chars(root, registry.get(src, sid).get("dir", "")) > args.only_long
		]
		logger.info(f"[--only-long {args.only_long}] {len(pending)}/{before} sesiones superan el umbral.")
	# MECH-001 (b)/D-13: apartar deltas antes de elegir targets (con y sin --target).
	deltas_apartados = 0
	from red_pill.memento.agentic import cycles_pass as _cycles

	if not args.force and not _cycles.enabled() and args.phase in (None, "distill", "annotate"):
		from red_pill.memento.agentic import runtime as _runtime

		pending, deltas_apartados = _drop_deltas(pending, registry, root, _runtime.annotate_prompt_version())

	part_id = ""
	if args.target:
		ref, _, part_id = args.target.partition("#")
		source, _, sid = ref.partition(":")
		if not source or not sid:
			parser.error("--target debe ser SOURCE:session_id[#cycle-NNN/part-MM]")
		# Canoniza a la clave real del registry (con o sin prefijo de fuente).
		_rows = (registry.state.get("registry") or {}).get(source) or {}
		_canon = _resolve_target_key(_rows, source, sid)
		if _canon:
			sid = _canon
		elif _rows:
			# No adivinar: si el id no existe, procesar "otra" sesión en silencio
			# es peor que fallar (1-dic: 6 `memory_queue` cerradas sin anotar).
			parser.error(f"--target {args.target}: no existe en el registry ({source})")
		# MECH-001 (b): guard de frescura. `--target` ignoraba `pending_agentic`,
		# así que dos jobs con la misma lista re-anotaban entero (29-nov: nightly
		# vs backfill, ~2 h de GPU tiradas). Si la sesión no está pendiente para
		# esta fase, no hay nada que hacer: exit 0 sin tocar disco ni modelo.
		# `titles` queda fuera: `pending_agentic` no modela esa fase.
		if _fresh_target(pending, source, sid, args.phase, force=bool(args.force)):
			logger.info(f"[--target {args.target}] ya está al día (phase={args.phase or 'all'}): skip sin GPU.")
			_write_run_state({"processed": 0, "failed": 0, "would_ingest": 0, "static_ascended": 0, "skipped_fresh": 1})
			return
		targets = [(source, sid)]
	elif args.heal_stale:
		targets = [(source, session_id) for source, session_id, reason in pending if reason == "stale"]
	else:
		limit = args.limit if args.limit is not None else int(getattr(cfg, "MEMENTO_AGENTIC_NIGHT_LIMIT", 20))
		msg_limit = int(getattr(cfg, "MEMENTO_AGENTIC_NIGHT_MSG_LIMIT", 3000))
		# Misma política que el `discover` del DAG (agentic/selection.py): stale primero,
		# dos presupuestos (sesiones + mensajes) y `limit=0` = sin tope de verdad.
		# NB-001 F5: con el cost model ON y `--phase`, el presupuesto variable pasa a
		# la divisa de la fase (chars en distill; unidades+notas en annotate).
		chosen = select_targets(pending, limit, msg_limit=msg_limit, registry=registry, phase=args.phase, root=root)
		targets = [(source, session_id) for source, session_id, _reason in chosen]

	if not targets:
		logger.info("Agentic pass: nothing pending.")
		_write_run_state({"processed": 0, "failed": 0, "would_ingest": 0, "static_ascended": 0})
		return

	# D-02 (1-dic): el append SÍ re-sintetiza la polaroid. Antes (D-14) un delta
	# pequeño sellaba el hash y se saltaba el destilado; con la parte = ventana,
	# la polaroid tiene que cubrir lo que ha entrado (si no, el anotador ve la
	# polaroid vieja o el material nuevo sin polaroid). El destilado es
	# incremental por unidad (`distill/_meta.json`), así que sólo cuesta lo nuevo.

	# T-01: con MEMENTO_CYCLES_ENABLED el pase de notas se enruta a las hojas ya
	# probadas (`memento_part.py`), sin reimplementar la lógica. Sin mapa se cae
	# al pase whole de esa sesión (mejor que dejarla fuera).
	if args.phase == "annotate":
		if _cycles.enabled():
			fallback = []
			rc = 0
			for source, sid in targets:
				entry = registry.get(source, sid) or {}
				r = _cycles.annotate_by_parts(root, source, sid, entry.get("dir", ""), part_id=part_id or None, force=bool(args.force))
				if r == 2:
					fallback.append((source, sid))
					continue
				rc |= r
			if not fallback:
				_write_run_state(
					{
						"processed": len(targets) if rc == 0 else 0,
						"failed": len(targets) if rc else 0,
						"would_ingest": 0,
						"static_ascended": 0,
						"cycles": True,
					}
				)
				sys.exit(rc)
			logger.warning("[cycles] %d sesión(es) sin mapa: fallback al pase whole", len(fallback))
			targets = fallback
	if not llm_available():
		logger.warning("Local LLM not available — agentic pass deferred to next cycle.")
		_write_run_state(
			{
				"processed": 0,
				"failed": 0,
				"would_ingest": 0,
				"static_ascended": 0,
				"aborted_llm_down": True,
				"defer_reason": "llm_available()=false (/v1/models no responde)",
			}
		)
		# Mismo contrato que el resto del pase: aplazar, no fingir éxito.
		import os

		sys.exit(int(os.environ.get("RP_DEFER_EXIT_CODE", "77")))

	# Con --target el progreso lo lleva el checkpoint del job DAG fan-out, no el
	# global de la ronda: run_agentic no escribe checkpoint del progress.
	cp = None if args.target else _checkpoint_path()
	stats = run_agentic(
		root,
		registry,
		targets,
		http_transport,
		checkpoint_path=cp,
		redistill_since=args.redistill_round,
		phase=args.phase,
	)
	registry.save()
	logger.info(
		f"Agentic pass complete [{args.phase or 'both'}]: {stats['processed']} session(s) processed, "
		f"{stats.get('skipped_distill', 0)} skipped (sin polaroids), "
		f"{stats.get('skipped_annotate_disabled', 0)} skipped (annotate con flag OFF), "
		f"{stats['failed']} failed, shadow would-ingest {stats['would_ingest']}/{stats['processed']}, "
		f"static ascensions {stats.get('static_ascended', 0)}."
	)
	_write_run_state(stats)
	# Deferral declarativo (regla job_dag_execution, 2026-09-08): si el LLM local
	# se cayó (3+ fallos consecutivos de conexión, o UNO en el fan-out de una
	# sola sesión) o no se procesó nada porque el modelo no se pudo cargar
	# (503/VRAM), salimos con código de defer para que el DAG marque la etapa
	# aplazada y el runner la reintente — NO es un error del trabajo.
	#
	# 2026-11-27 (ciclo 8a315ef2): sin `RP_DEFER_EXIT_CODE` el script salía 0
	# («salida limpia») y el DAG reportaba `success` con 60 pasos sin producir
	# memoria. El código por defecto (77) es el mismo que usan los demás pases
	# (memento_annotate, memento_validate); las etapas de `chronicle.yaml`
	# declaran `defer_exit_code: 77` para que el driver lo convierta en JobDeferred.
	if stats.get("aborted_llm_down"):
		import os

		defer_code = int(os.environ.get("RP_DEFER_EXIT_CODE", "77"))
		logger.warning(
			f"LLM local no disponible ({stats.get('defer_reason') or 'sin motivo'}) — "
			f"saliendo con defer_exit_code={defer_code} para que el ciclo se aplaza."
		)
		sys.exit(defer_code)
	# Fallo real (contenido, disco): no fingir éxito. La etapa queda `failed`
	# con su motivo; con `on_fail: warn` el DAG sigue y la evidencia se guarda.
	if stats["processed"] == 0 and stats["failed"] > 0:
		logger.error(f"{stats['failed']} sesión(es) fallidas sin progreso y sin causa ambiental — salida 1.")
		sys.exit(1)


if __name__ == "__main__":
	main()
