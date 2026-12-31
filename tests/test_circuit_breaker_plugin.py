"""CircuitBreakerPlugin sobre EdgeEngine/router (RFC-INFER-001 R1)."""

import asyncio
from unittest.mock import MagicMock, patch

from red_pill.core.inference_client import InferenceError
from red_pill.interceptors import __path__  # noqa: F401  # asegura paquete importable


def _plugin():
	import importlib.util
	from pathlib import Path

	import red_pill.interceptors as pkg

	path = Path(pkg.__path__[0]) / "03_circuit_breaker.py"
	spec = importlib.util.spec_from_file_location("red_pill.interceptors.cb_for_test", path)
	module = importlib.util.module_from_spec(spec)
	assert spec.loader is not None
	spec.loader.exec_module(module)
	return module.CircuitBreakerPlugin()


def _run(plugin, prompt):
	with patch("red_pill.config.INTERCEPTOR_ENABLED", True), patch(
		"red_pill.config.INTERCEPTOR_CIRCUIT_BREAKER_ENABLED", True
	):
		return asyncio.run(plugin.execute(prompt))


def test_valid_response_is_wrapped():
	plugin = _plugin()
	engine = MagicMock()
	engine.available = True
	engine.generate.return_value = "[VALID] respuesta directa"
	with patch("red_pill.swarm.agents.edge_engine.EdgeEngine", return_value=engine):
		out = _run(plugin, "hola")
	assert "<LOCAL_RESPONSE_READY>" in out
	assert "respuesta directa" in out
	assert engine.generate.call_args.kwargs["max_tokens"] == 64
	assert engine.generate.call_args.kwargs["temperature"] == 0.0
	assert engine.generate.call_args.kwargs["stop"]


def test_no_model_returns_empty():
	plugin = _plugin()
	engine = MagicMock()
	engine.available = False
	with patch("red_pill.swarm.agents.edge_engine.EdgeEngine", return_value=engine):
		assert _run(plugin, "hola") == ""


def test_router_error_returns_empty():
	plugin = _plugin()
	engine = MagicMock()
	engine.available = True
	engine.generate.side_effect = InferenceError("down")
	with patch("red_pill.swarm.agents.edge_engine.EdgeEngine", return_value=engine):
		assert _run(plugin, "hola") == ""


def test_response_without_valid_marker_returns_empty():
	plugin = _plugin()
	engine = MagicMock()
	engine.available = True
	engine.generate.return_value = "no marker"
	with patch("red_pill.swarm.agents.edge_engine.EdgeEngine", return_value=engine):
		assert _run(plugin, "hola") == ""
