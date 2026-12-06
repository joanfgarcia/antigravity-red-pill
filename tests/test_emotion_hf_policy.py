"""El clasificador de emoción carga de caché cuando HF_OFFLINE=1."""

import sys
import types

from red_pill.core import hf_policy
from red_pill.utils import emotion


def test_emotion_model_loads_local_only(monkeypatch):
	seen = {}

	class FakeTokenizer:
		@classmethod
		def from_pretrained(cls, name, **kwargs):
			seen["tokenizer"] = (name, kwargs)
			return object()

	class FakeModel:
		@classmethod
		def from_pretrained(cls, name, **kwargs):
			seen["model"] = (name, kwargs)
			return object()

	def fake_pipeline(*args, **kwargs):
		seen["pipeline"] = (args, kwargs)
		return lambda text: [{"label": "neutral", "score": 0.9}]

	fake_transformers = types.SimpleNamespace(
		AutoTokenizer=FakeTokenizer,
		AutoModelForSequenceClassification=FakeModel,
		pipeline=fake_pipeline,
	)
	monkeypatch.setitem(sys.modules, "transformers", fake_transformers)
	monkeypatch.setattr(hf_policy, "apply_env", lambda *a, **k: None)
	monkeypatch.setattr(hf_policy, "pretrained_kwargs", lambda: {"local_files_only": True})
	monkeypatch.setattr(emotion, "_classifier", None)
	monkeypatch.setattr(emotion, "_model_failed", False)

	result = emotion.get_emotions("hola")

	assert result == [{"label": "neutral", "score": 0.9}]
	assert seen["tokenizer"][1] == {"local_files_only": True}
	assert seen["model"][1] == {"local_files_only": True}
	assert seen["pipeline"][1]["model"] is not None
	assert seen["pipeline"][1]["tokenizer"] is not None
