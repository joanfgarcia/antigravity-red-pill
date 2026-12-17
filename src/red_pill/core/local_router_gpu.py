"""Cliente mínimo del lease de GPU del router local (RFC-S04 F0).

Habla HTTP con `redpill-local-router` (127.0.0.1:8780) usando solo stdlib:
lease exclusivo, renew, release (que restaura el modelo previo si hizo falta) y
administración de load/unload. Los jobs y `gen_cli` (vía su propia copia
stdlib) son los clientes; el router es el árbitro único de la GPU.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

DEFAULT_LOCAL_ROUTER_URL = "http://127.0.0.1:8780"


class GpuLeaseError(RuntimeError):
	def __init__(self, message: str, *, status: int | None = None, code: str | None = None):
		super().__init__(message)
		self.message = message
		self.status = status
		self.code = code or ""


class GpuLeaseBusy(GpuLeaseError):
	"""409 lease_held / model_busy: otro consumidor tiene la GPU."""


class GpuLeaseUnavailable(GpuLeaseError):
	"""Router caído o 5xx: el recurso no está disponible ahora."""


class GpuLeaseInvalid(GpuLeaseError):
	"""409 lease_invalid u otro 4xx no reintentable (p. ej. lease_id inválido)."""


def router_url() -> str:
	try:
		import red_pill.config as cfg

		url = str(getattr(cfg, "LOCAL_ROUTER_URL", "") or "").strip()
	except Exception:  # noqa: BLE001 — sin config, default local
		url = ""
	return (url or DEFAULT_LOCAL_ROUTER_URL).rstrip("/")


def _error_from_http(exc: urllib.error.HTTPError) -> GpuLeaseError:
	try:
		raw = exc.read().decode("utf-8", "replace")
		data = json.loads(raw)
		err = data.get("error") if isinstance(data, dict) else {}
		code = str(err.get("code") or "") if isinstance(err, dict) else ""
		message = str(err.get("message") or raw[:300]) if isinstance(err, dict) else raw[:300]
	except Exception:  # noqa: BLE001
		code, message = "", str(exc)
	status = int(getattr(exc, "code", 0) or 0)
	text = f"router local HTTP {status} {code}: {message}"
	if status == 409 and code in ("lease_held", "model_busy"):
		return GpuLeaseBusy(text, status=status, code=code)
	if status == 409 and code == "lease_invalid":
		return GpuLeaseInvalid(text, status=status, code=code)
	if status >= 500:
		return GpuLeaseUnavailable(text, status=status, code=code)
	return GpuLeaseError(text, status=status, code=code)


def _request(method: str, path: str, payload: dict[str, Any] | None = None, *, base_url: str | None = None, timeout: float = 10.0) -> dict[str, Any]:
	base = (base_url or router_url()).rstrip("/")
	data = json.dumps(payload if payload is not None else {}).encode("utf-8")
	req = urllib.request.Request(
		f"{base}{path}",
		data=data,
		method=method,
		headers={"Content-Type": "application/json", "Accept": "application/json"},
	)
	try:
		with urllib.request.urlopen(req, timeout=timeout) as resp:
			raw = resp.read().decode("utf-8", "replace")
	except urllib.error.HTTPError as exc:
		raise _error_from_http(exc) from None
	except (urllib.error.URLError, OSError, TimeoutError) as exc:
		raise GpuLeaseUnavailable(f"router local inalcanzable en {base}: {exc}") from None
	try:
		parsed = json.loads(raw)
	except ValueError:
		return {"ok": True, "_raw": raw}
	return parsed if isinstance(parsed, dict) else {"ok": True, "_raw": parsed}


def lease_acquire(
	owner: str,
	*,
	purpose: str = "",
	ttl_s: float | None = None,
	base_url: str | None = None,
	timeout: float = 10.0,
) -> dict[str, Any]:
	body: dict[str, Any] = {"owner": owner, "purpose": purpose}
	if ttl_s is not None:
		body["ttl_s"] = float(ttl_s)
	return _request("POST", "/admin/lease", body, base_url=base_url, timeout=timeout)


def lease_renew(lease_id: str, *, base_url: str | None = None, timeout: float = 10.0) -> dict[str, Any]:
	return _request("POST", "/admin/lease/renew", {"lease_id": lease_id}, base_url=base_url, timeout=timeout)


def lease_release(lease_id: str, *, base_url: str | None = None, timeout: float = 300.0) -> dict[str, Any]:
	return _request("POST", "/admin/lease/release", {"lease_id": lease_id}, base_url=base_url, timeout=timeout)


def router_unload(lease_id: str, *, base_url: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
	return _request("POST", "/admin/unload", {"lease_id": lease_id}, base_url=base_url, timeout=timeout)


def router_load(model_id: str, lease_id: str | None = None, *, base_url: str | None = None, timeout: float = 300.0) -> dict[str, Any]:
	body: dict[str, Any] = {"model": model_id}
	if lease_id:
		body["lease_id"] = lease_id
	return _request("POST", "/admin/load", body, base_url=base_url, timeout=timeout)


def router_status(*, base_url: str | None = None, timeout: float = 5.0) -> dict[str, Any]:
	base = (base_url or router_url()).rstrip("/")
	try:
		with urllib.request.urlopen(f"{base}/status", timeout=timeout) as resp:
			raw = resp.read().decode("utf-8", "replace")
	except urllib.error.HTTPError as exc:
		raise _error_from_http(exc) from None
	except (urllib.error.URLError, OSError, TimeoutError) as exc:
		raise GpuLeaseUnavailable(f"router local inalcanzable en {base}: {exc}") from None
	try:
		parsed = json.loads(raw)
	except ValueError:
		return {}
	return parsed if isinstance(parsed, dict) else {}
