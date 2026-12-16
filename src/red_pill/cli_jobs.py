"""CLI job domain — the Centralized Job Manager commands and their helpers.

Extracted from `cli.py` (SHARD-PS-04): a cohesive unit (submit/list/status/pause/
resume/skip/kill/cancel/logs/purge/process-queue/kick) plus the progress-display,
kill and lookup helpers. `main()` dispatches here via `handle_job`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import red_pill.config as cfg

_VOLATILE_RE = re.compile(r"(?<![\w/.~-])/(?:tmp|dev/shm|run/user/\d+)/[^\s\"']*")


def _volatile_paths(payload: Dict[str, Any]) -> List[str]:
	"""Rutas del payload que no sobreviven a un reinicio (/tmp, /dev/shm, /run/user/N)."""
	return sorted(set(_VOLATILE_RE.findall(json.dumps(payload, ensure_ascii=False))))


def _handle_recipe_list(args: argparse.Namespace) -> None:
	"""`job recipe-list`: catálogo de recetas con descripción/ayuda/parámetros."""
	import json as _json

	from red_pill.jobs.recipes import list_recipes

	recipes = list_recipes(
		include_seed=bool(getattr(args, "all", False)),
		include_templates=bool(getattr(args, "all", False)),
		source=getattr(args, "source", None),
		pattern=getattr(args, "pattern", None),
	)
	if getattr(args, "json", False):
		print(_json.dumps({"count": len(recipes), "recipes": recipes}, ensure_ascii=False, indent=1))
		return
	if not recipes:
		print("No hay recetas que coincidan.")
		return

	if getattr(args, "long", False):
		blocks: List[str] = []
		for r in recipes:
			kind = "seed" if r["seed"] else ("plantilla" if r["template"] else "activa")
			head = f"{r['name']}  [{r['source']} · prio {r['priority']} · {kind}]"
			lines = [head, f"  {r['description']}", f"  path: {r['path']}"]
			params = r.get("params") or []
			if params:
				lines.append("  Parámetros propios:")
				for p in params:
					detail = f"    - {p['name']}"
					if p.get("default") is not None:
						detail += f" (default: {p['default']})"
					if p.get("required"):
						detail += " [requerido]"
					if p.get("description"):
						detail += f": {p['description']}"
					lines.append(detail)
			else:
				lines.append("  Parámetros propios: —")
			if r.get("help"):
				lines.append("  Ayuda:")
				for hl in str(r["help"]).splitlines():
					lines.append(f"    {hl}" if hl.strip() else "")
			blocks.append("\n".join(lines))
		blocks.append(
			"Parámetros comunes de submit (todas las recetas): "
			"--priority N · --title TEXTO · --mission ID · --singleton · --kick · --paused · --continuity UUID · --allow-tmp"
		)
		print("\n\n".join(blocks))
		return

	headers = ["NAME", "SOURCE", "PRIO", "DESCRIPTION"]
	rows: List[List[str]] = []
	for r in recipes:
		desc = r["description"]
		if r["seed"]:
			desc = f"[seed] {desc}"
		elif r["template"]:
			desc = f"[plantilla] {desc}"
		rows.append([r["name"], r["source"] or "-", str(r["priority"]), desc])
	widths = [max(len(h), max((len(row[i]) for row in rows), default=0)) for i, h in enumerate(headers[:-1])]

	def render(cells: List[str]) -> str:
		parts = [f"{cells[i]:<{widths[i]}}" if headers[i] != "PRIO" else f"{cells[i]:>{widths[i]}}" for i in range(len(widths))]
		parts.append(cells[-1])
		return "  ".join(parts)

	print("\n".join([render(headers), *(render(row) for row in rows)]))
	print(f"\n{len(recipes)} receta(s) · --long para ayuda/parámetros · --json para scripting · --all para seeds y plantillas")


def handle_job(args: argparse.Namespace) -> None:
	"""Centralized Job Manager: cola persistente compartida (bunker_queue.db)."""
	import json as _json

	if args.job_cmd == "recipe-list":
		_handle_recipe_list(args)
		return

	from red_pill.cognitive.queue_manager import CognitiveQueueManager

	queue = CognitiveQueueManager()

	if args.job_cmd == "submit":
		# D2: todo lo que entra por CLI es BACKGROUND_DEFERRED por definición.
		source, priority, parent = args.source, args.priority, getattr(args, "parent", None)

		if getattr(args, "recipe", None):
			# La forma humana: el payload vive en YAML, versionado en el repo del
			# satélite. Nadie debería teclear veinte claves JSON en una terminal.
			from red_pill.jobs.recipes import load_recipe

			try:
				source, payload, recipe_priority, recipe_parent, recipe_is_seed = load_recipe(args.recipe)
			except (FileNotFoundError, ValueError) as e:
				print(f"[ERROR] {e}")
				return
			# Fail-safe: una receta SEED (plantilla por-instalación) no es una
			# config activa. Los roles agénticos requieren modelos reales — si
			# la receta es seed, la instalación no está configurada: bloquea.
			if recipe_is_seed:
				cfg_source = payload.get("source", source)
				if cfg_source in ("agentic_job", "dag_job"):
					print(
						f"[ERROR] La receta '{args.recipe}' es un SEED genérico, no una config activa. "
						f"Activa la configuración real de esta instalación copiándola a .red-pill/jobs/ "
						f"y ajustando el modelo por rol (ver docs/TECHNICAL/DECISION_LOG.md). "
						f"Bloqueado por seguridad: no se encola un job agéntico sin modelos configurados."
					)
					return
			priority = args.priority if args.priority != 5 else recipe_priority
			parent = parent or recipe_parent
		else:
			if not args.source:
				print("[ERROR] indica --source (o --recipe con una receta YAML).")
				return
			try:
				payload = _json.loads(args.payload)
			except _json.JSONDecodeError as e:
				print(f"[ERROR] --payload debe ser JSON válido: {e}")
				return

		if args.title:
			payload["title"] = args.title

		# Atribución explícita del Operador (escape cuando el proxy MCP no puede
		# desambiguar dos pestañas en el mismo workspace). Sin esto, el job hereda
		# el continuity_id del canal; con esto, queda auditado y dirigido.
		explicit_continuity = str(getattr(args, "continuity", None) or "").strip()
		if explicit_continuity:
			from red_pill.session.store import SessionRegistry

			rows = SessionRegistry().get_by_continuity(explicit_continuity)
			if not rows:
				print(f"[ERROR] --continuity '{explicit_continuity}' no existe en el registro de almas.")
				return
			owner = rows[0]
			payload["continuity_id"] = explicit_continuity
			payload.setdefault("parent_mission_id", str(owner.get("mission_id") or ""))
			payload["origin_session_id"] = str(owner.get("session_id") or "")
			payload["submitted_by"] = "cli"
		else:
			payload.setdefault("submitted_by", "cli")

		mission = getattr(args, "mission", None) or payload.get("mission_id") or payload.get("parent_mission_id")

		# Los timers de calendario re-encolan a diario: si el job de ayer sigue
		# vivo (p.ej. deferido toda la noche), duplicarlo solo ensucia la cola.
		if getattr(args, "singleton", False):
			active = queue.list_tasks(statuses=["PENDING", "PROCESSING", "PAUSED", "BLOCKED"])
			twin = next((t for t in active if t["source"] == source and t.get("title") == payload.get("title")), None)
			if twin:
				print(f"[OK] Ya hay un job vivo equivalente ({twin['id'][:8]}, {twin['status']}); no se encola otro (--singleton).")
				return

		# Un job sobrevive a los reinicios; /tmp no (incidente 2026-09-26: un piloto
		# con su árbol en el scratchpad de /tmp acabó FRUSTRATED tras un reboot).
		volatile = _volatile_paths(payload)
		if volatile and not getattr(args, "allow_tmp", False):
			print(
				f"[ERROR] el payload apunta a rutas volátiles ({', '.join(volatile[:3])}): no sobreviven a un "
				f"reinicio y el job sí. Usa una ruta persistente (p.ej. ~/.local/share/red-pill/…) o --allow-tmp si es deliberado."
			)
			return

		# Validar AQUÍ: un payload malformado debe morir al encolar, no tres
		# intentos después y FRUSTRATED de madrugada.
		from red_pill.jobs.drivers import get_driver_class

		driver_cls = get_driver_class(source)
		if driver_cls:
			try:
				driver_cls.validate(payload)
			except ValueError as e:
				print(f"[ERROR] Payload inválido para '{source}': {e}")
				return
			# RFC_JOB_DAG §4.5: expandir las etapas `type: dag` a compounds con las
			# stages de su receta — el job se persiste ya APLANADO (el determinismo
			# del resume no depende de que la receta siga igual en disco).
			expander = getattr(driver_cls, "expand_manifest", None)
			if expander:
				payload = expander(payload)
		# Resolver el padre a su UUID COMPLETO: las comparaciones del DAG (desbloqueo
		# y cascada de cancelación) van contra `parent_task_id` exacto — guardar un
		# prefijo corto dejaba hijos BLOCKED eternos (bug 2026-09-23).
		if parent:
			parent_task = _find_job(queue, parent)
			if not parent_task:
				print(f"[ERROR] --parent '{parent}' no encontrado (usa el id completo o un prefijo corto válido).")
				return
			parent = parent_task["id"]

		try:
			job_id = queue.enqueue_task(source=source, payload=payload, priority=priority, parent_task_id=parent, mission_id=mission)
		except ValueError as e:
			print(f"[ERROR] {e}")
			return
		if parent:
			if (queue.get_task(job_id) or {}).get("status") == "PENDING":
				print(f"[OK] Job {job_id} encolado (padre {parent[:8]} ya completado: arranca directo).")
			else:
				print(f"[OK] Job {job_id} encolado como BLOCKED (se desbloquea al completar {parent[:8]}).")
		elif getattr(args, "paused", False):
			# Nace PAUSADO: el runner no lo toca hasta `job resume` (encolado en
			# frío para lanzar a mano cuando toque).
			queue.pause_task(job_id)
			print(f"[OK] Job {job_id} encolado PAUSADO (source={source}, priority={priority}). Lánzalo con: red-pill job resume {job_id[:8]}")
		else:
			mission_note = f", mission={mission}" if mission else ""
			print(f"[OK] Job {job_id} encolado (source={source}, priority={priority}{mission_note}).")
		if getattr(args, "kick", False):
			_kick_queue()

	elif args.job_cmd == "list":
		statuses = ["PENDING", "PROCESSING", "PAUSING", "PAUSED", "BLOCKED", "FRUSTRATED", "DEGRADED", "REVIEW", "CANCELLED", "COMPLETED"] if args.all else None
		tasks = queue.list_tasks(
			statuses=statuses,
			mission_id=getattr(args, "mission", None),
			continuity_id=getattr(args, "continuity", None),
		)
		if getattr(args, "json", False):
			# JOB-001: salida estructurada para parseo agéntico directo
			print(_json.dumps(tasks, ensure_ascii=False, indent=1, default=str))
			return
		if not tasks:
			print("Cola vacía.")
			return
		print(_format_job_list_table(tasks))

	elif args.job_cmd == "status":
		task = _find_job(queue, args.job_id)
		if not task:
			print(f"[ERROR] Job '{args.job_id}' no encontrado.")
			return
		_print_measurements(task)
		task["file_progress"] = _read_job_progress_safe(task.get("id") or "")
		print(_json.dumps(task, indent=2, ensure_ascii=False, default=str))

	elif args.job_cmd in ("pause", "resume"):
		task = _find_job(queue, args.job_id)
		if not task:
			print(f"[ERROR] Job '{args.job_id}' no encontrado.")
			return
		if args.job_cmd == "pause":
			if queue.pause_task(task["id"]):
				updated = queue.get_task(task["id"])
				st = updated["status"] if updated else "PAUSED"
				if st == "PAUSED":
					print(f"[OK] Job {task['id'][:8]} pausado (PAUSED).")
				else:
					print(
						f"[OK] Solicitud de pausa registrada para Job {task['id'][:8]} (PAUSING). Se pausará al finalizar el step actual (usa 'job resume' para cancelar)."
					)
			else:
				print(f"[WARN] Job {task['id'][:8]} en estado '{task['status']}': transición a pausa no aplicable.")
		else:
			prev_st = task.get("status")
			conflict = _lease_conflict(task, force=bool(getattr(args, "force", False)))
			if conflict:
				print(conflict)
				return
			if queue.resume_task(task["id"]):
				_acquire_mission(task, force=bool(getattr(args, "force", False)) or os.getenv("REDPILL_OPERATOR") == "1")
				updated = queue.get_task(task["id"])
				st = updated["status"] if updated else "PENDING"
				if prev_st == "PAUSING" and st == "PROCESSING":
					print(f"[OK] Pausa cancelada para Job {task['id'][:8]}. El job continuará ejecutándose en PROCESSING.")
				else:
					print(f"[OK] Job {task['id'][:8]} reanudado (PENDING).")
			else:
				print(f"[WARN] Job {task['id'][:8]} en estado '{task['status']}': reanudación no aplicable.")

	elif args.job_cmd == "skip":
		task = _find_job(queue, args.job_id)
		if not task:
			print(f"[ERROR] Job '{args.job_id}' no encontrado.")
			return
		if queue.skip_next_task(task["id"]):
			updated = queue.get_task(task["id"])
			st = updated["status"] if updated else task["status"]
			if st == "PENDING":
				print(f"[OK] Job {task['id'][:8]}: siguiente step marcado para saltar (skip_next). El runner lo retoma y avanza sin reintentar.")
			else:
				print(f"[OK] Job {task['id'][:8]} en '{st}': skip_next marcado. Se consumirá en la frontera del próximo step.")
		else:
			print(f"[WARN] Job {task['id'][:8]} no encontrado o sin checkpoint aplicable.")

	elif args.job_cmd == "kill":
		task = _find_job(queue, args.job_id)
		if not task:
			print(f"[ERROR] Job '{args.job_id}' no encontrado.")
			return
		_kill_job(queue, task, discard=args.discard)

	elif args.job_cmd == "cancel":
		task = _find_job(queue, args.job_id)
		if not task:
			print(f"[ERROR] Job '{args.job_id}' no encontrado.")
			return
		# Cancelación limpia (sin marca de kill sucio en PENDING/BLOCKED) y con
		# cascada a hijos BLOCKED: equivalente a `kill --discard`.
		_kill_job(queue, task, discard=True)

	elif args.job_cmd == "review":
		task = _find_job(queue, args.job_id)
		if not task:
			print(f"[ERROR] Job '{args.job_id}' no encontrado.")
			return
		undo = bool(getattr(args, "undo", False))
		if queue.mark_review(task["id"], undo=undo):
			if undo:
				print(f"[OK] Job {task['id'][:8]}: reserva retirada (FRUSTRATED). Vuelve al pool de la purga.")
			else:
				print(
					f"[OK] Job {task['id'][:8]} reservado para revisión (REVIEW). "
					f"La purga automática no lo toca. Salidas: 'job resume' (reprocesar) o 'job discard' (cerrar)."
				)
		else:
			esperado = "REVIEW" if undo else "FRUSTRATED"
			print(f"[WARN] Job {task['id'][:8]} en estado '{task['status']}': solo se reserva (o libera) desde {esperado}.")

	elif args.job_cmd == "discard":
		task = _find_job(queue, args.job_id)
		if not task:
			print(f"[ERROR] Job '{args.job_id}' no encontrado.")
			return
		if queue.mark_cancelled(task["id"]):
			print(f"[OK] Job {task['id'][:8]} cerrado definitivamente (CANCELLED). No se ejecutará ni contará como dolor.")
		else:
			print(f"[WARN] Job {task['id'][:8]} en estado '{task['status']}': solo se descarta desde REVIEW o FRUSTRATED.")

	elif args.job_cmd == "logs":
		task = _find_job(queue, args.job_id)
		if not task:
			print(f"[ERROR] Job '{args.job_id}' no encontrado.")
			return
		from red_pill.jobs.drivers import job_log_path

		log_path = job_log_path(task["id"])
		if not log_path.exists():
			print(f"[INFO] Sin log todavía para {task['id'][:8]} ({log_path}).")
			return
		lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
		print("\n".join(lines[-args.tail :]))

	elif args.job_cmd == "purge":
		_purge_jobs(queue, args)

	elif args.job_cmd == "process-queue":
		_run_job_queue(queue)
	elif args.job_cmd == "kick":
		_kick_queue()
	else:
		print("Uso: red-pill job {submit|list|recipe-list|status|pause|resume|skip|kill|cancel|review|discard|logs|purge|process-queue|kick}")


def _kick_queue() -> None:
	"""Dispara el runner de cola AHORA (sin esperar al timer de 1 min).

	Vía oficial: `systemctl --user start --no-block redpill-queue.service` — el
	oneshot corre desatendido con OOM shield e inhibit del sueño, igual que el
	timer. `--no-block` devuelve al instante. Si otro runner ya está activo, el
	flock del worker lo hace ceder (exit 0) sin daño.
	"""
	try:
		subprocess.run(
			["systemctl", "--user", "start", "--no-block", "redpill-queue.service"],
			capture_output=True,
			text=True,
			timeout=15,
		)
	except (subprocess.SubprocessError, OSError) as e:
		print(f"[WARN] no se pudo disparar el runner al momento: {e} (el timer lo recogerá en ≤1 min)")
		return
	print("[OK] Runner disparado — la cola se procesará al momento.")


def _print_measurements(task: dict) -> None:
	"""Lo medido, en cristiano y antes del volcado JSON.

	La cadencia de checkpoint es el dato que decide si un job puede ceder la GPU:
	es el trabajo máximo que se pierde al interrumpirlo. Medida, no supuesta.
	"""
	from red_pill.jobs.drivers import compute_step_timeout, human_duration

	progress = task.get("progress") or {}
	if not isinstance(progress, dict) or not progress:
		return

	lines = [f"  progreso        : {_format_progress(progress)}"]
	if progress.get("step_seconds_ema"):
		lines.append(
			f"  duración media  : {human_duration(progress['step_seconds_ema'])} por step (último: {human_duration(progress.get('step_seconds_last', 0))})"
		)
		bound = compute_step_timeout(task.get("payload") or {}, progress, task.get("attempts", 0))
		lines.append(f"  cota del próximo: {human_duration(bound)}")

	cadence = progress.get("checkpoint_interval_s")
	if cadence:
		target = int(cfg.JOB_CHECKPOINT_CADENCE_TARGET)
		verdict = (
			"dentro del objetivo" if cadence <= target else f"POR ENCIMA del objetivo ({human_duration(target)}) — trabajo en riesgo si se interrumpe"
		)
		lines.append(
			f"  cadencia real   : guarda cada {human_duration(cadence)} ({progress.get('checkpoint_writes_in_step', 0)} por step) → {verdict}"
		)

	print("\n".join(lines) + "\n")


def _read_job_progress_safe(job_id: str) -> Optional[Dict[str, Any]]:
	try:
		from red_pill.core.progress import read_job_progress

		return read_job_progress(job_id)
	except Exception:
		return None


def _progress_display(task: dict) -> dict:
	"""Progreso a mostrar: el de la DB + (si PROCESSING) el avance fino del fichero.

	El fichero (RFC-JOBDAG-002 Fase 4) lo escribe el propio job **fuera de la DB**;
	para los PROCESSING se fusiona como `stage_*` ("· <label> k/N") y queda como
	forense. Nunca bloquea ni rompe el listado (best-effort).
	"""
	prog = dict(task.get("progress") or {})
	if task.get("status") == "PROCESSING":
		fp = _read_job_progress_safe(task.get("id") or "")
		if isinstance(fp, dict):
			if fp.get("label") is not None:
				prog["stage_label"] = fp["label"]
			if fp.get("current") is not None:
				prog["stage_current"] = fp["current"]
			if fp.get("total") is not None:
				prog["stage_total"] = fp["total"]
	return prog


def _format_progress(progress) -> str:
	"""Progreso honesto: contador solo cuando lo hay; fase/item cuando se declara.

	El avance **fino** del fichero de control (Fase 4) llega como `stage_*` y debe
	verse AUNQUE la DB no tenga `current` todavía (etapa larga en su primer step).
	"""
	if not isinstance(progress, dict) or not progress:
		return "-"

	current = progress.get("current")
	total = progress.get("total")
	if current is None:
		current, total = progress.get("current_step"), progress.get("total_steps")

	text = ""
	if current is not None:
		text = f"{current}/{total}" if total else str(current)
		if progress.get("percent") is not None:
			text += f" ({progress['percent']}%)"
	if progress.get("stage_current") is not None:
		segment = f"{progress.get('stage_label', 'fase')} {progress['stage_current']}/{progress.get('stage_total')}"
		text = f"{text} · {segment}" if text else segment
	if progress.get("eta_seconds"):
		text += f" ~{round(progress['eta_seconds'] / 60)}m"
	return text or "-"


def _format_local_timestamp(value: Any) -> str:
	"""Timestamp SQLite de la cola (UTC) → hora local legible `YYYY-MM-DD HH:MM:SS`."""
	if not value:
		return "-"
	raw = str(value).strip()
	if not raw:
		return "-"
	try:
		dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
	except ValueError:
		return raw[:19]
	if dt.tzinfo is None:
		dt = dt.replace(tzinfo=timezone.utc)
	return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _format_job_list_table(tasks: List[Dict[str, Any]]) -> str:
	"""Tabla de `job list` con anchos dinámicos: PROGRESS nunca desalinea TITLE.

	PROGRESS tiene un mínimo de 34 para que la etapa fina quepa con aire; si un
	valor crece más, la columna se ensancha. PRIO/ATT se alinean a la derecha.
	CREATED/UPDATED se pintan en hora local (`YYYY-MM-DD HH:MM:SS`): `created_at`
	es el alta real en la cola, no una hora programada.
	"""
	headers = ["ID", "SOURCE", "STATUS", "PRIO", "ATT", "MISSION", "PROGRESS", "CREATED", "UPDATED", "TITLE"]
	rows: List[List[str]] = []
	for t in tasks:
		# El asterisco marca una interrupción dura previa (kill o timeout):
		# reanudable con el mismo verbo, pero la limpieza no está garantizada.
		status = str(t.get("status") or "-")
		if t.get("dirty_kill"):
			status = f"{status}*"
		priority = t.get("priority")
		attempts = t.get("attempts")
		rows.append(
			[
				str(t.get("id") or "-")[:8],
				str(t.get("source") or "-")[:19],
				status,
				"-" if priority is None else str(priority),
				"-" if attempts is None else str(attempts),
				str(t.get("mission_id") or "-")[:20],
				_format_progress(_progress_display(t)),
				_format_local_timestamp(t.get("created_at")),
				_format_local_timestamp(t.get("updated_at")),
				str(t.get("title") or "-"),
			]
		)

	widths: List[int] = []
	for i, header in enumerate(headers[:-1]):
		width = max(len(header), max((len(row[i]) for row in rows), default=0))
		if header == "PROGRESS":
			width = max(width, 34)
		widths.append(width)

	def render(cells: List[str]) -> str:
		parts = []
		for i, width in enumerate(widths):
			align = ">" if headers[i] in ("PRIO", "ATT") else "<"
			parts.append(f"{cells[i]:{align}{width}}")
		parts.append(cells[-1])
		return "  ".join(parts)

	return "\n".join([render(headers), *(render(row) for row in rows)])


def _kill_job(queue, task: dict, discard: bool = False) -> None:
	"""Interrupción dura: sellar el estado ANTES de abatir el scope.

	Ese orden es lo que impide que el runner confunda el kill del operador con
	un fallo del job y le queme un intento del disyuntor.
	"""
	job_id = task["id"]
	try:
		killed, previous = queue.kill_task_ex(job_id, discard=discard)
		if not isinstance(killed, bool):
			raise TypeError("fake queue sin kill_task_ex real")
	except (AttributeError, TypeError, ValueError):
		killed, previous = queue.kill_task(job_id, discard=discard), task.get("status")
	if not killed:
		print(f"[WARN] Job {job_id[:8]} en estado '{task['status']}': no se puede abatir.")
		return
	if previous not in ("PROCESSING", "PAUSING"):
		_release_mission(task)

	short = job_id[:8]
	# Abatir TODOS los scopes del job por PREFIJO: el element_job usa
	# `redpill-job-<short>` y el CommandMinion del DAG `redpill-job-<short>-<uniq>`
	# (varias etapas por step). Parar solo el exacto dejaba huérfanos (SHARD-15).
	units: list = []
	try:
		listed = subprocess.run(
			["systemctl", "--user", "list-units", "--all", "--plain", "--no-legend", f"redpill-job-{short}*"],
			capture_output=True,
			text=True,
			timeout=10,
		)
		units = [ln.split()[0] for ln in listed.stdout.splitlines() if ln.strip()]
	except Exception:
		units = []
	if not units:
		units = [f"redpill-job-{short}.scope"]  # fallback: intentar el exacto
	stopped: list = []
	for unit in units:
		try:
			if subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True, text=True, timeout=30).returncode == 0:
				stopped.append(unit)
		except Exception:
			pass

	destino = "FRUSTRATED (descartado)" if discard else "PAUSED* (reanudable con `job resume`)"
	print(f"[OK] Job {short} → {destino}.")
	print(f"     Scopes abatidos: {', '.join(stopped) if stopped else 'ninguno activo'}.")


def _job_scope(task: Dict[str, Any]) -> "tuple[str, str]":
	cp = task.get("checkpoint_data") or {}
	return (
		str(task.get("continuity_id") or cp.get("continuity_id") or ""),
		str(task.get("parent_mission_id") or cp.get("parent_mission_id") or ""),
	)


def _lease_conflict(task: Dict[str, Any], *, force: bool = False) -> Optional[str]:
	"""CLI = Operador, pero sin atropellar el mando vivo de otra alma."""
	import os
	import time

	from red_pill.session.lease import LeaseStore

	if force or os.getenv("REDPILL_OPERATOR") == "1":
		return None
	if str(task.get("source") or "") != "dag_job":
		return None
	owner, mission = _job_scope(task)
	if not owner or not mission:
		return None
	row = LeaseStore().active_mission_lease(mission)
	if not row:
		return None
	deadline = min(
		float(row["last_heartbeat_at"]) + int(row["idle_ttl_s"]),
		float(row["started_at"]) + int(row["max_wall_s"]),
	)
	if time.time() > deadline or str(row.get("continuity_id") or "") == owner:
		return None
	return f"[ERROR] misión {mission} en manos de otra alma; split-brain bloqueado."


def _acquire_mission(task: Dict[str, Any], *, force: bool = False) -> None:
	if str(task.get("source") or "") != "dag_job":
		return
	owner, mission = _job_scope(task)
	if not owner or not mission:
		return
	try:
		from red_pill.session.lease import LeaseStore

		LeaseStore().begin_mission_lease(
			mission,
			continuity_id=owner,
			holder_originator="",
			owner_kind="operator",
			max_wall_s=604800,
			metadata={"job_id": str(task.get("id") or "")},
			allow_takeover=force,
		)
	except Exception:
		pass


def _release_mission(task: Dict[str, Any]) -> None:
	if str(task.get("source") or "") != "dag_job":
		return
	owner, mission = _job_scope(task)
	if not owner or not mission:
		return
	try:
		import json as _json

		from red_pill.session.lease import LeaseError, LeaseStore

		leases = LeaseStore()
		row = leases.get(f"mission:{mission}")
		if not row:
			return
		try:
			meta = _json.loads(row.get("metadata_json") or "{}")
		except (TypeError, ValueError):
			meta = {}
		if str(meta.get("job_id") or "") != str(task.get("id") or ""):
			return
		from red_pill.cognitive.queue_manager import CognitiveQueueManager

		siblings = CognitiveQueueManager().list_tasks(
			statuses=["PENDING", "PROCESSING", "PAUSING", "PAUSED", "BLOCKED"],
			continuity_id=owner,
			limit=200,
		)
		if any(str(r.get("parent_mission_id") or "") == mission and str(r.get("id") or "") != str(task.get("id") or "") for r in siblings):
			return
		leases.finish(f"mission:{mission}", state="aborted", reason="operator_kill", continuity_id=owner)
	except LeaseError:
		pass


def _purge_jobs(queue, args: argparse.Namespace) -> None:
	"""Retirar filas terminales de la cola: por id(s) o barrido `--terminal`.

	Se pide confirmación (o `--yes`) porque borrar una fila FRUSTRATED borra
	también su motivo — el forense se hace antes de purgar, no después.
	"""
	if not args.job_ids and not args.terminal:
		print("[ERROR] indica uno o más ids, o --terminal para barrer FRUSTRATED, COMPLETED y DEGRADED.")
		return

	if args.terminal:
		candidates = queue.list_tasks(statuses=["FRUSTRATED", "COMPLETED", "DEGRADED"], limit=500)
		if not candidates:
			print("Nada que purgar: no hay jobs FRUSTRATED, COMPLETED ni DEGRADED.")
			return
		print(f"Se retirarán {len(candidates)} job(s) terminales:")
		for t in candidates:
			print(f"  {t['id'][:8]}  {t['source'][:19]:<20} {t['status']:<11} {t.get('title') or '-'}")
		if not args.yes and not _confirm("¿Confirmar purga?"):
			print("Purga cancelada.")
			return
		print(f"[OK] {queue.purge_terminal()} job(s) retirados de la cola.")
		return

	for ref in args.job_ids:
		task = _find_job(queue, ref)
		if not task:
			print(f"[ERROR] Job '{ref}' no encontrado.")
			continue
		if not args.yes and not _confirm(f"¿Retirar {task['id'][:8]} ({task['status']}, {task.get('title') or task['source']})?"):
			print(f"[SKIP] Job {task['id'][:8]} conservado.")
			continue
		if queue.purge_task(task["id"], force=args.force):
			print(f"[OK] Job {task['id'][:8]} retirado de la cola.")
		else:
			hint = " — PAUSED requiere --force" if task["status"] == "PAUSED" else " — solo FRUSTRATED/COMPLETED (PAUSED con --force)"
			print(f"[WARN] Job {task['id'][:8]} en estado '{task['status']}': no purgable{hint}.")


def _confirm(question: str) -> bool:
	"""Confirmación interactiva y-slash-N; cualquier cosa que no sea sí es no."""
	try:
		return input(f"{question} [y/N] ").strip().lower() in ("y", "yes", "s", "si", "sí")
	except EOFError:
		return False


def _find_job(queue, job_ref: str):
	"""Resuelve un job por id completo o prefijo corto (el que muestra `job list`)."""
	task = queue.get_task(job_ref)
	if task:
		return task
	with queue._get_connection() as conn:
		rows = conn.execute("SELECT id FROM cognitive_tasks WHERE id LIKE ?", (f"{job_ref}%",)).fetchall()
	if len(rows) == 1:
		return queue.get_task(rows[0]["id"])
	return None


def _run_job_queue(queue) -> None:
	"""Runner shot-and-forget (el run-lock R6 vive dentro de process_driver_jobs)."""
	from red_pill.core.queue_worker import process_driver_jobs

	completed = process_driver_jobs(queue)
	print(f"[JOB] Cola procesada. {completed} job(s) completados. Apagando.")
