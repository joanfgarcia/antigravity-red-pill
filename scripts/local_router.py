#!/usr/bin/env python3
"""Router local de modelos (S-06, PoC).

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

from red_pill.core.kv_freeze import (
	MANIFEST_SCHEMA,
	FreezeError,
	FreezeRefused,
	PolyStrataHibernateAdapter,
	discard_frozen,
	read_manifest,
	utc_now_iso,
	verify_manifest,
	write_manifest,
)
from red_pill.core.kv_freeze import (
	session_ref as kv_session_ref,
)
from red_pill.core.paths import get_config_dir, get_data_dir
from red_pill.local_catalog import build_local_catalog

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
		super().__init__(message, headers={"Retry-After": "5"})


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
		super().__init__(message, headers={"Retry-After": "5"})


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


class SessionNotFound(RouterError):
	status = 404
	code = "session_not_found"
	type = "invalid_request_error"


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

	@property
	def v1(self) -> str:
		return f"http://127.0.0.1:{self.port}/v1"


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
	):
		self.cfg = cfg
		self._systemctl = systemctl or systemctl_user
		self._health_override = health
		self._client = client
		self._stats = stats or default_stats
		self._unit_state = unit_state or systemctl_user_state
		self._now = now or time.time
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
		self._freeze_lock = asyncio.Lock()
		self._active_session: dict[str, dict[str, Any]] = {}
		self._session_history: dict[str, dict[str, dict[str, Any]]] = {}
		self._pending_restore: dict[str, dict[str, Any]] = {}
		self._last_freeze: dict[str, Any] | None = None
		self._last_restore: dict[str, Any] | None = None
		self._swap_id: str | None = None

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

	async def acquire_lease(self, owner: str, purpose: str = "", ttl_s: float | None = None) -> dict[str, Any]:
		await self._expire_lease_if_needed()
		if self.lease is not None:
			raise LeaseHeld(
				f"lease activo de {self.lease.get('owner') or '?'} "
				f"({self.lease.get('purpose') or 'gpu'}) hasta {self.lease.get('expires_at')}"
			)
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

	# ── freeze nativo de KV (RFC-S04 F1) ────────────────────────────────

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

	def _record_session(self, model_id: str, body: dict[str, Any], session_id: str | None) -> dict[str, Any] | None:
		spec = self.cfg.models.get(model_id)
		if spec is None:
			return None
		messages = body.get("messages") if isinstance(body, dict) else None
		ref = kv_session_ref(spec, session_id=session_id, messages=messages)
		ref = {**ref, "last_seen": self._now()}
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
	) -> dict[str, Any] | None:
		"""Congela la conversación activa del modelo cargado antes de unload.

		`FreezeRefused` (disco insuficiente) se propaga como `SessionRefused`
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
			ref = self._active_session.get(model_id)
			if not ref:
				return self._freeze_fallback(
					reason="no_active_session",
					detail="sin petición de chat previa en el router",
					model_id=model_id,
				)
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
			try:
				size = blob_path.stat().st_size
				sha = adapter.hash_fn(blob_path)
				with contextlib.suppress(OSError):
					os.chmod(blob_path, 0o600)
			except OSError as exc:
				discard_frozen(manifest_path, blob_path)
				return self._freeze_fallback(
					reason="blob_unreadable",
					detail=str(exc),
					model_id=model_id,
					session_id=ref.get("session_id"),
				)
			history = self._session_history.get(model_id, {})
			discarded = [
				str(entry.get("session_id") or "")
				for key, entry in history.items()
				if key != ref["key"] and entry.get("session_id")
			]
			warning = None
			if discarded:
				warning = (
					f"solo se congela la sesión activa; {len(discarded)} conversación(es) "
					"aparcada(s) en RAM se re-prefillarán al volver (D-19)"
				)
				LOG.warning("freeze sesión %s: %s", ref["session_id"], warning)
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
				"sha256": sha,
				"save_ms": float(saved.get("save_ms") or 0.0),
				"blob_file": ref["blob_file"],
				"created_at": created_at,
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
				"sha256": sha,
				"save_ms": float(saved.get("save_ms") or 0.0),
				"freeze_ms": elapsed_ms,
				"owner": owner,
				"lease_id": lease_id,
				"swap_id": self._swap_id,
				"created_at": created_at,
				"warning": warning,
				"discarded_sessions": discarded,
			}
			self._last_freeze = summary
			self._pending_restore[model_id] = summary
			if self.lease is not None:
				self._persist_journal()
			LOG.info(
				"freeze sesión %s (%s): %d tokens, %.1f MiB, save=%.0f ms",
				ref["session_id"],
				model_id,
				summary["tokens"],
				summary["bytes"] / (1024 * 1024),
				summary["save_ms"],
			)
			return summary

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
				out = self._restore_failure(
					summary,
					model_id,
					"manifest_invalid",
					"nombres de blob/manifiesto ausentes",
					None,
					None,
				)
				return out
			manifest_path = self._freeze_dir / manifest_name
			blob_path = self._freeze_dir / blob_name
			spec = self.cfg.models.get(model_id)
			if spec is None:
				return self._restore_failure(summary, model_id, "model_unknown", model_id, manifest_path, blob_path)
			if self._client is None:
				return self._restore_failure(summary, model_id, "client_unavailable", "", manifest_path, blob_path)
			adapter = self._adapter_for(spec)
			started = time.monotonic()
			try:
				manifest = read_manifest(manifest_path)
				mb = manifest.get("blob_file")
				if not isinstance(mb, str) or not mb or Path(mb).name != mb:
					raise FreezeError("blob_file inválido", reason="manifest_invalid")
				blob_path = self._freeze_dir / mb
				if manifest.get("session_id") != summary.get("session_id") or manifest.get("model_id") != model_id:
					raise FreezeError("sesión/modelo del manifiesto no cuadran con el pendiente", reason="manifest_mismatch")
				if manifest.get("flavor") != summary.get("flavor"):
					raise FreezeError("flavor del manifiesto no cuadra", reason="manifest_mismatch")
				fingerprint = await adapter.fingerprint()
				verify_manifest(manifest, fingerprint, blob_path, hash_fn=adapter.hash_fn)
			except FreezeError as exc:
				return self._restore_failure(summary, model_id, exc.reason, exc.message, manifest_path, blob_path)
			except Exception as exc:  # noqa: BLE001 — fail-closed, jamás restaurar raro
				return self._restore_failure(summary, model_id, "verify_error", str(exc), manifest_path, blob_path)
			try:
				restored = await adapter.restore_state(blob_path.name)
			except FreezeError as exc:
				return self._restore_failure(summary, model_id, exc.reason, exc.message, manifest_path, blob_path)
			except Exception as exc:  # noqa: BLE001
				return self._restore_failure(summary, model_id, "restore_error", str(exc), manifest_path, blob_path)
			discard_frozen(manifest_path, blob_path)
			elapsed = time.monotonic() - started
			out = {
				"ok": True,
				"status": "restored",
				"fallback": None,
				"reason": None,
				"model_id": model_id,
				"flavor": manifest.get("flavor"),
				"session_id": manifest.get("session_id"),
				"tokens": int(restored.get("tokens") or 0),
				"bytes": int(restored.get("bytes") or 0),
				"restore_ms": float(restored.get("restore_ms") or 0.0),
				"restore_s": round(elapsed, 3),
				"reason_called": reason,
				"at": self._now(),
				"swap_id": self._swap_id,
			}
			self._last_restore = out
			if self.lease is not None:
				self._persist_journal()
			LOG.info(
				"restore sesión %s (%s, %s): %d tokens, %.1f MiB, restore=%.0f ms",
				out["session_id"],
				model_id,
				reason,
				out["tokens"],
				out["bytes"] / (1024 * 1024),
				out["restore_ms"],
			)
			return out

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

	def recover_frozen_manifests(self) -> int:
		"""Carga manifiestos de disco sin journal (unload sin lease + reinicio).

		La restauración es fail-closed y bajo demanda: al cargar el modelo o en
		su primera petición, `_restore_pending_for` verifica el manifiesto y el
		blob; si no cuadra, los descarta y cae a replay.
		"""
		if not self._freeze_dir or not self._freeze_dir.is_dir():
			return 0
		loaded = 0
		for path in sorted(self._freeze_dir.glob("kv_*.json")):
			try:
				manifest = read_manifest(path)
			except FreezeError:
				continue
			model_id = manifest.get("model_id")
			if not isinstance(model_id, str) or model_id not in self.cfg.models:
				continue
			if model_id in self._pending_restore:
				continue
			blob_file = manifest.get("blob_file")
			if not isinstance(blob_file, str) or not blob_file or Path(blob_file).name != blob_file:
				continue
			self._pending_restore[model_id] = {
				"ok": True,
				"status": "frozen",
				"model_id": model_id,
				"flavor": manifest.get("flavor"),
				"session_id": manifest.get("session_id"),
				"session_source": manifest.get("session_source"),
				"prefix_hash": manifest.get("prefix_hash"),
				"blob_file": blob_file,
				"manifest_file": path.name,
				"tokens": manifest.get("tokens"),
				"bytes": manifest.get("bytes"),
				"sha256": manifest.get("sha256"),
				"owner": manifest.get("owner"),
				"swap_id": manifest.get("swap_id"),
				"created_at": manifest.get("created_at"),
			}
			loaded += 1
		return loaded

	def _paused_sessions(self) -> list[dict[str, Any]]:
		if not self._freeze_dir or not self._freeze_dir.is_dir():
			return []
		out: list[dict[str, Any]] = []
		for path in sorted(self._freeze_dir.glob("kv_*.json")):
			try:
				manifest = read_manifest(path)
			except FreezeError:
				continue
			if manifest.get("schema") != MANIFEST_SCHEMA:
				continue
			out.append(
				{
					"session_id": manifest.get("session_id"),
					"model_id": manifest.get("model_id"),
					"flavor": manifest.get("flavor"),
					"tokens": manifest.get("tokens"),
					"bytes": manifest.get("bytes"),
					"created_at": manifest.get("created_at"),
					"owner": manifest.get("owner"),
					"swap_id": manifest.get("swap_id"),
				}
			)
		out.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
		return out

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
			"paused_sessions": self._paused_sessions(),
			"freeze": {
				"enabled": self._freeze_enabled,
				"dir": str(self._freeze_dir) if self._freeze_dir is not None else None,
				"min_free_disk_mib": self._freeze_min_free_disk_mib,
			},
		}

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

	# ── proxy ───────────────────────────────────────────────────────────

	async def proxy_chat(self, body: dict[str, Any], *, session_id: str | None = None) -> Response:
		model_id = str(body.get("model") or self.cfg.default_model)
		spec = await self.ensure_model(model_id)
		if self._freeze_enabled:
			self._record_session(model_id, body, session_id)
			if model_id in self._pending_restore:
				await self._restore_pending_for(model_id, reason="request")

		# Variantes por petición (`inject`): el router rellena lo que el cliente
		# no trae; lo que el cliente manda siempre gana.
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
		try:
			assert self._client is not None  # lo crea `build_app` si falta
			if stream:
				request = self._client.build_request("POST", url, json=body)
				upstream = await self._client.send(request, stream=True)
				if upstream.status_code >= 400:
					payload = await upstream.aread()
					await upstream.aclose()
					return Response(
						payload,
						status_code=upstream.status_code,
						media_type=upstream.headers.get("content-type", "application/json"),
					)

				async def relay():
					try:
						async for chunk in upstream.aiter_raw():
							yield chunk
					finally:
						with contextlib.suppress(Exception):
							await upstream.aclose()
						release()

				handed_off = True
				return StreamingResponse(
					relay(),
					status_code=upstream.status_code,
					media_type=upstream.headers.get("content-type", "text/event-stream"),
					headers={"x-local-router-model": model_id},
				)

			resp = await self._client.post(url, json=body)
			return Response(
				resp.content,
				status_code=resp.status_code,
				media_type=resp.headers.get("content-type", "application/json"),
				headers={"x-local-router-model": model_id},
			)
		finally:
			if not handed_off:
				release()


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
		try:
			return JSONResponse(await router.acquire_lease(owner, purpose=purpose, ttl_s=ttl_s))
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
		model_id = payload.get("model") or router.active_model
		if not isinstance(model_id, str) or not model_id:
			return error_response(InvalidRequest('el body debe incluir {"model": "<id>"}'))
		if not router._freeze_enabled:
			return error_response(InvalidRequest("freeze no está habilitado en el router"))
		if model_id not in router.cfg.models:
			return error_response(UnknownModel(f"modelo desconocido: {model_id}"))
		if model_id not in router._pending_restore:
			return error_response(SessionNotFound(f"no hay KV congelada para {model_id}"))
		try:
			spec = await router.ensure_model(model_id, lease_id=lease_id)
		except RouterError as exc:
			return error_response(exc)
		summary = await router._restore_pending_for(model_id, reason="admin")
		return JSONResponse({"ok": bool((summary or {}).get("ok")), "restore": summary, "model": spec.id})

	async def chat(request: Request) -> Response:
		try:
			body = await request.json()
		except Exception:  # noqa: BLE001
			return error_response(InvalidRequest("el body no es JSON"))
		if not isinstance(body, dict):
			return error_response(InvalidRequest("el body debe ser un objeto JSON"))
		try:
			session_id = request.headers.get("x-redpill-session-id")
			return await router.proxy_chat(body, session_id=session_id)
		except RouterError as exc:
			LOG.info("chat %s -> %d %s", body.get("model"), exc.status, exc.code)
			return error_response(exc)
		except Exception as exc:  # noqa: BLE001
			LOG.exception("fallo inesperado en /v1/chat/completions")
			return error_response(RouterError(f"fallo interno: {exc}"))

	@contextlib.asynccontextmanager
	async def lifespan(_app: Starlette):
		if router._client is None:
			router._client = httpx.AsyncClient(
				timeout=httpx.Timeout(connect=10.0, read=None, write=60.0, pool=60.0),
				limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
			)
		await router.adopt_existing()
		await router.recover_journal()
		router.recover_frozen_manifests()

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
			Route("/admin/restore", admin_restore, methods=["POST"]),
			Route("/admin/unload", admin_unload, methods=["POST"]),
			Route("/admin/load", admin_load, methods=["POST"]),
			Route("/v1/chat/completions", chat, methods=["POST"]),
		],
		lifespan=lifespan,
	)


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

	LOG.info(
		"router en http://%s:%d · modelos: %s",
		cfg.host,
		cfg.port,
		", ".join(cfg.models),
	)
	uvicorn.run(build_app(cfg), host=cfg.host, port=cfg.port, log_level="info")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
