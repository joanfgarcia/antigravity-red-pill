"""Provider de inferencia local sobre el router (RFC-INFER-001 R3).

Sustituye al antiguo `SipInferenceProvider` UDS: no hay payload crudo con
`task` al daemon. El provider resuelve `task → model_id` y conducta en
red-pill con `task_models` y habla el contrato de `inference_client`; el
router solo recibe `model` + contrato OpenAI-compatible (tools incluidos).
"""

import socket
import threading

import pytest

from red_pill.core import task_models
from red_pill.core.inference_client import InferenceClient, InferenceError, InferenceResponse
from red_pill.core.providers import RouterInferenceProvider, SipInferenceProvider


def _conduct(task):
	return {
		"profile": "granite_4_2_8b",
		"temperature": 0.1,
		"max_tokens": 1024,
		"thinking": "off",
		"sampling": {"top_p": 0.95},
	}


def _capture_chat(monkeypatch, response=None):
	seen = {}

	def fake_chat(self, messages, *, model, **params):
		seen["model"] = model
		seen["messages"] = messages
		seen["params"] = params
		if response is not None:
			return response
		return InferenceResponse({"choices": [{"message": {"role": "assistant", "content": "ok"}}]})

	monkeypatch.setattr(InferenceClient, "chat", fake_chat)
	monkeypatch.setattr(task_models, "resolve_task_conduct", _conduct)
	return seen


def test_generate_resuelve_task_local_y_no_manda_task_al_router(monkeypatch):
	seen = _capture_chat(monkeypatch)
	out = RouterInferenceProvider().generate("hola", task="hub", temperature=0.2, max_tokens=16)
	assert out == "ok"
	assert seen["model"] == "granite_4_2_8b"
	assert seen["params"]["temperature"] == 0.2
	assert seen["params"]["max_tokens"] == 16
	assert seen["params"]["thinking"] == "off"
	assert seen["params"]["top_p"] == 0.95
	assert "task" not in seen["params"]


def test_generate_model_explicito_gana_sobre_task(monkeypatch):
	seen = _capture_chat(monkeypatch)
	RouterInferenceProvider(model="granite_8b").generate("hola", task="hub")
	assert seen["model"] == "granite_8b"
	seen2 = _capture_chat(monkeypatch)
	RouterInferenceProvider(model="granite_8b").generate("hola", task="hub", model="k2_horizon_7b")
	assert seen2["model"] == "k2_horizon_7b"


def test_model_vacio_por_llamada_no_pisa_el_del_provider(monkeypatch):
	seen = _capture_chat(monkeypatch)
	RouterInferenceProvider(model="granite_8b").generate("hola", task="hub", model="")
	assert seen["model"] == "granite_8b"


def test_generate_mensajes_explicitos_y_system_prompt(monkeypatch):
	seen = _capture_chat(monkeypatch)
	RouterInferenceProvider().generate("user", system_prompt="sys")
	assert seen["messages"] == [
		{"role": "system", "content": "sys"},
		{"role": "user", "content": "user"},
	]
	seen2 = _capture_chat(monkeypatch)
	RouterInferenceProvider().generate(
		"ignored", messages=[{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
	)
	assert len(seen2["messages"]) == 2


def test_chat_reenvia_tools_y_devuelve_message(monkeypatch):
	msg = {
		"role": "assistant",
		"content": None,
		"tool_calls": [{"id": "c1", "type": "function", "function": {"name": "run_bash", "arguments": "{}"}}],
	}
	seen = _capture_chat(monkeypatch, InferenceResponse({"choices": [{"message": msg}]}))
	out = RouterInferenceProvider().chat(
		[{"role": "user", "content": "hi"}],
		tools=[{"type": "function", "function": {"name": "run_bash"}}],
		tool_choice="auto",
		temperature=1.0,
		max_tokens=2048,
		response_format={"type": "json_object"},
	)
	assert out == msg
	assert seen["model"] == "granite_4_2_8b"
	assert seen["params"]["tools"][0]["function"]["name"] == "run_bash"
	assert seen["params"]["tool_choice"] == "auto"
	assert seen["params"]["response_format"] == {"type": "json_object"}
	assert seen["params"]["temperature"] == 1.0
	assert seen["params"]["max_tokens"] == 2048
	assert "task" not in seen["params"]


def test_error_del_router_se_propaga_tipado(monkeypatch):
	def fail_chat(self, messages, *, model, **params):
		raise InferenceError("VRAM insuficiente", status=503, code="backend_unavailable", type="server_error")

	monkeypatch.setattr(InferenceClient, "chat", fail_chat)
	monkeypatch.setattr(task_models, "resolve_task_conduct", _conduct)
	with pytest.raises(InferenceError) as exc:
		RouterInferenceProvider().generate("hi", task="hub")
	assert exc.value.status == 503 and "VRAM" in str(exc.value)


def test_chat_sin_choices_es_error_claro(monkeypatch):
	_capture_chat(monkeypatch, InferenceResponse({"choices": []}))
	with pytest.raises(InferenceError, match="sin choices"):
		RouterInferenceProvider().chat([{"role": "user", "content": "hi"}])


def test_provider_es_alias_de_compatibilidad():
	assert SipInferenceProvider is RouterInferenceProvider


def test_generate_timeout_contra_router_mudo(tmp_path, monkeypatch):
	"""Un router que acepta la conexión y nunca responde expira tipado."""
	monkeypatch.setattr(task_models, "resolve_task_conduct", _conduct)
	sock_path = str(tmp_path / "mute.sock")
	server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
	server.bind(sock_path)
	server.listen(1)

	def _accept_and_ignore():
		try:
			conn, _ = server.accept()
			threading.Event().wait(5)
			conn.close()
		except Exception:
			pass

	threading.Thread(target=_accept_and_ignore, daemon=True).start()
	monkeypatch.setenv("REDPILL_ROUTER_SOCKET", sock_path)
	monkeypatch.delenv("REDPILL_ROUTER_URL", raising=False)
	try:
		with pytest.raises(InferenceError) as exc:
			RouterInferenceProvider().generate("hola", timeout=1)
		assert getattr(exc.value, "code", "") == "timeout"
	finally:
		server.close()
