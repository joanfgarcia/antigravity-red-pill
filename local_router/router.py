#!/usr/bin/env python3
"""Router local de modelos (RFC-INFER-001 F2; sucesor de S-06).

Un endpoint OpenAI-compatible estable (127.0.0.1:8780 por defecto) delante de
las unidades systemd de PolyStrata. El cliente elige modelo por `model`; el
router garantiza que esté cargado antes de generar.

Contrato: `Aleth_Core/planner/design/strata_polystrata/S-06_CONTRATO_ROUTER.md`.

Decisiones del PoC (no del diseño final):
- Solo `/v1/chat/completions` (stream y no stream) y `/v1/models`.
- Un modelo a la vez en la GPU; nunca se expropia una generación en curso.
- El router llama a `systemctl --user`; cuando exista el runtime en
	`redpill-llm`, delegará en él (S-06 §12).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from local_router.catalog import build_local_catalog
from local_router.kv_freeze import (
	MANIFEST_SCHEMA,
	FreezeError,
	FreezeRefused,
	PolyStrataHibernateAdapter,
	clean_session_id,
	conversation_prefix_hash,
	decrypt_file,
	discard_frozen,
	encrypt_file,
	manifest_summary,
	manifest_timestamp,
	normalize_priority,
	priority_rank,
	prune_freeze_dir,
	read_manifest,
	resolve_freeze_key,
	session_key_from_manifest,
	utc_now_iso,
	verify_manifest,
	write_manifest,
)
from local_router.kv_freeze import (
	session_ref as kv_session_ref,
)
from local_router.paths import default_runtime_socket, get_config_dir, get_data_dir

LOG = logging.getLogger("redpill.local_router")
DEFAULT_CONFIG = get_config_dir() / "local_router.json"


# ── errores con sobre OpenAI ────────────────────────────────────────────────


class RouterError(Exception):
	status = 500
	code = "internal_error"
	type = "server_error"
	headers: dict[str, str] | None = None

	def __init__(self, message: str, *, headers: dict[str, str] | None = None):
		super().__init__(message)
		self.message = message
		if headers:
			self.headers = headers


class InvalidRequest(RouterError):
	status = 400
	code = "invalid_request"
	type = "invalid_request_error"


class UnknownModel(RouterError):
	status = 400
	code = "unknown_model"
	type = "invalid_request_error"


class ModelBusy(RouterError):
	status = 409
	code = "model_busy"
	type = "server_error"

	def __init__(self, message: str):
		super().__init__(message, headers={"Retry-After": "5", "X-RedPill-State": "paused"})


class BackendUnavailable(RouterError):
	status = 502
	code = "backend_unavailable"
	type = "server_error"


class LoadTimeout(RouterError):
	status = 504
	code = "load_timeout"
	type = "server_error"


class LeaseHeld(RouterError):
	status = 409
	code = "lease_held"
	type = "server_error"

	def __init__(self, message: str):
		super().__init__(message, headers={"Retry-After": "5", "X-RedPill-State": "paused"})


class LeaseInvalid(RouterError):
	status = 409
	code = "lease_invalid"
	type = "server_error"


class RestoreFailed(RouterError):
	status = 502
	code = "restore_failed"
	type = "server_error"


class SessionRefused(RouterError):
	status = 503
	code = "session_refused"
	type = "server_error"


class PlacementUnavailable(RouterError):
	status = 503
	code = "placement_unavailable"
	type = "server_error"


class SessionNotFound(RouterError):
	status = 404
	code = "session_not_found"
	type = "invalid_request_error"


class ClassifyTimeout(RouterError):
	status = 504
	code = "classify_timeout"
	type = "server_error"


def error_response(exc: RouterError) -> JSONResponse:
	return JSONResponse(
		{"error": {"message": exc.message, "type": exc.type, "code": exc.code}},
		status_code=exc.status,
		headers=exc.headers,
	)


# ── configuración ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ModelSpec:
	id: str
	unit: str
	port: int
	context: int
	display_name: str = ""
	# Nombre que el servidor publica en /v1/models. Los flavors de un mismo
	# modelo comparten `model_name` (el id base); el `id` del flavor es el que
	# elige el cliente.
	model_name: str = ""
	# Ficha para el plugin del IDE (capacidades, effort, licencia, roles...).
	# El router no la interpreta: la publica tal cual en /v1/models.
	card: dict[str, Any] = field(default_factory=dict)
	# Campos que el router añade al body si el cliente no los trae. Sirve para
	# variantes por petición (p. ej. `reasoning_budget_tokens`) sin duplicar
	# unidad, puerto ni KV: varios ids pueden compartir `unit` y `port`.
	inject: dict[str, Any] = field(default_factory=dict)
	# Motor real detrás de la unidad: el adaptador de freeze solo soporta
	# `strata-poly` en F1; otro motor degrada a replay (D-04).
	engine: str = "strata-poly"
	# Dispositivos donde el mismo modelo puede correr (D-08): p. ej. ("gpu",)
	# o ("gpu", "cpu"). El router decide placement y nunca cambia de modelo.
	devices: tuple[str, ...] = ("gpu",)

	@property
	def v1(self) -> str:
		return f"http://127.0.0.1:{self.port}/v1"


@dataclass(frozen=True)
class ClassifierSpec:
	"""Adaptador de capacidad `classify` (D-09)."""

	id: str
	adapter: str = "laya"
	unit: str = ""
	socket: str = ""
	timeout_ms: int = 5000
	model_name: str = ""


class ClassifyAdapterError(RuntimeError):
	"""Fallo del adaptador de clasificación (señalado como 502)."""


class ClassifyTimeoutError(RuntimeError):
	"""Timeout del adaptador de clasificación (señalado como 504)."""


def default_laya_socket() -> str:
	env = os.getenv("LAYA_TAG_SOCK")
	if env:
		return env
	base = os.getenv("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
	return str(Path(base) / "red-pill" / "laya_tag.sock")


class ClassifierAdapter:
	"""Interfaz mínima de un adaptador de clasificación sustituible."""

	name = "base"

	async def ready(self, spec: ClassifierSpec, timeout_s: float) -> bool:
		return True

	async def classify(
		self,
		spec: ClassifierSpec,
		value: Any,
		labels: list[str] | None,
		schema: dict[str, Any] | None,
		timeout_s: float,
	) -> dict[str, Any]:
		raise NotImplementedError


class LayaClassifierAdapter(ClassifierAdapter):
	"""Adaptador CPU de Laya detrás de `POST /v1/classify` (sidecar UDS NDJSON)."""

	name = "laya"

	async def _request(self, spec: ClassifierSpec, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
		path = spec.socket or default_laya_socket()
		budget = max(0.01, float(timeout_s))
		try:
			reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(path), timeout=budget)
		except asyncio.TimeoutError:
			raise ClassifyTimeoutError("socket connect timeout") from None
		except OSError as exc:
			raise ClassifyAdapterError(f"sidecar-down: {exc}") from None
		try:
			writer.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
			await asyncio.wait_for(writer.drain(), timeout=budget)
			line = await asyncio.wait_for(reader.readline(), timeout=budget)
		except asyncio.TimeoutError:
			raise ClassifyTimeoutError("sidecar response timeout") from None
		except OSError as exc:
			raise ClassifyAdapterError(f"sidecar-down: {exc}") from None
		finally:
			try:
				writer.close()
				with contextlib.suppress(Exception):
					await writer.wait_closed()
			except Exception:  # noqa: BLE001
				pass
		if not line.strip():
			raise ClassifyAdapterError("empty-response")
		try:
			resp = json.loads(line.decode("utf-8"))
		except Exception as exc:  # noqa: BLE001
			raise ClassifyAdapterError(f"bad-response: {type(exc).__name__}") from None
		if not isinstance(resp, dict):
			raise ClassifyAdapterError("bad-response: no es objeto")
		return resp

	async def ready(self, spec: ClassifierSpec, timeout_s: float) -> bool:
		try:
			resp = await self._request(spec, {"id": "probe", "ping": True}, timeout_s)
		except Exception:  # noqa: BLE001
			return False
		return bool(resp.get("ok"))

	@staticmethod
	def _map_one(resp: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
		if not resp.get("ok"):
			raise ClassifyAdapterError(str(resp.get("error") or "sidecar-error")[:200])
		emo = resp.get("emotion") if isinstance(resp.get("emotion"), dict) else {}
		thm = resp.get("theme") if isinstance(resp.get("theme"), dict) else {}
		emo_label = str(emo.get("label") or "?")
		thm_label = str(thm.get("label") or "?")
		try:
			emo_conf = float(emo.get("confidence") or 0.0)
		except (TypeError, ValueError):
			emo_conf = 0.0
		try:
			thm_conf = float(thm.get("confidence") or 0.0)
		except (TypeError, ValueError):
			thm_conf = 0.0
		result = {
			"emotion": {"label": emo_label, "confidence": round(emo_conf, 3)},
			"theme": {"label": thm_label, "confidence": round(thm_conf, 3)},
			"confidence": resp.get("confidence"),
			"low_confidence": bool(resp.get("low_confidence")),
		}
		labels_out = [
			{"label": f"emotion:{emo_label}", "score": round(emo_conf, 3)},
			{"label": f"theme:{thm_label}", "score": round(thm_conf, 3)},
		]
		return result, labels_out

	async def classify(
		self,
		spec: ClassifierSpec,
		value: Any,
		labels: list[str] | None,
		schema: dict[str, Any] | None,
		timeout_s: float,
	) -> dict[str, Any]:
		items = value if isinstance(value, list) else [value]
		results: list[dict[str, Any]] = []
		label_sets: list[list[dict[str, Any]]] = []
		lat_s: list[Any] = []
		for item in items:
			resp = await self._request(spec, {"id": "classify", "text": str(item)}, timeout_s)
			result, labels_out = self._map_one(resp)
			results.append(result)
			label_sets.append(labels_out)
			lat_s.append(resp.get("lat_s"))
		payload: dict[str, Any] = {
			"result": results if isinstance(value, list) else results[0],
			"labels": label_sets if isinstance(value, list) else label_sets[0],
			"metadata": {"adapter": "laya", "engine": "laya-multilingual", "lat_s": lat_s if isinstance(value, list) else lat_s[0]},
		}
		if labels is not None:
			payload["metadata"]["requested_labels"] = list(labels)
		if schema is not None:
			payload["metadata"]["requested_schema"] = True
		return payload


@dataclass(frozen=True)
class RouterConfig:
	host: str
	port: int
	default_model: str
	idle_timeout_s: float
	load_timeout_s: float
	models: dict[str, ModelSpec]
	lease_ttl_s: float = 60.0
	config_path: str = ""
	freeze_enabled: bool = False
	freeze_dir: str = ""
	freeze_min_free_disk_mib: float = 4096.0
	freeze_max_disk_mib: float = 20480.0
	freeze_ttl_hours: float = 24.0
	freeze_encryption: bool = True
	freeze_key_file: str = ""
	freeze_multi_session: bool = True
	freeze_save_on_turn: bool = False
	freeze_queue_timeout_s: float = 0.0
	classifiers: dict[str, ClassifierSpec] = field(default_factory=dict)
	# Socket UDS del router (D-05). Vacío = solo TCP (tests/hermético).
	socket: str = ""


def load_config(path: Path) -> RouterConfig:
	raw = json.loads(path.read_text(encoding="utf-8"))
	if not isinstance(raw, dict):
		raise SystemExit(f"{path}: la raíz debe ser un objeto JSON")

	listen = raw.get("listen") or {}
	host = str(listen.get("host") or "127.0.0.1")
	port = int(listen.get("port") or 8780)

	models_raw = raw.get("models") or {}
	if not isinstance(models_raw, dict) or not models_raw:
		raise SystemExit(f"{path}: faltan modelos en `models`")

	models: dict[str, ModelSpec] = {}
	ports: dict[int, str] = {}
	for mid, item in models_raw.items():
		if not isinstance(item, dict):
			raise SystemExit(f"{path}: modelo {mid} inválido")
		unit = str(item.get("unit") or "")
		mport = int(item.get("port") or 0)
		context = int(item.get("context") or item.get("context_length") or 0)
		if not unit or not mport or not context:
			raise SystemExit(f"{path}: modelo {mid} necesita unit, port y context")
		if mport in ports and ports[mport] != unit:
			raise SystemExit(
				f"{path}: puerto {mport} repetido por unidades distintas "
				f"({ports[mport]} y {unit})"
			)
		ports[mport] = unit
		card = item.get("card") or {}
		if not isinstance(card, dict):
			raise SystemExit(f"{path}: modelo {mid}: `card` debe ser un objeto")
		inject = item.get("inject") or {}
		if not isinstance(inject, dict):
			raise SystemExit(f"{path}: modelo {mid}: `inject` debe ser un objeto")
		raw_devices = item.get("devices")
		if raw_devices is None:
			devices = ("gpu",)
		elif isinstance(raw_devices, list) and raw_devices and all(d in ("gpu", "cpu") for d in raw_devices):
			devices = tuple(dict.fromkeys(str(d) for d in raw_devices))
		else:
			raise SystemExit(f"{path}: modelo {mid}: `devices` debe ser lista no vacía de gpu|cpu")
		models[mid] = ModelSpec(
			id=mid,
			unit=unit,
			port=mport,
			context=context,
			display_name=str(item.get("display_name") or mid),
			model_name=str(item.get("model_name") or mid),
			card=card,
			inject=inject,
			engine=str(item.get("engine") or "strata-poly"),
			devices=devices,
		)

	default = str(raw.get("default_model") or next(iter(models)))
	if default not in models:
		raise SystemExit(f"{path}: default_model {default!r} no está en models")

	freeze_raw = raw.get("freeze") if isinstance(raw.get("freeze"), dict) else {}
	freeze_enabled = bool(freeze_raw.get("enabled"))
	freeze_dir_raw = freeze_raw.get("dir")
	if freeze_dir_raw:
		freeze_dir = str(Path(os.path.expanduser(str(freeze_dir_raw))))
	elif freeze_enabled:
		freeze_dir = str(get_data_dir() / "kv-freeze")
	else:
		freeze_dir = ""
	try:
		freeze_min_free_disk_mib = float(freeze_raw.get("min_free_disk_mib") or 4096)
	except (TypeError, ValueError):
		raise SystemExit(f"{path}: freeze.min_free_disk_mib debe ser numérico") from None
	try:
		freeze_max_disk_mib = float(freeze_raw.get("max_disk_mib", 20480) if freeze_raw.get("max_disk_mib") is not None else 20480)
		freeze_ttl_hours = float(freeze_raw.get("ttl_hours", 24) if freeze_raw.get("ttl_hours") is not None else 24)
		freeze_queue_timeout_s = float(
			freeze_raw.get("queue_timeout_s", 0.0) if freeze_raw.get("queue_timeout_s") is not None else 0.0
		)
	except (TypeError, ValueError):
		raise SystemExit(f"{path}: freeze.max_disk_mib/ttl_hours/queue_timeout_s deben ser numéricos") from None
	if freeze_max_disk_mib < 0 or freeze_ttl_hours < 0 or freeze_queue_timeout_s < 0:
		raise SystemExit(f"{path}: freeze.max_disk_mib/ttl_hours/queue_timeout_s no pueden ser negativos")
	freeze_encryption = freeze_raw.get("encryption", True)
	if not isinstance(freeze_encryption, bool):
		raise SystemExit(f"{path}: freeze.encryption debe ser true|false")
	freeze_multi_session = freeze_raw.get("multi_session", True)
	if not isinstance(freeze_multi_session, bool):
		raise SystemExit(f"{path}: freeze.multi_session debe ser true|false")
	freeze_save_on_turn = bool(freeze_raw.get("save_on_turn", False))
	freeze_key_file_raw = freeze_raw.get("key_file")
	freeze_key_file = str(Path(os.path.expanduser(str(freeze_key_file_raw)))) if freeze_key_file_raw else ""

	socket_raw = raw.get("socket")
	if socket_raw is None and isinstance(listen, dict):
		socket_raw = listen.get("socket")
	if socket_raw is False or socket_raw == "":
		socket_path = ""
	else:
		socket_path = str(Path(os.path.expanduser(str(socket_raw)))) if socket_raw else default_runtime_socket()

	classifiers_raw = raw.get("classifiers") or {}
	if not isinstance(classifiers_raw, dict):
		raise SystemExit(f"{path}: `classifiers` debe ser un objeto")
	classifiers: dict[str, ClassifierSpec] = {}
	for cid, item in classifiers_raw.items():
		if not isinstance(item, dict):
			raise SystemExit(f"{path}: classifier {cid} inválido")
		raw_timeout = item.get("timeout_ms")
		try:
			ctimeout = 5000 if raw_timeout is None else int(raw_timeout)
		except (TypeError, ValueError):
			raise SystemExit(f"{path}: classifier {cid}: timeout_ms debe ser entero") from None
		if ctimeout <= 0:
			raise SystemExit(f"{path}: classifier {cid}: timeout_ms debe ser > 0")
		classifiers[str(cid)] = ClassifierSpec(
			id=str(cid),
			adapter=str(item.get("adapter") or "laya"),
			unit=str(item.get("unit") or ""),
			socket=str(item.get("socket") or ""),
			timeout_ms=ctimeout,
			model_name=str(item.get("model_name") or cid),
		)

	return RouterConfig(
		host=host,
		port=port,
		default_model=default,
		idle_timeout_s=float(raw.get("idle_timeout_s") or 30),
		load_timeout_s=float(raw.get("load_timeout_s") or 240),
		models=models,
		lease_ttl_s=float(raw.get("lease_ttl_s") or 60),
		config_path=str(path),
		freeze_enabled=freeze_enabled,
		freeze_dir=freeze_dir,
		freeze_min_free_disk_mib=freeze_min_free_disk_mib,
		freeze_max_disk_mib=freeze_max_disk_mib,
		freeze_ttl_hours=freeze_ttl_hours,
		freeze_encryption=bool(freeze_encryption),
		freeze_key_file=freeze_key_file,
		freeze_multi_session=bool(freeze_multi_session),
		freeze_save_on_turn=freeze_save_on_turn,
		freeze_queue_timeout_s=freeze_queue_timeout_s,
		classifiers=classifiers,
		socket=socket_path,
	)


# ── systemctl ───────────────────────────────────────────────────────────────


def systemctl_user(*args: str) -> bool:
	"""(Re)arranca unidades del usuario. Devuelve False si systemd dice que no."""
	env = dict(os.environ)
	env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
	env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{os.getuid()}/bus")
	try:
		proc = subprocess.run(
			["systemctl", "--user", *args],
			capture_output=True,
			text=True,
			timeout=90,
			env=env,
		)
	except (OSError, subprocess.SubprocessError) as exc:
		LOG.warning("systemctl --user %s: %s", " ".join(args), exc)
		return False
	if proc.returncode != 0:
		detail = (proc.stderr or proc.stdout or "").strip().splitlines()
		LOG.warning(
			"systemctl --user %s: rc=%d %s",
			" ".join(args),
			proc.returncode,
			detail[-1] if detail else "",
		)
		return False
	return True


# ── router ──────────────────────────────────────────────────────────────────

HealthFn = Callable[[ModelSpec], Awaitable[bool]]
SystemctlFn = Callable[..., bool]
StatsFn = Callable[[], dict[str, int] | None]
UnitStateFn = Callable[[str], str]


def systemctl_user_state(unit: str) -> str:
	"""`systemctl --user is-active <unit>` como texto ("active", "inactive"...)."""
	env = dict(os.environ)
	env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
	env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{os.getuid()}/bus")
	try:
		proc = subprocess.run(
			["systemctl", "--user", "is-active", unit],
			capture_output=True,
			text=True,
			timeout=5,
			env=env,
		)
	except (OSError, subprocess.SubprocessError):
		return "unknown"
	return (proc.stdout or proc.stderr or "unknown").strip().splitlines()[0] or "unknown"


def default_stats() -> dict[str, int] | None:
	"""VRAM y RAM usadas, para que `/admin/unload` diga qué ha liberado.

	Best-effort: si `nvidia-smi` o `/proc/meminfo` no están, devuelve lo que
	pueda (o None). No es dependencia del router.
	"""
	vram: int | None = None
	try:
		proc = subprocess.run(
			["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
			capture_output=True,
			text=True,
			timeout=2,
		)
		if proc.returncode == 0 and proc.stdout.strip():
			vram = int(proc.stdout.split()[0])
	except (OSError, subprocess.SubprocessError, ValueError):
		pass
	ram: int | None = None
	try:
		total = avail = None
		with open("/proc/meminfo", encoding="ascii") as fh:
			for line in fh:
				if line.startswith("MemTotal:"):
					total = int(line.split()[1])
				elif line.startswith("MemAvailable:"):
					avail = int(line.split()[1])
				if total is not None and avail is not None:
					break
		if total is not None and avail is not None:
			ram = (total - avail) // 1024
	except OSError:
		pass
	out: dict[str, int] = {}
	if vram is not None:
		out["vram_mib"] = vram
	if ram is not None:
		out["ram_mb"] = ram
	return out or None


def default_device_available(device: str) -> bool:
	"""Disponibilidad genérica de un device sin abrir ``/dev/nvidia*``."""
	if device == "cpu":
		return True
	if device == "gpu":
		return Path("/proc/driver/nvidia").exists() or shutil.which("nvidia-smi") is not None
	return False


PlacementFn = Callable[[str], bool]


class LocalRouter:
	def __init__(
		self,
		cfg: RouterConfig,
		*,
		systemctl: SystemctlFn | None = None,
		health: HealthFn | None = None,
		client: httpx.AsyncClient | None = None,
		stats: StatsFn | None = None,
		unit_state: UnitStateFn | None = None,
		journal_path: Path | None = None,
		now: Callable[[], float] | None = None,
		classify_adapters: dict[str, ClassifierAdapter] | None = None,
		device_available: PlacementFn | None = None,
	):
		self.cfg = cfg
		self._classify_adapters: dict[str, ClassifierAdapter] = {"laya": LayaClassifierAdapter()}
		if classify_adapters:
			self._classify_adapters.update(classify_adapters)
		self._classifier_metrics: dict[str, dict[str, Any]] = {
			cid: {"requests": 0, "errors": 0, "last_latency_ms": None, "last_status": None}
			for cid in cfg.classifiers
		}
		self._systemctl = systemctl or systemctl_user
		self._health_override = health
		self._client = client
		self._stats = stats or default_stats
		self._unit_state = unit_state or systemctl_user_state
		self._now = now or time.time
		self._device_available = device_available or default_device_available
		if journal_path is None and cfg.config_path:
			journal_path = Path(cfg.config_path).with_name("local_router_lease.json")
		self._journal_path = journal_path
		self.active_model: str | None = None
		self.loading: str | None = None
		self.active_requests: dict[str, int] = {mid: 0 for mid in cfg.models}
		self._switch_lock = asyncio.Lock()
		self._last_switch_ms: int | None = None
		self._started = time.time()
		self.lease: dict[str, Any] | None = None
		self._fence = 0
		self._restore_model: str | None = None
		self._swap_phase = "idle"
		self._last_recovery: dict[str, Any] | None = None
		self._freeze_dir = Path(cfg.freeze_dir) if cfg.freeze_dir else None
		self._freeze_enabled = bool(cfg.freeze_enabled and self._freeze_dir is not None)
		self._freeze_min_free_disk_mib = float(cfg.freeze_min_free_disk_mib)
		self._freeze_max_disk_mib = float(cfg.freeze_max_disk_mib)
		self._freeze_ttl_hours = float(cfg.freeze_ttl_hours)
		self._freeze_encryption = bool(cfg.freeze_encryption)
		self._freeze_key_file = cfg.freeze_key_file
		self._freeze_multi_session = bool(cfg.freeze_multi_session)
		self._freeze_save_on_turn = bool(cfg.freeze_save_on_turn)
		self._freeze_queue_timeout_s = float(cfg.freeze_queue_timeout_s)
		self._freeze_lock = asyncio.Lock()
		self._active_session: dict[str, dict[str, Any]] = {}
		self._session_history: dict[str, dict[str, dict[str, Any]]] = {}
		self._loaded_session: dict[str, dict[str, Any]] = {}
		self._session_dirty: dict[str, bool] = {}
		self._generation = 1
		self._freeze_key: bytes | None = None
		self._freeze_key_source: str | None = None
		self._pending_restore: dict[str, dict[str, Any]] = {}
		self._last_freeze: dict[str, Any] | None = None
		self._last_restore: dict[str, Any] | None = None
		self._last_gc: dict[str, Any] | None = None
		self._gc_at: float | None = None
		self._swap_id: str | None = None
		self._queue: list[dict[str, Any]] = []
		self._queue_seq = 0
		self._last_admission: dict[str, Any] | None = None
		self._admission_history: list[dict[str, Any]] = []

	# ── lease y journal ─────────────────────────────────────────────────

	def _persist_journal(self) -> None:
		if self._journal_path is None:
			return
		payload = {
			"lease": self.lease,
			"restore_model": self._restore_model,
			"pending_restore": self._pending_restore,
			"swap_id": self._swap_id,
			"phase": self._swap_phase,
			"updated_at": self._now(),
		}
		try:
			self._journal_path.parent.mkdir(parents=True, exist_ok=True)
			tmp = self._journal_path.with_name(self._journal_path.name + ".tmp")
			tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
			os.replace(tmp, self._journal_path)
		except OSError as exc:
			LOG.warning("no se pudo escribir el journal del lease (%s): %s", self._journal_path, exc)

	def _clear_journal(self) -> None:
		if self._journal_path is None:
			return
		with contextlib.suppress(OSError):
			self._journal_path.unlink()

	def _read_journal(self) -> dict[str, Any] | None:
		if self._journal_path is None or not self._journal_path.is_file():
			return None
		try:
			data = json.loads(self._journal_path.read_text(encoding="utf-8"))
		except (OSError, ValueError) as exc:
			LOG.warning("journal del lease ilegible (%s): %s", self._journal_path, exc)
			return None
		return data if isinstance(data, dict) else None

	def _lease_expired(self) -> bool:
		if self.lease is None:
			return False
		return self._now() >= float(self.lease.get("expires_at") or 0)

	def _check_lease(self, lease_id: str | None) -> None:
		"""Valida que la operación respete el lease vigente, si lo hay."""
		if self.lease is None:
			return
		if not lease_id:
			who = f"{self.lease.get('owner') or '?'} ({self.lease.get('purpose') or 'gpu'})"
			raise LeaseHeld(f"GPU en lease de {who}; pasa lease_id o espera")
		if lease_id != self.lease.get("lease_id"):
			raise LeaseInvalid("lease_id no vigente")
		if self._lease_expired():
			raise LeaseInvalid("lease caducado")

	def _lease_summary(self) -> dict[str, Any] | None:
		if self.lease is None:
			return None
		out = dict(self.lease)
		out["active"] = not self._lease_expired()
		return out

	async def _expire_lease_if_needed(self) -> None:
		if self.lease is None or not self._lease_expired():
			return
		await self._expire_lease()

	async def _expire_lease(self) -> None:
		lease = self.lease
		if lease is None:
			return
		restored: str | None = None
		error: str | None = None
		target = self._restore_model
		if target:
			try:
				await self._ensure_model_core(target, _bypass_lease=True)
				restored = target
			except Exception as exc:  # noqa: BLE001 — el watchdog nunca tumba el router
				error = str(exc)
		kv_restore: dict[str, Any] | None = None
		if error is None and self._freeze_enabled:
			model_for_kv = restored or self.active_model
			if model_for_kv:
				kv_restore = await self._restore_pending_for(model_for_kv, reason="watchdog")
		self._last_recovery = {
			"at": self._now(),
			"lease_id": lease.get("lease_id"),
			"restore_model": self._restore_model,
			"ok": error is None,
			"error": error,
			"kv_restore": kv_restore,
		}
		if error is not None:
			LOG.error("lease %s caducado y no se pudo restaurar %s: %s", lease.get("lease_id"), self._restore_model, error)
			self._persist_journal()
			return
		LOG.info(
			"lease %s caducado (%s); restaurado=%s kv=%s",
			lease.get("lease_id"),
			"restaurado " + restored if restored else "sin modelo pendiente",
			restored,
			(kv_restore or {}).get("status"),
		)
		self.lease = None
		self._restore_model = None
		self._swap_phase = "idle"
		self._clear_journal()

	async def acquire_lease(
		self,
		owner: str,
		purpose: str = "",
		ttl_s: float | None = None,
		priority: str = "foreground",
	) -> dict[str, Any]:
		await self._expire_lease_if_needed()
		if self.lease is not None:
			raise LeaseHeld(
				f"lease activo de {self.lease.get('owner') or '?'} "
				f"({self.lease.get('purpose') or 'gpu'}) hasta {self.lease.get('expires_at')}"
			)
		try:
			lease_priority = normalize_priority(priority, default="foreground")
		except ValueError as exc:
			raise InvalidRequest(str(exc)) from exc
		ttl = float(ttl_s) if ttl_s is not None else float(self.cfg.lease_ttl_s)
		if ttl <= 0:
			raise InvalidRequest("ttl_s debe ser > 0")
		ttl = min(ttl, 3600.0)
		self._fence += 1
		now = self._now()
		lease = {
			"lease_id": uuid.uuid4().hex[:12],
			"fence": self._fence,
			"owner": owner or "unknown",
			"purpose": purpose or "",
			"ttl_s": ttl,
			"acquired_at": now,
			"expires_at": now + ttl,
			"previous_model": self.active_model,
			"priority": lease_priority,
		}
		self.lease = lease
		self._restore_model = None
		self._swap_id = uuid.uuid4().hex[:12]
		self._last_freeze = None
		self._last_restore = None
		self._swap_phase = "leased"
		self._persist_journal()
		LOG.info("lease %s adquirido por %s (%s) ttl=%.0fs active=%s", lease["lease_id"], lease["owner"], lease["purpose"], ttl, self.active_model)
		return {"ok": True, **lease}

	async def renew_lease(self, lease_id: str) -> dict[str, Any]:
		await self._expire_lease_if_needed()
		if self.lease is None:
			raise LeaseInvalid("no hay lease activo")
		if lease_id != self.lease.get("lease_id"):
			raise LeaseInvalid("lease_id no vigente")
		self.lease["expires_at"] = self._now() + float(self.lease.get("ttl_s") or self.cfg.lease_ttl_s)
		self._persist_journal()
		return {"ok": True, **self.lease}

	async def release_lease(self, lease_id: str) -> dict[str, Any]:
		await self._expire_lease_if_needed()
		if self.lease is None or lease_id != self.lease.get("lease_id"):
			return {"ok": True, "released": False}
		restored: str | None = None
		target = self._restore_model
		if target:
			try:
				await self._ensure_model_core(target, _bypass_lease=True)
				restored = target
			except Exception as exc:  # noqa: BLE001
				self._last_recovery = {
					"at": self._now(),
					"lease_id": lease_id,
					"restore_model": target,
					"ok": False,
					"error": str(exc),
				}
				self._persist_journal()
				raise RestoreFailed(f"no se pudo restaurar {target}: {exc}") from exc
		kv_restore: dict[str, Any] | None = None
		if self._freeze_enabled:
			model_for_kv = restored or self.active_model
			if model_for_kv:
				kv_restore = await self._restore_pending_for(model_for_kv, reason="release")
		self._last_recovery = {
			"at": self._now(),
			"lease_id": lease_id,
			"restore_model": restored,
			"ok": True,
			"error": None,
			"kv_restore": kv_restore,
		}
		self.lease = None
		self._restore_model = None
		self._swap_phase = "idle"
		self._clear_journal()
		LOG.info("lease %s liberado; restaurado=%s kv=%s", lease_id, restored, (kv_restore or {}).get("status"))
		return {"ok": True, "released": lease_id, "restored": restored, "restore": kv_restore}

	async def watchdog(self) -> None:
		await self._expire_lease_if_needed()
		if self._freeze_enabled and self._freeze_dir is not None:
			now = self._now()
			if self._gc_at is None or now - self._gc_at >= 60.0 or now < self._gc_at:
				protect = {
					str(item.get("blob_id"))
					for item in self._pending_restore.values()
					if item.get("blob_id")
				}
				self._prune_freeze(protect_blob_ids=protect or None, reason="watchdog")

	async def recover_journal(self) -> None:
		"""Tras reiniciar el router, completa un swap que dejó el modelo descargado."""
		raw = self._read_journal()
		if raw is None:
			return
		restore = raw.get("restore_model")
		old_lease = raw.get("lease")
		if isinstance(raw.get("swap_id"), str):
			self._swap_id = raw["swap_id"]
		pending_raw = raw.get("pending_restore")
		if isinstance(pending_raw, dict):
			self._pending_restore = {str(k): v for k, v in pending_raw.items() if isinstance(v, dict)}
		restored: str | None = None
		error: str | None = None
		if isinstance(restore, str) and restore and restore in self.cfg.models:
			if self.active_model is None:
				try:
					await self._ensure_model_core(restore, _bypass_lease=True)
					restored = restore
				except Exception as exc:  # noqa: BLE001
					error = str(exc)
			elif self.active_model == restore:
				restored = restore
		kv_restore: dict[str, Any] | None = None
		if error is None and self._freeze_enabled:
			model_for_kv = restored or self.active_model
			if model_for_kv:
				kv_restore = await self._restore_pending_for(model_for_kv, reason="recover")
		self._last_recovery = {
			"at": self._now(),
			"lease_id": old_lease.get("lease_id") if isinstance(old_lease, dict) else None,
			"restore_model": restore,
			"ok": error is None,
			"error": error,
			"kv_restore": kv_restore,
		}
		if error is not None:
			LOG.error("recuperación de journal: no se pudo restaurar %s: %s", restore, error)
		else:
			LOG.info("recuperación de journal: restaurado=%s kv=%s", restored, (kv_restore or {}).get("status"))
		self.lease = None
		self._restore_model = None
		self._swap_phase = "idle"
		self._clear_journal()

	# ── freeze nativo de KV (RFC-S04 F1/F2) ────────────────────────────

	def _bump_generation(self, spec: ModelSpec) -> None:
		"""Invalida la generación de los blobs del motor que acaba de parar/arrancar."""
		self._generation += 1
		for mid, mspec in self.cfg.models.items():
			if mspec.unit == spec.unit:
				self._loaded_session.pop(mid, None)
				self._session_dirty.pop(mid, None)

	def _freeze_max_bytes(self) -> int:
		if self._freeze_max_disk_mib <= 0:
			return 0
		return int(self._freeze_max_disk_mib * 1024 * 1024)

	def _freeze_key_material(self) -> tuple[bytes, str]:
		if self._freeze_key is None:
			key, source = resolve_freeze_key(self._freeze_key_file or None)
			self._freeze_key = key
			self._freeze_key_source = source
		return self._freeze_key, str(self._freeze_key_source or "unknown")

	def _prune_freeze(self, *, protect_blob_ids: set[str] | None = None, reason: str = "gc") -> dict[str, Any]:
		if not self._freeze_dir or not self._freeze_dir.is_dir():
			return {"removed": [], "invalid": [], "bytes_freed": 0, "remaining_bytes": 0, "remaining_sessions": 0}
		report = prune_freeze_dir(
			self._freeze_dir,
			ttl_hours=self._freeze_ttl_hours,
			max_disk_mib=self._freeze_max_disk_mib,
			protect_blob_ids=protect_blob_ids,
			now=self._now(),
		)
		self._last_gc = {**report, "at": self._now(), "reason": reason, "generation": self._generation}
		self._gc_at = self._now()
		if report.get("removed") or report.get("invalid"):
			LOG.info(
				"freeze gc (%s): %d evictados, %d inválidos, %.1f MiB liberados; quedan %d sesión(es) %.1f MiB",
				reason,
				len(report.get("removed") or []),
				len(report.get("invalid") or []),
				float(report.get("bytes_freed") or 0) / (1024 * 1024),
				int(report.get("remaining_sessions") or 0),
				float(report.get("remaining_bytes") or 0) / (1024 * 1024),
			)
		return report

	def _freeze_fallback(self, *, reason: str, detail: str = "", **extra: Any) -> dict[str, Any]:
		summary = {
			"ok": False,
			"status": "fallback_replay",
			"fallback": "replay",
			"reason": reason,
			"detail": detail,
			"at": self._now(),
			"swap_id": self._swap_id,
			**extra,
		}
		if detail:
			summary["warning"] = f"KV no congelada ({reason}: {detail}); replay en frío al volver"
		else:
			summary["warning"] = f"KV no congelada ({reason}); replay en frío al volver"
		self._last_freeze = summary
		LOG.warning("freeze fallback replay: %s %s", reason, detail)
		return summary

	def _record_session(
		self,
		model_id: str,
		body: dict[str, Any],
		session_id: str | None,
		priority: str = "interactive",
		continuity: str = "session",
	) -> dict[str, Any] | None:
		spec = self.cfg.models.get(model_id)
		if spec is None:
			return None
		messages = body.get("messages") if isinstance(body, dict) else None
		ref = kv_session_ref(spec, session_id=session_id, messages=messages)
		ref = {**ref, "last_seen": self._now(), "priority": priority, "continuity": continuity}
		self._active_session[model_id] = ref
		hist = self._session_history.setdefault(model_id, {})
		hist[ref["key"]] = ref
		if len(hist) > 50:
			active_key = ref["key"]
			stale = sorted(
				(k for k in hist if k != active_key),
				key=lambda k: float(hist[k].get("last_seen") or 0),
			)
			for key in stale[: len(hist) - 50]:
				hist.pop(key, None)
		return ref

	def _adapter_for(self, spec: ModelSpec) -> PolyStrataHibernateAdapter:
		assert self._freeze_dir is not None
		assert self._client is not None
		return PolyStrataHibernateAdapter(
			spec,
			self._client,
			self._freeze_dir,
			min_free_disk_mib=self._freeze_min_free_disk_mib,
		)

	async def _freeze_active(
		self,
		*,
		owner: str = "unload",
		lease_id: str | None = None,
		reason: str = "unload",
		set_pending: bool = True,
		ref_override: dict[str, Any] | None = None,
	) -> dict[str, Any] | None:
		"""Congela la conversación activa del modelo cargado (slot 0) a disco.

		`FreezeRefused` (disco/presupuesto) se propaga como `SessionRefused`
		desde los endpoints; el resto de fallos degradan a replay con aviso.
		"""
		if not self._freeze_enabled or self._freeze_dir is None:
			return None
		model_id = self.active_model
		if not model_id or model_id not in self.cfg.models:
			return None
		spec = self.cfg.models[model_id]
		async with self._freeze_lock:
			if self._client is None:
				return self._freeze_fallback(reason="client_unavailable", model_id=model_id)
			adapter = self._adapter_for(spec)
			if not adapter.can_hibernate():
				return self._freeze_fallback(
					reason="engine_unsupported",
					detail=f"engine={spec.engine}",
					model_id=model_id,
				)
			ref = ref_override or self._loaded_session.get(model_id) or self._active_session.get(model_id)
			if not ref:
				return self._freeze_fallback(
					reason="no_active_session",
					detail="sin petición de chat previa en el router",
					model_id=model_id,
				)
			if ref.get("continuity", "session") != "session":
				return self._freeze_fallback(
					reason="continuity_none",
					detail="la sesión es one-shot (continuity=none)",
					model_id=model_id,
					session_id=ref.get("session_id"),
				)
			try:
				priority = normalize_priority(ref.get("priority"), default="interactive")
			except ValueError:
				priority = "interactive"
			started = time.monotonic()
			try:
				adapter.ensure_disk_room()
			except FreezeRefused as exc:
				self._last_freeze = {
					"ok": False,
					"status": "refused",
					"fallback": None,
					"reason": exc.reason,
					"detail": exc.message,
					"session_id": ref.get("session_id"),
					"model_id": model_id,
					"at": self._now(),
					"swap_id": self._swap_id,
				}
				raise
			try:
				fingerprint = await adapter.fingerprint()
			except FreezeError as exc:
				return self._freeze_fallback(
					reason=exc.reason,
					detail=exc.message,
					model_id=model_id,
					session_id=ref.get("session_id"),
				)
			blob_path = self._freeze_dir / ref["blob_file"]
			manifest_path = self._freeze_dir / ref["manifest_file"]
			try:
				saved = await adapter.save_state(ref["blob_file"])
			except FreezeRefused as exc:
				self._last_freeze = {
					"ok": False,
					"status": "refused",
					"fallback": None,
					"reason": exc.reason,
					"detail": exc.message,
					"session_id": ref.get("session_id"),
					"model_id": model_id,
					"at": self._now(),
					"swap_id": self._swap_id,
				}
				raise
			except FreezeError as exc:
				discard_frozen(manifest_path, blob_path)
				return self._freeze_fallback(
					reason=exc.reason,
					detail=exc.message,
					model_id=model_id,
					session_id=ref.get("session_id"),
				)
			if int(saved.get("tokens") or 0) <= 0:
				discard_frozen(manifest_path, blob_path)
				return self._freeze_fallback(
					reason="empty_state",
					detail="el motor no tenía conversación activa",
					model_id=model_id,
					session_id=ref.get("session_id"),
				)
			if not blob_path.is_file():
				discard_frozen(manifest_path, blob_path)
				return self._freeze_fallback(
					reason="blob_missing",
					detail=f"SAVE no escribió {ref['blob_file']}",
					model_id=model_id,
					session_id=ref.get("session_id"),
				)
			encryption: dict[str, Any] | None = None
			plaintext_bytes: int | None = None
			try:
				if self._freeze_encryption:
					key, key_source = self._freeze_key_material()
					enc_info = encrypt_file(blob_path, key, blob_file=ref["blob_file"])
					plaintext_bytes = int(enc_info["plaintext_bytes"])
					encryption = {
						"alg": enc_info["alg"],
						"chunk_mib": enc_info["chunk_mib"],
						"key_source": key_source,
					}
				size = blob_path.stat().st_size
				sha = adapter.hash_fn(blob_path)
				with contextlib.suppress(OSError):
					os.chmod(blob_path, 0o600)
				if plaintext_bytes is None:
					plaintext_bytes = int(size)
			except FreezeError as exc:
				discard_frozen(manifest_path, blob_path)
				return self._freeze_fallback(
					reason=exc.reason,
					detail=exc.message,
					model_id=model_id,
					session_id=ref.get("session_id"),
				)
			except OSError as exc:
				discard_frozen(manifest_path, blob_path)
				return self._freeze_fallback(
					reason="blob_unreadable",
					detail=str(exc),
					model_id=model_id,
					session_id=ref.get("session_id"),
				)
			max_bytes = self._freeze_max_bytes()
			if max_bytes > 0 and (int(size) + 4096) > max_bytes:
				discard_frozen(manifest_path, blob_path)
				exc = FreezeRefused(
					f"la sesión no cabe en el presupuesto de freeze ({size} B > {max_bytes} B)",
					reason="budget_exceeded",
				)
				self._last_freeze = {
					"ok": False,
					"status": "refused",
					"fallback": None,
					"reason": exc.reason,
					"detail": exc.message,
					"session_id": ref.get("session_id"),
					"model_id": model_id,
					"at": self._now(),
					"swap_id": self._swap_id,
				}
				raise exc
			created_at = utc_now_iso()
			manifest = {
				"schema": MANIFEST_SCHEMA,
				"session_id": ref["session_id"],
				"session_source": ref["source"],
				"prefix_hash": ref["prefix_hash"],
				"model_id": fingerprint["model_id"],
				"flavor": fingerprint["flavor"],
				"kv": fingerprint["kv"],
				"n_ctx": fingerprint["n_ctx"],
				"model_sha256": fingerprint.get("model_sha256"),
				"model_path": fingerprint.get("model_path"),
				"engine": fingerprint["engine"],
				"engine_version": fingerprint["engine_version"],
				"tokenizer_hash": fingerprint.get("tokenizer_hash"),
				"mtp": fingerprint.get("mtp"),
				"tokens": int(saved["tokens"]),
				"bytes": int(size),
				"plaintext_bytes": int(plaintext_bytes),
				"sha256": sha,
				"save_ms": float(saved.get("save_ms") or 0.0),
				"blob_file": ref["blob_file"],
				"created_at": created_at,
				"updated_at": created_at,
				"last_used_at": created_at,
				"priority": priority,
				"continuity": ref.get("continuity", "session"),
				"generation": self._generation,
				"encryption": encryption,
				"owner": owner,
				"lease_id": lease_id,
				"swap_id": self._swap_id,
			}
			try:
				write_manifest(manifest_path, manifest)
			except OSError as exc:
				discard_frozen(manifest_path, blob_path)
				return self._freeze_fallback(
					reason="manifest_write_failed",
					detail=str(exc),
					model_id=model_id,
					session_id=ref.get("session_id"),
				)
			gc = self._prune_freeze(protect_blob_ids={ref["blob_id"]}, reason=reason)
			if max_bytes > 0 and int(gc.get("remaining_bytes") or 0) > max_bytes:
				discard_frozen(manifest_path, blob_path)
				exc = FreezeRefused(
					f"presupuesto de freeze desbordado ({gc.get('remaining_bytes')} B > {max_bytes} B)",
					reason="budget_exceeded",
				)
				self._last_freeze = {
					"ok": False,
					"status": "refused",
					"fallback": None,
					"reason": exc.reason,
					"detail": exc.message,
					"session_id": ref.get("session_id"),
					"model_id": model_id,
					"at": self._now(),
					"swap_id": self._swap_id,
				}
				raise exc
			history = self._session_history.get(model_id, {})
			active_now = self._active_session.get(model_id)
			discarded: list[str] = []
			for key, entry in history.items():
				if key == ref["key"]:
					continue
				if active_now is not None and key == active_now.get("key"):
					continue
				sid = entry.get("session_id")
				if not sid:
					continue
				if self._freeze_multi_session:
					other_manifest = self._freeze_dir / str(entry.get("manifest_file") or "")
					if entry.get("manifest_file") and other_manifest.is_file():
						continue
				discarded.append(str(sid))
			warning = None
			if discarded:
				if self._freeze_multi_session:
					warning = (
						f"{len(discarded)} conversación(es) sin checkpoint en disco se re-prefillarán al volver (D-19)"
					)
				else:
					warning = (
						f"solo se congela la sesión activa; {len(discarded)} conversación(es) "
						"aparcada(s) en RAM se re-prefillarán al volver (D-19)"
					)
				LOG.warning("freeze sesión %s: %s", ref["session_id"], warning)
			elapsed_ms = int((time.monotonic() - started) * 1000)
			summary = {
				"ok": True,
				"status": "frozen",
				"fallback": None,
				"model_id": fingerprint["model_id"],
				"flavor": fingerprint["flavor"],
				"session_id": ref["session_id"],
				"session_source": ref["source"],
				"prefix_hash": ref["prefix_hash"],
				"blob_id": ref["blob_id"],
				"blob_file": ref["blob_file"],
				"manifest_file": ref["manifest_file"],
				"tokens": int(saved["tokens"]),
				"bytes": int(size),
				"plaintext_bytes": int(plaintext_bytes),
				"sha256": sha,
				"save_ms": float(saved.get("save_ms") or 0.0),
				"freeze_ms": elapsed_ms,
				"owner": owner,
				"lease_id": lease_id,
				"swap_id": self._swap_id,
				"created_at": created_at,
				"priority": priority,
				"generation": self._generation,
				"encrypted": bool(encryption),
				"warning": warning,
				"discarded_sessions": discarded,
			}
			self._last_freeze = summary
			self._active_session[model_id] = ref
			self._session_history.setdefault(model_id, {})[ref["key"]] = ref
			if set_pending:
				self._pending_restore[model_id] = summary
			if self._loaded_session.get(model_id, {}).get("key") == ref["key"]:
				self._session_dirty[model_id] = False
			if self.lease is not None:
				self._persist_journal()
			LOG.info(
				"freeze sesión %s (%s, %s): %d tokens, %.1f MiB, save=%.0f ms, encrypted=%s",
				ref["session_id"],
				model_id,
				reason,
				summary["tokens"],
				summary["bytes"] / (1024 * 1024),
				summary["save_ms"],
				summary["encrypted"],
			)
			return summary

	async def _checkpoint_loaded(self, model_id: str, *, reason: str = "session_switch") -> dict[str, Any] | None:
		"""Checkpoint del slot 0 actual antes de cambiar de sesión/modelo (multi-sesión)."""
		if not self._freeze_enabled or not self._freeze_multi_session or self._freeze_dir is None:
			return None
		ref = self._loaded_session.get(model_id)
		if not ref or not self._session_dirty.get(model_id, False):
			return None
		if self.active_model != model_id or model_id not in self.cfg.models:
			return None
		try:
			return await self._freeze_active(
				owner=reason,
				reason=reason,
				set_pending=False,
				ref_override=ref,
			)
		except FreezeRefused as exc:
			LOG.warning("checkpoint %s (%s) rechazado: %s", ref.get("session_id"), reason, exc.message)
			return None
		except Exception as exc:  # noqa: BLE001 — un checkpoint nunca tumba la petición
			LOG.warning("checkpoint %s (%s) falló: %s", ref.get("session_id"), reason, exc)
			return None

	async def _restore_locked(
		self,
		model_id: str,
		spec: ModelSpec,
		adapter: PolyStrataHibernateAdapter,
		summary: dict[str, Any],
		*,
		reason: str,
		manifest_path: Path,
		blob_path: Path,
		validate_summary: bool = True,
	) -> dict[str, Any]:
		started = time.monotonic()
		temp_path: Path | None = None
		manifest: dict[str, Any] | None = None
		try:
			manifest = read_manifest(manifest_path)
			mb = manifest.get("blob_file")
			if not isinstance(mb, str) or not mb or Path(mb).name != mb:
				raise FreezeError("blob_file inválido", reason="manifest_invalid")
			blob_path = self._freeze_dir / mb  # type: ignore[operator]
			if validate_summary:
				if manifest.get("session_id") != summary.get("session_id") or manifest.get("model_id") != model_id:
					raise FreezeError("sesión/modelo del manifiesto no cuadran con el pendiente", reason="manifest_mismatch")
				if manifest.get("flavor") != summary.get("flavor"):
					raise FreezeError("flavor del manifiesto no cuadra", reason="manifest_mismatch")
			fingerprint = await adapter.fingerprint()
			verify_manifest(
				manifest,
				fingerprint,
				blob_path,
				hash_fn=adapter.hash_fn,
				require_encryption=self._freeze_encryption,
			)
		except FreezeError as exc:
			return self._restore_failure(summary, model_id, exc.reason, exc.message, manifest_path, blob_path)
		except Exception as exc:  # noqa: BLE001 — fail-closed, jamás restaurar raro
			return self._restore_failure(summary, model_id, "verify_error", str(exc), manifest_path, blob_path)
		try:
			engine_filename = blob_path.name
			if manifest.get("encryption"):
				key, _ = self._freeze_key_material()
				temp_name = f"rp-restore-{uuid.uuid4().hex[:16]}.bin"
				temp_path = self._freeze_dir / temp_name  # type: ignore[operator]
				decrypt_file(blob_path, key, temp_path, blob_file=blob_path.name)
				engine_filename = temp_name
			restored = await adapter.restore_state(engine_filename)
		except FreezeError as exc:
			return self._restore_failure(summary, model_id, exc.reason, exc.message, manifest_path, blob_path)
		except Exception as exc:  # noqa: BLE001
			return self._restore_failure(summary, model_id, "restore_error", str(exc), manifest_path, blob_path)
		finally:
			if temp_path is not None:
				with contextlib.suppress(OSError):
					temp_path.unlink()
		discard_frozen(manifest_path, blob_path)
		elapsed = time.monotonic() - started
		blob_id = manifest_path.stem[3:] if manifest_path.stem.startswith("kv_") else manifest_path.stem
		out = {
			"ok": True,
			"status": "restored",
			"fallback": None,
			"reason": None,
			"model_id": model_id,
			"flavor": manifest.get("flavor"),
			"session_id": manifest.get("session_id"),
			"priority": manifest.get("priority") or "interactive",
			"encrypted": bool(manifest.get("encryption")),
			"tokens": int(restored.get("tokens") or 0),
			"bytes": int(restored.get("bytes") or 0),
			"restore_ms": float(restored.get("restore_ms") or 0.0),
			"restore_s": round(elapsed, 3),
			"reason_called": reason,
			"at": self._now(),
			"swap_id": self._swap_id,
		}
		self._last_restore = out
		loaded = {
			"key": session_key_from_manifest(manifest),
			"session_id": manifest.get("session_id"),
			"source": manifest.get("session_source"),
			"prefix_hash": manifest.get("prefix_hash"),
			"model_id": model_id,
			"flavor": manifest.get("flavor"),
			"blob_id": blob_id,
			"blob_file": manifest.get("blob_file"),
			"manifest_file": manifest_path.name,
			"priority": manifest.get("priority") or "interactive",
			"continuity": manifest.get("continuity") or "session",
			"last_seen": self._now(),
		}
		self._loaded_session[model_id] = loaded
		self._session_dirty[model_id] = True
		self._active_session[model_id] = loaded
		self._session_history.setdefault(model_id, {})[loaded["key"]] = loaded
		if self.lease is not None:
			self._persist_journal()
		LOG.info(
			"restore sesión %s (%s, %s): %d tokens, %.1f MiB, restore=%.0f ms, encrypted=%s",
			out["session_id"],
			model_id,
			reason,
			out["tokens"],
			out["bytes"] / (1024 * 1024),
			out["restore_ms"],
			out["encrypted"],
		)
		return out

	async def _restore_pending_for(self, model_id: str, *, reason: str = "release") -> dict[str, Any] | None:
		"""Restaura el blob pendiente del modelo; fallo → descarte + replay."""
		if not self._freeze_enabled or self._freeze_dir is None:
			return None
		if model_id not in self._pending_restore:
			return None
		async with self._freeze_lock:
			summary = self._pending_restore.pop(model_id, None)
			if summary is None:
				return None
			manifest_name = Path(str(summary.get("manifest_file") or "")).name
			blob_name = Path(str(summary.get("blob_file") or "")).name
			if not manifest_name or not blob_name:
				return self._restore_failure(
					summary,
					model_id,
					"manifest_invalid",
					"nombres de blob/manifiesto ausentes",
					None,
					None,
				)
			manifest_path = self._freeze_dir / manifest_name
			blob_path = self._freeze_dir / blob_name
			spec = self.cfg.models.get(model_id)
			if spec is None:
				return self._restore_failure(summary, model_id, "model_unknown", model_id, manifest_path, blob_path)
			if self._client is None:
				return self._restore_failure(summary, model_id, "client_unavailable", "", manifest_path, blob_path)
			adapter = self._adapter_for(spec)
			return await self._restore_locked(
				model_id,
				spec,
				adapter,
				summary,
				reason=reason,
				manifest_path=manifest_path,
				blob_path=blob_path,
			)

	async def _restore_session_for_request(
		self,
		model_id: str,
		ref: dict[str, Any],
		*,
		reason: str = "request",
	) -> dict[str, Any] | None:
		"""Restaura bajo demanda el blob de una sesión aparcada (multi-sesión)."""
		if not self._freeze_enabled or not self._freeze_dir or self._client is None:
			return None
		manifest_path = self._freeze_dir / ref["manifest_file"]
		blob_path = self._freeze_dir / ref["blob_file"]
		if not manifest_path.is_file():
			return None
		spec = self.cfg.models.get(model_id)
		if spec is None:
			return None
		async with self._freeze_lock:
			if not manifest_path.is_file():
				return None
			try:
				manifest = read_manifest(manifest_path)
			except FreezeError as exc:
				return self._restore_failure(ref, model_id, exc.reason, exc.message, manifest_path, blob_path)
			if (
				manifest.get("session_id") != ref.get("session_id")
				or manifest.get("model_id") != model_id
				or manifest.get("flavor") != ref.get("flavor")
			):
				return self._restore_failure(
					ref,
					model_id,
					"manifest_mismatch",
					"el manifiesto no corresponde a la sesión",
					manifest_path,
					blob_path,
				)
			mb = manifest.get("blob_file")
			if isinstance(mb, str) and mb and Path(mb).name == mb:
				blob_path = self._freeze_dir / mb
			summary = manifest_summary(manifest, manifest_file=manifest_path.name)
			summary["ok"] = True
			summary["status"] = "frozen"
			adapter = self._adapter_for(spec)
			return await self._restore_locked(
				model_id,
				spec,
				adapter,
				summary,
				reason=reason,
				manifest_path=manifest_path,
				blob_path=blob_path,
				validate_summary=False,
			)

	async def _restore_parked_session(
		self,
		model_id: str,
		session_id: str,
		*,
		reason: str = "admin",
	) -> dict[str, Any] | None:
		"""Restaura el checkpoint más reciente de una sesión concreta (admin)."""
		if not self._freeze_enabled or not self._freeze_dir or self._client is None:
			return None
		matches: list[tuple[float, Path, dict[str, Any]]] = []
		for path in sorted(self._freeze_dir.glob("kv_*.json")):
			try:
				manifest = read_manifest(path)
			except FreezeError:
				continue
			if manifest.get("model_id") == model_id and manifest.get("session_id") == session_id:
				matches.append((manifest_timestamp(manifest), path, manifest))
		if not matches:
			return None
		matches.sort(key=lambda item: item[0], reverse=True)
		_, manifest_path, manifest = matches[0]
		mb = manifest.get("blob_file")
		if not isinstance(mb, str) or not mb or Path(mb).name != mb:
			return None
		blob_path = self._freeze_dir / mb
		summary = manifest_summary(manifest, manifest_file=manifest_path.name)
		summary["ok"] = True
		summary["status"] = "frozen"
		spec = self.cfg.models.get(model_id)
		if spec is None:
			return None
		await self._checkpoint_loaded(model_id, reason="admin_restore")
		async with self._freeze_lock:
			pending = self._pending_restore.get(model_id)
			if pending and (
				pending.get("session_id") == session_id or pending.get("manifest_file") == manifest_path.name
			):
				self._pending_restore.pop(model_id, None)
			adapter = self._adapter_for(spec)
			return await self._restore_locked(
				model_id,
				spec,
				adapter,
				summary,
				reason=reason,
				manifest_path=manifest_path,
				blob_path=blob_path,
				validate_summary=False,
			)

	def _restore_failure(
		self,
		summary: dict[str, Any],
		model_id: str,
		reason: str,
		detail: str,
		manifest_path: Path | None,
		blob_path: Path | None,
	) -> dict[str, Any]:
		discard_frozen(manifest_path, blob_path)
		out = {
			"ok": False,
			"status": "fallback_replay",
			"fallback": "replay",
			"reason": reason,
			"detail": detail,
			"warning": f"KV descartada ({reason}); replay en frío al volver",
			"session_id": summary.get("session_id"),
			"model_id": summary.get("model_id", model_id),
			"flavor": summary.get("flavor"),
			"at": self._now(),
			"swap_id": self._swap_id,
		}
		self._last_restore = out
		LOG.warning("restore fallback replay (%s): %s", reason, detail)
		return out

	async def _activate_session(self, model_id: str, ref: dict[str, Any]) -> None:
		"""Activa una sesión en el modelo residente: checkpoint de la anterior y restore bajo demanda."""
		if not self._freeze_enabled:
			return
		if not self._freeze_multi_session:
			self._loaded_session[model_id] = ref
			self._session_dirty[model_id] = True
			return
		if model_id not in self.cfg.models:
			return
		unit = self.cfg.models[model_id].unit
		busy_ids = [mid for mid, spec in self.cfg.models.items() if spec.unit == unit]
		if sum(self.active_requests.get(mid, 0) for mid in busy_ids) > 0:
			LOG.info(
				"sesión %s: hay peticiones en vuelo en %s; sin checkpoint/restore en caliente",
				ref.get("session_id"),
				model_id,
			)
			self._loaded_session[model_id] = ref
			self._session_dirty[model_id] = True
			return
		prev = self._loaded_session.get(model_id)
		if prev and prev.get("key") != ref.get("key") and self._session_dirty.get(model_id, False):
			await self._checkpoint_loaded(model_id, reason="session_switch")
		should_restore = False
		if self._freeze_dir is not None:
			manifest_path = self._freeze_dir / ref["manifest_file"]
			if manifest_path.is_file():
				try:
					manifest = read_manifest(manifest_path)
					gen = int(manifest.get("generation") or 0)
				except FreezeError:
					gen = -1
				except (TypeError, ValueError):
					gen = 0
				should_restore = gen < self._generation
		if should_restore and self.active_model == model_id:
			out = await self._restore_session_for_request(model_id, ref, reason="request")
			if not (out and out.get("ok")):
				LOG.warning(
					"restore bajo demanda de %s falló (%s); replay en frío",
					ref.get("session_id"),
					(out or {}).get("reason"),
				)
		self._loaded_session[model_id] = ref
		self._session_dirty[model_id] = True
		self._active_session[model_id] = ref
		self._session_history.setdefault(model_id, {})[ref["key"]] = ref

	async def _save_on_turn(self, model_id: str, ref: dict[str, Any] | None) -> None:
		"""Checkpoint opt-in al terminar un turno (`freeze.save_on_turn`)."""
		if not self._freeze_enabled or not self._freeze_save_on_turn or ref is None:
			return
		if self.active_model != model_id or model_id not in self.cfg.models:
			return
		unit = self.cfg.models[model_id].unit
		busy_ids = [mid for mid, spec in self.cfg.models.items() if spec.unit == unit]
		if sum(self.active_requests.get(mid, 0) for mid in busy_ids) > 0:
			return
		try:
			await self._freeze_active(owner="turn", reason="turn", set_pending=False, ref_override=ref)
		except FreezeRefused as exc:
			LOG.warning("save_on_turn %s rechazado: %s", ref.get("session_id"), exc.message)
		except Exception as exc:  # noqa: BLE001 — un checkpoint no rompe la respuesta
			LOG.warning("save_on_turn %s falló: %s", ref.get("session_id"), exc)

	def recover_frozen_manifests(self) -> int:
		"""Carga manifiestos de disco sin journal, aplica TTL/LRU y sube generación.

		La restauración es fail-closed y bajo demanda: la sesión activa queda como
		pendiente del modelo y el resto se restaura cuando su cliente vuelve.
		"""
		if not self._freeze_dir or not self._freeze_dir.is_dir():
			return 0
		self._prune_freeze(reason="startup")
		loaded = 0
		max_gen = 0
		latest_by_model: dict[str, tuple[float, dict[str, Any]]] = {}
		for path in sorted(self._freeze_dir.glob("kv_*.json")):
			try:
				manifest = read_manifest(path)
			except FreezeError:
				continue
			model_id = manifest.get("model_id")
			if not isinstance(model_id, str) or model_id not in self.cfg.models:
				continue
			blob_file = manifest.get("blob_file")
			if not isinstance(blob_file, str) or not blob_file or Path(blob_file).name != blob_file:
				continue
			if not (self._freeze_dir / blob_file).is_file():
				continue
			try:
				gen = int(manifest.get("generation") or 0)
			except (TypeError, ValueError):
				gen = 0
			max_gen = max(max_gen, gen)
			summary = manifest_summary(manifest, manifest_file=path.name)
			summary["ok"] = True
			summary["status"] = "frozen"
			loaded += 1
			ts = manifest_timestamp(manifest)
			current = latest_by_model.get(model_id)
			if current is None or ts >= current[0]:
				latest_by_model[model_id] = (ts, summary)
		if max_gen >= self._generation:
			self._generation = max_gen + 1
		if self._last_gc is not None:
			self._last_gc["generation"] = self._generation
		for model_id, (_, summary) in latest_by_model.items():
			if model_id not in self._pending_restore:
				self._pending_restore[model_id] = summary
		return loaded

	def _paused_sessions(self) -> list[dict[str, Any]]:
		if not self._freeze_dir or not self._freeze_dir.is_dir():
			return []
		out: list[dict[str, Any]] = []
		ttl_s = max(0.0, self._freeze_ttl_hours) * 3600.0
		for path in sorted(self._freeze_dir.glob("kv_*.json")):
			try:
				manifest = read_manifest(path)
			except FreezeError:
				continue
			if manifest.get("schema") != MANIFEST_SCHEMA:
				continue
			item = manifest_summary(manifest, manifest_file=path.name)
			ts = manifest_timestamp(manifest)
			if ttl_s > 0 and ts > 0:
				item["expires_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts + ttl_s))
			loaded = self._loaded_session.get(str(manifest.get("model_id") or ""))
			item["active"] = bool(loaded and loaded.get("key") == session_key_from_manifest(manifest))
			out.append(item)
		out.sort(key=lambda item: str(item.get("last_used_at") or item.get("created_at") or ""), reverse=True)
		return out

	# ── cola de peticiones con prioridades (RFC-S04 F2) ─────────────────

	def _parse_priority(self, raw: Any, default: str = "interactive") -> str:
		try:
			return normalize_priority(raw, default=default)
		except ValueError as exc:
			raise InvalidRequest(str(exc)) from exc

	def _model_busy(self, model_id: str) -> bool:
		spec = self.cfg.models.get(model_id)
		if spec is None:
			return False
		return any(
			int(self.active_requests.get(mid, 0) or 0) > 0
			for mid, mspec in self.cfg.models.items()
			if mspec.unit == spec.unit
		)

	async def _wait_for_gpu(self, priority: str, session_id: str | None) -> None:
		"""Cola acotada por prioridad mientras hay lease activo (D-12/G7)."""
		timeout = max(0.0, self._freeze_queue_timeout_s)
		if timeout <= 0:
			return
		if self.lease is not None and self._lease_expired():
			await self._expire_lease_if_needed()
		if self.lease is None:
			return
		self._queue_seq += 1
		waiter = {
			"seq": self._queue_seq,
			"priority": priority,
			"rank": priority_rank(priority),
			"session_id": session_id,
			"enqueued_at": self._now(),
		}
		self._queue.append(waiter)
		started = time.monotonic()
		expiry_tried: set[str] = set()
		try:
			while True:
				if self.lease is not None and self._lease_expired():
					lease_id_now = str(self.lease.get("lease_id") or "")
					if lease_id_now not in expiry_tried:
						expiry_tried.add(lease_id_now)
						await self._expire_lease_if_needed()
				if self.lease is None:
					head = min(self._queue, key=lambda w: (int(w.get("rank", 1)), int(w.get("seq", 0))))
					if head is waiter:
						self._queue.remove(waiter)
						self._last_admission = {
							"seq": waiter["seq"],
							"priority": priority,
							"session_id": session_id,
							"waited_ms": int((time.monotonic() - started) * 1000),
							"at": self._now(),
						}
						self._admission_history.append(dict(self._last_admission))
						if len(self._admission_history) > 50:
							self._admission_history = self._admission_history[-50:]
						return
				if time.monotonic() - started >= timeout:
					raise LeaseHeld(
						f"GPU en lease de {(self.lease or {}).get('owner') or '?'}; cola agotada tras {timeout:.1f}s"
					)
				await asyncio.sleep(0.02)
		finally:
			if waiter in self._queue:
				self._queue.remove(waiter)

	def _queue_public(self) -> list[dict[str, Any]]:
		return [dict(item) for item in self._queue]

	# ── salud ───────────────────────────────────────────────────────────

	async def _healthy(self, spec: ModelSpec) -> bool:
		if self._health_override is not None:
			return bool(await self._health_override(spec))
		if self._client is None:
			return False
		try:
			resp = await self._client.get(f"{spec.v1}/models", timeout=1.5)
			if resp.status_code != 200:
				return False
			data = (resp.json() or {}).get("data") or []
			ids = {spec.id, spec.model_name or spec.id}
			return any(str(item.get("id")) in ids for item in data)
		except Exception:  # noqa: BLE001 — un puerto cerrado no es un error del router
			return False

	async def adopt_existing(self) -> None:
		"""Si ya hay un modelo escuchando (arrancado a mano o al boot), lo adopta."""
		for spec in self.cfg.models.values():
			if await self._healthy(spec):
				if self.active_model is None:
					self.active_model = spec.id
					LOG.info("adoptado %s en 127.0.0.1:%d", spec.id, spec.port)
				else:
					LOG.warning(
						"también responde %s en :%d; se queda %s",
						spec.id,
						spec.port,
						self.active_model,
					)

	# ── catálogo / estado ───────────────────────────────────────────────

	async def catalog(self) -> dict[str, Any]:
		data: list[dict[str, Any]] = []
		for spec in self.cfg.models.values():
			loaded = self.active_model == spec.id and await self._healthy(spec)
			data.append(
				{
					"id": spec.id,
					"object": "model",
					"created": int(self._started),
					"owned_by": "local",
					"context_length": spec.context,
					"max_model_len": spec.context,
					"status": "loaded" if loaded else "available",
					"active": loaded,
					**({"card": spec.card} if spec.card else {}),
				}
			)
		return {"object": "list", "data": data}

	async def model_catalog(self) -> dict[str, Any]:
		"""Catálogo estándar (`redpill.local-catalog/v1`) con estado en vivo."""
		statuses: dict[str, dict[str, Any]] = {}
		for spec in self.cfg.models.values():
			loaded = self.active_model == spec.id and await self._healthy(spec)
			loading = self.loading == spec.id
			statuses[spec.id] = {
				"status": "loading" if loading else ("loaded" if loaded else "available"),
				"active": loaded,
				"loading": loading,
			}
		return build_local_catalog(self.cfg, statuses=statuses)

	@property
	def last_switch_ms(self) -> int | None:
		return self._last_switch_ms

	def status(self) -> dict[str, Any]:
		units = list(dict.fromkeys(spec.unit for spec in self.cfg.models.values()))
		paused = self._paused_sessions()
		paused_bytes = sum(int(item.get("bytes") or 0) for item in paused)
		return {
			"active_model": self.active_model,
			"loading": self.loading,
			"active_requests": dict(self.active_requests),
			"last_switch_ms": self._last_switch_ms,
			"models": list(self.cfg.models),
			"units": {unit: self._unit_state(unit) for unit in units},
			"stats": self._stats(),
			"uptime_s": int(time.time() - self._started),
			"lease": self._lease_summary(),
			"swap": {
				"phase": self._swap_phase,
				"restore_model": self._restore_model,
				"swap_id": self._swap_id,
				"last_freeze": self._last_freeze,
				"last_restore": self._last_restore,
			},
			"last_recovery": self._last_recovery,
			"paused_sessions": paused,
			"freeze": {
				"enabled": self._freeze_enabled,
				"dir": str(self._freeze_dir) if self._freeze_dir is not None else None,
				"min_free_disk_mib": self._freeze_min_free_disk_mib,
				"max_disk_mib": self._freeze_max_disk_mib,
				"ttl_hours": self._freeze_ttl_hours,
				"encryption": self._freeze_encryption,
				"key_source": self._freeze_key_source,
				"multi_session": self._freeze_multi_session,
				"save_on_turn": self._freeze_save_on_turn,
				"paused_bytes": paused_bytes,
				"paused_sessions": len(paused),
				"last_gc": self._last_gc,
			},
			"scheduler": {
				"queue_timeout_s": self._freeze_queue_timeout_s,
				"queue": self._queue_public(),
				"last_admission": self._last_admission,
			},
			"classifiers": self._classifiers_public(),
			"sessions": self._sessions_public(),
		}

	def _sessions_public(self) -> list[dict[str, Any]]:
		"""Vista unificada de sesiones activas y congeladas (D-10)."""
		out: list[dict[str, Any]] = []
		seen: set[tuple[str, str]] = set()
		for item in self._paused_sessions():
			sid = str(item.get("session_id") or "")
			mid = str(item.get("model_id") or "")
			seen.add((sid, mid))
			out.append(
				{
					**item,
					"continuity": item.get("continuity") or "session",
					"state": "frozen",
					"last_seen": item.get("last_seen") or item.get("last_used_at") or item.get("updated_at"),
				}
			)
		for mid, ref in self._active_session.items():
			sid = str(ref.get("session_id") or "")
			if (sid, mid) in seen:
				continue
			seen.add((sid, mid))
			out.append(
				{
					"session_id": sid,
					"model_id": mid,
					"continuity": ref.get("continuity", "session"),
					"bytes": int(ref.get("bytes") or 0),
					"last_seen": ref.get("last_seen"),
					"priority": ref.get("priority") or "interactive",
					"active": self.active_model == mid and bool((self._loaded_session.get(mid) or {}).get("key") == ref.get("key")),
					"state": "resident" if self.active_model == mid else "paused",
					"flavor": ref.get("flavor"),
				}
			)
		return out

	def drop_session(self, session_id: str) -> dict[str, Any]:
		"""Borra checkpoints y referencias en memoria de una sesión (D-10)."""
		sid = clean_session_id(session_id)
		if not sid:
			raise InvalidRequest("session_id debe ser texto no vacío")
		removed: list[str] = []
		if self._freeze_dir is not None and self._freeze_dir.is_dir():
			for path in sorted(self._freeze_dir.glob("kv_*.json")):
				try:
					manifest = read_manifest(path)
				except FreezeError:
					continue
				if manifest.get("session_id") != sid:
					continue
				blob_name = manifest.get("blob_file")
				blob_path = self._freeze_dir / str(blob_name) if isinstance(blob_name, str) and blob_name else None
				discard_frozen(path, blob_path)
				removed.append(path.name)
		for mid in list(self._active_session):
			if self._active_session[mid].get("session_id") == sid:
				self._active_session.pop(mid, None)
		for mid in list(self._loaded_session):
			if self._loaded_session[mid].get("session_id") == sid:
				self._loaded_session.pop(mid, None)
				self._session_dirty.pop(mid, None)
		for mid, hist in list(self._session_history.items()):
			for key in [k for k, v in hist.items() if v.get("session_id") == sid]:
				hist.pop(key, None)
		for mid in list(self._pending_restore):
			if self._pending_restore[mid].get("session_id") == sid:
				self._pending_restore.pop(mid, None)
		LOG.info("session drop %s: %d checkpoint(s)", sid, len(removed))
		return {"ok": True, "session_id": sid, "dropped": len(removed), "removed": removed}

	def _classifiers_public(self) -> dict[str, Any]:
		out: dict[str, Any] = {}
		for cid, spec in self.cfg.classifiers.items():
			metrics = self._classifier_metrics.setdefault(
				cid, {"requests": 0, "errors": 0, "last_latency_ms": None, "last_status": None}
			)
			out[cid] = {
				"adapter": spec.adapter,
				"unit": spec.unit or None,
				"unit_state": self._unit_state(spec.unit) if spec.unit else None,
				"timeout_ms": spec.timeout_ms,
				"requests": metrics["requests"],
				"errors": metrics["errors"],
				"last_latency_ms": metrics["last_latency_ms"],
				"last_status": metrics["last_status"],
			}
		return out

	# ── clasificación (D-09) ────────────────────────────────────────────

	CLASSIFY_ALLOWED_FIELDS = frozenset({"model", "input", "labels", "schema", "timeout_ms"})

	def _classifier_adapter(self, spec: ClassifierSpec) -> ClassifierAdapter:
		adapter = self._classify_adapters.get(spec.id) or self._classify_adapters.get(spec.adapter)
		if adapter is None:
			raise BackendUnavailable(f"adaptador de clasificación desconocido: {spec.adapter}")
		return adapter

	async def _ensure_classifier_ready(self, spec: ClassifierSpec, adapter: ClassifierAdapter, budget_s: float) -> None:
		loop = asyncio.get_running_loop()
		deadline = loop.time() + max(0.0, budget_s)
		if spec.unit and self._unit_state(spec.unit) != "active":
			await asyncio.to_thread(self._systemctl, "start", spec.unit)
		while True:
			remaining = deadline - loop.time()
			if remaining <= 0:
				raise ClassifyTimeout(f"classifier {spec.id} no listo en {budget_s:.2f}s")
			try:
				ok = await asyncio.wait_for(adapter.ready(spec, remaining), timeout=remaining)
			except asyncio.TimeoutError:
				raise ClassifyTimeout(f"classifier {spec.id} no listo en {budget_s:.2f}s") from None
			if ok:
				return
			if not spec.unit:
				raise BackendUnavailable(f"classifier {spec.id} no disponible")
			remaining = deadline - loop.time()
			if remaining <= 0:
				raise ClassifyTimeout(f"classifier {spec.id} no listo en {budget_s:.2f}s")
			await asyncio.sleep(min(0.25, remaining))

	async def classify(self, body: dict[str, Any]) -> dict[str, Any]:
		unknown = set(body) - self.CLASSIFY_ALLOWED_FIELDS
		if unknown:
			raise InvalidRequest(f"campos no permitidos en classify: {', '.join(sorted(unknown))}")
		model_id = body.get("model")
		if not isinstance(model_id, str) or not model_id.strip():
			raise InvalidRequest('classify requiere {"model": "<id>"}')
		value = body.get("input")
		if isinstance(value, str):
			if not value.strip():
				raise InvalidRequest("input no puede estar vacío")
		elif isinstance(value, list):
			if not value or any(not isinstance(item, str) for item in value):
				raise InvalidRequest("input lista debe contener textos no vacíos")
		else:
			raise InvalidRequest("input debe ser texto o lista")
		labels = body.get("labels")
		if labels is not None and (
			not isinstance(labels, list) or not labels or any(not isinstance(lb, str) or not lb for lb in labels)
		):
			raise InvalidRequest("labels debe ser lista no vacía de textos")
		schema = body.get("schema")
		if schema is not None and not isinstance(schema, dict):
			raise InvalidRequest("schema debe ser objeto")
		timeout_ms = body.get("timeout_ms")
		if timeout_ms is not None:
			if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or timeout_ms <= 0:
				raise InvalidRequest("timeout_ms debe ser entero > 0")
		spec = self.cfg.classifiers.get(model_id)
		if spec is None:
			raise UnknownModel(f"modelo de clasificación desconocido: {model_id}")
		metrics = self._classifier_metrics.setdefault(
			spec.id, {"requests": 0, "errors": 0, "last_latency_ms": None, "last_status": None}
		)
		metrics["requests"] += 1
		effective_ms = int(timeout_ms or spec.timeout_ms)
		budget_s = effective_ms / 1000.0
		t0 = time.monotonic()
		try:
			adapter = self._classifier_adapter(spec)
			await self._ensure_classifier_ready(spec, adapter, budget_s)
			remaining = budget_s - (time.monotonic() - t0)
			if remaining <= 0:
				raise ClassifyTimeout(f"classifier {spec.id} agotó {effective_ms} ms")
			try:
				out = await asyncio.wait_for(
					adapter.classify(spec, value, labels, schema, remaining),
					timeout=remaining,
				)
			except asyncio.TimeoutError:
				raise ClassifyTimeout(f"classifier {spec.id} agotó {effective_ms} ms") from None
			except ClassifyTimeoutError as exc:
				raise ClassifyTimeout(f"classifier {spec.id}: {exc}") from None
			except ClassifyAdapterError as exc:
				raise BackendUnavailable(f"classifier {spec.id}: {exc}") from None
			if not isinstance(out, dict) or "result" not in out:
				raise BackendUnavailable(f"classifier {spec.id}: respuesta de adaptador inválida")
		except RouterError:
			metrics["errors"] += 1
			metrics["last_status"] = "error"
			metrics["last_latency_ms"] = int((time.monotonic() - t0) * 1000)
			raise
		latency_ms = int((time.monotonic() - t0) * 1000)
		metrics["last_latency_ms"] = latency_ms
		metrics["last_status"] = "ok"
		payload: dict[str, Any] = {
			"model": spec.id,
			"latency_ms": latency_ms,
			"result": out.get("result"),
		}
		if out.get("labels") is not None:
			payload["labels"] = out.get("labels")
		if out.get("metadata") is not None:
			payload["metadata"] = out.get("metadata")
		return payload

	# ── ciclo de vida de los modelos ────────────────────────────────────

	async def _wait_idle(self, model_id: str) -> None:
		# Las peticiones se cuentan por id del cliente, pero lo que no puede
		# cortarse es el proceso: se suma todo lo que comparte unidad.
		unit = self.cfg.models[model_id].unit
		ids = [mid for mid, spec in self.cfg.models.items() if spec.unit == unit]
		timeout = max(0.0, self.cfg.idle_timeout_s)
		deadline = time.monotonic() + timeout
		while (n := sum(self.active_requests.get(mid, 0) for mid in ids)) > 0:
			if time.monotonic() >= deadline:
				raise ModelBusy(f"{model_id} tiene {n} petición(es) en vuelo; no se cambia")
			await asyncio.sleep(0.2)

	async def _stop(self, spec: ModelSpec) -> None:
		self._systemctl("stop", spec.unit)
		deadline = time.monotonic() + 30.0
		while time.monotonic() < deadline:
			if not await self._healthy(spec):
				self._bump_generation(spec)
				return
			await asyncio.sleep(0.5)
		raise BackendUnavailable(f"{spec.id} sigue respondiendo tras parar {spec.unit}")

	async def _stop_running(self, keep: str) -> None:
		"""Para cualquier otra unidad del catálogo, esté sana o a medio arrancar.

		No basta con mirar el puerto: una unidad puede estar `active` en systemd
		todavía cargando y luego robar VRAM al destino. Se para por systemd y se
		espera a que el puerto se cierre. Las entradas que comparten unidad con
		`keep` (variantes por `inject`) no se tocan.
		"""
		keep_unit = self.cfg.models[keep].unit
		for mid, spec in self.cfg.models.items():
			if mid == keep or spec.unit == keep_unit:
				continue
			self._systemctl("stop", spec.unit)
			deadline = time.monotonic() + 30.0
			while time.monotonic() < deadline:
				if not await self._healthy(spec):
					break
				await asyncio.sleep(0.5)
			if self.active_model == mid:
				self.active_model = None

	async def _wait_ready(self, spec: ModelSpec) -> None:
		deadline = time.monotonic() + max(1.0, self.cfg.load_timeout_s)
		while time.monotonic() < deadline:
			if await self._healthy(spec):
				return
			await asyncio.sleep(1.0)
		raise LoadTimeout(
			f"{spec.id} no quedó listo en {int(self.cfg.load_timeout_s)}s ({spec.unit})"
		)

	async def _same_unit_running(self, spec: ModelSpec) -> bool:
		"""True si la unidad que sirve `spec` ya está arriba (otra variante del mismo proceso)."""
		current = self.cfg.models.get(self.active_model or "")
		if current is None or current.unit != spec.unit:
			return False
		return await self._healthy(spec)

	async def ensure_model(self, model_id: str, *, lease_id: str | None = None, _bypass_lease: bool = False) -> ModelSpec:
		await self._expire_lease_if_needed()
		if not _bypass_lease and self.lease is not None:
			self._check_lease(lease_id)
		return await self._ensure_model_core(model_id)

	def _mark_restored_if_pending(self) -> None:
		if self.lease is not None and self._restore_model is not None and self.active_model == self._restore_model:
			self._restore_model = None
			self._swap_phase = "restored"
			self._persist_journal()

	async def _ensure_model_core(self, model_id: str, *, _bypass_lease: bool = False) -> ModelSpec:
		spec = self.cfg.models.get(model_id)
		if spec is None:
			raise UnknownModel(f"modelo desconocido: {model_id}")

		if self.active_model == model_id and await self._healthy(spec):
			self._mark_restored_if_pending()
			return spec
		# Varios ids pueden compartir unidad (variantes por `inject`): cambiar
		# entre ellos no es un switch, es solo otro body sobre el mismo proceso.
		if await self._same_unit_running(spec):
			self.active_model = model_id
			self._mark_restored_if_pending()
			return spec

		async with self._switch_lock:
			switch_started = time.monotonic()
			# Otra petición pudo cargarlo mientras esperábamos el lock.
			if self.active_model == model_id and await self._healthy(spec):
				self._mark_restored_if_pending()
				return spec
			if await self._same_unit_running(spec):
				self.active_model = model_id
				self._mark_restored_if_pending()
				return spec

			current = self.active_model
			if current:
				await self._wait_idle(current)

			if current and current != model_id:
				if self._freeze_enabled and self._freeze_multi_session:
					await self._checkpoint_loaded(current, reason="model_switch")
				await self._stop(self.cfg.models[current])
				self.active_model = None

			# Cualquier otra unidad encendida (p. ej. un flavor que quedó
			# arriba tras un timeout) se para antes de arrancar el destino.
			await self._stop_running(keep=model_id)

			if not await self._healthy(spec):
				self.loading = model_id
				started = time.monotonic()
				try:
					if not self._systemctl("start", spec.unit):
						raise BackendUnavailable(f"no se pudo arrancar {spec.unit}")
					await self._wait_ready(spec)
					self._bump_generation(spec)
				except Exception:
					self.loading = None
					self.active_model = None
					with contextlib.suppress(Exception):
						await self._stop(spec)
					raise
				LOG.info("cargado %s en %.0f ms", model_id, (time.monotonic() - started) * 1000)

			self.loading = None
			self.active_model = model_id
			self._last_switch_ms = int((time.monotonic() - switch_started) * 1000)
			self._mark_restored_if_pending()
			return spec

	# ── administración ──────────────────────────────────────────────────

	async def unload(self, *, force: bool = False, lease_id: str | None = None) -> dict[str, Any]:
		"""Descarga las unidades del catálogo (se van VRAM y RAM del cgroup).

		Sin `force` se niega si hay peticiones en vuelo: el contrato del router
		nunca corta una generación. Con `force` la corta. Si hay un lease activo,
		la operación exige su `lease_id` (ni `force` lo salta). El router sigue
		escuchando; el siguiente request vuelve a cargar el modelo que pidan.
		"""
		await self._expire_lease_if_needed()
		if self.lease is not None:
			self._check_lease(lease_id)
		busy = sum(self.active_requests.values())
		if busy and not force:
			raise ModelBusy(f"{busy} petición(es) en vuelo; usa force para cortarlas")
		freeze_summary = None
		if self._freeze_enabled:
			owner = str((self.lease or {}).get("owner") or "admin:unload")
			lease_id_for_freeze = str(self.lease["lease_id"]) if self.lease else None
			try:
				freeze_summary = await self._freeze_active(
					owner=owner,
					lease_id=lease_id_for_freeze,
					reason="unload",
				)
			except FreezeRefused as exc:
				raise SessionRefused(f"freeze rechazado: {exc.message}") from exc
		before = self._stats()
		was_active = self.active_model
		stopped: list[str] = []
		seen: set[str] = set()
		for spec in self.cfg.models.values():
			if spec.unit in seen:
				continue
			seen.add(spec.unit)
			await self._stop(spec)  # idempotente y espera a que el puerto cierre
			stopped.append(spec.unit)
		self.active_model = None
		self.loading = None
		self._loaded_session.clear()
		self._session_dirty.clear()
		if self.lease is not None:
			self._restore_model = was_active if was_active in self.cfg.models else None
			self._swap_phase = "unloaded"
			self._persist_journal()
		after = self._stats()
		LOG.info("unload: %d unidad(es), activo era %s", len(stopped), was_active)
		return {
			"ok": True,
			"was_active": was_active,
			"unloaded": stopped,
			"before": before,
			"after": after,
			"lease_id": lease_id if self.lease is not None else None,
			"restore_model": self._restore_model,
			"freeze": freeze_summary,
		}

	# ── placement (D-08) ────────────────────────────────────────────────

	CHAT_FORBIDDEN_DOMAIN_FIELDS = frozenset({"task", "profile", "lane", "priority"})
	PLACEMENT_DEFAULT = {"device": "any", "mode": "prefer", "wait_timeout_s": 0.0}

	def _validate_placement(self, raw: Any) -> dict[str, Any]:
		if raw is None:
			return dict(self.PLACEMENT_DEFAULT)
		if not isinstance(raw, dict):
			raise InvalidRequest("placement debe ser un objeto")
		unknown = set(raw) - {"device", "mode", "wait_timeout_s"}
		if unknown:
			raise InvalidRequest(f"placement tiene campos desconocidos: {sorted(unknown)}")
		device = raw.get("device", "any")
		mode = raw.get("mode", "prefer")
		wait = raw.get("wait_timeout_s", 0)
		if device not in ("gpu", "cpu", "any"):
			raise InvalidRequest(f"placement.device inválido: {device!r}")
		if mode not in ("require", "prefer"):
			raise InvalidRequest(f"placement.mode inválido: {mode!r}")
		if isinstance(wait, bool) or not isinstance(wait, (int, float)) or wait < 0:
			raise InvalidRequest("placement.wait_timeout_s debe ser número >= 0")
		return {"device": device, "mode": mode, "wait_timeout_s": float(wait)}

	async def resolve_placement(self, model_id: str, raw: Any = None) -> str:
		spec = self.cfg.models.get(model_id)
		if spec is None:
			raise UnknownModel(f"modelo desconocido: {model_id}")
		p = self._validate_placement(raw)
		requested = str(p["device"])
		mode = str(p["mode"])
		supported = list(spec.devices)
		if requested == "any":
			candidates = supported
		elif requested not in supported:
			if mode == "require":
				candidates = []
			else:
				candidates = supported
		elif mode == "require":
			candidates = [requested]
		else:
			candidates = [requested] + [d for d in supported if d != requested]

		def pick() -> str | None:
			for dev in candidates:
				if self._device_available(dev):
					return dev
			return None

		chosen = pick()
		if chosen is not None:
			return chosen
		wait = float(p["wait_timeout_s"])
		if wait <= 0:
			raise PlacementUnavailable(
				f"device {requested!r} no disponible para {model_id} (soportados: {supported})"
			)
		deadline = time.monotonic() + wait
		while time.monotonic() < deadline:
			await asyncio.sleep(0.05)
			chosen = pick()
			if chosen is not None:
				return chosen
		raise LoadTimeout(f"device {requested!r} no disponible para {model_id} tras {wait:.2f}s")

	# ── proxy ───────────────────────────────────────────────────────────

	_SESSION_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*:[^\s]+$")

	def _validate_session(self, session_id: str | None, continuity: str) -> str:
		if continuity not in ("none", "session"):
			raise InvalidRequest(f"continuity inválida: {continuity!r} (none|session)")
		if session_id is not None:
			sid = clean_session_id(session_id)
			if not sid or not self._SESSION_RE.match(sid):
				raise InvalidRequest(f"session_id debe ser namespaced (p. ej. 'opencode:ses_...'): {session_id!r}")
		return continuity

	async def proxy_chat(
		self,
		body: dict[str, Any],
		*,
		session_id: str | None = None,
		priority: str | None = None,
		continuity: str | None = None,
		placement: dict[str, Any] | None = None,
	) -> Response:
		model_id = str(body.get("model") or self.cfg.default_model)
		forbidden = set(body) & self.CHAT_FORBIDDEN_DOMAIN_FIELDS
		if forbidden:
			raise InvalidRequest(f"campos de dominio no permitidos en el router: {', '.join(sorted(forbidden))}")
		effective_continuity = self._validate_session(session_id, continuity or "session")
		raw_placement = placement if placement is not None else body.get("placement")
		device = await self.resolve_placement(model_id, raw_placement)
		prio = self._parse_priority(priority, default="interactive")
		if self._freeze_enabled and self._freeze_queue_timeout_s > 0 and self.lease is not None:
			await self._wait_for_gpu(prio, session_id)
		spec = await self.ensure_model(model_id)
		ref: dict[str, Any] | None = None
		if self._freeze_enabled:
			ref = self._record_session(
				model_id, body, session_id if effective_continuity == "session" else None,
				priority=prio, continuity=effective_continuity,
			)
			if model_id in self._pending_restore:
				pending = self._pending_restore[model_id]
				matches_pending = (
					ref is not None
					and pending.get("session_id") == ref.get("session_id")
					and (
						ref.get("source") == "header"
						or pending.get("prefix_hash") == ref.get("prefix_hash")
					)
				)
				if not self._freeze_multi_session or matches_pending:
					await self._restore_pending_for(model_id, reason="request")
			if ref is not None:
				await self._activate_session(model_id, ref)

		# Variantes por petición (`inject`): el router rellena lo que el cliente
		# no trae; lo que el cliente manda siempre gana.
		body = {k: v for k, v in body.items() if k != "placement"}
		if spec.inject:
			body = {**spec.inject, **body}
		# Varias entradas pueden compartir proceso: el backend conoce su
		# `model_name`, no el id de la variante.
		if spec.model_name and body.get("model") != spec.model_name:
			body["model"] = spec.model_name

		self.active_requests[model_id] += 1
		released = False

		def release() -> None:
			nonlocal released
			if not released:
				released = True
				self.active_requests[model_id] -= 1

		url = f"{spec.v1}/chat/completions"
		stream = bool(body.get("stream"))
		handed_off = False  # el stream se libera al cerrarse, no al devolverlo
		response: Response | None = None
		try:
			assert self._client is not None  # lo crea `build_app` si falta
			if stream:
				request = self._client.build_request("POST", url, json=body)
				upstream = await self._client.send(request, stream=True)
				if upstream.status_code >= 400:
					payload = await upstream.aread()
					await upstream.aclose()
					response = Response(
						payload,
						status_code=upstream.status_code,
						media_type=upstream.headers.get("content-type", "application/json"),
					)
				else:

					async def relay():
						try:
							async for chunk in upstream.aiter_raw():
								yield chunk
						finally:
							with contextlib.suppress(Exception):
								await upstream.aclose()
							release()
							if upstream.status_code < 400 and self._freeze_enabled and self._freeze_save_on_turn:
								await self._save_on_turn(model_id, ref)

					handed_off = True
					response = StreamingResponse(
						relay(),
						status_code=upstream.status_code,
						media_type=upstream.headers.get("content-type", "text/event-stream"),
						headers={
							"x-local-router-model": model_id,
							"X-Inference-Model": model_id,
							"X-Inference-Device": device,
							"X-Inference-Continuity": effective_continuity,
						},
					)
			else:
				resp = await self._client.post(url, json=body)
				response = Response(
					resp.content,
					status_code=resp.status_code,
					media_type=resp.headers.get("content-type", "application/json"),
					headers={
						"x-local-router-model": model_id,
						"X-Inference-Model": model_id,
						"X-Inference-Device": device,
						"X-Inference-Continuity": effective_continuity,
					},
				)
		finally:
			if not handed_off:
				release()
		assert response is not None
		if not stream and self._freeze_enabled and self._freeze_save_on_turn and response.status_code < 400:
			await self._save_on_turn(model_id, ref)
		return response


# ── app ─────────────────────────────────────────────────────────────────────


def build_app(
	cfg: RouterConfig,
	*,
	systemctl: SystemctlFn | None = None,
	health: HealthFn | None = None,
	client: httpx.AsyncClient | None = None,
	stats: StatsFn | None = None,
	unit_state: UnitStateFn | None = None,
	journal_path: Path | None = None,
	now: Callable[[], float] | None = None,
	classify_adapters: dict[str, ClassifierAdapter] | None = None,
	device_available: PlacementFn | None = None,
) -> Starlette:
	router = LocalRouter(
		cfg,
		systemctl=systemctl,
		health=health,
		client=client,
		stats=stats,
		unit_state=unit_state,
		journal_path=journal_path,
		now=now,
		classify_adapters=classify_adapters,
		device_available=device_available,
	)
	owns_client = client is None

	async def healthz(_request: Request) -> JSONResponse:
		return JSONResponse({"ok": True})

	async def models(_request: Request) -> JSONResponse:
		return JSONResponse(await router.catalog())

	async def model_catalog(_request: Request) -> JSONResponse:
		return JSONResponse(await router.model_catalog())

	async def status(_request: Request) -> JSONResponse:
		return JSONResponse(router.status())

	async def admin_unload(request: Request) -> Response:
		force = False
		lease_id = None
		raw = await request.body()
		if raw:
			try:
				payload = json.loads(raw)
			except Exception:  # noqa: BLE001
				return error_response(InvalidRequest("el body no es JSON"))
			if not isinstance(payload, dict):
				return error_response(InvalidRequest("el body debe ser un objeto JSON"))
			force = bool(payload.get("force"))
			lease_id = payload.get("lease_id")
			if lease_id is not None and not isinstance(lease_id, str):
				return error_response(InvalidRequest("lease_id debe ser texto"))
		try:
			return JSONResponse(await router.unload(force=force, lease_id=lease_id))
		except RouterError as exc:
			return error_response(exc)

	async def admin_load(request: Request) -> Response:
		raw = await request.body()
		try:
			payload = json.loads(raw) if raw else {}
		except Exception:  # noqa: BLE001
			return error_response(InvalidRequest("el body no es JSON"))
		if not isinstance(payload, dict):
			return error_response(InvalidRequest("el body debe ser un objeto JSON"))
		model_id = payload.get("model")
		lease_id = payload.get("lease_id")
		if not model_id:
			return error_response(InvalidRequest('el body debe ser {"model": "<id>"}'))
		if lease_id is not None and not isinstance(lease_id, str):
			return error_response(InvalidRequest("lease_id debe ser texto"))
		try:
			spec = await router.ensure_model(str(model_id), lease_id=lease_id)
		except RouterError as exc:
			return error_response(exc)
		return JSONResponse(
			{
				"ok": True,
				"model": spec.id,
				"model_name": spec.model_name,
				"port": spec.port,
				"context": spec.context,
				"switch_ms": router.last_switch_ms,
			}
		)

	async def _json_object(request: Request) -> tuple[dict[str, Any] | None, Response | None]:
		raw = await request.body()
		try:
			payload = json.loads(raw) if raw else {}
		except Exception:  # noqa: BLE001
			return None, error_response(InvalidRequest("el body no es JSON"))
		if not isinstance(payload, dict):
			return None, error_response(InvalidRequest("el body debe ser un objeto JSON"))
		return payload, None

	async def admin_lease(request: Request) -> Response:
		payload, error = await _json_object(request)
		if error is not None:
			return error
		owner = payload.get("owner")
		if not isinstance(owner, str) or not owner.strip():
			return error_response(InvalidRequest('el body debe incluir {"owner": "<texto>"}'))
		purpose = payload.get("purpose") or ""
		if not isinstance(purpose, str):
			return error_response(InvalidRequest("purpose debe ser texto"))
		ttl_raw = payload.get("ttl_s")
		try:
			ttl_s = float(ttl_raw) if ttl_raw is not None else None
		except (TypeError, ValueError):
			return error_response(InvalidRequest("ttl_s debe ser numérico"))
		priority = payload.get("priority") or "foreground"
		if not isinstance(priority, str):
			return error_response(InvalidRequest("priority debe ser texto (interactive|foreground|batch)"))
		try:
			return JSONResponse(await router.acquire_lease(owner, purpose=purpose, ttl_s=ttl_s, priority=priority))
		except RouterError as exc:
			return error_response(exc)

	async def admin_lease_renew(request: Request) -> Response:
		payload, error = await _json_object(request)
		if error is not None:
			return error
		lease_id = payload.get("lease_id")
		if not isinstance(lease_id, str) or not lease_id:
			return error_response(InvalidRequest('el body debe incluir {"lease_id": "<id>"}'))
		try:
			return JSONResponse(await router.renew_lease(lease_id))
		except RouterError as exc:
			return error_response(exc)

	async def admin_lease_release(request: Request) -> Response:
		payload, error = await _json_object(request)
		if error is not None:
			return error
		lease_id = payload.get("lease_id")
		if not isinstance(lease_id, str) or not lease_id:
			return error_response(InvalidRequest('el body debe incluir {"lease_id": "<id>"}'))
		try:
			return JSONResponse(await router.release_lease(lease_id))
		except RouterError as exc:
			return error_response(exc)

	async def admin_freeze(request: Request) -> Response:
		payload, error = await _json_object(request)
		if error is not None:
			return error
		lease_id = payload.get("lease_id")
		if lease_id is not None and not isinstance(lease_id, str):
			return error_response(InvalidRequest("lease_id debe ser texto"))
		try:
			if router.lease is not None:
				router._check_lease(lease_id)
			if not router._freeze_enabled:
				raise InvalidRequest("freeze no está habilitado en el router")
			if not router.active_model:
				raise InvalidRequest("no hay modelo activo que congelar")
			owner = str((router.lease or {}).get("owner") or "admin:freeze")
			summary = await router._freeze_active(
				owner=owner,
				lease_id=str(router.lease["lease_id"]) if router.lease else None,
				reason="admin",
			)
		except FreezeRefused as exc:
			return error_response(SessionRefused(f"freeze rechazado: {exc.message}"))
		except RouterError as exc:
			return error_response(exc)
		return JSONResponse({"ok": bool((summary or {}).get("ok")), "freeze": summary})

	async def admin_restore(request: Request) -> Response:
		payload, error = await _json_object(request)
		if error is not None:
			return error
		lease_id = payload.get("lease_id")
		if lease_id is not None and not isinstance(lease_id, str):
			return error_response(InvalidRequest("lease_id debe ser texto"))
		session_id = payload.get("session_id")
		if session_id is not None and (not isinstance(session_id, str) or not session_id):
			return error_response(InvalidRequest("session_id debe ser texto no vacío"))
		model_id = payload.get("model") or router.active_model
		if not isinstance(model_id, str) or not model_id:
			return error_response(InvalidRequest('el body debe incluir {"model": "<id>"}'))
		if not router._freeze_enabled:
			return error_response(InvalidRequest("freeze no está habilitado en el router"))
		if model_id not in router.cfg.models:
			return error_response(UnknownModel(f"modelo desconocido: {model_id}"))
		if session_id is None and model_id not in router._pending_restore:
			return error_response(SessionNotFound(f"no hay KV congelada para {model_id}"))
		try:
			spec = await router.ensure_model(model_id, lease_id=lease_id)
		except RouterError as exc:
			return error_response(exc)
		if session_id is not None:
			summary = await router._restore_parked_session(model_id, session_id, reason="admin")
			if summary is None:
				return error_response(SessionNotFound(f"no hay KV congelada de {session_id} en {model_id}"))
		else:
			summary = await router._restore_pending_for(model_id, reason="admin")
		return JSONResponse({"ok": bool((summary or {}).get("ok")), "restore": summary, "model": spec.id})

	async def admin_session_drop(request: Request) -> Response:
		payload, error = await _json_object(request)
		if error is not None:
			return error
		session_id = payload.get("session_id")
		if not isinstance(session_id, str) or not session_id.strip():
			return error_response(InvalidRequest('el body debe incluir {"session_id": "<texto>"}'))
		try:
			return JSONResponse(router.drop_session(session_id))
		except RouterError as exc:
			return error_response(exc)

	async def admin_freeze_gc(request: Request) -> Response:
		if not router._freeze_enabled:
			return error_response(InvalidRequest("freeze no está habilitado en el router"))
		gc = router._prune_freeze(reason="admin")
		return JSONResponse({"ok": True, "gc": gc, "paused_sessions": router._paused_sessions(), "freeze": router.status()["freeze"]})

	async def chat(request: Request) -> Response:
		try:
			body = await request.json()
		except Exception:  # noqa: BLE001
			return error_response(InvalidRequest("el body no es JSON"))
		if not isinstance(body, dict):
			return error_response(InvalidRequest("el body debe ser un objeto JSON"))
		try:
			session_id = request.headers.get("x-inference-session") or request.headers.get("x-redpill-session-id")
			continuity = request.headers.get("x-inference-continuity")
			if continuity is None:
				# Cliente sin cabecera (p. ej. opencode con baseURL /v1): la
				# continuidad es propiedad de la conversación, no un permiso.
				# Derivamos la sesión del prefijo estable (hasta el primer user)
				# para reutilizar KV en los turnos siguientes.
				effective_continuity = "session"
				if not session_id:
					messages = body.get("messages")
					if isinstance(messages, list) and messages:
						session_id = f"prefix:{conversation_prefix_hash(messages)[:16]}"
					else:
						effective_continuity = "none"
			elif continuity == "session" and not session_id:
				raise InvalidRequest("continuity=session requiere X-Inference-Session")
			else:
				effective_continuity = continuity
			if effective_continuity == "session" and not session_id:
				raise InvalidRequest("continuity=session requiere X-Inference-Session")
			priority = request.headers.get("x-redpill-priority")
			return await router.proxy_chat(
				body,
				session_id=session_id,
				priority=priority,
				continuity=effective_continuity,
			)
		except RouterError as exc:
			LOG.info("chat %s -> %d %s", body.get("model"), exc.status, exc.code)
			return error_response(exc)
		except Exception as exc:  # noqa: BLE001
			LOG.exception("fallo inesperado en /v1/chat/completions")
			return error_response(RouterError(f"fallo interno: {exc}"))

	async def classify(request: Request) -> Response:
		try:
			body = await request.json()
		except Exception:  # noqa: BLE001
			return error_response(InvalidRequest("el body no es JSON"))
		if not isinstance(body, dict):
			return error_response(InvalidRequest("el body debe ser un objeto JSON"))
		try:
			return JSONResponse(await router.classify(body))
		except RouterError as exc:
			LOG.info("classify %s -> %d %s", body.get("model"), exc.status, exc.code)
			return error_response(exc)
		except Exception as exc:  # noqa: BLE001
			LOG.exception("fallo inesperado en /v1/classify")
			return error_response(RouterError(f"fallo interno: {exc}"))

	@contextlib.asynccontextmanager
	async def lifespan(_app: Starlette):
		if router._client is None:
			router._client = httpx.AsyncClient(
				timeout=httpx.Timeout(connect=10.0, read=None, write=60.0, pool=60.0),
				limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
			)
		await router.adopt_existing()
		router.recover_frozen_manifests()
		await router.recover_journal()

		async def _watchdog() -> None:
			while True:
				await asyncio.sleep(1.0)
				try:
					await router.watchdog()
				except Exception:  # noqa: BLE001 — el watchdog nunca tumba el router
					LOG.exception("watchdog de lease falló")

		watch_task = asyncio.create_task(_watchdog())
		try:
			yield
		finally:
			watch_task.cancel()
			with contextlib.suppress(asyncio.CancelledError, Exception):
				await watch_task
			if owns_client and router._client is not None:
				await router._client.aclose()

	return Starlette(
		routes=[
			Route("/healthz", healthz, methods=["GET"]),
			Route("/v1/models", models, methods=["GET"]),
			Route("/v1/model-catalog", model_catalog, methods=["GET"]),
			Route("/status", status, methods=["GET"]),
			Route("/admin/lease", admin_lease, methods=["POST"]),
			Route("/admin/lease/renew", admin_lease_renew, methods=["POST"]),
			Route("/admin/lease/release", admin_lease_release, methods=["POST"]),
			Route("/admin/freeze", admin_freeze, methods=["POST"]),
			Route("/admin/freeze/gc", admin_freeze_gc, methods=["POST"]),
			Route("/admin/restore", admin_restore, methods=["POST"]),
			Route("/admin/sessions/drop", admin_session_drop, methods=["POST"]),
			Route("/admin/unload", admin_unload, methods=["POST"]),
			Route("/admin/load", admin_load, methods=["POST"]),
			Route("/v1/chat/completions", chat, methods=["POST"]),
			Route("/v1/classify", classify, methods=["POST"]),
		],
		lifespan=lifespan,
	)


# ── servidor (TCP + UDS) ────────────────────────────────────────────────────


def _make_sockets(cfg: RouterConfig) -> list[Any]:
	"""Crea los sockets de escucha del router: UDS (si `cfg.socket`) + TCP."""
	import socket as _socket

	sockets: list[Any] = []
	if cfg.socket:
		path = Path(cfg.socket)
		path.parent.mkdir(parents=True, exist_ok=True)
		with contextlib.suppress(FileNotFoundError):
			path.unlink()
		sock = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
		sock.bind(str(path))
		with contextlib.suppress(OSError):
			os.chmod(path, 0o600)
		sockets.append(sock)
	if cfg.host:
		family = _socket.AF_INET6 if ":" in cfg.host else _socket.AF_INET
		tcp = _socket.socket(family, _socket.SOCK_STREAM)
		tcp.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
		tcp.bind((cfg.host, int(cfg.port)))
		sockets.append(tcp)
	return sockets


def serve(cfg: RouterConfig, app: Any) -> None:
	"""Sirve la app por los transportes configurados (D-05)."""
	LOG.info(
		"router en %s%s · modelos: %s",
		f"http://{cfg.host}:{cfg.port}" if cfg.host else "",
		f" + uds {cfg.socket}" if cfg.socket else "",
		", ".join(cfg.models),
	)
	sockets = _make_sockets(cfg)
	try:
		server = uvicorn.Server(uvicorn.Config(app, log_level="info"))
		asyncio.run(server.serve(sockets=sockets))
	finally:
		for sock in sockets:
			with contextlib.suppress(OSError):
				sock.close()
		if cfg.socket:
			with contextlib.suppress(OSError):
				Path(cfg.socket).unlink()


# ── CLI ─────────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description="Router local de modelos (S-06 PoC)")
	parser.add_argument("--config", default=str(DEFAULT_CONFIG))
	parser.add_argument("--check", action="store_true", help="valida la config y sale")
	args = parser.parse_args(argv)

	logging.basicConfig(
		level=logging.INFO,
		format="%(asctime)s %(levelname)s %(name)s %(message)s",
	)

	try:
		cfg = load_config(Path(args.config))
	except (OSError, ValueError, SystemExit) as exc:
		LOG.error("config inválida: %s", exc)
		return 2

	if args.check:
		print(
			json.dumps(
				{
					"listen": f"{cfg.host}:{cfg.port}",
					"socket": cfg.socket or None,
					"default_model": cfg.default_model,
					"models": {
						mid: {"unit": spec.unit, "port": spec.port, "context": spec.context}
						for mid, spec in cfg.models.items()
					},
				},
				ensure_ascii=False,
				indent=2,
			)
		)
		return 0

	serve(cfg, build_app(cfg))
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
