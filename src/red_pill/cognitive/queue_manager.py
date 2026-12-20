import json
import logging
import sqlite3
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Un descarte deliberado NO es un fallo: es un cierre, y desde 2026-11-12 se
# sella como CANCELLED (el mismo estado que `job discard` produce al revisar),
# no como FRUSTRATED. Este filtro sobrevive por las filas LEGACY: hasta esa
# fecha `kill_task_ex(discard=True)` escribía FRUSTRATED + estos textos, y una
# dead-letter de 14 días seguía viva en la cola. Borrarlo habría resucitado el
# dolor que se midió el 2026-11-10 (la misión NB-001, descartada a propósito,
# sostenía `jobs_frustrated` con `error_log: cancelled by operator`).
OPERATOR_DISCARD_ERRORS = ("cancelled by operator", "parent cancelled")

# Fragmento SQL compartido: el filtro del descarte deliberado se escribe UNA vez
# para que recuento (`job_health`) y atribución (`frustrated_jobs`) no discrepen.
_DISCARD_SQL = "COALESCE(error_log, '') NOT IN (%s)" % ",".join(["?"] * len(OPERATOR_DISCARD_ERRORS))


# RFC-JOBDAG-003 / AD-183 / AD-186 — una deuda ya pagada no sigue doliendo.
#
# Un DEGRADED es un terminal CON deuda (`on_fail=warn` parcial → `degraded=True`
# en `dag_schedule`); un COMPLETED limpio es la prueba de que esa deuda se pagó.
# El filtro exige SIEMPRE:
#   - mismo `source`;
#   - el terminal limpio es POSTERIOR (`updated_at` mayor);
#   - el terminal limpio no arrastra `soft_failures` (un COMPLETED con deuda
#     escondida no paga nada).
# Y la deuda se da por pagada de dos formas:
#   (1) misma `mission_id` (AD-178/AD-183): el siguiente ciclo de la misión
#       cerró limpio;
#   (2) curación cruzada (AD-186): otra misión posterior completó con éxito
#       TODAS las etapas/fan-out items que fallaron en el DEGRADED. Las etapas
#       de fan-out se mapean por su item fuente (`fanout_items`), no por el
#       índice de instancia (que cambia entre pasadas). Sólo con `soft_failures`
#       identificables y evidencia de éxito en el checkpoint limpio.
# `mission_id IS NULL` no supersede por misión (NULL = NULL es falso); la vía
# de evidencia cruzada sigue necesitando el mismo source y cobertura completa.
# Mismo helper para recuento, atribución y purga: no pueden discrepar.
# La fila DEGRADED NO se borra aquí: sigue en el registro histórico del job y
# `purge_hygiene` la retira cuando se detecta pagada (o a los 7 días).
def _checkpoint_dict(raw: Any) -> Dict[str, Any]:
	if isinstance(raw, dict):
		return raw
	if not raw:
		return {}
	try:
		data = json.loads(raw)
	except (TypeError, ValueError):
		return {}
	return data if isinstance(data, dict) else {}


def _is_clean_completed_checkpoint(ckpt: Dict[str, Any]) -> bool:
	soft = ckpt.get("soft_failures")
	return soft is None or soft == "" or soft == "null" or soft == {}


def _successful_completed_stages(ckpt: Dict[str, Any]) -> set:
	completed = {str(x) for x in (ckpt.get("completed_stage_ids") or [])}
	results = ckpt.get("results")
	if not isinstance(results, dict) or not results:
		return completed
	return {cid for cid in completed if results.get(cid) == "success"}


def _item_key(item: Any) -> str:
	if isinstance(item, str):
		return item
	try:
		return json.dumps(item, sort_keys=True, ensure_ascii=False)
	except (TypeError, ValueError):
		return str(item)


def _fanout_target_for_stage(failed_key: str, ckpt: Dict[str, Any]) -> Optional[Tuple[str, str]]:
	"""Devuelve (base_etapa, item) si `failed_key` es una instancia de fan-out."""
	fanouts = ckpt.get("fanout_items")
	if not isinstance(fanouts, dict):
		return None
	head, _, leaf = failed_key.rpartition("/")
	base, sep, suffix = leaf.rpartition("-")
	if not head or not sep or not base or not suffix.isdigit():
		return None
	idx = int(suffix)
	for key, items in fanouts.items():
		if str(key) != head or not isinstance(items, list) or idx >= len(items):
			continue
		return base, _item_key(items[idx])
	return None


def _stage_paid_in_clean(
	failed_key: str,
	degraded_ckpt: Dict[str, Any],
	clean_ckpt: Dict[str, Any],
	clean_success: set,
) -> bool:
	# 1) La misma etapa (con o sin prefijo de compuesto) se completó con éxito.
	for cid in clean_success:
		if cid == failed_key or cid.endswith("/" + failed_key) or failed_key.endswith("/" + cid):
			return True
	# 2) Instancia de fan-out: el fallo fue el índice N; el COMPLETED limpio
	#    completó el MISMO item fuente en su propio índice.
	mapped = _fanout_target_for_stage(failed_key, degraded_ckpt)
	if mapped is None:
		return False
	base, target = mapped
	fanouts = clean_ckpt.get("fanout_items")
	if not isinstance(fanouts, dict):
		return False
	for key, items in fanouts.items():
		if not isinstance(items, list):
			continue
		for j, item in enumerate(items):
			if _item_key(item) != target:
				continue
			if f"{key}/{base}-{j}" in clean_success:
				return True
	return False


def _superseded_degraded_ids(conn: sqlite3.Connection, sources: Optional[List[str]] = None) -> set:
	"""IDs DEGRADED cuya deuda ya pagó un COMPLETED limpio posterior."""
	filter_sql = ""
	params: Tuple[Any, ...] = ()
	if sources:
		filter_sql = " AND source IN (%s)" % ",".join("?" * len(sources))
		params = tuple(sources)
	degraded_rows = conn.execute(
		f"SELECT id, source, mission_id, created_at, updated_at, checkpoint_data FROM cognitive_tasks WHERE status = 'DEGRADED'{filter_sql}",
		params,
	).fetchall()
	if not degraded_rows:
		return set()
	clean_rows = conn.execute(
		f"SELECT id, source, mission_id, created_at, updated_at, checkpoint_data FROM cognitive_tasks WHERE status = 'COMPLETED'{filter_sql}",
		params,
	).fetchall()
	clean_index = []
	for row in clean_rows:
		ckpt = _checkpoint_dict(row["checkpoint_data"])
		if _is_clean_completed_checkpoint(ckpt):
			clean_index.append(
				(
					row["source"],
					row["mission_id"],
					str(row["created_at"] or ""),
					str(row["updated_at"] or ""),
					ckpt,
					_successful_completed_stages(ckpt),
				)
			)
	superseded = set()
	for d in degraded_rows:
		deg_ckpt = _checkpoint_dict(d["checkpoint_data"])
		soft = deg_ckpt.get("soft_failures") or {}
		soft_keys = [str(k) for k in soft.keys()] if isinstance(soft, dict) else []
		d_created = str(d["created_at"] or "")
		d_updated = str(d["updated_at"] or "")
		for c_source, c_mission, c_created, c_updated, c_ckpt, c_success in clean_index:
			if c_source != d["source"]:
				continue
			# Pasada posterior: o terminó después, o al menos arrancó después
			# (caso `b6dc8343`: el ciclo limpio terminó antes de que el DEGRADED
			# cerrara su último step, pero arrancó 12 h más tarde y ya había
			# curado las partes durante la ventana de solape).
			newer = (c_updated and d_updated and c_updated > d_updated) or (c_created and d_created and c_created > d_created)
			if not newer:
				continue
			if d["mission_id"] is not None and c_mission == d["mission_id"]:
				superseded.add(d["id"])
				break
			if not soft_keys or not c_success:
				continue
			if all(_stage_paid_in_clean(k, deg_ckpt, c_ckpt, c_success) for k in soft_keys):
				superseded.add(d["id"])
				break
	return superseded


class CognitiveQueueManager:
	"""
	Gestor soberano de la cola asíncrona.
	Soporta operaciones concurrentes gracias al modo WAL de SQLite.
	Las tareas inyectadas aquí pueden despertar tanto a Minions simples
	como al propio Enjambre Soberano (Aleth) en modo background.
	"""

	def __init__(self, db_path: Optional[str] = None):
		if not db_path:
			# Por defecto vive junto a las memorias del Bünker (ahora en XDG data dir)
			from red_pill.core.paths import get_queue_dir

			db_path = str(get_queue_dir() / "bunker_queue.db")

		self.db_path = db_path
		self._init_db()

	def _get_connection(self) -> sqlite3.Connection:
		conn = sqlite3.connect(self.db_path, timeout=5.0)  # 5s timeout to avoid locked errors
		conn.row_factory = sqlite3.Row
		return conn

	def _init_db(self) -> None:
		with self._get_connection() as conn:
			# Habilitar WAL para concurrencia IDE vs Daemon
			conn.execute("PRAGMA journal_mode=WAL;")
			conn.execute("PRAGMA synchronous=NORMAL;")

			conn.execute("""
				CREATE TABLE IF NOT EXISTS cognitive_tasks (
					id TEXT PRIMARY KEY,
					source TEXT NOT NULL,
					priority INTEGER NOT NULL DEFAULT 5,
					payload TEXT NOT NULL,
					status TEXT NOT NULL DEFAULT 'PENDING',
					parent_task_id TEXT DEFAULT NULL,
					created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
					updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
					attempts INTEGER NOT NULL DEFAULT 0,
					error_log TEXT
				)
			""")

			# Migración para añadir la columna si la tabla ya existía
			try:
				conn.execute("ALTER TABLE cognitive_tasks ADD COLUMN parent_task_id TEXT DEFAULT NULL")
			except sqlite3.OperationalError:
				pass  # La columna ya existe

			# Migración Job Manager (F1): reanudación nativa de ResumableJobDriver
			for ddl in (
				"ALTER TABLE cognitive_tasks ADD COLUMN checkpoint_data TEXT DEFAULT NULL",
				"ALTER TABLE cognitive_tasks ADD COLUMN progress TEXT DEFAULT NULL",
			):
				try:
					conn.execute(ddl)
				except sqlite3.OperationalError:
					pass

			# Migración Forge (2026-08-05): mission_id para aislamiento entre forges.
			# Almacena el payload[mission_id] de jobs mecánicos (dag_job, agentic_job)
			# para filtrar/aislar misiones sin parsear payloads en cada consulta.
			try:
				conn.execute("ALTER TABLE cognitive_tasks ADD COLUMN mission_id TEXT DEFAULT NULL")
			except sqlite3.OperationalError:
				pass

			# RFC-INTEROP-003 S0: continuidad de alma en el job (aditiva).
			for ddl in (
				"ALTER TABLE cognitive_tasks ADD COLUMN continuity_id TEXT DEFAULT NULL",
				"ALTER TABLE cognitive_tasks ADD COLUMN parent_mission_id TEXT DEFAULT NULL",
				# Auditoría de procedencia (2026-11-09): quién envió realmente el job.
				# El continuity_id puede ser heredado/ambiguo; estos campos no.
				"ALTER TABLE cognitive_tasks ADD COLUMN origin_session_id TEXT DEFAULT NULL",
				"ALTER TABLE cognitive_tasks ADD COLUMN submitted_by TEXT DEFAULT NULL",
			):
				try:
					conn.execute(ddl)
				except sqlite3.OperationalError:
					pass
			conn.execute("CREATE INDEX IF NOT EXISTS idx_cognitive_tasks_continuity ON cognitive_tasks(continuity_id, status)")
			conn.execute("CREATE INDEX IF NOT EXISTS idx_cognitive_tasks_parent_mission ON cognitive_tasks(parent_mission_id, status)")

			# A4 (2026-10-27): marca de cancelación MONOTÓNICA. Un kill sella el
			# job con el instante de la orden; ninguna transición del runner puede
			# devolverlo a la vida (PENDING/COMPLETED) salvo un `resume`/`skip`
			# explícito del Operador, que la limpia. Cierra la resurrección
			# kill↔claim (T6): antes, kill → PAUSED y la excepción del step en
			# vuelo → `mark_failed` → PENDING → el runner lo volvía a reclamar.
			try:
				conn.execute("ALTER TABLE cognitive_tasks ADD COLUMN cancel_requested_at REAL DEFAULT NULL")
			except sqlite3.OperationalError:
				pass  # La columna ya existe

			# Índice para extracción ultrarrápida del router
			conn.execute("""
				CREATE INDEX IF NOT EXISTS idx_queue_routing
				ON cognitive_tasks(status, priority DESC, created_at ASC)
			""")

	def enqueue_task(
		self, source: str, payload: Dict[str, Any], priority: int = 5, parent_task_id: Optional[str] = None, mission_id: Optional[str] = None
	) -> str:
		"""Inyecta un estímulo/tarea en la cola cognitiva. Si tiene un parent_task_id, entra como BLOCKED.

		`mission_id`: grupo de aislamiento entre forges (misiones independientes).
		Si no se pasa, se lee de `payload["mission_id"]` — así los callers que ya
		llevan la clave en el payload no tienen que duplicarla.
		"""
		task_id = str(uuid.uuid4())
		payload_str = json.dumps(payload)
		initial_status = "BLOCKED" if parent_task_id else "PENDING"
		mission = mission_id or payload.get("mission_id")
		continuity = payload.get("continuity_id")
		parent_mission = payload.get("parent_mission_id")
		origin_session_id = payload.get("origin_session_id")
		submitted_by = payload.get("submitted_by")

		with self._get_connection() as conn:
			if parent_task_id:
				# Guard de padre terminal (auditoría adversarial 2026-09-23): un hijo
				# de un padre ya terminado quedaría BLOCKED eterno — nadie lo
				# desbloqueará (el desbloqueo vive en mark_completed). BEGIN
				# IMMEDIATE cierra además el TOCTOU lectura→INSERT frente a un
				# mark_completed concurrente.
				conn.execute("BEGIN IMMEDIATE")
				row = conn.execute("SELECT status FROM cognitive_tasks WHERE id = ?", (parent_task_id,)).fetchone()
				if row is None:
					raise ValueError(f"parent_task_id '{parent_task_id}' no existe en la cola")
				parent_status = str(row["status"])
				if parent_status in ("COMPLETED", "DEGRADED"):
					initial_status = "PENDING"
				elif parent_status in ("FRUSTRATED", "CANCELLED"):
					raise ValueError(f"el padre {parent_task_id} está {parent_status}: el hijo nunca arrancaría (re-encola el padre primero)")
			conn.execute(
				"""
				INSERT INTO cognitive_tasks (
					id, source, priority, payload, status, parent_task_id, mission_id,
					continuity_id, parent_mission_id, origin_session_id, submitted_by
				) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
				""",
				(
					task_id,
					source,
					priority,
					payload_str,
					initial_status,
					parent_task_id,
					mission,
					continuity,
					parent_mission,
					origin_session_id,
					submitted_by,
				),
			)
		logger.debug(f"[QUEUE] Task {task_id} injected (Priority {priority}, Status {initial_status}). Source: {source}")
		return task_id

	def has_pending(self, source: Optional[str] = None) -> bool:
		"""O(1) non-destructive check for pending tasks. Does NOT pop or lock."""
		with self._get_connection() as conn:
			if source:
				row = conn.execute(
					"SELECT 1 FROM cognitive_tasks WHERE status = 'PENDING' AND source = ? LIMIT 1",
					(source,),
				).fetchone()
			else:
				row = conn.execute("SELECT 1 FROM cognitive_tasks WHERE status = 'PENDING' LIMIT 1").fetchone()
			return row is not None

	def find_task_by_payload_key(self, source: str, key: str, value: str, *, limit: Optional[int] = 10) -> Optional[Dict[str, Any]]:
		"""Find a task by a key in its JSON payload. Used for exclusion checks."""
		sql = """
			SELECT id, source, status, payload
			FROM cognitive_tasks
			WHERE source = ? AND status IN ('PENDING', 'PROCESSING')
			ORDER BY created_at DESC
		"""
		params: list = [source]
		if limit is not None:
			sql += " LIMIT ?"
			params.append(max(1, int(limit)))
		with self._get_connection() as conn:
			cursor = conn.execute(sql, tuple(params))
			for row in cursor:
				try:
					payload = json.loads(row["payload"])
					if payload.get(key) == value:
						return {"id": row["id"], "source": row["source"], "status": row["status"], "payload": payload}
				except (json.JSONDecodeError, KeyError):
					continue
		return None

	def pop_next_task(
		self,
		allowed_sources: Optional[List[str]] = None,
		exclude_sources: Optional[List[str]] = None,
		exclude_ids: Optional[List[str]] = None,
	) -> Optional[Dict[str, Any]]:
		"""
		Extrae la tarea de mayor prioridad, filtrando por origen si se especifica.
		Marca como PROCESSING atómicamente.
		Retorna la tarea o None si la cola está vacía.

		exclude_ids: ids a saltar en esta pasada (jobs diferidos por entorno —
		la ordenación determinista los devolvería como top en bucle estéril).
		"""
		query = """
			SELECT id, source, priority, payload, attempts, checkpoint_data,
				mission_id, continuity_id, parent_mission_id
			FROM cognitive_tasks
			WHERE status = 'PENDING' AND cancel_requested_at IS NULL
		"""
		params = []
		if allowed_sources is not None:
			if not allowed_sources:
				return None
			placeholders = ",".join(["?"] * len(allowed_sources))
			query += f" AND source IN ({placeholders})"
			params.extend(allowed_sources)
		if exclude_sources is not None:
			if exclude_sources:
				placeholders = ",".join(["?"] * len(exclude_sources))
				query += f" AND source NOT IN ({placeholders})"
				params.extend(exclude_sources)
		if exclude_ids:
			placeholders = ",".join(["?"] * len(exclude_ids))
			query += f" AND id NOT IN ({placeholders})"
			params.extend(exclude_ids)

		query += " ORDER BY priority DESC, created_at ASC LIMIT 1"

		with self._get_connection() as conn:
			conn.execute("BEGIN EXCLUSIVE")
			cursor = conn.execute(query, params)
			row = cursor.fetchone()

			if not row:
				conn.execute("COMMIT")
				return None

			task_id = row["id"]
			# Marcar atómicamente. A4: el WHERE repite la guarda de cancelación —
			# si un kill selló el job entre el SELECT y el UPDATE (imposible bajo
			# BEGIN EXCLUSIVE, pero la guarda es barata), no se reclama.
			cursor = conn.execute(
				"""
				UPDATE cognitive_tasks
				SET status = 'PROCESSING', updated_at = CURRENT_TIMESTAMP
				WHERE id = ? AND status = 'PENDING' AND cancel_requested_at IS NULL
				""",
				(task_id,),
			)
			if cursor.rowcount == 0:
				conn.execute("ROLLBACK")
				return None
			conn.execute("COMMIT")

			checkpoint_raw = row["checkpoint_data"]
			return {
				"id": task_id,
				"source": row["source"],
				"priority": row["priority"],
				"attempts": row["attempts"],
				"payload": json.loads(row["payload"]),
				"checkpoint_data": json.loads(checkpoint_raw) if checkpoint_raw else {},
				"mission_id": row["mission_id"],
				"continuity_id": row["continuity_id"],
				"parent_mission_id": row["parent_mission_id"],
			}

	def _update_curiosity_rating(self, task_id: str, success: bool) -> None:
		"""Actualiza las calificaciones de curiosidad en base al resultado de la ejecución."""
		try:
			from red_pill.config import get_config

			if not getattr(get_config(), "CURIOSITY_ENGINE_ENABLED", True):
				return

			# 1. Obtener la tarea para extraer su payload y categoría
			with self._get_connection() as conn:
				cursor = conn.execute("SELECT payload, source FROM cognitive_tasks WHERE id = ?", (task_id,))
				row = cursor.fetchone()
				if not row:
					return
				# El rating de curiosidad pertenece al carril cognitivo: los jobs
				# mecánicos no deben alimentarlo (su categoría desconocida caería
				# al fallback dynamic_spark e inflaría el rating).
				if row["source"] != "drive_evaluator":
					return
				payload = json.loads(row["payload"])

			category = payload.get("category")
			if not category:
				# Mapeo de respaldo basado en la acción
				action = payload.get("action")
				if action == "orchestrate_minions":
					category = "minion_maintenance"
				elif action == "autonomous_research":
					category = "strategic_synthesis"
				elif action == "spawn_mcp_subagent":
					category = "proactive_coding"
				elif action == "autonomous_ingestion":
					category = "active_learning"
				elif action == "run_command" and "graphify" in payload.get("command", ""):
					category = "graphify_sync"
				else:
					category = "dynamic_spark"

			# 2. Cargar calificaciones
			from red_pill.core.paths import get_state_dir

			curiosity_file = get_state_dir() / "curiosity_ratings.json"
			if not curiosity_file.exists():
				return

			with open(curiosity_file, "r") as f:
				ratings = json.load(f)

			profile_name = getattr(get_config(), "CURIOSITY_PROFILE", "balanced")
			if profile_name not in ratings:
				ratings[profile_name] = {}

			profile_ratings = ratings[profile_name]
			cat_data = profile_ratings.get(category)
			if not cat_data:
				# Si no existe, lo inicializamos para este perfil
				cat_data = {"rating": 25.0, "uncertainty": 8.33, "last_rho": 0.5, "executed_count": 0}
				profile_ratings[category] = cat_data

			# 3. Calcular recompensa en base al resultado (rho)
			rho = 1.0 if success else 0.0
			if not success:
				teacher_reward = -0.5
			else:
				# Las chispas dinámicas ganan recompensa de curiosidad positiva.
				# Las tareas fijas exitosas obtienen 0.0, permitiendo que su prioridad
				# decante al agotarse la incertidumbre (evita inflación de tareas triviales).
				teacher_reward = 0.5 if category == "dynamic_spark" else 0.0

			rating = cat_data.get("rating", 25.0)
			uncertainty = cat_data.get("uncertainty", 8.33)
			executed_count = cat_data.get("executed_count", 0) + 1

			# Actualización estilo TrueSkill simplificado
			lr = 0.5
			new_rating = max(10.0, min(100.0, rating + (lr * teacher_reward * uncertainty)))
			new_uncertainty = max(2.0, uncertainty * 0.9)

			cat_data["rating"] = round(new_rating, 2)
			cat_data["uncertainty"] = round(new_uncertainty, 2)
			cat_data["last_rho"] = rho
			cat_data["executed_count"] = executed_count

			profile_ratings[category] = cat_data
			ratings[profile_name] = profile_ratings

			with open(curiosity_file, "w") as f:
				json.dump(ratings, f, indent=4)

			logger.info(
				f"[CURIOSITY] Category '{category}' updated: rating={new_rating:.2f}, uncertainty={new_uncertainty:.2f}, reward={teacher_reward:.2f}"
			)

		except Exception as e:
			logger.warning(f"[CURIOSITY] Failed to update curiosity ratings: {e}")

	def is_cancel_requested(self, task_id: str) -> bool:
		"""A4: ¿lleva el job la marca monotónica de cancelación (kill del Operador)?"""
		with self._get_connection() as conn:
			row = conn.execute("SELECT cancel_requested_at FROM cognitive_tasks WHERE id = ?", (task_id,)).fetchone()
		return bool(row and row["cancel_requested_at"] is not None)

	def mark_completed(self, task_id: str) -> None:
		"""Marca una tarea como finalizada exitosamente y desbloquea tareas hijas (Flujo DAG).

		A4: la guarda `cancel_requested_at IS NULL` es la que hace monotónica la
		cancelación — un job matado mientras corría un step ya no puede sellarse
		como COMPLETED cuando ese step termina. La condición `dirty_kill` se
		conserva para filas selladas antes de existir la columna.
		"""
		self._update_curiosity_rating(task_id, success=True)
		with self._get_connection() as conn:
			cursor = conn.execute(
				"""
				UPDATE cognitive_tasks
				SET status = 'COMPLETED', updated_at = CURRENT_TIMESTAMP
				WHERE id = ? AND status NOT IN ('FRUSTRATED', 'CANCELLED') AND cancel_requested_at IS NULL
					AND NOT (status = 'PAUSED' AND checkpoint_data LIKE '%"dirty_kill"%')
				""",
				(task_id,),
			)
			completed = cursor.rowcount > 0
			if not completed:
				# A4 (auditoría 2026-10-28): el COMPLETED se negó (job cancelado o
				# frustrado) → NO se desbloquean los hijos. Un kill no puede
				# resucitar trabajo por la puerta del DAG; antes este UPDATE
				# corría igual y devolvía los hijos BLOCKED a PENDING.
				logger.info(f"[QUEUE] Task {task_id} completed after cancel; COMPLETED refused, children kept BLOCKED (A4).")
				return
			# DAG: Desbloquear dependencias (solo si el padre pasó de verdad a COMPLETED)
			cursor = conn.execute(
				"""
				UPDATE cognitive_tasks
				SET status = 'PENDING', updated_at = CURRENT_TIMESTAMP
				WHERE parent_task_id = ? AND status = 'BLOCKED'
				""",
				(task_id,),
			)
			unlocked_count = cursor.rowcount
			if unlocked_count > 0:
				logger.debug(f"[QUEUE-DAG] Task {task_id} completed. Unlocked {unlocked_count} child tasks.")

	def mark_degraded(self, task_id: str) -> None:
		"""Sella el job como DEGRADED: terminó y el resultado sirve, pero alguna
		hoja quedó degradada (`on_fail: warn`). Ver D-01 (1-dic).

		Terminal como COMPLETED: desbloquea hijos (el backup del nocturno debe
		correr aunque el chronicle degrade), se entrega y se purga con los demás
		terminales. La guarda monotónica es la misma que `mark_completed`: un
		kill/cancel gana la carrera y NO se resucita trabajo por el DAG.
		"""
		self._update_curiosity_rating(task_id, success=True)
		with self._get_connection() as conn:
			cursor = conn.execute(
				"""
				UPDATE cognitive_tasks
				SET status = 'DEGRADED', updated_at = CURRENT_TIMESTAMP
				WHERE id = ? AND status NOT IN ('FRUSTRATED', 'CANCELLED') AND cancel_requested_at IS NULL
					AND NOT (status = 'PAUSED' AND checkpoint_data LIKE '%"dirty_kill"%')
				""",
				(task_id,),
			)
			degraded = cursor.rowcount > 0
			if not degraded:
				logger.info(f"[QUEUE] Task {task_id} ended after cancel; DEGRADED refused, children kept BLOCKED (A4).")
				return
			cursor = conn.execute(
				"""
				UPDATE cognitive_tasks
				SET status = 'PENDING', updated_at = CURRENT_TIMESTAMP
				WHERE parent_task_id = ? AND status = 'BLOCKED'
				""",
				(task_id,),
			)
			if cursor.rowcount > 0:
				logger.debug(f"[QUEUE-DAG] Task {task_id} degraded. Unlocked {cursor.rowcount} child tasks.")

	def mark_failed(self, task_id: str, error_msg: str) -> None:
		"""
		Marca un fallo. Incrementa intentos.
		Si attempts > 3, activa el disyuntor y la etiqueta como FRUSTRATED.

		A4 — NO RESUCITA. Si el job lleva marca de cancelación o está detenido
		por el Operador (PAUSING/PAUSED/FRUSTRATED), el fallo del step en vuelo
		solo se anota en `error_log`: ni `attempts++` ni vuelta a PENDING. Ese
		`PENDING` era exactamente la resurrección: kill → PAUSED, excepción del
		step → mark_failed → cola → `pop_next_task` lo reclamaba de nuevo.
		"""
		with self._get_connection() as conn:
			row = conn.execute(
				"SELECT status, cancel_requested_at FROM cognitive_tasks WHERE id = ?",
				(task_id,),
			).fetchone()
			if row and (row["cancel_requested_at"] is not None or str(row["status"]) in ("PAUSING", "PAUSED", "FRUSTRATED", "CANCELLED")):
				conn.execute(
					"UPDATE cognitive_tasks SET error_log = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
					(error_msg, task_id),
				)
				logger.info(f"[QUEUE] Task {task_id} failed after cancel/pause; kept {row['status']} (A4: no resurrection).")
				return

		self._update_curiosity_rating(task_id, success=False)
		with self._get_connection() as conn:
			# Primero incrementamos intentos
			conn.execute(
				"""
				UPDATE cognitive_tasks
				SET attempts = attempts + 1,
					error_log = ?,
					updated_at = CURRENT_TIMESTAMP
				WHERE id = ?
				""",
				(error_msg, task_id),
			)

			# Comprobamos el disyuntor de frustración
			cursor = conn.execute("SELECT attempts FROM cognitive_tasks WHERE id = ?", (task_id,))
			row = cursor.fetchone()

			if row and row["attempts"] >= 3:
				conn.execute("UPDATE cognitive_tasks SET status = 'FRUSTRATED' WHERE id = ?", (task_id,))
				# Un padre FRUSTRATED no completará jamás: sus hijos BLOCKED se
				# cancelan en cascada (auditoría adversarial 2026-09-23).
				self._cancel_blocked_children(conn, task_id)
				logger.error(f"[QUEUE] Task {task_id} marked as FRUSTRATED (Circuit Breaker Activated).")
			else:
				conn.execute("UPDATE cognitive_tasks SET status = 'PENDING' WHERE id = ?", (task_id,))
				logger.warning(f"[QUEUE] Task {task_id} failed. Returned to PENDING queue.")

	# ── Job Manager (F1): operaciones de ResumableJobDriver ────────────────────

	def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
		"""Fila completa de una tarea (estado, checkpoint, progreso). Para `job status` y R3."""
		with self._get_connection() as conn:
			row = conn.execute("SELECT * FROM cognitive_tasks WHERE id = ?", (task_id,)).fetchone()
			if not row:
				return None
			task = dict(row)
		for key in ("payload", "checkpoint_data", "progress"):
			if task.get(key):
				try:
					task[key] = json.loads(task[key])
				except (json.JSONDecodeError, TypeError):
					pass
		return task

	def list_tasks(
		self,
		statuses: Optional[List[str]] = None,
		limit: int = 50,
		mission_id: Optional[str] = None,
		mission_prefix: Optional[str] = None,
		continuity_id: Optional[str] = None,
	) -> List[Dict[str, Any]]:
		"""Listado resumido para `red-pill job list` (activas por defecto, sin payload completo).

		`mission_id`: filtra por el grupo de aislamiento entre forges (solo jobs
		de esa misión). None = todas las misiones.
		`mission_prefix` (D22): filtra por prefijo del mission_id (LIKE) — usado
		por el delivery de Telegram (mission_id `telegram:...`). None = sin filtro.
		"""
		if statuses is None:
			statuses = ["PENDING", "PROCESSING", "PAUSING", "PAUSED", "BLOCKED", "FRUSTRATED", "DEGRADED", "REVIEW"]
		placeholders = ",".join(["?"] * len(statuses))
		query = f"""
			SELECT id, source, priority, status, attempts, progress, created_at, updated_at, mission_id,
				continuity_id, parent_mission_id, parent_task_id,
				json_extract(payload, '$.title') AS title,
				json_extract(checkpoint_data, '$.dirty_kill.reason') AS dirty_kill
			FROM cognitive_tasks
			WHERE status IN ({placeholders})
			"""
		params: List = list(statuses)
		if mission_id is not None:
			query += " AND mission_id = ?"
			params.append(mission_id)
		if mission_prefix is not None:
			query += " AND mission_id LIKE ? || '%'"
			params.append(mission_prefix)
		if continuity_id is not None:
			query += " AND continuity_id = ?"
			params.append(continuity_id)
		query += " ORDER BY status = 'PROCESSING' DESC, status = 'PAUSING' DESC, priority DESC, created_at ASC LIMIT ?"
		params.append(limit)

		with self._get_connection() as conn:
			rows = conn.execute(query, params).fetchall()
		tasks = []
		for row in rows:
			task = dict(row)
			if task.get("progress"):
				try:
					task["progress"] = json.loads(task["progress"])
				except (json.JSONDecodeError, TypeError):
					pass
			tasks.append(task)
		return tasks

	def job_health(self, sources: List[str], stuck_after_seconds: int = 1800) -> Dict[str, int]:
		"""Salud del carril mecánico (solo lectura, para el DaemonPlugin job_monitor):
		jobs PROCESSING sin latido reciente y jobs FRUSTRATED (disyuntor activado).

		`frustrated` cuenta SOLO el fallo que pide atención: un job descartado a
		propósito ya nace CANCELLED (2026-11-12) y no entra en el recuento; las
		filas LEGACY selladas `FRUSTRATED` con `error_log: cancelled by operator`
		siguen excluidas hasta que caduque su dead-letter — ver
		`OPERATOR_DISCARD_ERRORS`.

		El latido no es solo `updated_at`: esa columna se escribe en frontera de step
		y se congela durante horas en una etapa larga. Si el hijo publica progreso
		fino en su fichero de control y ese fichero está fresco, el job está vivo
		aunque la fila esté quieta. Sin esta comprobación, cualquier paso de más de
		`stuck_after_seconds` encendía `jobs_stuck` (falso positivo medido el
		2026-11-03: el ciclo nocturno pasó horas en un `annotate` de 1.500 mensajes).
		"""
		if not sources:
			return {"stuck": 0, "frustrated": 0, "degraded": 0}
		placeholders = ",".join(["?"] * len(sources))
		with self._get_connection() as conn:
			quiet = conn.execute(
				f"""
				SELECT id FROM cognitive_tasks
				WHERE status = 'PROCESSING' AND source IN ({placeholders})
					AND cancel_requested_at IS NULL
					AND updated_at < datetime('now', ?)
				""",
				(*sources, f"-{int(stuck_after_seconds)} seconds"),
			).fetchall()
			frustrated = conn.execute(
				f"SELECT COUNT(*) FROM cognitive_tasks WHERE status = 'FRUSTRATED' AND source IN ({placeholders}) AND {_DISCARD_SQL}",
				(*sources, *OPERATOR_DISCARD_ERRORS),
			).fetchone()[0]
			degraded_ids = _superseded_degraded_ids(conn, sources)
			degraded = sum(
				1
				for row in conn.execute(
					f"SELECT id FROM cognitive_tasks WHERE status = 'DEGRADED' AND source IN ({placeholders})",
					(*sources,),
				).fetchall()
				if row["id"] not in degraded_ids
			)
		from red_pill.core.progress import job_progress_age_s

		stuck = 0
		for row in quiet:
			age = job_progress_age_s(str(row["id"]))
			if age is not None and age < stuck_after_seconds:
				continue  # el hijo late por el fichero: la fila quieta no es un atasco
			stuck += 1
		return {"stuck": stuck, "frustrated": frustrated, "degraded": degraded}

	def frustrated_jobs(self, sources: List[str], limit: int = 10) -> List[Dict[str, Any]]:
		"""Atribución de los jobs FRUSTRATED (solo lectura, para el DaemonPlugin job_monitor).

		`job_health` da el recuento; esto da el QUIÉN: id, source y título (del payload)
		de cada job que sostiene el dolor, con su edad en horas. Sin esto, el dolor
		`jobs_frustrated` es un número anónimo (y, por escalado, un 10 fijo) que no dice
		al operador qué encolar de nuevo ni qué es basura de cola.

		Mismo filtro que `job_health`: el descarte deliberado del Operador no sostiene
		el dolor (si discrepasen, el mensaje citaría jobs que el recuento no cuenta).
		Hoy el descarte nace en CANCELLED; el filtro queda para las filas legacy.
		"""
		if not sources:
			return []
		placeholders = ",".join(["?"] * len(sources))
		with self._get_connection() as conn:
			rows = conn.execute(
				f"""
				SELECT id, source,
					json_extract(payload, '$.title') AS title,
					CAST((julianday('now') - julianday(updated_at)) * 24 AS INTEGER) AS age_hours
				FROM cognitive_tasks
				WHERE status = 'FRUSTRATED' AND source IN ({placeholders})
					AND {_DISCARD_SQL}
				ORDER BY updated_at DESC
				LIMIT ?
				""",
				(*sources, *OPERATOR_DISCARD_ERRORS, int(limit)),
			).fetchall()
		return [dict(row) for row in rows]

	def degraded_jobs(self, sources: List[str], limit: int = 10) -> List[Dict[str, Any]]:
		"""Atribución de los jobs DEGRADED (terminales con algo que mirar, D-01).

		Igual que `frustrated_jobs`: el recuento sin el QUIÉN no dice qué revisar.
		Mismo filtro de supersesión que `job_health` (RFC-JOBDAG-003): el número y
		la lista no pueden discrepar, o el mensaje citaría deudas ya pagadas.
		"""
		if not sources:
			return []
		placeholders = ",".join(["?"] * len(sources))
		with self._get_connection() as conn:
			rows = conn.execute(
				f"""
				SELECT t.id, t.source,
					json_extract(t.payload, '$.title') AS title,
					CAST((julianday('now') - julianday(t.updated_at)) * 24 AS INTEGER) AS age_hours
				FROM cognitive_tasks t
				WHERE t.status = 'DEGRADED' AND t.source IN ({placeholders})
				ORDER BY t.updated_at DESC
				""",
				(*sources,),
			).fetchall()
			superseded = _superseded_degraded_ids(conn, sources)
		return [dict(row) for row in rows if row["id"] not in superseded][: int(limit)]

	def purge_hygiene(
		self,
		completed_days: int = 7,
		frustrated_days: int = 14,
		stale_processing_hours: int = 24,
		completed_before: Optional[str] = None,
		frustrated_before: Optional[str] = None,
	) -> Dict[str, int]:
		"""Autolimpieza de la cola (invocada por el JanitorMinion nocturno):

		- borra DEGRADED **superseded** por un COMPLETED limpio posterior de la
		misma misión + source (mismo criterio que AD-178 para el dolor): la
		deuda ya está pagada y no hace falta esperar `completed_days`;
		- borra COMPLETED/DEGRADED con más de `completed_days` días;
		- borra FRUSTRATED con más de `frustrated_days` días (dead-letter caducado);
		- PROCESSING sin latido > `stale_processing_hours` = colgado → FRUSTRATED, visible en `job list` hasta que la purga lo retire. El carril mecánico nunca llega aquí (requeue_stale lo recupera a los 15 min); esto caza los huérfanos de los demás carriles (samantha, cognitivo).

		Nunca toca PENDING, PAUSED ni BLOCKED. Tampoco REVIEW (un frustrado
		reservado por el Operador: la purga no puede retirar lo que está en
		revisión) ni CANCELLED (el registro de una decisión, no basura de cola).
		Devuelve contadores por operación.
		"""
		with self._get_connection() as conn:
			superseded_ids = _superseded_degraded_ids(conn)
			superseded_degraded = 0
			if superseded_ids:
				placeholders = ",".join("?" * len(superseded_ids))
				superseded_degraded = conn.execute(
					f"DELETE FROM cognitive_tasks WHERE id IN ({placeholders})",
					tuple(sorted(superseded_ids)),
				).rowcount
			if completed_before is not None:
				completed = conn.execute(
					"DELETE FROM cognitive_tasks WHERE status IN ('COMPLETED', 'DEGRADED') AND updated_at < ?",
					(completed_before,),
				).rowcount
			else:
				completed = conn.execute(
					"DELETE FROM cognitive_tasks WHERE status IN ('COMPLETED', 'DEGRADED') AND updated_at < datetime('now', ?)",
					(f"-{int(completed_days)} days",),
				).rowcount
			if frustrated_before is not None:
				frustrated_ids = [
					r["id"]
					for r in conn.execute(
						"SELECT id FROM cognitive_tasks WHERE status = 'FRUSTRATED' AND updated_at < ?",
						(frustrated_before,),
					).fetchall()
				]
			else:
				frustrated_ids = [
					r["id"]
					for r in conn.execute(
						"SELECT id FROM cognitive_tasks WHERE status = 'FRUSTRATED' AND updated_at < datetime('now', ?)",
						(f"-{int(frustrated_days)} days",),
					).fetchall()
				]
			for _r in frustrated_ids:
				self._cancel_blocked_children(conn, _r)
			if frustrated_before is not None:
				frustrated = conn.execute(
					"DELETE FROM cognitive_tasks WHERE status = 'FRUSTRATED' AND updated_at < ?",
					(frustrated_before,),
				).rowcount
			else:
				frustrated = conn.execute(
					"DELETE FROM cognitive_tasks WHERE status = 'FRUSTRATED' AND updated_at < datetime('now', ?)",
					(f"-{int(frustrated_days)} days",),
				).rowcount
			stuck_rows = conn.execute(
				"SELECT id FROM cognitive_tasks WHERE status = 'PROCESSING' AND updated_at < datetime('now', ?)",
				(f"-{int(stale_processing_hours)} hours",),
			).fetchall()
			for _r in stuck_rows:
				conn.execute(
					"""
					UPDATE cognitive_tasks
					SET status = 'FRUSTRATED',
						error_log = COALESCE(error_log, '') || ' [queue_hygiene: colgado en PROCESSING > ' || ? || 'h]',
						updated_at = CURRENT_TIMESTAMP
					WHERE id = ?
					""",
					(int(stale_processing_hours), _r["id"]),
				)
				self._cancel_blocked_children(conn, _r["id"])
			stuck = len(stuck_rows)
		if completed or superseded_degraded or frustrated or stuck:
			logger.info(
				f"[QUEUE-HYGIENE] purged completed={completed} superseded_degraded={superseded_degraded} "
				f"frustrated={frustrated}, stuck→FRUSTRATED={stuck}"
			)
		return {
			"completed_purged": completed,
			"superseded_degraded_purged": superseded_degraded,
			"frustrated_purged": frustrated,
			"stuck_marked": stuck,
		}

	def purge_task(self, task_id: str, force: bool = False) -> bool:
		"""Retira una fila de la cola por orden del operador (`job purge`).

		Solo estados terminales — FRUSTRATED y COMPLETED —, más REVIEW y
		CANCELLED (ambos son actos explícitos del Operador: retirar la reserva
		o el registro de lo descartado); PAUSED únicamente con `force` (un
		pausado es trabajo reanudable, no basura). PENDING/PROCESSING jamás: un
		job vivo se pausa o se abate, nunca se borra debajo del runner.
		Complementa a purge_hygiene (temporal, nocturna): esto es la versión en
		caliente y dirigida.
		"""
		allowed = (
			("FRUSTRATED", "COMPLETED", "DEGRADED", "REVIEW", "CANCELLED", "PAUSED", "BLOCKED")
			if force
			else ("FRUSTRATED", "COMPLETED", "DEGRADED", "REVIEW", "CANCELLED")
		)
		placeholders = ",".join("?" for _ in allowed)
		with self._get_connection() as conn:
			# Auditoría adversarial (2026-09-23): borrar un padre PAUSED/BLOCKED con
			# `force` dejaría huérfanos BLOCKED eternos — cascada antes del DELETE
			# (idempotente para terminales: sus hijos ya no están BLOCKED).
			row = conn.execute(
				f"SELECT status FROM cognitive_tasks WHERE id = ? AND status IN ({placeholders})",
				(task_id, *allowed),
			).fetchone()
			if row is None:
				return False
			self._cancel_blocked_children(conn, task_id)
			cursor = conn.execute(
				f"DELETE FROM cognitive_tasks WHERE id = ? AND status IN ({placeholders})",
				(task_id, *allowed),
			)
			return cursor.rowcount > 0

	def purge_terminal(self) -> int:
		"""Barre TODAS las filas FRUSTRATED y COMPLETED de una vez.

		La versión inmediata de purge_hygiene, sin ventana temporal. No toca
		PENDING, PAUSED, BLOCKED ni PROCESSING. Devuelve filas retiradas.
		"""
		with self._get_connection() as conn:
			for _r in conn.execute("SELECT id FROM cognitive_tasks WHERE status = 'FRUSTRATED'").fetchall():
				self._cancel_blocked_children(conn, _r["id"])
			removed = conn.execute("DELETE FROM cognitive_tasks WHERE status IN ('FRUSTRATED', 'COMPLETED', 'DEGRADED')").rowcount
		if removed:
			logger.info(f"[QUEUE-PURGE] operator purge removed {removed} terminal job(s)")
		return removed

	def save_checkpoint(self, task_id: str, checkpoint: Dict[str, Any], progress: Optional[Dict[str, Any]] = None) -> None:
		"""Persiste el avance atómico tras un step().

		Incondicional sobre el id: el checkpoint es DATO, no estado — si el
		operador pausó a mitad de step, el avance de ese step debe conservarse.
		"""
		with self._get_connection() as conn:
			conn.execute(
				"""
				UPDATE cognitive_tasks
				SET checkpoint_data = ?, progress = ?, updated_at = CURRENT_TIMESTAMP
				WHERE id = ?
				""",
				(json.dumps(checkpoint), json.dumps(progress) if progress is not None else None, task_id),
			)

	def update_checkpoint(self, task_id: str, checkpoint: Dict[str, Any], progress: Optional[Dict[str, Any]] = None) -> bool:
		"""Escribe un checkpoint en un job (handoff de control transferible).

		El puente del handoff: cuando el main-loop toma el control de un
		dag_job, ejecuta N pasos inline y escribe aquí el nuevo checkpoint
		(`step_index` avanzado). El job debe estar PAUSED/PENDING — un job en
		vuelo (PROCESSING) no se toca: el runner persiste sus propios checkpoints
		tras cada step (R4). Devuelve True si se aplicó.
		"""
		with self._get_connection() as conn:
			row = conn.execute("SELECT status FROM cognitive_tasks WHERE id = ?", (task_id,)).fetchone()
			if not row:
				return False
			if row["status"] in ("PROCESSING", "PAUSING"):
				return False
			if progress is not None:
				conn.execute(
					"UPDATE cognitive_tasks SET checkpoint_data = ?, progress = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
					(json.dumps(checkpoint), json.dumps(progress), task_id),
				)
			else:
				# Handoff sin progress: preservar el existente (borrarlo a NULL
				# destruye step_seconds_ema y descalibra la cota del runner).
				conn.execute(
					"UPDATE cognitive_tasks SET checkpoint_data = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
					(json.dumps(checkpoint), task_id),
				)
			return True

	def mark_dirty_kill(self, task_id: str, marker: Dict[str, Any]) -> None:
		"""Sella el checkpoint como interrumpido en duro (kill del operador o timeout).

		No es un estado nuevo: el job sigue siendo reanudable con el mismo verbo,
		pero la marca viaja con él para que el driver valide el estado del
		satélite antes de relanzar (y para el análisis forense posterior). La
		limpia el propio driver al devolver checkpoint fresco tras un step bueno.
		"""
		with self._get_connection() as conn:
			row = conn.execute("SELECT checkpoint_data FROM cognitive_tasks WHERE id = ?", (task_id,)).fetchone()
			if not row:
				return
			try:
				checkpoint = json.loads(row["checkpoint_data"]) if row["checkpoint_data"] else {}
			except (json.JSONDecodeError, TypeError):
				checkpoint = {}
			checkpoint["dirty_kill"] = {**marker, "at": time.time()}
			conn.execute(
				"UPDATE cognitive_tasks SET checkpoint_data = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
				(json.dumps(checkpoint), task_id),
			)

	def set_checkpoint_key(self, task_id: str, key: str, value: Any) -> None:
		"""Read-modify-write de una clave del checkpoint (D22/D19).

		A diferencia de `update_checkpoint()` — que REEMPLAZA el JSON completo y
		destruiría `checkpoint_data.response` — este método añade/actualiza una
		sola clave preservando el resto. Patrón de `mark_dirty_kill()`. Lo usa el
		delivery de Telegram para sellar `telegram_delivered` sin tocar `response`.
		"""
		with self._get_connection() as conn:
			row = conn.execute("SELECT checkpoint_data FROM cognitive_tasks WHERE id = ?", (task_id,)).fetchone()
			if not row:
				return
			try:
				checkpoint = json.loads(row["checkpoint_data"]) if row["checkpoint_data"] else {}
			except (json.JSONDecodeError, TypeError):
				checkpoint = {}
			checkpoint[key] = value
			conn.execute(
				"UPDATE cognitive_tasks SET checkpoint_data = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
				(json.dumps(checkpoint), task_id),
			)

	def kill_task(self, task_id: str, discard: bool = False) -> bool:
		"""Compatibilidad: `True` si el kill se aplicó (ver `kill_task_ex`)."""
		return self.kill_task_ex(task_id, discard=discard)[0]

	def kill_task_ex(self, task_id: str, discard: bool = False) -> "tuple[bool, str]":
		"""Interrupción dura ATÓMICA: sella estado + dirty_kill y devuelve el previo.

		`BEGIN IMMEDIATE` cubre SELECT/UPDATE para que un PENDING→PROCESSING
		concurrente no devuelva un estado viejo (carrera H2). El UPDATE lleva
		guarda de estado para no resucitar un job que terminó entre medias.

		A4: toda cancelación sella además `cancel_requested_at` (marca monotónica)
		en la MISMA transacción. Esa marca es la que impide que el step en vuelo
		cierre el job como COMPLETED o lo devuelva a PENDING tras un fallo.

		`discard=True` sella **CANCELLED** (2026-11-12: antes FRUSTRATED). El
		FRUSTRATED del disyuntor significa «falló tres veces, míralo»; un descarte
		del Operador es lo contrario — «decidido, no lo mires» — y compartía estado
		con el fallo, así que el tablón mentía y hacía falta un filtro por TEXTO
		de `error_log` para que no doliera. Mismo cierre que `job discard`
		(`mark_cancelled`): un único estado terminal para toda decisión del
		Operador, y el rastro deja de caducar con la dead-letter.
		"""
		with self._get_connection() as conn:
			conn.execute("BEGIN IMMEDIATE")
			row = conn.execute("SELECT status, checkpoint_data FROM cognitive_tasks WHERE id = ?", (task_id,)).fetchone()
			if not row:
				conn.rollback()
				return False, ""
			current = str(row["status"])
			if current not in ("PENDING", "PROCESSING", "PAUSED", "PAUSING", "BLOCKED"):
				conn.rollback()
				return False, current
			# A4: sello monotónico antes de tocar el estado — la orden del
			# Operador queda grabada aunque el runner esté a mitad de step.
			cancel_ts = time.time()
			conn.execute(
				"UPDATE cognitive_tasks SET cancel_requested_at = ? WHERE id = ?",
				(cancel_ts, task_id),
			)
			if current != "BLOCKED":
				try:
					checkpoint = json.loads(row["checkpoint_data"]) if row["checkpoint_data"] else {}
				except (json.JSONDecodeError, TypeError):
					checkpoint = {}
				checkpoint["dirty_kill"] = {"reason": "operator", "at": time.time()}
				conn.execute(
					"UPDATE cognitive_tasks SET checkpoint_data=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
					(json.dumps(checkpoint), task_id),
				)
			status, error_log = ("CANCELLED", "cancelled by operator") if discard else ("PAUSED", None)
			cursor = conn.execute(
				"UPDATE cognitive_tasks SET status = ?, error_log = COALESCE(?, error_log), updated_at = CURRENT_TIMESTAMP "
				"WHERE id = ? AND status = ?",
				(status, error_log, task_id, current),
			)
			if not (cursor.rowcount > 0):
				conn.rollback()
				return False, current
			if discard:
				self._cancel_blocked_children(conn, task_id, status="CANCELLED")
			conn.commit()
			return True, current

	def _cancel_blocked_children(self, conn: Any, parent_id: str, status: str = "FRUSTRATED") -> int:
		"""Cancela en cascada los hijos BLOCKED de un job descartado (ninguno
		resucitará: el desbloqueo filtra status='BLOCKED').

		`status` es el estado final de los hijos: FRUSTRATED por defecto (purga de
		un padre terminal que falló) y CANCELLED cuando el padre fue descartado a
		propósito (`kill_task_ex(discard=True)`, `mark_cancelled`) — un hijo de un
		job cancelado no es un fallo que revisar.
		"""
		queue = [parent_id]
		cancelled = 0
		while queue:
			current = queue.pop()
			rows = conn.execute("SELECT id FROM cognitive_tasks WHERE parent_task_id = ? AND status = 'BLOCKED'", (current,)).fetchall()
			for r in rows:
				conn.execute(
					"UPDATE cognitive_tasks SET status = ?, error_log = 'parent cancelled', "
					"cancel_requested_at = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
					(status, time.time(), r["id"]),
				)
				cancelled += 1
				queue.append(r["id"])
		if cancelled:
			logger.info(f"[QUEUE-DAG] parent {parent_id[:8]} discarded → {cancelled} blocked child(ren) cancelled")
		return cancelled

	def pause_task(self, task_id: str) -> bool:
		"""Solicitud de pausa del operador.

		- PENDING → PAUSED (sin step en vuelo, pausa inmediata).
		- PROCESSING → PAUSING (step en vuelo; el runner pausará al alcanzar la frontera del step).
		Devuelve True si la pausa fue aplicada/solicitada, o False si no aplica.
		"""
		with self._get_connection() as conn:
			row = conn.execute("SELECT status FROM cognitive_tasks WHERE id = ?", (task_id,)).fetchone()
			if not row:
				return False
			current_status = row["status"]
			if current_status == "PENDING":
				conn.execute("UPDATE cognitive_tasks SET status = 'PAUSED', updated_at = CURRENT_TIMESTAMP WHERE id = ?", (task_id,))
				return True
			elif current_status == "PROCESSING":
				conn.execute("UPDATE cognitive_tasks SET status = 'PAUSING', updated_at = CURRENT_TIMESTAMP WHERE id = ?", (task_id,))
				return True
			return False

	def mark_paused(self, task_id: str) -> bool:
		"""Sella la pausa definitiva cuando el runner alcanza la frontera del step (PAUSING/PROCESSING → PAUSED)."""
		with self._get_connection() as conn:
			cursor = conn.execute(
				"UPDATE cognitive_tasks SET status = 'PAUSED', updated_at = CURRENT_TIMESTAMP WHERE id = ? AND status IN ('PAUSING', 'PROCESSING', 'PENDING')",
				(task_id,),
			)
			return cursor.rowcount > 0

	def mark_review(self, task_id: str, undo: bool = False) -> bool:
		"""Reserva un job FRUSTRATED para revisión humana (`job review`), o libera la reserva.

		REVIEW no es un estado de ejecución: el runner no lo mira (no es PENDING),
		la purga automática (`purge_hygiene` / `purge_terminal`) no lo toca y
		`job_health` deja de contarlo como dolor. Es un aparcamiento explícito
		del Operador para que un frustrado no caduque mientras decide qué hacer
		con él (reprocesar o descartar).

		Salidas: `job resume` (REVIEW → PENDING, se reprocesa) y `job discard`
		(REVIEW → CANCELLED, se cierra definitivamente). `undo` devuelve la
		fila a FRUSTRATED, de vuelta al pool de la purga.
		"""
		target, origin = ("FRUSTRATED", "REVIEW") if undo else ("REVIEW", "FRUSTRATED")
		with self._get_connection() as conn:
			cursor = conn.execute(
				"UPDATE cognitive_tasks SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND status = ?",
				(target, task_id, origin),
			)
			return cursor.rowcount > 0

	def mark_cancelled(self, task_id: str) -> bool:
		"""Cierra definitivamente un job revisado (`job discard`): REVIEW/FRUSTRATED → CANCELLED.

		CANCELLED es terminal y decidido: no se ejecuta, no cuenta como dolor y
		la purga automática no lo toca (el registro de la decisión se retira a
		mano con `job purge <id>`). Sus hijos BLOCKED se cancelan en cascada —
		un padre descartado no los va a desbloquear nunca.
		"""
		with self._get_connection() as conn:
			row = conn.execute("SELECT status FROM cognitive_tasks WHERE id = ?", (task_id,)).fetchone()
			if row is None or str(row["status"]) not in ("REVIEW", "FRUSTRATED"):
				return False
			self._cancel_blocked_children(conn, task_id, status="CANCELLED")
			cursor = conn.execute(
				"UPDATE cognitive_tasks SET status = 'CANCELLED', updated_at = CURRENT_TIMESTAMP WHERE id = ?",
				(task_id,),
			)
			return cursor.rowcount > 0

	def resume_task(self, task_id: str) -> bool:
		"""Reanuda o cancela la pausa de un job.

		- PAUSING → PROCESSING: cancela la solicitud de pausa en vuelo antes del fin del step.
		- PAUSED / FRUSTRATED / REVIEW / stuck PROCESSING (>900s) → PENDING: reanuda en el siguiente disparo del runner.
		(REVIEW es la salida "revisado, se reprocesa": vuelve a la cola con attempts a cero.)
		Devuelve True si se reanudó/canceló la pausa, o False si no aplica.
		"""
		with self._get_connection() as conn:
			row = conn.execute("SELECT status, updated_at FROM cognitive_tasks WHERE id = ?", (task_id,)).fetchone()
			if not row:
				return False
			current_status = row["status"]

			# Cancelación de pausa en caliente: el job está corriendo en PAUSING.
			# A4: reanudar es la ÚNICA puerta que limpia la marca de cancelación.
			if current_status == "PAUSING":
				conn.execute(
					"UPDATE cognitive_tasks SET status = 'PROCESSING', cancel_requested_at = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
					(task_id,),
				)
				return True

			# Reanudación desde estado detenido
			cursor = conn.execute(
				"""
				UPDATE cognitive_tasks SET status = 'PENDING', attempts = 0,
					cancel_requested_at = NULL, updated_at = CURRENT_TIMESTAMP
				WHERE id = ? AND (
					status IN ('PAUSED', 'FRUSTRATED', 'REVIEW')
					OR (status = 'PROCESSING' AND updated_at < datetime('now', '-900 seconds'))
				)
				""",
				(task_id,),
			)
			return cursor.rowcount > 0

	def skip_next_task(self, task_id: str) -> bool:
		"""Marca el siguiente elemento/step para saltar (operador, `job_skip`).

		Escribe `skip_next: true` en el checkpoint (read-modify-write, sin tocar el
		resto del avance) y, si el job estaba PAUSED/FRUSTRATED/REVIEW, lo devuelve a
		PENDING con attempts a cero para que el runner lo recoja. Un job en vuelo
		(PROCESSING/PAUSING) solo se marca: el runner relee `skip_next` en la
		frontera del step (R3) y el driver lo consume (avanza índice + `skipped`).
		"""
		with self._get_connection() as conn:
			row = conn.execute("SELECT status, checkpoint_data FROM cognitive_tasks WHERE id = ?", (task_id,)).fetchone()
			if not row:
				return False
			try:
				checkpoint = json.loads(row["checkpoint_data"]) if row["checkpoint_data"] else {}
			except (json.JSONDecodeError, TypeError):
				checkpoint = {}
			checkpoint["skip_next"] = True
			status = row["status"]
			if status in ("PAUSED", "FRUSTRATED", "REVIEW"):
				# A4: saltar es una orden explícita del Operador sobre un job
				# detenido → también es puerta legítima para limpiar la marca.
				conn.execute(
					"UPDATE cognitive_tasks SET checkpoint_data = ?, status = 'PENDING', attempts = 0, "
					"cancel_requested_at = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
					(json.dumps(checkpoint), task_id),
				)
			else:
				conn.execute(
					"UPDATE cognitive_tasks SET checkpoint_data = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
					(json.dumps(checkpoint), task_id),
				)
			return True

	def has_higher_priority_pending(self, sources: List[str], priority: int) -> bool:
		"""¿Espera un job PENDING de los carriles dados con prioridad ESTRICTAMENTE mayor?

		Alimenta la cesión en frontera de step del runner: la prioridad de la cola
		solo ordena pops, y un job de múltiples steps (un entrenamiento de días)
		monopolizaría el runner — el sueño de las 03:00 no puede esperar a que la
		escuela complete. Acotado a los sources de drivers: el carril cognitivo
		jamás desaloja a nadie.
		"""
		if not sources:
			return False
		placeholders = ",".join(["?"] * len(sources))
		with self._get_connection() as conn:
			row = conn.execute(
				f"SELECT 1 FROM cognitive_tasks WHERE status = 'PENDING' AND priority > ? AND source IN ({placeholders}) LIMIT 1",
				[priority, *sources],
			).fetchone()
		return row is not None

	def defer_task(self, task_id: str) -> bool:
		"""Deferral por entorno no disponible (VRAM/IDE/SIP): PROCESSING → PENDING
		SIN incrementar attempts (R1 — el disyuntor es para fallos reales del job).
		Condicional sobre PROCESSING: una pausa del operador a mitad de step gana (R3).
		A4: tampoco devuelve a la vida un job con marca de cancelación."""
		with self._get_connection() as conn:
			cursor = conn.execute(
				"UPDATE cognitive_tasks SET status = 'PENDING', updated_at = CURRENT_TIMESTAMP "
				"WHERE id = ? AND status = 'PROCESSING' AND cancel_requested_at IS NULL",
				(task_id,),
			)
			return cursor.rowcount > 0

	def requeue_stale(self, sources: List[str], older_than_seconds: int = 900) -> int:
		"""Recupera huérfanos PROCESSING de un crash del runner → PENDING con attempts+1.

		ACOTADA por source (R5): el carril cognitivo deja PROCESSING colgando a
		propósito (el agente reporta por MCP) y jamás debe resetearse desde aquí.
		"""
		if not sources:
			return 0
		placeholders = ",".join(["?"] * len(sources))
		with self._get_connection() as conn:
			cursor = conn.execute(
				f"""
				UPDATE cognitive_tasks
				SET status = 'PENDING', attempts = attempts + 1, updated_at = CURRENT_TIMESTAMP
				WHERE status = 'PROCESSING' AND source IN ({placeholders})
					AND cancel_requested_at IS NULL
					AND updated_at < datetime('now', ?)
				""",
				(*sources, f"-{int(older_than_seconds)} seconds"),
			)
			recovered = cursor.rowcount
		if recovered:
			logger.warning(f"[QUEUE] Recovered {recovered} stale PROCESSING job(s) from sources {sources}.")
		return recovered

	def recover_stale_processing(self, source: str, older_than_seconds: int = 900) -> int:
		"""Recupera huérfanos PROCESSING de un carril sin recovery propio.

		A diferencia de `requeue_stale` (carril mecánico, donde el driver gestiona
		el disyuntor), aquí el huérfano se trata como fallo real: `mark_failed`
		incrementa `attempts` y a los 3 lo sella FRUSTRATED. Pensado para el carril
		`samantha`, cuyo consumidor es un hilo daemon del pulse efímero — si el
		proceso muere a mitad de tarea, nada más la recuperaría hasta el barrido
		nocturno del janitor (>24h).

		Acotada por `source` (R5): jamás debe tocar carriles que dejan PROCESSING
		a propósito (p. ej. el cognitivo, que reporta por MCP).
		"""
		with self._get_connection() as conn:
			rows = conn.execute(
				"""
				SELECT id FROM cognitive_tasks
				WHERE status = 'PROCESSING' AND source = ?
					AND cancel_requested_at IS NULL
					AND updated_at < datetime('now', ?)
				""",
				(source, f"-{int(older_than_seconds)} seconds"),
			).fetchall()
		orphans = [row["id"] for row in rows]
		for task_id in orphans:
			self.mark_failed(task_id, "Orphan PROCESSING recovery (consumer died mid-task)")
		if orphans:
			logger.warning(f"[QUEUE] Recovered {len(orphans)} orphan PROCESSING task(s) from source '{source}'.")
		return len(orphans)
