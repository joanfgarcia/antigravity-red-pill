"""Tests for swarm/orchestrator.py — targeting lines 24, 44-45."""

from unittest.mock import MagicMock, patch

import pytest


class TestGruOrchestrator:
	def test_is_local_ready_without_edge_model(self):
		"""Sin model_id para task edge (aunque haya GGUF) → False."""
		from red_pill.core.model_runtime import ModelRuntimeConfigError
		from red_pill.swarm.orchestrator import GruOrchestrator

		gru = GruOrchestrator()
		with patch(
			"red_pill.core.task_models.resolve_task_conduct",
			side_effect=ModelRuntimeConfigError("no task"),
		), patch("red_pill.core.task_models.DEFAULT_EDGE_MODEL", ""):
			with patch("os.getenv", return_value=""):
				result = gru.is_local_ready()
		assert result is False

	def test_is_local_ready_with_router(self):
		"""Router sano + task edge resuelto → True."""
		from red_pill.swarm.orchestrator import GruOrchestrator

		gru = GruOrchestrator()
		client = MagicMock()
		client.healthz.return_value = {"status": "ok"}
		with patch("red_pill.core.task_models.resolve_task_conduct", return_value={"profile": "granite_4_2_8b"}), patch(
			"red_pill.core.inference_client.InferenceClient", return_value=client
		):
			result = gru.is_local_ready()
		assert result is True

	def test_is_local_ready_router_down(self):
		"""Modelo resuelto pero router caído → False."""
		from red_pill.swarm.orchestrator import GruOrchestrator

		gru = GruOrchestrator()
		client = MagicMock()
		client.healthz.side_effect = OSError("router down")
		with patch("red_pill.core.task_models.resolve_task_conduct", return_value={"profile": "granite_4_2_8b"}), patch(
			"red_pill.core.inference_client.InferenceClient", return_value=client
		):
			result = gru.is_local_ready()
		assert result is False

	@pytest.mark.asyncio
	async def test_deploy_swarm_success(self):
		"""Lines 29-37: minions deployed, notify_os called."""
		from red_pill.swarm.orchestrator import GruOrchestrator

		gru = GruOrchestrator()
		mock_minion = MagicMock()
		mock_minion.id = "test-id"

		async def fake_execute(task, **kwargs):
			return {"status": "ok"}

		mock_minion.execute = fake_execute
		with patch("red_pill.core.notifier.SovereignNotifier.notify_os") as mock_notify:
			results = await gru.deploy_swarm("health_check", [mock_minion])
		assert mock_notify.called
		assert len(results) == 1

	@pytest.mark.asyncio
	async def test_run_minion_success(self):
		"""Line 42-43: execute succeeds → SwarmResult with status='success'."""
		from red_pill.swarm.orchestrator import GruOrchestrator

		gru = GruOrchestrator()
		mock_minion = MagicMock()
		mock_minion.id = "m-001"
		mock_minion.execute = MagicMock(return_value={"data": 42})

		async def fake_execute(task, **kwargs):
			return {"data": 42}

		mock_minion.execute = fake_execute
		result = await gru._run_minion(mock_minion, "test_task")
		assert result.status == "success"
		assert result.minion_id == "m-001"

	@pytest.mark.asyncio
	async def test_run_minion_exception(self):
		"""Lines 44-45: execute raises → SwarmResult with status='failed'."""
		from red_pill.swarm.orchestrator import GruOrchestrator

		gru = GruOrchestrator()
		mock_minion = MagicMock()
		mock_minion.id = "m-002"

		async def failing_execute(task, **kwargs):
			raise RuntimeError("minion crashed")

		mock_minion.execute = failing_execute
		result = await gru._run_minion(mock_minion, "test_task")
		assert result.status == "failed"
		assert "crashed" in result.error  # type: ignore
