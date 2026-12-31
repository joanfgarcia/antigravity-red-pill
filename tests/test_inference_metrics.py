"""Métricas locales `task → model_id` del cliente (RFC-INFER-001 F1 #5)."""

from __future__ import annotations

from pathlib import Path

import pytest

from red_pill.core import inference_metrics
from red_pill.core.inference_client import InferenceError, InferenceResponse


@pytest.fixture(autouse=True)
def _isolated_metrics(tmp_path, monkeypatch):
	path = tmp_path / "inference_metrics.json"
	monkeypatch.setenv("REDPILL_INFERENCE_METRICS_FILE", str(path))
	inference_metrics.reset(path)
	yield path
	inference_metrics.reset()


class _FakeClient:
	def __init__(self, *, error: Exception | None = None):
		self.error = error

	def chat(self, messages, *, model, **params):
		if self.error is not None:
			raise self.error
		return InferenceResponse({"choices": [{"message": {"content": "ok"}}]})


def test_task_generate_registra_task_model_latencia(monkeypatch):
	from red_pill.core import task_models

	monkeypatch.setattr(
		task_models,
		"resolve_task_conduct",
		lambda task: {"profile": "k2_horizon_7b", "temperature": 0.1, "max_tokens": 64, "thinking": "off"},
	)
	out = task_models.task_generate(_FakeClient(), "annotate", "hola")
	assert out == "ok"
	snap = inference_metrics.snapshot()
	row = snap["annotate|k2_horizon_7b"]
	assert row["task"] == "annotate" and row["model_id"] == "k2_horizon_7b"
	assert row["calls"] == 1 and row["errors"] == 0
	assert row["total_latency_ms"] >= 0 and row["last_ts"] is not None


def test_task_chat_error_registra_error_y_relanza(monkeypatch):
	from red_pill.core import task_models

	monkeypatch.setattr(
		task_models,
		"resolve_task_conduct",
		lambda task: {"profile": "granite_4_2_8b", "temperature": 0.1, "max_tokens": 64, "thinking": "off"},
	)
	with pytest.raises(InferenceError):
		task_models.task_chat(
			_FakeClient(error=InferenceError("mini", status=503, code="backend_unavailable", type="server_error")),
			"hub",
			[{"role": "user", "content": "x"}],
		)
	row = inference_metrics.snapshot()["hub|granite_4_2_8b"]
	assert row["calls"] == 1 and row["errors"] == 1
	assert row["last_error"] == "backend_unavailable"


def test_metricas_persisten_y_se_recargan(_isolated_metrics):
	path: Path = _isolated_metrics
	inference_metrics.record_call("distill", "bonsai_25_27b_distill", 12.5)
	assert path.is_file()
	inference_metrics.reset()
	# reset() sin path limpia memoria y fuerza recarga desde disco
	row = inference_metrics.snapshot()["distill|bonsai_25_27b_distill"]
	assert row["calls"] == 1 and row["last_latency_ms"] == 12.5


def test_classify_de_realtime_tag_tambien_registra(monkeypatch):
	import red_pill.config as cfg
	from red_pill.core import realtime_tag

	monkeypatch.setattr(cfg, "MEMENTO_REALTIME_TAG_ENABLED", True)
	monkeypatch.setattr(cfg, "MEMENTO_REALTIME_TAG_MODEL", "laya-multilingual")

	def fake_classify(self, input, **kwargs):
		return InferenceResponse(
			{
				"model": "laya-multilingual",
				"latency_ms": 3,
				"result": {"emotion": {"label": "calm", "confidence": 0.9}, "theme": {"label": "work", "confidence": 0.8}, "confidence": 0.8, "low_confidence": False},
			}
		)

	monkeypatch.setattr("red_pill.core.inference_client.InferenceClient.classify", fake_classify)
	assert realtime_tag.tag_turn("hola")["tag_status"] == "ok"
	row = inference_metrics.snapshot()["classify|laya-multilingual"]
	assert row["calls"] == 1 and row["errors"] == 0
