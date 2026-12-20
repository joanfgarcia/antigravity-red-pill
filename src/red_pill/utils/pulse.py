import json
import os
import time
from contextvars import ContextVar, Token
from typing import Any, Dict

import red_pill.config as cfg
from red_pill.core.paths import get_state_dir

HEARTBEAT_FILE = str(get_state_dir() / "pulse.json")

# ContextVar para propagar el session_id actual a través del call stack.
# Se establece por petición desde la identidad del proxy (`IdentityMiddleware`):
# el backend MCP es stateless y cada tool call corre en su propia task, así que
# un valor fijado dentro de un handler no sobrevive al siguiente tool call.
_current_session_var: ContextVar[str | None] = ContextVar("redpill_current_session", default=None)


def set_current_session(session_id: str | None) -> Token[str | None]:
	"""Establece el session_id actual en el contexto y devuelve el token de reset."""
	return _current_session_var.set(session_id)


def reset_current_session(token: Token[str | None]) -> None:
	"""Restaura el session_id previo al final de la petición."""
	_current_session_var.reset(token)


def session_id_from_originator(originator: Any) -> str | None:
	"""Extrae el id nativo del cuerpo (`proveedor:id-nativo`) o None."""
	raw = str(originator or "").strip()
	if not raw or ":" not in raw:
		return None
	return raw.split(":", 1)[1].strip() or None


def get_current_session() -> str | None:
	"""Obtiene el session_id actual del contexto."""
	return _current_session_var.get()


def record_interaction(session_id: str | None = None) -> Dict[str, Any]:
	"""Records current interaction time and returns cadence stats."""
	now = time.time()
	# AD-201: un turno del agente es día activo del reloj `agent`.
	try:
		from red_pill.core.activity_clocks import record_day

		record_day("agent", now)
	except Exception:
		pass
	# `session_start`: desde cuándo va esta sesión. Se reinicia cuando el hueco
	# con el turno anterior es de AUSENCIA (no de una pausa dentro de la charla)
	# o cuando cambia el `session_id` del arnés (sesión nueva del mismo Bünker).
	data: Dict[str, Any] = {"last_interaction": now, "prev_interaction": 0.0, "session_start": now}
	prev_session_id: str | None = None

	if os.path.exists(HEARTBEAT_FILE):
		try:
			with open(HEARTBEAT_FILE, "r") as f:
				old_data = json.load(f)
				data["prev_interaction"] = old_data.get("last_interaction", 0.0)
				prev_session_id = old_data.get("session_id")
				prev_start = old_data.get("session_start") or old_data.get("last_interaction") or now
				gap = now - data["prev_interaction"] if data["prev_interaction"] else None
				nueva = gap is None or gap > cfg.CADENCE_ABSENCE_THRESHOLD
				# Sesión nueva del arnés: el session_id cambió (o no había uno
				# persistido aún), arrancar de cero — nunca heredar el ancla de otra.
				if session_id and session_id != prev_session_id:
					nueva = True
				data["session_start"] = now if nueva else prev_start
		except Exception:
			pass

	# Persistir el session_id de la sesión actual (se conserva el anterior si el
	# llamador no aporta uno — p.ej. un barrido que no conoce la sesión).
	data["session_id"] = session_id or prev_session_id

	# CQ-004: Atomic write — write to .tmp, then os.replace() (POSIX-atomic rename).
	# Prevents torn reads in concurrent session scenarios: readers always see
	# either the complete old file or the complete new file, never a partial write.
	_atomic_write_heartbeat(data)

	delta = now - data["prev_interaction"] if data["prev_interaction"] > 0 else 0

	status = "normal"
	if data["prev_interaction"] == 0:
		status = "initial"
	elif delta < cfg.CADENCE_BURST_THRESHOLD:
		status = "burst"
	elif delta > cfg.CADENCE_ABSENCE_THRESHOLD:
		status = "dormant"

	return {"status": status, "delta_seconds": delta, "delta_human": _human_time(delta)}


_DIAS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")


def _stamp(ts: float) -> str:
	"""Fecha local con offset y día de la semana: `2026-10-31 14:52 (sáb)`."""
	from datetime import datetime

	d = datetime.fromtimestamp(ts).astimezone()
	return f"{d.strftime('%Y-%m-%d %H:%M')} ({_DIAS[d.weekday()]})"


def time_line(now: float | None = None) -> str:
	"""Línea de tiempo para el handshake: qué hora es, cuánto hace del turno
	anterior y desde cuándo va la sesión.

	Pedido del Operador (2026-10-31): sin esto no puedo distinguir "ayer" de "hace
	dos turnos", y una memoria que confunde esas dos escalas miente sobre el
	tiempo. Se lee de `pulse.json` (lo escribe `record_interaction` en el pase de
	memoria); no escribe nada y nunca lanza.
	"""
	now = time.time() if now is None else now
	session_start = None
	prev = 0.0
	try:
		if os.path.exists(HEARTBEAT_FILE):
			with open(HEARTBEAT_FILE, "r") as f:
				data = json.load(f)
			prev = float(data.get("last_interaction") or 0.0)
			session_start = float(data.get("session_start") or 0.0) or None
	except Exception:
		pass

	partes = [f"- Ahora: {_stamp(now)}"]
	if prev > 0:
		delta = now - prev
		partes.append(f"turno anterior: hace {_human_time(delta)}")
	if session_start:
		partes.append(f"sesión desde {_stamp(session_start)} ({_human_time(now - session_start)})")
	return " · ".join(partes)


def _atomic_write_heartbeat(data: Dict[str, Any]) -> None:
	"""
	Writes heartbeat data atomically to HEARTBEAT_FILE.

	Pattern: write to <HEARTBEAT_FILE>.tmp → os.replace() → HEARTBEAT_FILE.
	os.replace() is guaranteed atomic on POSIX (same filesystem).
	"""
	heartbeat_dir = os.path.dirname(HEARTBEAT_FILE)
	os.makedirs(heartbeat_dir, exist_ok=True)

	tmp_path = HEARTBEAT_FILE + ".tmp"
	try:
		with open(tmp_path, "w") as f:
			json.dump(data, f)
			f.flush()
			os.fsync(f.fileno())  # Flush kernel buffers to disk before rename
		os.replace(tmp_path, HEARTBEAT_FILE)
	except Exception:
		# Best-effort cleanup of temp file on failure
		try:
			os.unlink(tmp_path)
		except OSError:
			pass
		raise


def _human_time(seconds: float) -> str:
	if seconds < 60:
		return f"{int(seconds)}s"
	if seconds < 3600:
		return f"{int(seconds // 60)}m"
	if seconds < 86400:
		return f"{int(seconds // 3600)}h"
	return f"{int(seconds // 86400)}d"
