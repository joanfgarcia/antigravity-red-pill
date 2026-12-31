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
