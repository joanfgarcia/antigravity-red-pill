"""Tests de EdgeEngine sobre el router local (RFC-INFER-001 R1).

Sin llama_cpp, sin torch, sin model_path: el adaptador resuelve task edge →
model_id y habla por inference_client; los fallbacks de dominio se conservan.
"""

from unittest.mock import MagicMock, patch

import pytest

from red_pill.core.inference_client import InferenceError


def _client(content="  resultado  "):
	client = MagicMock()
	client.generate.return_value = content
	return client


class TestEdgeEngineInit:
	def test_explicit_model(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		engine = EdgeEngine(model="granite_4_2_8b", client=_client())
		assert engine.model == "granite_4_2_8b"
		assert engine.available is True

	def test_resolves_edge_task_model(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		with patch("red_pill.swarm.agents.edge_engine.resolve_edge_model", return_value="granite_4_2_8b"):
			engine = EdgeEngine(client=_client())
		assert engine.model == "granite_4_2_8b"

	def test_no_model_is_unavailable(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		with patch("red_pill.swarm.agents.edge_engine.resolve_edge_model", return_value=None):
			engine = EdgeEngine(client=_client())
		assert engine.available is False

	def test_no_in_process_engine_attributes(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		engine = EdgeEngine(model="granite_4_2_8b", client=_client())
		assert not hasattr(engine, "llm")
		assert not hasattr(engine, "model_path")
		assert not hasattr(engine, "_ensure_loaded")


class TestGenerate:
	def test_generate_calls_router(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		client = _client("  hola  ")
		engine = EdgeEngine(model="granite_4_2_8b", client=client)
		out = engine.generate("sys", "user", max_tokens=64, temperature=0.0, timeout=5.0)
		assert out == "hola"
		client.generate.assert_called_once_with(
			"user",
			model="granite_4_2_8b",
			system="sys",
			max_tokens=64,
			temperature=0.0,
			timeout=5.0,
			session_id=None,
			continuity="none",
			thinking="off",
		)

	def test_generate_passes_stop_when_given(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		client = _client()
		engine = EdgeEngine(model="granite_4_2_8b", client=client)
		engine.generate("sys", "user", stop=["<|im_end|>"])
		assert client.generate.call_args.kwargs["stop"] == ["<|im_end|>"]

	def test_generate_without_model_raises(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		engine = EdgeEngine(model="", client=_client())
		with pytest.raises(InferenceError):
			engine.generate("sys", "user")

	def test_generate_propagates_router_error(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		client = _client()
		client.generate.side_effect = InferenceError("boom", status=502, code="backend_unavailable")
		engine = EdgeEngine(model="granite_4_2_8b", client=client)
		with pytest.raises(InferenceError):
			engine.generate("sys", "user")


class TestCompress:
	def test_uses_router_and_rendered_prompt(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		client = _client("  compressed output  ")
		engine = EdgeEngine(model="granite_4_2_8b", client=client)
		result = engine.compress("Long text to compress")
		assert result == "compressed output"
		kwargs = client.generate.call_args.kwargs
		assert kwargs["model"] == "granite_4_2_8b"
		assert kwargs["max_tokens"] == 256
		assert kwargs["temperature"] == 0.1
		assert kwargs["continuity"] == "none"
		assert "TECHNICAL_EXTRACTOR" in kwargs["system"]

	def test_router_error_falls_back_to_local_extraction(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		client = _client()
		client.generate.side_effect = InferenceError("router down")
		engine = EdgeEngine(model="granite_4_2_8b", client=client)
		result = engine.compress("Necesito que implementes autenticación. Podrías usar JWT.")
		assert isinstance(result, str)
		assert "jwt" in result.lower()

	def test_unavailable_uses_fallback(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		client = _client()
		engine = EdgeEngine(model="", client=client)
		result = engine.compress("Texto de prueba importante")
		assert isinstance(result, str)
		assert len(result) > 0
		client.generate.assert_not_called()


class TestFallbackCompress:
	def test_removes_fluff_patterns(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		engine = EdgeEngine(model="", client=_client())
		text = "Necesito que implementes un sistema de auth. Creo que podría usar JWT."
		result = engine._fallback_compress(text)
		assert isinstance(result, str)
		assert "jwt" in result.lower()

	def test_empty_result_returns_original(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		engine = EdgeEngine(model="", client=_client())
		result = engine._fallback_compress("   ")
		assert isinstance(result, str)


class TestSynthesize:
	def test_synthesize_strict_uses_router(self):
		from red_pill.swarm.agents.edge_engine import SYNTHESIS_SYSTEM, EdgeEngine

		client = _client("  synthesis result  ")
		engine = EdgeEngine(model="granite_4_2_8b", client=client)
		result = engine.synthesize_strict("background", "query")
		assert result == "synthesis result"
		kwargs = client.generate.call_args.kwargs
		assert kwargs["system"] == SYNTHESIS_SYSTEM
		assert "Context:\nbackground" in client.generate.call_args.args[0]
		assert "Query: query" in client.generate.call_args.args[0]
		assert kwargs["max_tokens"] == 1024
		assert kwargs["temperature"] == 0.2

	def test_synthesize_strict_propagates_error(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		client = _client()
		client.generate.side_effect = InferenceError("down")
		engine = EdgeEngine(model="granite_4_2_8b", client=client)
		with pytest.raises(InferenceError):
			engine.synthesize_strict("bg", "q")

	def test_synthesize_fallback_when_unavailable(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		engine = EdgeEngine(model="", client=_client())
		result = engine.synthesize("some background", "what is this?")
		assert "Contexto Refinado" in result

	def test_synthesize_fallback_on_router_error(self):
		from red_pill.swarm.agents.edge_engine import EdgeEngine

		client = _client()
		client.generate.side_effect = InferenceError("crash")
		engine = EdgeEngine(model="granite_4_2_8b", client=client)
		result = engine.synthesize("background text", "query")
		assert "Synthesis Failure" in result or "Err:" in result
