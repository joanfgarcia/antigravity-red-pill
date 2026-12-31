"""Sovereign Inference Proxy (SIP) — adaptador legado UDS sobre el router local.

Expone un socket Unix con el subconjunto OpenAI que usaban los clientes
antiguos y lo traduce al seam ``inference_client`` (task → model_id resuelto en
red-pill). Ya no abre ``MLX_LM_URL`` ni conoce puertos de motores.
"""

import asyncio
import json
import logging
import os
import threading
from typing import Any

import red_pill.config as cfg
from red_pill.memory import MemoryManager

logger = logging.getLogger("red_pill.sip")

_CHAT_PARAMS = frozenset(
	{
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
	}
)


def _capture_interaction(request, response):
	try:
		messages = request.get("messages", [])
		if not messages:
			return

		prompt = ""
		for m in reversed(messages):
			if m.get("role") == "user":
				prompt = m.get("content", "")
				break

		choices = response.get("choices", [])
		if not choices:
			return

		resp_text = choices[0].get("message", {}).get("content", "")

		if prompt and resp_text:
			threading.Thread(target=_save_to_bunker, args=(prompt, resp_text), daemon=True).start()

	except Exception as e:
		logger.error(f"SIP Capture Error: {e}")


def _save_to_bunker(prompt, response):
	try:
		mgr = MemoryManager()
		mgr.record_interaction_pair(prompt, response, role="assistant")
		logger.debug("SIP: Interaction recorded successfully.")
	except Exception as e:
		logger.error(f"SIP Persistence Failure: {e}")


def _route_chat(req_json: dict[str, Any]) -> tuple[int, dict[str, Any]]:
	from red_pill.core.inference_client import InferenceClient, InferenceError
	from red_pill.core.task_models import task_chat

	task_id = str(req_json.get("task") or "conversation")
	model = str(req_json.get("model") or "").strip() or None
	messages = req_json.get("messages")
	if not isinstance(messages, list) or not messages:
		return 400, {"error": {"type": "invalid_request_error", "code": "invalid_request", "message": "messages requerido"}}
	params = {k: v for k, v in req_json.items() if k in _CHAT_PARAMS and v is not None}
	try:
		resp = task_chat(
			InferenceClient(timeout=120),
			task_id,
			messages,
			model=model,
			session_id=None,
			continuity="none",
			**params,
		)
	except InferenceError as exc:
		status = exc.status if exc.status and exc.status >= 400 else 502
		return status, {
			"error": {
				"type": exc.type,
				"code": exc.code,
				"message": exc.message,
			}
		}
	return 200, dict(resp)


def _route_get(path: str) -> tuple[int, dict[str, Any]]:
	from red_pill.core.inference_client import InferenceClient, InferenceError

	client = InferenceClient(timeout=30)
	try:
		if path == "/health":
			return 200, dict(client.healthz(timeout=30))
		if path == "/v1/models":
			return 200, dict(client.models(timeout=30))
		if path == "/status":
			return 200, dict(client.status(timeout=30))
		return 404, {"error": {"type": "invalid_request_error", "code": "invalid_request", "message": f"ruta desconocida: {path}"}}
	except InferenceError as exc:
		status = exc.status if exc.status and exc.status >= 400 else 502
		return status, {"error": {"type": exc.type, "code": exc.code, "message": exc.message}}


async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
	try:
		request_line = await reader.readline()
		if not request_line:
			return

		parts = request_line.decode("utf-8").strip().split()
		if len(parts) < 3:
			return
		method, path, version = parts[0], parts[1], parts[2]

		headers = {}
		content_length = 0
		while True:
			line = await reader.readline()
			line_str = line.decode("utf-8").strip()
			if not line_str:
				break
			key, val = line_str.split(":", 1)
			key, val = key.strip(), val.strip()
			headers[key] = val
			if key.lower() == "content-length":
				content_length = int(val)

		body = await reader.readexactly(content_length) if content_length > 0 else b""
		loop = asyncio.get_running_loop()

		if method == "POST" and path == "/v1/chat/completions":
			try:
				req_json = json.loads(body.decode("utf-8"))
			except Exception as e:
				writer.write(f"{version} 400 Bad Request\r\n\r\nInvalid JSON: {e}".encode("utf-8"))
				await writer.drain()
				return
			status, payload = await loop.run_in_executor(None, _route_chat, req_json)
			if status == 200:
				try:
					_capture_interaction(req_json, payload)
				except Exception:
					pass
		elif method == "GET":
			status, payload = await loop.run_in_executor(None, _route_get, path)
		else:
			status, payload = 404, {"error": {"type": "invalid_request_error", "code": "invalid_request", "message": "método no soportado"}}

		raw = json.dumps(payload).encode("utf-8")
		reason = "OK"
		writer.write(f"{version} {status} {reason}\r\n".encode("utf-8"))
		writer.write(b"Content-Type: application/json\r\n")
		writer.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("utf-8"))
		writer.write(raw)
		await writer.drain()
	except asyncio.CancelledError:
		pass
	except Exception as e:
		logger.error(f"SIP Async Error: {e}")
	finally:
		if not writer.is_closing():
			writer.close()
			try:
				await writer.wait_closed()
			except Exception:
				pass


async def serve_sip(socket_path):
	if os.path.exists(socket_path):
		os.remove(socket_path)

	server = await asyncio.start_unix_server(handle_client, path=socket_path)
	os.chmod(socket_path, 0o600)
	logger.info(f"Sovereign Inference Proxy (SIP) active at Async UNIX Socket: {socket_path}")

	async with server:
		await server.serve_forever()


def run_sip(socket_path=None):
	"""Sync entrypoint for backwards compatibility"""
	if socket_path is None:
		socket_path = cfg.SIP_SOCKET_PATH
	try:
		asyncio.run(serve_sip(socket_path))
	except KeyboardInterrupt:
		logger.info("SIP Terminated.")
