from unittest.mock import MagicMock, patch

from red_pill.metabolism.sleep import chunk_text, distill_engram, perform_sleep_cycle, synthesize_hub


def _synthesis_services_down():
	"""Las fases de síntesis (OperatorProfile/RecentActivity) hablan HTTP con Qdrant y
	el LLM local: en test, ambos caídos (nunca el Bünker ni el daemon reales)."""
	return patch("red_pill.metabolism.phases.synthesis_common.urllib.request.urlopen", side_effect=OSError("offline (test)"))


def test_chunk_text():
	text = "This is a long text. It has multiple sentences. We want to test chunking."
	chunks = chunk_text(text, size=20)
	assert len(chunks) > 1
	assert "".join(chunks) == text


def test_chunk_text_edge_cases():
	assert chunk_text("", size=10) == []
	assert chunk_text("short", size=10) == ["short"]


def test_distill_engram():
	from red_pill.core.providers import ProviderRegistry

	mock_inference = ProviderRegistry.get_inference_provider("sip")
	mock_inference.generate.return_value = '{"summary": "test", "emotion": "joy", "intensity": 0.9}'  # type: ignore
	result = distill_engram("raw content")
	assert result["summary"] == "test"
	assert result["emotion"] == "joy"
	assert result["intensity"] == 0.9


def test_distill_engram_fallback():
	from red_pill.core.providers import ProviderRegistry

	mock_inference = ProviderRegistry.get_inference_provider("sip")
	mock_inference.generate.side_effect = Exception("Network fail")  # type: ignore
	result = distill_engram("raw content")
	assert "raw content" in result["summary"]
	assert result["emotion"] == "neutral"


def test_synthesize_hub(monkeypatch):
	from red_pill.core.inference_client import InferenceClient, InferenceResponse

	monkeypatch.setattr(
		"red_pill.core.task_models.resolve_task_conduct",
		lambda task: {"profile": "granite_4_2_8b", "temperature": 0.1, "max_tokens": 1024, "thinking": "off"},
	)
	seen = {}

	def fake_chat(self, messages, *, model, **params):
		seen["model"] = model
		seen["messages"] = messages
		return InferenceResponse({"choices": [{"message": {"content": "[TreeKEM Fix] Arreglado el leaf_index omitido en el hash del árbol."}}]})

	monkeypatch.setattr(InferenceClient, "chat", fake_chat)
	result = synthesize_hub(["s1", "s2"])
	assert result == "[TreeKEM Fix] Arreglado el leaf_index omitido en el hash del árbol."
	assert seen["model"] == "granite_4_2_8b"


@patch("red_pill.metabolism.phases.consolidation._check_llm_available", return_value=True)
def test_perform_sleep_cycle_empty_buffer(mock_llm):
	mock_mem_mgr = MagicMock()
	mock_mem_mgr.client.collection_exists.return_value = True
	mock_mem_mgr.client.scroll.return_value = ([], None)
	with _synthesis_services_down():
		assert perform_sleep_cycle(mock_mem_mgr) == 0


def test_detect_category_heuristics_non_string():
	from red_pill.metabolism.sleep import detect_category_heuristics

	assert detect_category_heuristics({"some": "dict"}) == "social"
	assert detect_category_heuristics(12.34) == "social"
	assert detect_category_heuristics("```python\nprint(1)```") == "work"


def test_distill_engram_malformed_json_types():
	from red_pill.core.providers import ProviderRegistry

	mock_inference = ProviderRegistry.get_inference_provider("sip")

	# Scenario 1: emotion is a dict, intensity is a dict, category is a dict
	mock_inference.generate.return_value = (
		'{"summary": "dict test", "emotion": {"type": "joy"}, "intensity": {"value": 0.95}, "category": {"name": "work"}}'  # type: ignore
	)
	res1 = distill_engram("raw content")
	assert res1["summary"] == "dict test"
	assert res1["emotion"] == "joy"
	assert res1["intensity"] == 0.95
	assert res1["category"] == "work"

	# Scenario 2: emotion is a float, category is None
	mock_inference.generate.return_value = '{"summary": "float test", "emotion": 12.3, "intensity": "invalid", "category": null}'  # type: ignore
	res2 = distill_engram("raw content")
	assert res2["summary"] == "float test"
	assert res2["emotion"] == "neutral"  # V3: values outside the closed taxonomy normalize to neutral
	assert res2["intensity"] == 0.5
	assert res2["category"] == "social"  # fallback_category is social


def test_chunk_text_runt_absorption():
	# A trailing shard under 15% of size folds into the previous chunk
	text = ("A" * 490 + ". ") + ("B" * 480 + ". ") + "tail..."
	chunks = chunk_text(text, size=500)
	assert "".join(chunks) == text
	assert len(chunks[-1]) >= 500 * 0.15 or len(chunks) == 1
	assert chunks[-1].endswith("tail...")


def test_chunk_text_runt_single_chunk_untouched():
	# A single short text is never "absorbed" into nothing
	assert chunk_text("tiny", size=500) == ["tiny"]


def test_emotion_synonyms_normalization():
	from red_pill.core.providers import ProviderRegistry

	mock_inference = ProviderRegistry.get_inference_provider("sip")
	mock_inference.generate.return_value = '{"summary": "test entusiasmo", "emotion": "entusiasmo", "intensity": 0.85, "category": "social"}'  # type: ignore
	res = distill_engram("raw content")
	assert res["emotion"] == "joy"

	mock_inference.generate.return_value = '{"summary": "test ansiedad", "emotion": "ansiedad", "intensity": 0.7, "category": "social"}'  # type: ignore
	res2 = distill_engram("raw content")
	assert res2["emotion"] == "anxiety"


def test_audit_engram_quality():
	from red_pill.metabolism.distiller import audit_engram_quality

	with patch("red_pill.core.providers.ProviderRegistry.get_inference_provider") as mock_prov:
		mock_provider = MagicMock()
		mock_prov.return_value = mock_provider

		# Scenario 1: LLM deems memory clinical/3rd-person -> needs_redistillation = True
		mock_provider.generate.return_value = '{"needs_redistillation": true, "reason": "3rd person clinical observer"}'
		assert audit_engram_quality("Joan informó que...") is True

		# Scenario 2: LLM deems memory clean 1st-person -> needs_redistillation = False
		mock_provider.generate.return_value = '{"needs_redistillation": false, "reason": "Clean 1st-person voice"}'
		assert audit_engram_quality("Me dijiste que en Zaragoza estabas de visita...") is False


def test_multi_hub_batching_partitioning():
	"""El batching es de producción (partition_hub_items), no una copia local.

	Antes este test reimplementaba el slicing y pasaba aunque el pipeline
	hubiera perdido el batching (regresión de 8.0.0). Ahora ejerce el helper
	real que usa `synthesize_hub_v2`.
	"""
	from red_pill.metabolism.distiller import partition_hub_items, render_hub_items

	chunks = [
		{"summary": f"Chunk {i} " + ("x" * 80), "texture": "", "emotion": "neutral", "intensity": 0.5, "category": "work"}
		for i in range(14)
	]
	batches = partition_hub_items(chunks, budget=500, max_chunks=4)

	assert sum(len(b) for b in batches) == 14
	assert all(len(render_hub_items(b)) <= 500 for b in batches)
	assert max(len(b) for b in batches) <= 4


def test_cleanup_orphan_raw_parents():
	from red_pill.metabolism.maintenance import cleanup_orphan_raw_parents

	mock_mem_mgr = MagicMock()
	mock_client = mock_mem_mgr.client
	mock_client.collection_exists.return_value = True

	# parent1 has children that no longer exist (retrieve -> [])
	parent1 = MagicMock(id="parent1", payload={"lazarus_phase": "raw_parent", "associations": ["child1", "child2"]})
	mock_client.scroll.side_effect = [([parent1], None), ([], None)]
	mock_client.retrieve.return_value = []

	report = cleanup_orphan_raw_parents(mock_mem_mgr, collections=["work_memories"])
	assert report["work_memories"] == 1
	assert mock_client.delete.called
