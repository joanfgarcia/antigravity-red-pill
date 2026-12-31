"""Tests de resolución task → model_id (RFC-INFER-001 D-06)."""

from unittest.mock import patch

from red_pill.core.model_runtime import ModelRuntimeConfigError
from red_pill.core.task_models import resolve_edge_model, resolve_task_model


def test_resolve_task_model_reads_profile():
	with patch(
		"red_pill.core.task_models.resolve_task_conduct",
		return_value={"profile": "granite_4_2_8b"},
	):
		assert resolve_task_model("edge") == "granite_4_2_8b"


def test_missing_task_uses_explicit_fallback():
	with patch(
		"red_pill.core.task_models.resolve_task_conduct",
		side_effect=ModelRuntimeConfigError("no task"),
	):
		assert resolve_task_model("edge", fallback="granite_4_2_8b") == "granite_4_2_8b"


def test_empty_profile_uses_fallback():
	with patch("red_pill.core.task_models.resolve_task_conduct", return_value={"profile": ""}):
		assert resolve_task_model("edge", fallback="granite_4_2_8b") == "granite_4_2_8b"


def test_resolve_edge_model_env_override_on_missing_task(monkeypatch):
	monkeypatch.setenv("REDPILL_EDGE_PROFILE", "granite_4_2_8b")
	with patch(
		"red_pill.core.task_models.resolve_task_conduct",
		side_effect=ModelRuntimeConfigError("no task"),
	):
		assert resolve_edge_model() == "granite_4_2_8b"


def test_resolve_edge_model_defaults_when_no_task_and_no_env(monkeypatch):
	monkeypatch.delenv("REDPILL_EDGE_PROFILE", raising=False)
	with patch(
		"red_pill.core.task_models.resolve_task_conduct",
		side_effect=ModelRuntimeConfigError("no task"),
	):
		assert resolve_edge_model() == "granite_4_2_8b"


def test_resolve_task_plan_merge_conduct_y_override():
	from red_pill.core.task_models import resolve_task_plan

	with patch(
		"red_pill.core.task_models.resolve_task_conduct",
		return_value={
			"profile": "granite_4_2_8b",
			"temperature": 0.1,
			"max_tokens": 512,
			"thinking": "on",
			"reasoning_effort": "high",
			"sampling": {"top_p": 0.95},
		},
	):
		plan = resolve_task_plan("hub")
		assert plan["model"] == "granite_4_2_8b"
		assert plan["temperature"] == 0.1 and plan["max_tokens"] == 512
		assert plan["thinking"] == "on" and plan["reasoning_effort"] == "high"
		assert plan["sampling"] == {"top_p": 0.95}

		pinned = resolve_task_plan("hub", model="k2_horizon_7b")
		assert pinned["model"] == "k2_horizon_7b"
		assert pinned["temperature"] == 0.1  # conducta de la task, modelo fijado


def test_placement_from_device_fallback():
	from red_pill.core.task_models import placement_from_device_fallback

	assert placement_from_device_fallback(None) is None
	assert placement_from_device_fallback([]) is None
	assert placement_from_device_fallback(["gpu"]) == {"device": "gpu", "mode": "require", "wait_timeout_s": 0}
	assert placement_from_device_fallback(["gpu", "cpu"]) == {"device": "gpu", "mode": "prefer", "wait_timeout_s": 0}
	assert placement_from_device_fallback(["cpu"]) == {"device": "cpu", "mode": "require", "wait_timeout_s": 0}


def test_task_chat_resuelve_task_sin_enviar_campos_dominio():
	from red_pill.core.inference_client import InferenceResponse
	from red_pill.core.task_models import task_chat, task_generate

	calls = []

	class FakeClient:
		def chat(self, messages, *, model, **params):
			calls.append({"messages": messages, "model": model, **params})
			return InferenceResponse({"choices": [{"message": {"content": "ok"}}]})

	conduct = {
		"profile": "k2_horizon_7b",
		"temperature": 0.1,
		"max_tokens": 2048,
		"thinking": "off",
		"sampling": {"top_p": 0.95, "top_k": 40},
	}
	with patch("red_pill.core.task_models.resolve_task_conduct", return_value=conduct):
		text = task_generate(
			FakeClient(),
			"annotate",
			"hola",
			system="sys",
			placement={"device": "gpu", "mode": "require", "wait_timeout_s": 0},
			repeat_penalty=1.1,
			timeout=30,
		)
		response = task_chat(FakeClient(), "annotate", [{"role": "user", "content": "x"}], temperature=0.0, max_tokens=32)

	assert text == "ok" and response["choices"][0]["message"]["content"] == "ok"
	call = calls[0]
	assert call["model"] == "k2_horizon_7b"
	assert call["messages"][0] == {"role": "system", "content": "sys"}
	assert call["temperature"] == 0.1 and call["max_tokens"] == 2048
	assert call["thinking"] == "off"
	assert call["top_p"] == 0.95 and call["top_k"] == 40
	assert call["repeat_penalty"] == 1.1
	assert call["placement"] == {"device": "gpu", "mode": "require", "wait_timeout_s": 0}
	assert "task" not in call and "profile" not in call
	overridden = calls[1]
	assert overridden["temperature"] == 0.0 and overridden["max_tokens"] == 32


def test_task_chat_sin_model_id_falla_antes_de_red():
	import pytest

	from red_pill.core.inference_client import InferenceError
	from red_pill.core.task_models import task_chat

	class FakeClient:
		def chat(self, *a, **k):
			raise AssertionError("no debió llamar al router")

	with patch("red_pill.core.task_models.resolve_task_conduct", return_value={"profile": ""}):
		with pytest.raises(InferenceError) as exc:
			task_chat(FakeClient(), "desconocida", [{"role": "user", "content": "x"}])
	assert exc.value.code == "invalid_request"


def test_paridad_f2_tareas_activas_y_router_sin_nombres_dominio():
	from pathlib import Path
	from unittest.mock import patch

	from red_pill.core.task_models import resolve_task_plan

	# Matriz congelada del §4.0.3/§4.0.5 F2 (task -> model_id, thinking).
	expected = {
		"annotate": ("k2_horizon_7b", "off"),
		"distill": ("bonsai_25_27b_distill", "off"),
		"titles": ("bonsai_2_9b", "off"),
		"hub": ("k2_horizon_7b", "off"),
		"minion_tool": ("k2_horizon_7b", "off"),
		"refine": ("granite_4_2_8b", "off"),
		"validate": ("granite_4_2_8b", "off"),
		"conversation": ("granite_4_2_8b", "low"),
		"distill_low": ("granite_4_2_8b", "low"),
	}
	for task, (model_id, thinking) in expected.items():
		with patch(
			"red_pill.core.task_models.resolve_task_conduct",
			return_value={"profile": model_id, "thinking": thinking, "temperature": 0.1, "max_tokens": 128},
		):
			plan = resolve_task_plan(task)
		assert plan["model"] == model_id, task
		assert plan["thinking"] == thinking, task
		assert "task" not in plan or plan["task"] == task

	root = Path(__file__).resolve().parents[1] / "local_router"
	for path in root.rglob("*.py"):
		if "__pycache__" in path.parts:
			continue
		text = path.read_text(encoding="utf-8")
		for word in ("annotate", "distill", "titles", "minion_tool", "distill_low"):
			assert word not in text, f"nombre de tarea de dominio {word!r} en {path.name}"
