"""Métricas locales de inferencia `task → model_id` (RFC-INFER-001 F1, D-08).

Red-pill registra localmente cada llamada resuelta por tarea: `task`,
`model_id`, latencia y error (si lo hubo). El router registra por su lado por
`model_id`; nunca recibe nombres de tarea (D-06). Estas métricas permiten
decidir qué perfiles sin tráfico se retiran sin reabrir el contrato.

Persistencia best-effort en JSON agregado (contadores por `task|model_id`), en
`$XDG_DATA_HOME/red-pill/inference_metrics.json` (override por
`REDPILL_INFERENCE_METRICS_FILE`) o en el path explícito de tests. Un fallo de
disco nunca rompe una llamada de inferencia.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_DATA: dict[str, dict[str, Any]] = {}
_LOADED_PATH: str | None = None
_MISSING = object()


def _path() -> Path:
	override = os.getenv("REDPILL_INFERENCE_METRICS_FILE", "").strip()
	if override:
		return Path(override)
	from red_pill.core.paths import get_data_dir

	return get_data_dir() / "inference_metrics.json"


def _ensure_loaded(path: Path) -> None:
	global _LOADED_PATH
	key = str(path)
	if _LOADED_PATH == key:
		return
	_LOADED_PATH = key
	_DATA.clear()
	try:
		raw = json.loads(path.read_text(encoding="utf-8"))
	except (OSError, ValueError):
		return
	rows = raw.get("tasks") if isinstance(raw, dict) else None
	if not isinstance(rows, dict):
		return
	for k, row in rows.items():
		if not isinstance(row, dict):
			continue
		_DATA[str(k)] = {
			"task": str(row.get("task") or ""),
			"model_id": str(row.get("model_id") or ""),
			"calls": int(row.get("calls") or 0),
			"errors": int(row.get("errors") or 0),
			"total_latency_ms": float(row.get("total_latency_ms") or 0.0),
			"last_latency_ms": row.get("last_latency_ms"),
			"last_error": row.get("last_error"),
			"last_ts": row.get("last_ts"),
		}


def _persist(path: Path) -> None:
	try:
		path.parent.mkdir(parents=True, exist_ok=True)
		payload = {"schema": "redpill-inference-metrics/v1", "tasks": _DATA}
		raw = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
		fd, tmp = tempfile.mkstemp(prefix=".inference_metrics.", dir=str(path.parent))
		try:
			with os.fdopen(fd, "w", encoding="utf-8") as fh:
				fh.write(raw)
			os.replace(tmp, path)
		except Exception:
			try:
				os.unlink(tmp)
			except OSError:
				pass
			raise
	except OSError as exc:
		logger.debug("no se pudieron persistir métricas de inferencia: %s", exc)


def record_call(
	task: str,
	model_id: str,
	latency_ms: float,
	*,
	error: str | None = None,
) -> dict[str, Any]:
	"""Registra una llamada resuelta (`task` local, `model_id` enviado al router)."""
	task_id = str(task or "")
	model = str(model_id or "")
	key = f"{task_id}|{model}"
	lat = max(0.0, float(latency_ms))
	now = time.time()
	with _LOCK:
		path = _path()
		_ensure_loaded(path)
		row = _DATA.get(key)
		if row is None:
			row = {
				"task": task_id,
				"model_id": model,
				"calls": 0,
				"errors": 0,
				"total_latency_ms": 0.0,
				"last_latency_ms": None,
				"last_error": None,
				"last_ts": None,
			}
			_DATA[key] = row
		row["calls"] += 1
		if error:
			row["errors"] += 1
			row["last_error"] = str(error)[:160]
		row["total_latency_ms"] = round(float(row["total_latency_ms"]) + lat, 3)
		row["last_latency_ms"] = round(lat, 3)
		row["last_ts"] = now
		_persist(path)
		return dict(row)


def snapshot(*, path: str | Path | None = None) -> dict[str, dict[str, Any]]:
	"""Copia de los contadores agregados (`task|model_id` → métricas)."""
	target = Path(path) if path is not None else _path()
	with _LOCK:
		_ensure_loaded(target)
		return {k: dict(v) for k, v in sorted(_DATA.items())}


def reset(path: str | Path | None = None) -> None:
	"""Limpia los contadores en memoria (y el fichero si se indica path)."""
	global _LOADED_PATH
	with _LOCK:
		_DATA.clear()
		_LOADED_PATH = str(path) if path is not None else None
		if path is not None:
			try:
				Path(path).unlink()
			except OSError:
				pass
