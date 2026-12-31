"""Cliente del lease de GPU del router local (RFC-S04 F0 / RFC-INFER-001 R2).

Fachada mínima sobre ``InferenceClient`` para los drivers de job: lease
exclusivo, renew, release (que restaura el modelo previo si hizo falta) y
administración de load/unload/status. No abre HTTP/UDS por su cuenta: el seam
``inference_client`` es el único transporte contra el router.
"""

from __future__ import annotations

from typing import Any

from red_pill.core.inference_client import InferenceClient, InferenceError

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


def _wrap_error(exc: InferenceError) -> GpuLeaseError:
	status = exc.status
	code = str(exc.code or "")
	text = f"router local HTTP {status} {code}: {exc.message}"
	if status == 409 and code in ("lease_held", "model_busy"):
		return GpuLeaseBusy(text, status=status, code=code)
	if status == 409 and code == "lease_invalid":
		return GpuLeaseInvalid(text, status=status, code=code)
	if status is None or (status >= 500):
		return GpuLeaseUnavailable(text, status=status, code=code)
	return GpuLeaseError(text, status=status, code=code)


def _client(*, base_url: str | None = None, timeout: float = 10.0) -> InferenceClient:
	if base_url:
		return InferenceClient(base_url=base_url.rstrip("/"), timeout=timeout)
	return InferenceClient(timeout=timeout)


def lease_acquire(
	owner: str,
	*,
	purpose: str = "",
	ttl_s: float | None = None,
	base_url: str | None = None,
	timeout: float = 10.0,
) -> dict[str, Any]:
	try:
		resp = _client(base_url=base_url, timeout=timeout).lease_acquire(
			owner,
			purpose=purpose,
			ttl_s=float(ttl_s) if ttl_s is not None else None,
			timeout=timeout,
		)
	except InferenceError as exc:
		raise _wrap_error(exc) from None
	return dict(resp)


def lease_renew(lease_id: str, *, base_url: str | None = None, timeout: float = 10.0) -> dict[str, Any]:
	try:
		return dict(_client(base_url=base_url, timeout=timeout).lease_renew(lease_id, timeout=timeout))
	except InferenceError as exc:
		raise _wrap_error(exc) from None


def lease_release(lease_id: str, *, base_url: str | None = None, timeout: float = 300.0) -> dict[str, Any]:
	try:
		return dict(_client(base_url=base_url, timeout=timeout).lease_release(lease_id, timeout=timeout))
	except InferenceError as exc:
		raise _wrap_error(exc) from None


def router_unload(lease_id: str, *, base_url: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
	try:
		return dict(_client(base_url=base_url, timeout=timeout).unload(lease_id=lease_id, timeout=timeout))
	except InferenceError as exc:
		raise _wrap_error(exc) from None


def router_load(model_id: str, lease_id: str | None = None, *, base_url: str | None = None, timeout: float = 300.0) -> dict[str, Any]:
	try:
		return dict(_client(base_url=base_url, timeout=timeout).load(model_id, lease_id=lease_id, timeout=timeout))
	except InferenceError as exc:
		raise _wrap_error(exc) from None


def router_status(*, base_url: str | None = None, timeout: float = 5.0) -> dict[str, Any]:
	try:
		return dict(_client(base_url=base_url, timeout=timeout).status(timeout=timeout))
	except InferenceError as exc:
		raise _wrap_error(exc) from None
