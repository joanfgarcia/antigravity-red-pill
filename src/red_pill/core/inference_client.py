"""Cliente único de inferencia local (RFC-INFER-001 §4.0.4, D-11 R0).

Seam de red-pill contra el contrato del router local: chat (JSON/SSE),
herramientas, timeout, sesión/continuidad, placement, classify, lease y admin.
No importa nada de red-pill ni del paquete del router; habla HTTP por UDS
(default) o TCP loopback (opcional) y no carga motores ni modelos.

Todo error del router se normaliza a ``InferenceError`` con ``status``/``code``/
``type``/``retry_after``. Los errores de validación local usan
``code="invalid_request"`` y ``status=None`` (no llegaron a la red).
"""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import urllib.parse
from collections.abc import Iterator
from typing import Any

# Contrato congelado §4.0.4 (copia deliberada, sin importar local_router.*).
CONTRACT_VERSION = "2026-12-31"

SESSION_HEADER = "X-Inference-Session"
CONTINUITY_HEADER = "X-Inference-Continuity"
CONTINUITY_VALUES = ("none", "session")
CONTINUITY_DEFAULT = "none"

RESPONSE_MODEL_HEADER = "X-Inference-Model"
RESPONSE_DEVICE_HEADER = "X-Inference-Device"
RESPONSE_CONTINUITY_HEADER = "X-Inference-Continuity"

HEALTHZ_ENDPOINT = "/healthz"
MODELS_ENDPOINT = "/v1/models"
MODEL_CATALOG_ENDPOINT = "/v1/model-catalog"
CHAT_ENDPOINT = "/v1/chat/completions"
CLASSIFY_ENDPOINT = "/v1/classify"
STATUS_ENDPOINT = "/status"

ADMIN_LEASE_ENDPOINT = "/admin/lease"
ADMIN_LEASE_RENEW_ENDPOINT = "/admin/lease/renew"
ADMIN_LEASE_RELEASE_ENDPOINT = "/admin/lease/release"
ADMIN_LOAD_ENDPOINT = "/admin/load"
ADMIN_UNLOAD_ENDPOINT = "/admin/unload"
ADMIN_FREEZE_ENDPOINT = "/admin/freeze"
ADMIN_FREEZE_GC_ENDPOINT = "/admin/freeze/gc"
ADMIN_RESTORE_ENDPOINT = "/admin/restore"
ADMIN_SESSION_DROP_ENDPOINT = "/admin/sessions/drop"

CHAT_ALLOWED_FIELDS = frozenset(
	{
		"stream",
		"temperature",
		"max_tokens",
		"top_p",
		"top_k",
		"min_p",
		"stop",
		"seed",
		"response_format",
		"tools",
		"tool_choice",
		"thinking",
		"reasoning_effort",
		"chat_template_kwargs",
		"repeat_penalty",
		"repeat_last_n",
		"metadata",
	}
)
CHAT_FORBIDDEN_DOMAIN_FIELDS = frozenset({"task", "profile", "lane", "priority"})
PLACEMENT_DEVICES = ("gpu", "cpu", "any")
PLACEMENT_MODES = ("require", "prefer")

DEFAULT_TIMEOUT_S = 600.0
DEFAULT_CLASSIFY_GRACE_S = 2.0
_SESSION_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*:[^\s]+$")
_UNSET = object()


class InferenceError(RuntimeError):
	"""Error estable del contrato de inferencia local."""

	def __init__(
		self,
		message: str,
		*,
		status: int | None = None,
		code: str = "internal_error",
		type: str = "server_error",
		retry_after: int | float | None = None,
		headers: dict[str, str] | None = None,
		body: Any = None,
	) -> None:
		super().__init__(message)
		self.message = message
		self.status = status
		self.code = code
		self.type = type
		self.retry_after = retry_after
		self.headers = headers or {}
		self.body = body

	def __str__(self) -> str:
		prefix: list[str] = []
		if self.status is not None:
			prefix.append(f"HTTP {self.status}")
		if self.code:
			prefix.append(self.code)
		return f"{' '.join(prefix)}: {self.message}" if prefix else self.message


class InferenceTimeout(InferenceError):
	"""Timeout de cliente (conexión o lectura)."""

	def __init__(self, message: str) -> None:
		super().__init__(message, status=None, code="timeout", type="timeout_error")


class InferenceUnavailable(InferenceError):
	"""Router inalcanzable o conexión rota antes de respuesta."""

	def __init__(self, message: str) -> None:
		super().__init__(message, status=None, code="unavailable", type="connection_error")


class InferenceResponse(dict[str, Any]):
	"""Dict JSON de respuesta con las cabeceras HTTP en ``.headers``."""

	def __init__(self, payload: dict[str, Any], headers: dict[str, str] | None = None) -> None:
		super().__init__(payload)
		self.headers: dict[str, str] = headers or {}


class _UnixHTTPConnection(http.client.HTTPConnection):
	def __init__(self, path: str, timeout: float) -> None:
		super().__init__("localhost", timeout=timeout)
		self._socket_path = path

	def connect(self) -> None:
		sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
		sock.settimeout(self.timeout)
		try:
			sock.connect(self._socket_path)
		except Exception:
			sock.close()
			raise
		self.sock = sock


def default_socket_path() -> str:
	"""Ruta UDS por defecto (override: ``REDPILL_ROUTER_SOCKET``)."""

	explicit = (os.getenv("REDPILL_ROUTER_SOCKET") or "").strip()
	if explicit:
		return explicit
	runtime_dir = (os.getenv("XDG_RUNTIME_DIR") or "").strip() or f"/run/user/{os.getuid()}"
	return os.path.join(runtime_dir, "red-pill", "local_router.sock")


def _invalid(message: str) -> InferenceError:
	return InferenceError(message, status=None, code="invalid_request", type="invalid_request_error")


def _validate_nonempty_str(value: Any, field: str) -> str:
	if not isinstance(value, str) or not value.strip():
		raise _invalid(f"{field} debe ser texto no vacío")
	return value


def _validate_session_id(value: Any) -> str:
	text = _validate_nonempty_str(value, "session_id")
	if not _SESSION_RE.match(text):
		raise _invalid(f"session_id debe ser namespaced (p. ej. 'opencode:ses_...'): {text!r}")
	return text


def _validate_continuity(value: Any) -> str:
	if value not in CONTINUITY_VALUES:
		raise _invalid(f"continuity debe ser uno de {CONTINUITY_VALUES}: {value!r}")
	return str(value)


def _validate_timeout(value: Any, field: str = "timeout") -> float:
	if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
		raise _invalid(f"{field} debe ser número > 0")
	return float(value)


def _normalize_placement(raw: Any) -> dict[str, Any] | None:
	if raw is None:
		return None
	if not isinstance(raw, dict):
		raise _invalid("placement debe ser un objeto")
	unknown = set(raw) - {"device", "mode", "wait_timeout_s"}
	if unknown:
		raise _invalid(f"placement tiene campos desconocidos: {sorted(unknown)}")
	device = raw.get("device", "any")
	mode = raw.get("mode", "prefer")
	wait = raw.get("wait_timeout_s", 0)
	if device not in PLACEMENT_DEVICES:
		raise _invalid(f"placement.device debe ser uno de {PLACEMENT_DEVICES}: {device!r}")
	if mode not in PLACEMENT_MODES:
		raise _invalid(f"placement.mode debe ser uno de {PLACEMENT_MODES}: {mode!r}")
	if isinstance(wait, bool) or not isinstance(wait, (int, float)) or wait < 0:
		raise _invalid("placement.wait_timeout_s debe ser número >= 0")
	return {"device": device, "mode": mode, "wait_timeout_s": wait}


def _parse_retry_after(value: str | None) -> int | float | None:
	if value is None:
		return None
	text = value.strip()
	if not text:
		return None
	try:
		number = float(text)
	except ValueError:
		return None
	if number < 0:
		return None
	return int(number) if number.is_integer() else number


def _headers_dict(resp: http.client.HTTPResponse) -> dict[str, str]:
	out: dict[str, str] = {}
	for key, value in resp.getheaders():
		out[key.lower()] = value
	return out


def _error_from_response(status: int, raw: bytes, headers: dict[str, str]) -> InferenceError:
	text = raw.decode("utf-8", "replace")
	parsed: Any
	try:
		parsed = json.loads(text) if text else None
	except ValueError:
		parsed = None
	code = "http_error"
	type_ = "invalid_request_error" if status < 500 else "server_error"
	message = text[:1000] or f"HTTP {status}"
	body: Any = text[:2000]
	if isinstance(parsed, dict):
		body = parsed
		err = parsed.get("error")
		if isinstance(err, dict):
			code = str(err.get("code") or code)
			type_ = str(err.get("type") or type_)
			message = str(err.get("message") or message)
		elif isinstance(err, str):
			message = err
	return InferenceError(
		message,
		status=status,
		code=code,
		type=type_,
		retry_after=_parse_retry_after(headers.get("retry-after")),
		headers=headers,
		body=body,
	)


class InferenceClient:
	"""Cliente síncrono del contrato cliente ↔ router local.

	Transporte: ``socket_path`` (UDS, default) o ``base_url`` (TCP loopback,
	p. ej. ``http://127.0.0.1:8780``). Si no se pasa ninguno, usa
	``REDPILL_ROUTER_SOCKET``/``default_socket_path()``; ``REDPILL_ROUTER_URL``
	permite el override TCP.
	"""

	def __init__(
		self,
		*,
		socket_path: str | None = None,
		base_url: str | None = None,
		timeout: float = DEFAULT_TIMEOUT_S,
		session_id: str | None = None,
		continuity: str = CONTINUITY_DEFAULT,
	) -> None:
		if socket_path is not None and base_url is not None:
			raise ValueError("usa socket_path (UDS) o base_url (TCP), no ambos")
		if socket_path is None and base_url is None:
			env_socket = (os.getenv("REDPILL_ROUTER_SOCKET") or "").strip()
			env_url = (os.getenv("REDPILL_ROUTER_URL") or "").strip()
			if env_socket:
				socket_path = env_socket
			elif env_url:
				base_url = env_url
			else:
				socket_path = default_socket_path()
		self.socket_path = socket_path
		self.base_url = base_url.rstrip("/") if base_url else None
		self.timeout = _validate_timeout(timeout)
		self.session_id = _validate_session_id(session_id) if session_id is not None else None
		self.continuity = _validate_continuity(continuity)

		if self.base_url is not None:
			parts = urllib.parse.urlsplit(self.base_url)
			if parts.scheme != "http" or not parts.hostname:
				raise ValueError(f"base_url debe ser http://host:puerto: {self.base_url!r}")
			if parts.path not in ("", "/"):
				raise ValueError("base_url no debe incluir path")
			self._tcp_host = parts.hostname
			self._tcp_port = parts.port or 80
		else:
			self._tcp_host = ""
			self._tcp_port = 0

	# ── Transporte ────────────────────────────────────────────────────────

	def _connect(self, timeout: float) -> http.client.HTTPConnection:
		if self.socket_path is not None:
			return _UnixHTTPConnection(self.socket_path, timeout)
		return http.client.HTTPConnection(self._tcp_host, self._tcp_port, timeout=timeout)

	def _open_stream(
		self,
		method: str,
		path: str,
		*,
		body: dict[str, Any] | None,
		headers: dict[str, str] | None,
		timeout: float,
	) -> tuple[http.client.HTTPResponse, http.client.HTTPConnection]:
		merged = {"Accept": "text/event-stream"}
		if headers:
			merged.update(headers)
		data: bytes | None = None
		if body is not None:
			data = json.dumps(body, ensure_ascii=False).encode("utf-8")
			merged.setdefault("Content-Type", "application/json")
		conn = self._connect(timeout)
		try:
			conn.request(method, path, body=data, headers=merged)
			resp = conn.getresponse()
		except TimeoutError as exc:
			conn.close()
			raise InferenceTimeout(f"timeout de cliente tras {timeout:.2f}s en {method} {path}") from exc
		except (OSError, http.client.HTTPException) as exc:
			conn.close()
			raise InferenceUnavailable(f"router inalcanzable en {self._endpoint_label()} ({method} {path}): {exc}") from exc

		if 200 <= resp.status < 300:
			return resp, conn
		headers_lower = _headers_dict(resp)
		try:
			raw = resp.read()
		except TimeoutError as exc:
			raise InferenceTimeout(f"timeout de lectura tras {timeout:.2f}s en {method} {path}") from exc
		except (OSError, http.client.HTTPException) as exc:
			raise InferenceUnavailable(f"conexión rota leyendo {method} {path}: {exc}") from exc
		finally:
			conn.close()
		raise _error_from_response(resp.status, raw, headers_lower)

	def _endpoint_label(self) -> str:
		return self.socket_path if self.socket_path is not None else (self.base_url or "")

	def _request_json_raw(
		self,
		method: str,
		path: str,
		*,
		body: dict[str, Any] | None = None,
		headers: dict[str, str] | None = None,
		timeout: float | None = None,
	) -> InferenceResponse:
		effective_timeout = self.timeout if timeout is None else _validate_timeout(timeout)
		merged = {"Accept": "application/json"}
		if headers:
			merged.update(headers)
		data: bytes | None = None
		if body is not None:
			data = json.dumps(body, ensure_ascii=False).encode("utf-8")
			merged.setdefault("Content-Type", "application/json")
		conn = self._connect(effective_timeout)
		try:
			try:
				conn.request(method, path, body=data, headers=merged)
				resp = conn.getresponse()
			except TimeoutError as exc:
				raise InferenceTimeout(f"timeout de cliente tras {effective_timeout:.2f}s en {method} {path}") from exc
			except (OSError, http.client.HTTPException) as exc:
				raise InferenceUnavailable(f"router inalcanzable en {self._endpoint_label()} ({method} {path}): {exc}") from exc
			headers_lower = _headers_dict(resp)
			status = resp.status
			try:
				raw = resp.read()
			except TimeoutError as exc:
				raise InferenceTimeout(f"timeout de lectura tras {effective_timeout:.2f}s en {method} {path}") from exc
			except (OSError, http.client.HTTPException) as exc:
				raise InferenceUnavailable(f"conexión rota leyendo {method} {path}: {exc}") from exc
		finally:
			conn.close()
		if status >= 400:
			raise _error_from_response(status, raw, headers_lower)
		try:
			parsed = json.loads(raw.decode("utf-8")) if raw else {}
		except (UnicodeDecodeError, ValueError) as exc:
			raise InferenceError(
				f"respuesta no JSON en {method} {path}: {raw[:300]!r}",
				status=status,
				code="invalid_response",
				type="server_error",
				headers=headers_lower,
				body=raw[:1000],
			) from exc
		if not isinstance(parsed, dict):
			raise InferenceError(
				f"respuesta JSON no objeto en {method} {path}",
				status=status,
				code="invalid_response",
				type="server_error",
				headers=headers_lower,
				body=parsed,
			)
		return InferenceResponse(parsed, headers_lower)

	# ── Cabeceras de sesión/continuidad ───────────────────────────────────

	def _attribution_headers(
		self,
		*,
		session_id: Any = _UNSET,
		continuity: str | None = None,
	) -> dict[str, str]:
		effective_session: str | None
		if session_id is _UNSET:
			effective_session = self.session_id
		elif session_id is None:
			effective_session = None
		else:
			effective_session = _validate_session_id(session_id)
		effective_continuity = self.continuity if continuity is None else _validate_continuity(continuity)
		if effective_continuity == "session" and not effective_session:
			raise _invalid("continuity=session requiere X-Inference-Session")
		headers = {CONTINUITY_HEADER: effective_continuity}
		if effective_session:
			headers[SESSION_HEADER] = effective_session
		return headers

	# ── Chat ──────────────────────────────────────────────────────────────

	def chat(
		self,
		messages: list[dict[str, Any]],
		*,
		model: str,
		stream: bool = False,
		timeout: float | None = None,
		session_id: Any = _UNSET,
		continuity: str | None = None,
		placement: dict[str, Any] | None = None,
		**params: Any,
	) -> InferenceResponse | Iterator[InferenceResponse]:
		"""POST /v1/chat/completions.

		``model`` es el model_id del router (obligatorio); red-pill resuelve
		task→model_id fuera del cliente. ``stream=True`` devuelve un iterador de
		eventos SSE ya parseados (dicts JSON; ``[DONE]`` no se emite).
		"""

		_validate_nonempty_str(model, "model")
		if not isinstance(messages, list) or not messages:
			raise _invalid("messages debe ser una lista no vacía")
		for index, message in enumerate(messages):
			if not isinstance(message, dict) or not message.get("role"):
				raise _invalid(f"messages[{index}] debe ser un objeto con role")
		for key in params:
			if key in CHAT_FORBIDDEN_DOMAIN_FIELDS or key not in CHAT_ALLOWED_FIELDS:
				raise _invalid(f"campo no permitido en chat: {key!r}")
		if not isinstance(stream, bool):
			raise _invalid("stream debe ser booleano")
		payload: dict[str, Any] = {"model": model, "messages": messages}
		if stream:
			payload["stream"] = True
		for key, value in params.items():
			if value is not None:
				payload[key] = value
		normalized_placement = _normalize_placement(placement)
		if normalized_placement is not None:
			payload["placement"] = normalized_placement
		headers = self._attribution_headers(session_id=session_id, continuity=continuity)
		effective_timeout = self.timeout if timeout is None else _validate_timeout(timeout)

		if stream:
			resp, conn = self._open_stream(
				"POST",
				CHAT_ENDPOINT,
				body=payload,
				headers=headers,
				timeout=effective_timeout,
			)
			return self._iter_sse(resp, conn)

		# No-stream: reutiliza el camino JSON común para leer/parsear/cerrar.
		return self._request_json_raw(
			"POST",
			CHAT_ENDPOINT,
			body=payload,
			headers=headers,
			timeout=effective_timeout,
		)

	def _iter_sse(self, resp: http.client.HTTPResponse, conn: http.client.HTTPConnection) -> Iterator[InferenceResponse]:
		headers = _headers_dict(resp)
		try:
			data_lines: list[str] = []
			while True:
				try:
					line = resp.readline()
				except TimeoutError as exc:
					raise InferenceTimeout("timeout leyendo stream SSE") from exc
				except (OSError, http.client.HTTPException) as exc:
					raise InferenceUnavailable(f"stream SSE cortado: {exc}") from exc
				if not line:
					break
				text = line.decode("utf-8", "replace").rstrip("\r\n")
				if text == "":
					if not data_lines:
						continue
					raw_event = "\n".join(data_lines)
					data_lines.clear()
					if raw_event.strip() == "[DONE]":
						return
					try:
						event = json.loads(raw_event)
					except ValueError as exc:
						raise InferenceError(
							f"evento SSE no JSON: {raw_event[:200]!r}",
							status=resp.status,
							code="invalid_response",
							type="server_error",
							headers=headers,
						) from exc
					if isinstance(event, dict) and isinstance(event.get("error"), dict):
						err = event["error"]
						raise InferenceError(
							str(err.get("message") or "error en stream SSE"),
							status=None,
							code=str(err.get("code") or "backend_unavailable"),
							type=str(err.get("type") or "server_error"),
							headers=headers,
							body=event,
						)
					yield InferenceResponse(event if isinstance(event, dict) else {"data": event}, headers)
				elif text.startswith(":"):
					continue
				elif text.startswith("data:"):
					value = text[5:]
					if value.startswith(" "):
						value = value[1:]
					data_lines.append(value)
			if data_lines:
				raw_event = "\n".join(data_lines)
				if raw_event.strip() != "[DONE]":
					try:
						event = json.loads(raw_event)
					except ValueError as exc:
						raise InferenceError(
							f"evento SSE final no JSON: {raw_event[:200]!r}",
							status=resp.status,
							code="invalid_response",
							type="server_error",
							headers=headers,
						) from exc
					yield InferenceResponse(event if isinstance(event, dict) else {"data": event}, headers)
		finally:
			conn.close()

	def generate(
		self,
		prompt: str,
		*,
		model: str,
		system: str | None = None,
		timeout: float | None = None,
		session_id: Any = _UNSET,
		continuity: str | None = None,
		**params: Any,
	) -> str:
		"""Conveniencia: chat no-stream con un solo turno user → texto."""

		if not isinstance(prompt, str):
			raise _invalid("prompt debe ser texto")
		messages: list[dict[str, Any]] = []
		if system is not None:
			messages.append({"role": "system", "content": system})
		messages.append({"role": "user", "content": prompt})
		if params.pop("stream", False):
			raise _invalid("generate no soporta stream; usa chat(..., stream=True)")
		response = self.chat(
			messages,
			model=model,
			stream=False,
			timeout=timeout,
			session_id=session_id,
			continuity=continuity,
			**params,
		)
		assert isinstance(response, InferenceResponse)
		choices = response.get("choices")
		if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
			raise InferenceError(
				"respuesta sin choices",
				status=200,
				code="invalid_response",
				type="server_error",
				headers=response.headers,
				body=dict(response),
			)
		message = choices[0].get("message")
		if not isinstance(message, dict):
			raise InferenceError(
				"respuesta sin choices[0].message",
				status=200,
				code="invalid_response",
				type="server_error",
				headers=response.headers,
				body=dict(response),
			)
		content = message.get("content")
		return "" if content is None else str(content)

	# ── Clasificación (D-09) ──────────────────────────────────────────────

	def classify(
		self,
		input: str | list[Any],
		*,
		model: str,
		labels: list[str] | None = None,
		schema: dict[str, Any] | None = None,
		timeout_ms: int | None = None,
		timeout: float | None = None,
		session_id: Any = _UNSET,
		continuity: str | None = None,
	) -> InferenceResponse:
		_validate_nonempty_str(model, "model")
		if isinstance(input, str):
			if not input.strip():
				raise _invalid("input no puede estar vacío")
		elif isinstance(input, list):
			if not input:
				raise _invalid("input no puede ser lista vacía")
		else:
			raise _invalid("input debe ser texto o lista")
		if labels is not None:
			if not isinstance(labels, list) or not labels or any(not isinstance(label, str) or not label for label in labels):
				raise _invalid("labels debe ser lista no vacía de textos")
		if schema is not None and not isinstance(schema, dict):
			raise _invalid("schema debe ser objeto")
		if timeout_ms is not None:
			if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or timeout_ms <= 0:
				raise _invalid("timeout_ms debe ser entero > 0")
		payload: dict[str, Any] = {"model": model, "input": input}
		if labels is not None:
			payload["labels"] = labels
		if schema is not None:
			payload["schema"] = schema
		if timeout_ms is not None:
			payload["timeout_ms"] = timeout_ms
		headers = self._attribution_headers(session_id=session_id, continuity=continuity)
		if timeout is not None:
			effective_timeout = _validate_timeout(timeout)
		elif timeout_ms is not None:
			effective_timeout = timeout_ms / 1000.0 + DEFAULT_CLASSIFY_GRACE_S
		else:
			effective_timeout = self.timeout
		return self._request_json_raw(
			"POST",
			CLASSIFY_ENDPOINT,
			body=payload,
			headers=headers,
			timeout=effective_timeout,
		)

	# ── Observabilidad y admin ────────────────────────────────────────────

	def healthz(self, *, timeout: float | None = None) -> InferenceResponse:
		return self._request_json_raw("GET", HEALTHZ_ENDPOINT, timeout=timeout)

	def models(self, *, timeout: float | None = None) -> InferenceResponse:
		return self._request_json_raw("GET", MODELS_ENDPOINT, timeout=timeout)

	def model_catalog(self, *, timeout: float | None = None) -> InferenceResponse:
		return self._request_json_raw("GET", MODEL_CATALOG_ENDPOINT, timeout=timeout)

	def status(self, *, timeout: float | None = None) -> InferenceResponse:
		return self._request_json_raw("GET", STATUS_ENDPOINT, timeout=timeout)

	def sessions(self, *, timeout: float | None = None) -> list[dict[str, Any]]:
		status = self.status(timeout=timeout)
		sessions = status.get("sessions")
		if sessions is None:
			sessions = status.get("paused_sessions", [])
		if not isinstance(sessions, list):
			raise InferenceError(
				"status.sessions no es lista",
				status=200,
				code="invalid_response",
				type="server_error",
				headers=status.headers,
				body=dict(status),
			)
		return [item for item in sessions if isinstance(item, dict)]

	def drop_session(self, session_id: str, *, timeout: float | None = None) -> InferenceResponse:
		validated = _validate_session_id(session_id)
		return self._request_json_raw(
			"POST",
			ADMIN_SESSION_DROP_ENDPOINT,
			body={"session_id": validated},
			timeout=timeout,
		)

	def lease_acquire(
		self,
		owner: str,
		*,
		purpose: str = "",
		ttl_s: float | None = None,
		timeout: float | None = None,
	) -> InferenceResponse:
		_validate_nonempty_str(owner, "owner")
		if not isinstance(purpose, str):
			raise _invalid("purpose debe ser texto")
		body: dict[str, Any] = {"owner": owner, "purpose": purpose}
		if ttl_s is not None:
			if isinstance(ttl_s, bool) or not isinstance(ttl_s, (int, float)) or ttl_s <= 0:
				raise _invalid("ttl_s debe ser número > 0")
			body["ttl_s"] = ttl_s
		return self._request_json_raw("POST", ADMIN_LEASE_ENDPOINT, body=body, timeout=timeout)

	def lease_renew(self, lease_id: str, *, timeout: float | None = None) -> InferenceResponse:
		_validate_nonempty_str(lease_id, "lease_id")
		return self._request_json_raw(
			"POST",
			ADMIN_LEASE_RENEW_ENDPOINT,
			body={"lease_id": lease_id},
			timeout=timeout,
		)

	def lease_release(self, lease_id: str, *, timeout: float | None = None) -> InferenceResponse:
		_validate_nonempty_str(lease_id, "lease_id")
		return self._request_json_raw(
			"POST",
			ADMIN_LEASE_RELEASE_ENDPOINT,
			body={"lease_id": lease_id},
			timeout=timeout,
		)

	def load(
		self,
		model: str,
		*,
		lease_id: str | None = None,
		timeout: float | None = None,
	) -> InferenceResponse:
		_validate_nonempty_str(model, "model")
		body: dict[str, Any] = {"model": model}
		if lease_id is not None:
			body["lease_id"] = _validate_nonempty_str(lease_id, "lease_id")
		return self._request_json_raw("POST", ADMIN_LOAD_ENDPOINT, body=body, timeout=timeout)

	def unload(
		self,
		*,
		force: bool = False,
		lease_id: str | None = None,
		timeout: float | None = None,
	) -> InferenceResponse:
		body: dict[str, Any] = {"force": bool(force)}
		if lease_id is not None:
			body["lease_id"] = _validate_nonempty_str(lease_id, "lease_id")
		return self._request_json_raw("POST", ADMIN_UNLOAD_ENDPOINT, body=body, timeout=timeout)

	def freeze(self, *, lease_id: str | None = None, timeout: float | None = None) -> InferenceResponse:
		body: dict[str, Any] = {}
		if lease_id is not None:
			body["lease_id"] = _validate_nonempty_str(lease_id, "lease_id")
		return self._request_json_raw("POST", ADMIN_FREEZE_ENDPOINT, body=body, timeout=timeout)

	def freeze_gc(self, *, timeout: float | None = None) -> InferenceResponse:
		return self._request_json_raw("POST", ADMIN_FREEZE_GC_ENDPOINT, body={}, timeout=timeout)

	def restore(
		self,
		*,
		session_id: str | None = None,
		model: str | None = None,
		lease_id: str | None = None,
		timeout: float | None = None,
	) -> InferenceResponse:
		body: dict[str, Any] = {}
		if session_id is not None:
			body["session_id"] = _validate_session_id(session_id)
		if model is not None:
			body["model"] = _validate_nonempty_str(model, "model")
		if lease_id is not None:
			body["lease_id"] = _validate_nonempty_str(lease_id, "lease_id")
		return self._request_json_raw("POST", ADMIN_RESTORE_ENDPOINT, body=body, timeout=timeout)


__all__ = [
	"CHAT_ALLOWED_FIELDS",
	"CHAT_FORBIDDEN_DOMAIN_FIELDS",
	"CLASSIFY_ENDPOINT",
	"CONTINUITY_DEFAULT",
	"CONTINUITY_HEADER",
	"CONTINUITY_VALUES",
	"CONTRACT_VERSION",
	"DEFAULT_TIMEOUT_S",
	"InferenceClient",
	"InferenceError",
	"InferenceResponse",
	"InferenceTimeout",
	"InferenceUnavailable",
	"PLACEMENT_DEVICES",
	"PLACEMENT_MODES",
	"SESSION_HEADER",
	"default_socket_path",
]
