"""Relojes de actividad para TTLs y retenciones (AD-201).

Una cosa temporal declara de quién depende su **edad** con una etiqueta
`clock`:

- `natural` (o `None`/vacío): reloj de calendario; avanza siempre, también con el equipo apagado. Deadlines externos, tokens, retención legal, timeouts.
- `operator`: días en que el Operador interactuó de verdad. Una ausencia no añade días: la memoria se acumula en vez de erosionarse.
- `agent`: días en que el agente trabajó (turno, despertar, job).
- `system`: días en que el sistema estuvo inicializado/arriba.

Los tres relojes de actividad persisten una lista monótona de medianoches
locales en `state/activity_clocks.json` (un único registrador). Los días
viejos que reaparezcan en un backfill se ignoran; la ausencia no cobra edad.
Si un reloj de actividad no tiene estado legible, los consumidores fallan
cerrados (`cutoff` → `None`): no se purga ni se decide nada por edad.

La etiqueta es configurable (`MEMORY_CLOCK` hoy para todo lo de memoria;
`operator` por defecto) y el helper sirve para cualquier política futura.
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional

logger = logging.getLogger(__name__)

NATURAL = "natural"
OPERATOR = "operator"
AGENT = "agent"
SYSTEM = "system"
ACTIVE_CLOCKS = (OPERATOR, AGENT, SYSTEM)
VALID_CLOCKS = (NATURAL, *ACTIVE_CLOCKS)

_ALIASES = {
	"": NATURAL,
	"none": NATURAL,
	"null": NATURAL,
	"calendar": NATURAL,
	"wall": NATURAL,
	"reloj": NATURAL,
}

_MAX_DAYS = 500
_STATE_FILE = "activity_clocks.json"
_LEGACY_OPERATOR_FILE = "olvido_active_days.json"

# Orígenes de sesión que NO son actividad del Operador (trabajo autónomo del
# agente, jobs, minions, sistema). Un origen ausente se considera del Operador
# (mismo criterio que `autonomous_cron`).
NON_OPERATOR_ORIGINS = frozenset({"awakening", "agent", "system", "job", "jobs", "minion", "minions", "subagent", "heartbeat", "cron"})


def normalize_clock(value: Any, *, strict: bool = False) -> str:
	"""Normaliza la etiqueta de reloj: vacío/None/`null` → `natural`.

	Con `strict=True` un valor desconocido lanza ValueError (config no debe
	degradar en silencio a calendario: un typo en `MEMORY_CLOCK` borraría
	memoria durante una ausencia). Sin strict, desconocido → natural.
	"""
	if value is None:
		return NATURAL
	raw = str(value).strip().lower()
	if raw in _ALIASES:
		return _ALIASES[raw]
	if raw in VALID_CLOCKS:
		return raw
	if strict:
		raise ValueError(f"reloj de actividad desconocido: {value!r} (usa {', '.join(VALID_CLOCKS)})")
	return NATURAL


def resolve_memory_clock(override: Any = None) -> str:
	"""Reloj de memoria: override explícito o `MEMORY_CLOCK` de la config."""
	if override is not None and str(override).strip() != "":
		return normalize_clock(override)
	try:
		import red_pill.config as cfg

		return normalize_clock(getattr(cfg, "MEMORY_CLOCK", OPERATOR))
	except Exception:
		return OPERATOR


def memory_clock_name() -> str:
	return resolve_memory_clock()


def resolve_buffer_clock(override: Any = None) -> str:
	"""Reloj de los buffers de interacción: override explícito o `BUFFER_CLOCK`."""
	if override is not None and str(override).strip() != "":
		return normalize_clock(override)
	try:
		import red_pill.config as cfg

		return normalize_clock(getattr(cfg, "BUFFER_CLOCK", AGENT))
	except Exception:
		return AGENT


def buffer_clock_name() -> str:
	return resolve_buffer_clock()


def resolve_session_mirror_clock(override: Any = None) -> str:
	"""Reloj del espejo canónico de turnos: override o `SESSION_MIRROR_CLOCK`."""
	if override is not None and str(override).strip() != "":
		return normalize_clock(override)
	try:
		import red_pill.config as cfg

		return normalize_clock(getattr(cfg, "SESSION_MIRROR_CLOCK", AGENT))
	except Exception:
		return AGENT


def resolve_situation_clock(override: Any = None) -> str:
	"""Reloj de los semáforos de situación: override o `SITUATION_CLOCK`."""
	if override is not None and str(override).strip() != "":
		return normalize_clock(override)
	try:
		import red_pill.config as cfg

		return normalize_clock(getattr(cfg, "SITUATION_CLOCK", SYSTEM))
	except Exception:
		return SYSTEM


def resolve_system_ops_clock(override: Any = None) -> str:
	"""Reloj de artefactos operativos generados por el sistema (`SYSTEM_OPS_CLOCK`)."""
	if override is not None and str(override).strip() != "":
		return normalize_clock(override)
	try:
		import red_pill.config as cfg

		return normalize_clock(getattr(cfg, "SYSTEM_OPS_CLOCK", SYSTEM))
	except Exception:
		return SYSTEM


def resolve_agent_ops_clock(override: Any = None) -> str:
	"""Reloj de artefactos operativos generados por el agente (`AGENT_OPS_CLOCK`)."""
	if override is not None and str(override).strip() != "":
		return normalize_clock(override)
	try:
		import red_pill.config as cfg

		return normalize_clock(getattr(cfg, "AGENT_OPS_CLOCK", AGENT))
	except Exception:
		return AGENT


def _state_path():
	from red_pill.core.paths import get_state_dir

	return get_state_dir() / _STATE_FILE


def _legacy_operator_path():
	from red_pill.core.paths import get_state_dir

	return get_state_dir() / _LEGACY_OPERATOR_FILE


def _day_start(ts: float) -> float:
	lt = time.localtime(ts)
	return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, lt.tm_wday, lt.tm_yday, lt.tm_isdst))


def _date_of(ts: float) -> str:
	return time.strftime("%Y-%m-%d", time.localtime(ts))


def _empty_entry() -> Dict[str, Any]:
	return {"epoch": 0, "days": [], "last_date": "", "started_epoch": 0}


def _empty_state() -> Dict[str, Any]:
	return {name: _empty_entry() for name in ACTIVE_CLOCKS}


def _normalize_entry(entry: Any) -> Dict[str, Any]:
	out = _empty_entry()
	if isinstance(entry, dict):
		days = sorted({float(d) for d in (entry.get("days") or []) if isinstance(d, (int, float)) and float(d) > 0})[-_MAX_DAYS:]
		out["days"] = days
		out["epoch"] = int(entry.get("epoch") or len(days))
		raw_started = entry.get("started_epoch")
		if isinstance(raw_started, (int, float)) and not isinstance(raw_started, bool):
			out["started_epoch"] = int(raw_started)
		else:
			out["started_epoch"] = min(int(out["epoch"]), len(days))
		out["last_date"] = str(entry.get("last_date") or (_date_of(days[-1]) if days else ""))
	return out


def _read_state_readonly() -> Optional[Dict[str, Any]]:
	path = _state_path()
	state = _empty_state()
	if path.exists():
		try:
			loaded = json.loads(path.read_text(encoding="utf-8"))
		except Exception as exc:
			logger.error(f"[CLOCKS] Estado ilegible ({path}): {exc} — fail-closed")
			return None
		if not isinstance(loaded, dict):
			logger.error(f"[CLOCKS] Estado corrupto ({path}) — fail-closed")
			return None
		for name in ACTIVE_CLOCKS:
			state[name] = _normalize_entry(loaded.get(name))
	# Migración única: el reloj del olvido (días de actividad desde
	# session_mirror) pasa a ser la historia inicial de `operator`.
	if not state[OPERATOR]["days"]:
		legacy = _legacy_operator_path()
		if legacy.exists():
			try:
				old = json.loads(legacy.read_text(encoding="utf-8"))
			except Exception as exc:
				logger.error(f"[CLOCKS] Reloj legacy ilegible ({legacy}): {exc} — fail-closed")
				return None
			if isinstance(old, dict):
				entry = _normalize_entry(old)
				if entry["days"]:
					state[OPERATOR] = entry
	return state


def _write_state(state: Dict[str, Any]) -> bool:
	path = _state_path()
	try:
		path.parent.mkdir(parents=True, exist_ok=True)
		fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".activity_clocks-", suffix=".json")
		with os.fdopen(fd, "w", encoding="utf-8") as fh:
			json.dump(state, fh, ensure_ascii=False)
			fh.flush()
			os.fsync(fh.fileno())
		os.replace(tmp, path)
		return True
	except Exception as exc:
		logger.error(f"[CLOCKS] No se pudo escribir el estado del reloj: {exc}")
		return False


@contextmanager
def _state_lock() -> Iterator[None]:
	"""Lock entre procesos para no perder el día en carreras cortas."""
	path = _state_path()
	lock_path = str(path) + ".lock"
	path.parent.mkdir(parents=True, exist_ok=True)
	fh = None
	try:
		fh = open(lock_path, "a+")
		try:
			import fcntl

			fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
		except Exception:
			pass
		yield
	finally:
		if fh is not None:
			try:
				import fcntl

				fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
			except Exception:
				pass
			fh.close()


def _merge_new_days(entry: Dict[str, Any], new_days: List[float], *, initial_epoch: int = 0) -> bool:
	"""Fusiona días nuevos (solo fechas > `last_date`) en la entrada. Devuelve si cambió."""
	today = _date_of(time.time())
	by_date: Dict[str, float] = {}
	for d in sorted(float(x) for x in new_days if isinstance(x, (int, float))):
		if d <= 0:
			continue
		day_date = _date_of(d)
		if day_date > today:
			continue
		if day_date not in by_date:
			by_date[day_date] = _day_start(d)
	last_date = str(entry.get("last_date") or "")
	existing = set(float(x) for x in (entry.get("days") or []))
	starts = {_day_start(d) for d in existing}
	added: List[float] = []
	for day_date in sorted(by_date):
		if last_date and day_date <= last_date:
			continue
		start = by_date[day_date]
		if start in starts:
			continue
		starts.add(start)
		added.append(start)
	if not added:
		return False
	all_days = sorted(starts)[-_MAX_DAYS:]
	entry["days"] = all_days
	entry["last_date"] = _date_of(max(added))
	entry["epoch"] = int(entry.get("epoch") or 0) + len(added)
	if not entry.get("started_epoch"):
		entry["started_epoch"] = int(entry.get("epoch") or 0)
	return True


def _seed_entry(entry: Dict[str, Any], days: List[float]) -> bool:
	"""Semilla inicial (sin estado previo): epoch = nº de días históricos."""
	starts = sorted({_day_start(float(d)) for d in days if isinstance(d, (int, float)) and float(d) > 0})[-_MAX_DAYS:]
	if not starts:
		return False
	entry["days"] = starts
	entry["epoch"] = len(starts)
	entry["started_epoch"] = len(starts)
	entry["last_date"] = _date_of(starts[-1])
	return True


def _is_operator_originator(originator: str, origins: Optional[Dict[str, Any]] = None) -> bool:
	raw = str(originator or "").strip()
	if not raw or ":" not in raw:
		return bool(raw)
	provider, native = raw.split(":", 1)
	info = ((origins or {}).get(provider) or {}).get(native) if isinstance(origins, dict) else None
	origin = info.get("origin") if isinstance(info, dict) else None
	if origin is None:
		return True  # no registrado: actividad de usuario/operador (mismo criterio que autonomous_cron)
	return str(origin) not in NON_OPERATOR_ORIGINS


def is_operator_activity(originator: Any) -> bool:
	"""¿El `provider:session_id` pertenece a actividad del Operador (no autónoma)?"""
	from red_pill.core.origins import read_origins

	return _is_operator_originator(str(originator or ""), read_origins())


def _mirror_days(clock: str, after_date: Optional[str] = None) -> Optional[List[float]]:
	"""Días observados en `session_mirror` para el reloj indicado."""
	import sqlite3

	from red_pill.core.origins import read_origins
	from red_pill.core.paths import get_session_db

	sql = "SELECT DISTINCT date(ts,'unixepoch','localtime') AS d, originator, role FROM session_mirror WHERE ts > 0"
	args: tuple = ()
	if after_date:
		sql += " AND date(ts,'unixepoch','localtime') > ?"
		args = (after_date,)
	try:
		with sqlite3.connect(str(get_session_db())) as conn:
			rows = conn.execute(sql, args).fetchall()
	except sqlite3.OperationalError as exc:
		if "no such table" in str(exc):
			# Base recién creada/sin espejo: no hay días observados (conservador).
			return []
		logger.warning(f"[CLOCKS] session_mirror ilegible para {clock}: {exc}")
		return None
	except Exception as exc:
		logger.warning(f"[CLOCKS] session_mirror ilegible para {clock}: {exc}")
		return None
	origins = read_origins() if clock == OPERATOR else {}
	by_day: Dict[str, float] = {}
	for day, originator, role in rows:
		if not day:
			continue
		if clock == OPERATOR:
			# Día del Operador = día con mensaje de usuario en una sesión que no
			# sea de origen autónomo/sistema.
			if str(role or "") != "user":
				continue
			if not _is_operator_originator(str(originator or ""), origins):
				continue
		if day not in by_day:
			try:
				by_day[str(day)] = time.mktime(time.strptime(str(day), "%Y-%m-%d"))
			except Exception:
				continue
	return [by_day[d] for d in sorted(by_day)]


def _load_for_write() -> Optional[Dict[str, Any]]:
	return _read_state_readonly()


def _natural_snapshot(now: float) -> Dict[str, Any]:
	"""Snapshot sintético del reloj natural (últimos 500 días de calendario)."""
	today = _day_start(now)
	days = []
	for i in range(_MAX_DAYS - 1, -1, -1):
		days.append(_day_start(today - i * 86400.0))
	epoch = int(now // 86400)
	return {
		"clock": NATURAL,
		"epoch": epoch,
		"days": days,
		"last_date": _date_of(now),
		"started_epoch": max(0, epoch - len(days)),
	}


def _snapshot(name: str, entry: Dict[str, Any], now: float) -> Dict[str, Any]:
	if name == NATURAL:
		return _natural_snapshot(now)
	out = dict(entry)
	out["clock"] = name
	if not out.get("days") and name == OPERATOR:
		pass
	return out


def read_clock(clock: Any, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
	"""Lectura PURA del reloj (no escribe ni avanza desde fuentes).

	`natural` devuelve un snapshot sintético; los relojes de actividad
	devuelven su estado persistido o `None` si es ilegible.
	"""
	name = normalize_clock(clock)
	now = time.time() if now is None else now
	if name == NATURAL:
		return _natural_snapshot(now)
	state = _read_state_readonly()
	if state is None:
		return None
	return _snapshot(name, state[name], now)


def refresh_clock(clock: Any, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
	"""Avanza el reloj desde sus fuentes (session_mirror) y persiste atómico."""
	name = normalize_clock(clock)
	now = time.time() if now is None else now
	if name == NATURAL:
		return _natural_snapshot(now)
	try:
		with _state_lock():
			state = _load_for_write()
			if state is None:
				return None
			entry = state[name]
			changed = False
			if name in (OPERATOR, AGENT):
				if not entry.get("days"):
					seed = _mirror_days(name)
					if seed is None:
						return None
					changed = _seed_entry(entry, seed) or changed
				else:
					new = _mirror_days(name, entry.get("last_date") or None)
					if new is None:
						return None
					changed = _merge_new_days(entry, new) or changed
			if changed and not _write_state(state):
				return None
			return _snapshot(name, entry, now)
	except Exception as exc:
		logger.warning(f"[CLOCKS] refresh {name} falló: {exc}")
		return None


def record_day(clock: Any, ts: Optional[float] = None) -> bool:
	"""Registra que el dueño del reloj estuvo activo en el día de `ts`."""
	name = normalize_clock(clock)
	if name == NATURAL:
		return True
	ts = time.time() if ts is None else ts
	try:
		with _state_lock():
			state = _load_for_write()
			if state is None:
				return False
			entry = state[name]
			changed = False
			# El primer día del agente siembra su histórico desde `session_mirror`
			# para no nacer sin pasado (si no hubiera filas, empieza vacío).
			if name == AGENT and not entry.get("days"):
				seed = _mirror_days(AGENT)
				if seed:
					changed = _seed_entry(entry, seed)
			changed = _merge_new_days(entry, [ts]) or changed
			if not changed:
				return True
			return _write_state(state)
	except Exception as exc:
		logger.warning(f"[CLOCKS] record_day {name} falló: {exc}")
		return False


def cutoff_from_snapshot(snapshot: Optional[Dict[str, Any]], units_days: float, now: Optional[float] = None) -> Optional[float]:
	"""Timestamp de corte para una edad de `units_days` en el reloj dado.

	- natural: `now - units_days*86400` (tiempo exacto).
	- actividad: exige `ceil(units_days)` días activos y devuelve el inicio del día
		activo número N desde el final (`days[-N]`); un punto con `ts < corte` tiene
		al menos N días activos encima. Si el reloj no es legible o no hay días
		suficientes, devuelve `None` (fail-closed).
	"""
	now = time.time() if now is None else now
	if not snapshot or not isinstance(snapshot, dict):
		return None
	name = normalize_clock(snapshot.get("clock"))
	if units_days <= 0:
		return now if name == NATURAL else None
	if name == NATURAL:
		return now - float(units_days) * 86400.0
	required = max(1, int(math.ceil(float(units_days))))
	days = list(snapshot.get("days") or [])
	if len(days) < required:
		return None
	return float(days[-required])


def cutoff_for(clock: Any, units_days: float, now: Optional[float] = None) -> Optional[float]:
	"""Corte para una etiqueta: natural directo; actividad lee estado persistido."""
	now = time.time() if now is None else now
	name = normalize_clock(clock)
	if name == NATURAL:
		return now - float(units_days) * 86400.0 if units_days > 0 else now
	snapshot = read_clock(name, now)
	return cutoff_from_snapshot(snapshot, units_days, now)


def memory_cutoff(units_days: float, now: Optional[float] = None, override: Any = None) -> Optional[float]:
	"""Corte para una retención de memoria según `MEMORY_CLOCK` (parametrizable)."""
	return cutoff_for(resolve_memory_clock(override), units_days, now)


def buffer_cutoff(units_days: float, now: Optional[float] = None, override: Any = None) -> Optional[float]:
	"""Corte para un buffer de interacción según `BUFFER_CLOCK` (parametrizable)."""
	return cutoff_for(resolve_buffer_clock(override), units_days, now)


def status(now: Optional[float] = None) -> Dict[str, Any]:
	"""Resumen legible de los relojes (día más reciente y días conocidos)."""
	now = time.time() if now is None else now
	state = _read_state_readonly() or {}
	out: Dict[str, Any] = {
		"memory_clock": resolve_memory_clock(),
		"buffer_clock": resolve_buffer_clock(),
		"session_mirror_clock": resolve_session_mirror_clock(),
		"situation_clock": resolve_situation_clock(),
		"system_ops_clock": resolve_system_ops_clock(),
		"agent_ops_clock": resolve_agent_ops_clock(),
		"clocks": {},
	}
	for name in ACTIVE_CLOCKS:
		entry = state.get(name) or _empty_entry()
		days = list(entry.get("days") or [])
		out["clocks"][name] = {
			"days_known": len(days),
			"epoch": int(entry.get("epoch") or 0),
			"last_date": entry.get("last_date") or "",
			"last_day_epoch": days[-1] if days else None,
		}
	return out
