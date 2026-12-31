from typing import Iterator

import pytest

from red_pill.core.providers import BaseInferenceProvider, ProviderRegistry


class MockInferenceProvider(BaseInferenceProvider):
	def generate(self, prompt: str, **kwargs) -> str:
		return f"Mock response to: {prompt}"

	def stream(self, prompt: str, **kwargs) -> Iterator[str]:
		yield f"Mock chunk for: {prompt}"


@pytest.fixture(autouse=True)
def reset_registry():
	ProviderRegistry.reset()
	yield


def test_inference_provider_registration():
	provider = MockInferenceProvider()
	ProviderRegistry.register_inference_provider("mock", provider)

	assert ProviderRegistry.get_inference_provider("mock") == provider
	assert "mock" in ProviderRegistry.list_inference_providers()


def test_default_inference_provider():
	provider1 = MockInferenceProvider()
	provider2 = MockInferenceProvider()

	# First one becomes default
	ProviderRegistry.register_inference_provider("p1", provider1)
	assert ProviderRegistry.get_inference_provider() == provider1

	# Second one can be marked default
	ProviderRegistry.register_inference_provider("p2", provider2, default=True)
	assert ProviderRegistry.get_inference_provider() == provider2


def test_missing_inference_provider():
	# Clear registry for pure test (not strictly necessary but good)
	ProviderRegistry._inference_providers = {}
	ProviderRegistry._default_inference_key = None

	with pytest.raises(RuntimeError, match="No inference provider registered"):
		ProviderRegistry.get_inference_provider("non_existent")


def test_base_provider_behavior():
	provider = MockInferenceProvider()
	assert provider.generate("test") == "Mock response to: test"
	chunks = list(provider.stream("test"))
	assert chunks == ["Mock chunk for: test"]


def test_router_generate_times_out_against_mute_server(tmp_path, monkeypatch):
	"""Un router que acepta la conexión pero nunca responde no puede bloquear
	generate() indefinidamente — el sueño del 29 jul 2026 se quedó 4h colgado
	en hub synthesis por esto. El timeout debe aflorar como excepción tipada."""
	import socket
	import threading

	from red_pill.core import task_models
	from red_pill.core.inference_client import InferenceError
	from red_pill.core.providers import RouterInferenceProvider

	monkeypatch.setattr(
		task_models,
		"resolve_task_conduct",
		lambda task: {"profile": "granite_4_2_8b", "temperature": 0.1, "max_tokens": 128, "thinking": "off"},
	)
	sock_path = str(tmp_path / "mute.sock")
	server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
	server.bind(sock_path)
	server.listen(1)

	def _accept_and_ignore():
		try:
			conn, _ = server.accept()
			threading.Event().wait(5)  # acepta y calla: jamás responde
			conn.close()
		except Exception:
			pass

	thread = threading.Thread(target=_accept_and_ignore, daemon=True)
	thread.start()
	monkeypatch.setenv("REDPILL_ROUTER_SOCKET", sock_path)
	monkeypatch.delenv("REDPILL_ROUTER_URL", raising=False)
	try:
		provider = RouterInferenceProvider()
		with pytest.raises(InferenceError) as exc:
			provider.generate("hola", timeout=1)
		assert getattr(exc.value, "code", "") == "timeout"
	finally:
		server.close()
