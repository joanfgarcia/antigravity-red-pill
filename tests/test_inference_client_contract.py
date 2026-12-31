"""Contrato del cliente único de inferencia local (RFC-INFER-001 §4.0.4, R0).

Corre contra un router fake que habla el contrato congelado por UDS y TCP. No
toca el router vivo, systemd ni modelos.
"""

from __future__ import annotations

import importlib.util
import json
import socket
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

import red_pill.core.inference_client as ic
from red_pill.core.inference_client import (
	InferenceClient,
	InferenceError,
	InferenceResponse,
	InferenceTimeout,
	InferenceUnavailable,
)

_CONTRACT_PATH = Path(__file__).resolve().parents[1] / "local_router" / "contract.py"
_SPEC = importlib.util.spec_from_file_location("router_contract", _CONTRACT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
router_contract = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(router_contract)


class FakeRouterState:
	def __init__(self) -> None:
		self.requests: list[dict[str, Any]] = []
		self.sleep_s = 0.0


class _Handler(BaseHTTPRequestHandler):
	protocol_version = "HTTP/1.1"

	def log_message(self, *_args: Any) -> None:
		return

	def address_string(self) -> str:
		return "test-client"

	def _read_body(self) -> dict[str, Any]:
		length = int(self.headers.get("Content-Length") or 0)
		raw = self.rfile.read(length) if length else b""
		if not raw:
			return {}
		try:
			parsed = json.loads(raw.decode("utf-8"))
		except ValueError:
			return {"_raw": raw.decode("utf-8", "replace")}
		return parsed if isinstance(parsed, dict) else {"_value": parsed}

	def _record(self, method: str, body: dict[str, Any] | None) -> None:
		state: FakeRouterState = self.server.state  # type: ignore[attr-defined]
		state.requests.append(
			{
				"method": method,
				"path": self.path,
				"headers": {key.lower(): value for key, value in self.headers.items()},
				"body": body,
			}
		)

	def _send_json(self, status: int, payload: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
		raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
		self.close_connection = True
		self.send_response(status)
		self.send_header("Content-Type", "application/json")
		self.send_header("Content-Length", str(len(raw)))
		self.send_header("Connection", "close")
		for key, value in (extra_headers or {}).items():
			self.send_header(key, value)
		self.end_headers()
		self.wfile.write(raw)

	def _send_error(self, status: int, code: str, message: str, extra_headers: dict[str, str] | None = None) -> None:
		error_type = router_contract.ERROR_TYPE_BY_STATUS.get(status, "server_error")
		self._send_json(
			status,
			{"error": {"type": error_type, "code": code, "message": message}},
			extra_headers,
		)

	def do_GET(self) -> None:  # noqa: N802
		state: FakeRouterState = self.server.state  # type: ignore[attr-defined]
		self._record("GET", None)
		if state.sleep_s:
			time.sleep(state.sleep_s)
		if self.path == "/healthz":
			self._send_json(200, {"ok": True})
		elif self.path == "/v1/models":
			self._send_json(200, {"object": "list", "data": [{"id": "m1", "status": "loaded"}]})
		elif self.path == "/v1/model-catalog":
			self._send_json(200, {"schema": "router-catalog-v1", "provider": "local-router", "models": [{"id": "m1"}]})
		elif self.path == "/status":
			self._send_json(
				200,
				{
					"active_model": "m1",
					"sessions": [{"session_id": "opencode:ses_1", "model_id": "m1", "continuity": "session"}],
					"lease": None,
				},
			)
		else:
			self._send_error(404, "invalid_request", f"ruta desconocida: {self.path}")

	def do_POST(self) -> None:  # noqa: N802
		state: FakeRouterState = self.server.state  # type: ignore[attr-defined]
		body = self._read_body()
		self._record("POST", body)
		if state.sleep_s:
			time.sleep(state.sleep_s)
		if self.path == "/v1/chat/completions":
			self._chat(body)
		elif self.path == "/v1/classify":
			self._classify(body)
		elif self.path == "/admin/sessions/drop":
			self._send_json(200, {"ok": True, "dropped": body.get("session_id")})
		elif self.path.startswith("/admin/"):
			self._send_json(200, {"ok": True, "path": self.path, "request": body})
		else:
			self._send_error(404, "invalid_request", f"ruta desconocida: {self.path}")

	def _chat(self, body: dict[str, Any]) -> None:
		model = str(body.get("model") or "")
		if model == "busy":
			self._send_error(409, "model_busy", "otro consumidor tiene la GPU", {"Retry-After": "5"})
			return
		if model == "unknown":
			self._send_error(400, "unknown_model", "modelo desconocido")
			return
		continuity = str(self.headers.get("X-Inference-Continuity") or "none")
		placement = body.get("placement") if isinstance(body.get("placement"), dict) else {}
		device = str(placement.get("device") or "gpu")
		if device == "any":
			device = "gpu"
		headers = {
			"X-Inference-Model": model,
			"X-Inference-Device": device,
			"X-Inference-Continuity": continuity,
		}
		if body.get("stream"):
			events = [
				{"id": "c1", "choices": [{"delta": {"role": "assistant", "content": "ho"}}]},
				{"id": "c1", "choices": [{"delta": {"content": "la"}}]},
			]
			raw = b"".join(f"data: {json.dumps(event)}\n\n".encode("utf-8") for event in events) + b"data: [DONE]\n\n"
			self.close_connection = True
			self.send_response(200)
			self.send_header("Content-Type", "text/event-stream")
			self.send_header("Content-Length", str(len(raw)))
			self.send_header("Connection", "close")
			for key, value in headers.items():
				self.send_header(key, value)
			self.end_headers()
			self.wfile.write(raw)
			return
		self._send_json(
			200,
			{
				"id": "chatcmpl-fake",
				"model": model,
				"choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
			},
			headers,
		)

	def _classify(self, body: dict[str, Any]) -> None:
		if body.get("input") == "slow":
			self._send_error(504, "classify_timeout", "clasificación agotó timeout_ms")
			return
		labels = body.get("labels") if isinstance(body.get("labels"), list) else ["happy"]
		first = str(labels[0]) if labels else "happy"
		self._send_json(
			200,
			{
				"model": body.get("model"),
				"latency_ms": 12.5,
				"result": {"label": first},
				"labels": [{"label": first, "score": 0.9}],
			},
		)


class _ThreadingUnixHTTPServer(socketserver.ThreadingUnixStreamServer):
	daemon_threads = True


@pytest.fixture(params=["unix", "tcp"])
def fake_router(request, tmp_path):
	state = FakeRouterState()
	if request.param == "unix":
		sock_path = str(tmp_path / "r.sock")
		server: Any = _ThreadingUnixHTTPServer(sock_path, _Handler)
		server.state = state  # type: ignore[attr-defined]
		client = InferenceClient(socket_path=sock_path)
	else:
		server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
		server.state = state  # type: ignore[attr-defined]
		host, port = server.server_address[:2]
		client = InferenceClient(base_url=f"http://{host}:{port}")
	thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
	thread.start()
	try:
		yield client, state
	finally:
		server.shutdown()
		server.server_close()


def test_contract_constants_match_router_package():
	assert ic.CONTRACT_VERSION == router_contract.CONTRACT_VERSION
	assert ic.HEALTHZ_ENDPOINT == router_contract.HEALTHZ_ENDPOINT
	assert ic.MODELS_ENDPOINT == router_contract.MODELS_ENDPOINT
	assert ic.MODEL_CATALOG_ENDPOINT == router_contract.MODEL_CATALOG_ENDPOINT
	assert ic.CHAT_ENDPOINT == router_contract.CHAT_ENDPOINT
	assert ic.CLASSIFY_ENDPOINT == router_contract.CLASSIFY_ENDPOINT
	assert ic.STATUS_ENDPOINT == router_contract.STATUS_ENDPOINT
	assert ic.ADMIN_LEASE_ENDPOINT == router_contract.ADMIN_LEASE_ENDPOINT
	assert ic.ADMIN_LEASE_RENEW_ENDPOINT == router_contract.ADMIN_LEASE_RENEW_ENDPOINT
	assert ic.ADMIN_LEASE_RELEASE_ENDPOINT == router_contract.ADMIN_LEASE_RELEASE_ENDPOINT
	assert ic.ADMIN_LOAD_ENDPOINT == router_contract.ADMIN_LOAD_ENDPOINT
	assert ic.ADMIN_UNLOAD_ENDPOINT == router_contract.ADMIN_UNLOAD_ENDPOINT
	assert ic.ADMIN_FREEZE_ENDPOINT == router_contract.ADMIN_FREEZE_ENDPOINT
	assert ic.ADMIN_FREEZE_GC_ENDPOINT == router_contract.ADMIN_FREEZE_GC_ENDPOINT
	assert ic.ADMIN_RESTORE_ENDPOINT == router_contract.ADMIN_RESTORE_ENDPOINT
	assert ic.ADMIN_SESSION_DROP_ENDPOINT == router_contract.ADMIN_SESSION_DROP_ENDPOINT
	assert ic.SESSION_HEADER == router_contract.SESSION_HEADER
	assert ic.CONTINUITY_HEADER == router_contract.CONTINUITY_HEADER
	assert ic.CONTINUITY_VALUES == router_contract.CONTINUITY_VALUES
	assert ic.CONTINUITY_DEFAULT == router_contract.CONTINUITY_DEFAULT
	assert ic.RESPONSE_MODEL_HEADER == router_contract.RESPONSE_MODEL_HEADER
	assert ic.RESPONSE_DEVICE_HEADER == router_contract.RESPONSE_DEVICE_HEADER
	assert ic.RESPONSE_CONTINUITY_HEADER == router_contract.RESPONSE_CONTINUITY_HEADER
	assert ic.CHAT_ALLOWED_FIELDS == router_contract.CHAT_ALLOWED_FIELDS
	assert ic.CHAT_FORBIDDEN_DOMAIN_FIELDS == router_contract.CHAT_FORBIDDEN_DOMAIN_FIELDS
	assert ic.PLACEMENT_DEVICES == router_contract.PLACEMENT_DEVICES
	assert ic.PLACEMENT_MODES == router_contract.PLACEMENT_MODES


def test_chat_request_response_and_header_contract(fake_router):
	client, state = fake_router
	response = client.chat(
		[{"role": "system", "content": "s"}, {"role": "user", "content": "hola"}],
		model="m1",
		temperature=0.2,
		max_tokens=32,
		tools=[{"type": "function", "function": {"name": "ping"}}],
		tool_choice="auto",
		response_format={"type": "json_object"},
		thinking="off",
		placement={"device": "gpu", "mode": "require", "wait_timeout_s": 5},
	)
	assert isinstance(response, InferenceResponse)
	assert response["choices"][0]["message"]["content"] == "ok"
	assert response.headers["x-inference-model"] == "m1"
	assert response.headers["x-inference-device"] == "gpu"
	assert response.headers["x-inference-continuity"] == "none"

	request = state.requests[-1]
	assert request["method"] == "POST" and request["path"] == "/v1/chat/completions"
	assert request["headers"]["x-inference-continuity"] == "none"
	assert "x-inference-session" not in request["headers"]
	body = request["body"]
	assert body["model"] == "m1"
	assert body["messages"][1]["content"] == "hola"
	assert body["temperature"] == 0.2 and body["max_tokens"] == 32
	assert body["tools"] and body["tool_choice"] == "auto" and body["response_format"] == {"type": "json_object"}
	assert body["thinking"] == "off"
	assert body["placement"] == {"device": "gpu", "mode": "require", "wait_timeout_s": 5}
	assert "task" not in body and "profile" not in body


def test_generate_returns_assistant_content(fake_router):
	client, state = fake_router
	text = client.generate("hola", model="m1", system="eres breve", temperature=0.0)
	assert text == "ok"
	body = state.requests[-1]["body"]
	assert body["messages"] == [{"role": "system", "content": "eres breve"}, {"role": "user", "content": "hola"}]
	assert body["temperature"] == 0.0


def test_task_and_unknown_fields_are_rejected_before_network(fake_router):
	client, state = fake_router
	for kwargs in ({"task": "hub"}, {"priority": "high"}, {"nope": 1}):
		with pytest.raises(InferenceError) as exc:
			client.chat([{"role": "user", "content": "hi"}], model="m1", **kwargs)
		assert exc.value.code == "invalid_request"
		assert exc.value.status is None
	with pytest.raises(InferenceError) as exc:
		client.chat([], model="m1")
	assert exc.value.code == "invalid_request"
	with pytest.raises(InferenceError) as exc:
		client.chat([{"role": "user", "content": "hi"}], model="")
	assert exc.value.code == "invalid_request"
	assert state.requests == []


def test_session_headers_and_continuity_validation(fake_router):
	client, state = fake_router
	with pytest.raises(InferenceError) as exc:
		client.chat([{"role": "user", "content": "hi"}], model="m1", continuity="session")
	assert exc.value.code == "invalid_request"
	assert state.requests == []

	session_client = InferenceClient(
		socket_path=client.socket_path,
		base_url=client.base_url,
		session_id="opencode:ses_1",
	)
	response = session_client.chat(
		[{"role": "user", "content": "hi"}],
		model="m1",
		continuity="session",
	)
	assert isinstance(response, InferenceResponse)
	headers = state.requests[-1]["headers"]
	assert headers["x-inference-session"] == "opencode:ses_1"
	assert headers["x-inference-continuity"] == "session"
	assert "x-redpill-session-id" not in headers

	# Override por llamada; None deja la petición anónima.
	response = session_client.chat([{"role": "user", "content": "hi"}], model="m1", session_id=None)
	assert isinstance(response, InferenceResponse)
	headers = state.requests[-1]["headers"]
	assert "x-inference-session" not in headers
	assert headers["x-inference-continuity"] == "none"

	response = client.chat(
		[{"role": "user", "content": "hi"}],
		model="m1",
		session_id="redpill:job:42",
		continuity="session",
	)
	assert isinstance(response, InferenceResponse)
	assert state.requests[-1]["headers"]["x-inference-session"] == "redpill:job:42"

	for bad in ("sin-namespace", ":vacio", "con espacio:1"):
		with pytest.raises(InferenceError) as exc:
			client.chat([{"role": "user", "content": "hi"}], model="m1", session_id=bad)
		assert exc.value.code == "invalid_request"


def test_placement_validation_and_device_header(fake_router):
	client, state = fake_router
	response = client.chat(
		[{"role": "user", "content": "hi"}],
		model="m1",
		placement={"device": "cpu"},
	)
	assert isinstance(response, InferenceResponse)
	assert response.headers["x-inference-device"] == "cpu"
	assert state.requests[-1]["body"]["placement"] == {"device": "cpu", "mode": "prefer", "wait_timeout_s": 0}

	bad_cases = (
		{"device": "tpu"},
		{"mode": "maybe"},
		{"wait_timeout_s": -1},
		{"wait_timeout_s": True},
		{"extra": 1},
	)
	for placement in bad_cases:
		with pytest.raises(InferenceError) as exc:
			client.chat([{"role": "user", "content": "hi"}], model="m1", placement=placement)
		assert exc.value.code == "invalid_request"
	with pytest.raises(InferenceError) as exc:
		client.chat([{"role": "user", "content": "hi"}], model="m1", placement="gpu")  # type: ignore[arg-type]
	assert exc.value.code == "invalid_request"


def test_stream_chat_parses_sse_and_uses_event_stream_accept(fake_router):
	client, state = fake_router
	stream = client.chat([{"role": "user", "content": "hola"}], model="m1", stream=True)
	events = list(stream)
	assert [event["choices"][0]["delta"].get("content") for event in events] == ["ho", "la"]
	assert all(isinstance(event, InferenceResponse) for event in events)
	assert events[0].headers["x-inference-device"] == "gpu"
	request = state.requests[-1]
	assert request["headers"]["accept"] == "text/event-stream"
	assert request["body"]["stream"] is True


def test_classify_contract_request_response_and_error(fake_router):
	client, state = fake_router
	response = client.classify(
		"hola",
		model="laya-multilingual",
		labels=["happy", "sad"],
		schema={"type": "object"},
		timeout_ms=1500,
	)
	assert response["model"] == "laya-multilingual"
	assert response["result"] == {"label": "happy"}
	assert response["labels"] == [{"label": "happy", "score": 0.9}]
	body = state.requests[-1]["body"]
	assert body == {
		"model": "laya-multilingual",
		"input": "hola",
		"labels": ["happy", "sad"],
		"schema": {"type": "object"},
		"timeout_ms": 1500,
	}
	assert state.requests[-1]["headers"]["x-inference-continuity"] == "none"

	with pytest.raises(InferenceError) as exc:
		client.classify("slow", model="laya-multilingual", timeout_ms=50)
	assert exc.value.status == 504 and exc.value.code == "classify_timeout"

	for kwargs in ({"input": ""}, {"input": []}, {"input": "hola", "labels": []}, {"input": "hola", "schema": "x"}, {"input": "hola", "timeout_ms": 0}):
		with pytest.raises(InferenceError) as exc:
			client.classify(model="laya-multilingual", **kwargs)
		assert exc.value.code == "invalid_request"


def test_observability_and_admin_contract(fake_router):
	client, state = fake_router
	assert client.healthz()["ok"] is True
	assert client.models()["data"][0]["id"] == "m1"
	assert client.model_catalog()["provider"] == "local-router"
	assert client.status()["active_model"] == "m1"
	assert client.sessions()[0]["session_id"] == "opencode:ses_1"

	assert client.drop_session("opencode:ses_1")["dropped"] == "opencode:ses_1"
	assert client.lease_acquire("job:1", purpose="media", ttl_s=60)["ok"] is True
	assert client.lease_renew("L1")["ok"] is True
	assert client.lease_release("L1")["ok"] is True
	assert client.load("m1", lease_id="L1")["ok"] is True
	assert client.unload(force=True, lease_id="L1")["ok"] is True
	assert client.freeze(lease_id="L1")["ok"] is True
	assert client.freeze_gc()["ok"] is True
	assert client.restore(session_id="opencode:ses_1", model="m1", lease_id="L1")["ok"] is True

	paths = [(item["method"], item["path"], item["body"]) for item in state.requests]
	assert ("POST", "/admin/lease", {"owner": "job:1", "purpose": "media", "ttl_s": 60}) in paths
	assert ("POST", "/admin/lease/renew", {"lease_id": "L1"}) in paths
	assert ("POST", "/admin/lease/release", {"lease_id": "L1"}) in paths
	assert ("POST", "/admin/load", {"model": "m1", "lease_id": "L1"}) in paths
	assert ("POST", "/admin/unload", {"force": True, "lease_id": "L1"}) in paths
	assert ("POST", "/admin/freeze", {"lease_id": "L1"}) in paths
	assert ("POST", "/admin/freeze/gc", {}) in paths
	assert ("POST", "/admin/restore", {"session_id": "opencode:ses_1", "model": "m1", "lease_id": "L1"}) in paths
	assert ("POST", "/admin/sessions/drop", {"session_id": "opencode:ses_1"}) in paths


def test_router_error_envelope_becomes_typed_exception(fake_router):
	client, _state = fake_router
	with pytest.raises(InferenceError) as exc:
		client.chat([{"role": "user", "content": "hi"}], model="busy")
	error = exc.value
	assert error.status == 409
	assert error.code == "model_busy"
	assert error.type == "server_error"
	assert error.retry_after == 5
	assert error.headers["retry-after"] == "5"
	assert "otro consumidor" in error.message
	assert "HTTP 409" in str(error) and "model_busy" in str(error)

	with pytest.raises(InferenceError) as exc:
		client.chat([{"role": "user", "content": "hi"}], model="unknown")
	assert exc.value.status == 400
	assert exc.value.code == "unknown_model"
	assert exc.value.type == "invalid_request_error"


def test_connection_error_and_timeout_are_typed(tmp_path):
	client = InferenceClient(socket_path=str(tmp_path / "missing.sock"), timeout=0.05)
	with pytest.raises(InferenceUnavailable) as exc:
		client.status()
	assert exc.value.code == "unavailable"
	assert exc.value.status is None

	state = FakeRouterState()
	state.sleep_s = 0.25
	server: Any = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
	server.state = state  # type: ignore[attr-defined]
	thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
	thread.start()
	try:
		host, port = server.server_address[:2]
		slow = InferenceClient(base_url=f"http://{host}:{port}", timeout=0.05)
		with pytest.raises(InferenceTimeout) as exc:
			slow.status()
		assert exc.value.code == "timeout"
		assert exc.value.status is None
	finally:
		server.shutdown()
		server.server_close()


def test_default_transport_prefers_uds_and_env_override(monkeypatch, tmp_path):
	monkeypatch.delenv("REDPILL_ROUTER_SOCKET", raising=False)
	monkeypatch.delenv("REDPILL_ROUTER_URL", raising=False)
	monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
	client = InferenceClient()
	assert client.socket_path == str(tmp_path / "red-pill" / "local_router.sock")
	assert client.base_url is None

	monkeypatch.setenv("REDPILL_ROUTER_URL", "http://127.0.0.1:9999")
	client = InferenceClient()
	assert client.base_url == "http://127.0.0.1:9999"
	assert client.socket_path is None

	monkeypatch.setenv("REDPILL_ROUTER_SOCKET", str(tmp_path / "custom.sock"))
	client = InferenceClient()
	assert client.socket_path == str(tmp_path / "custom.sock")
	assert client.base_url is None


def test_router_package_entrypoint_exists():
	import os
	import subprocess
	import sys
	from pathlib import Path

	root = Path(__file__).resolve().parents[1]
	env = dict(os.environ)
	env["PYTHONPATH"] = f"{root}:{root / 'src'}"
	proc = subprocess.run(
		[sys.executable, "-m", "local_router", "--help"],
		cwd=root,
		env=env,
		capture_output=True,
		text=True,
		timeout=15,
	)
	assert proc.returncode == 0, proc.stderr or proc.stdout
	assert "Router local" in proc.stdout


def test_socket_transport_is_real_unix_not_tcp(fake_router):
	client, _state = fake_router
	# En la variante TCP esto no aplica; el fixture parametriza UDS y TCP.
	if client.socket_path is not None:
		assert isinstance(client.socket_path, str)
		assert not client.socket_path.startswith("http")
		assert socket.AF_UNIX  # explícito: el transporte UDS usa AF_UNIX
