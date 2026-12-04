"""Coverage for the SleepPhase pipeline introduced by ADR-SLEEP-001 (phase B)."""

from unittest.mock import MagicMock, patch

from red_pill.metabolism.phases import ErosionPhase, EvolutionPhase, HubSynthesisPhase, SleepContext, WashoutPhase
from red_pill.metabolism.sleep import finalize_sleep_cycle, perform_sleep_cycle

CONS = "red_pill.metabolism.phases.consolidation"
MAINT = "red_pill.metabolism.phases.maintenance_phases"
EVO = "red_pill.metabolism.phases.evolution_phase"
EPH = "red_pill.metabolism.ephemeral_server"


# ── Phase contract ────────────────────────────────────────────────────────────


def test_phase_names_and_gpu_flags():
	assert HubSynthesisPhase().name == "consolidation"
	assert HubSynthesisPhase().requires_gpu is True
	for phase in (ErosionPhase(), WashoutPhase(), EvolutionPhase()):
		assert phase.name
		assert phase.requires_gpu is False  # CPU-only default from SleepPhase


def test_is_enabled_default_and_disabled():
	phase = ErosionPhase()
	assert phase.is_enabled({}) is True
	assert phase.is_enabled({"sleep_phases": {"erosion": {"enabled": False}}}) is False
	assert phase.is_enabled({"sleep_phases": {"erosion": {"enabled": True}}}) is True


# ── SleepContext.record: producción real ──────────────────────────────────────


def test_record_accumulates_total_and_metrics():
	ctx = SleepContext(memory_manager=MagicMock())
	ctx.record("consolidation", 3, hubs=3, thread_links=7)
	ctx.record("hygiene", 2, purged=2)
	assert ctx.total_processed == 5
	assert ctx.metrics["consolidation"] == 3
	assert ctx.metrics["consolidation.hubs"] == 3
	assert ctx.metrics["consolidation.thread_links"] == 7
	assert ctx.metrics["hygiene"] == 2


def test_record_ignores_non_numeric():
	ctx = SleepContext(memory_manager=MagicMock())
	ctx.record("erosion", "boom", decayed="nope")
	assert ctx.total_processed == 0
	assert ctx.metrics["erosion"] == 0
	assert "erosion.decayed" not in ctx.metrics


def test_update_status_persists_metrics(monkeypatch, tmp_path):
	monkeypatch.setattr("red_pill.core.paths.get_state_dir", lambda: tmp_path)
	ctx = SleepContext(memory_manager=MagicMock())
	ctx.record("axon_weaver", 8, woven=8)
	ctx.update_status("axon_weaver", status="completed")
	import json

	data = json.loads((tmp_path / "sleep_phase_status.json").read_text(encoding="utf-8"))
	assert data["total_processed"] == 8
	assert data["metrics"]["axon_weaver"] == 8
	assert data["metrics"]["axon_weaver.woven"] == 8


# ── CPU-only phases delegate and swallow errors ────────────────────────────────


def test_erosion_phase_delegates():
	"""RFC-OLV-001: la fase ya no eroda ramas por umbral; corre la escalera y el reaper."""
	import red_pill.config as cfg

	ctx = SleepContext(memory_manager=MagicMock())
	with (
		patch.object(cfg, "SW_FORGETTING_LADDER_MODE", "dry_run"),
		patch(f"{MAINT}.run_ladder") as ladder,
		patch(f"{MAINT}.reap_leafless_branches") as reaper,
	):
		ErosionPhase().execute(ctx)
		ladder.assert_called_once()
		reaper.assert_called_once()


def test_washout_phase_delegates():
	ctx = SleepContext(memory_manager=MagicMock())
	with patch(f"{MAINT}.run_rhizodb_washout_and_pruning") as fn:
		WashoutPhase().execute(ctx)
		fn.assert_called_once_with(ctx.memory_manager)


def test_evolution_phase_delegates():
	ctx = SleepContext(memory_manager=MagicMock())
	with patch(f"{EVO}.IdentityEvaluator.evaluate_set_point") as fn:
		EvolutionPhase().execute(ctx)
		fn.assert_called_once_with(ctx.memory_manager)


def test_cpu_phases_swallow_exceptions():
	ctx = SleepContext(memory_manager=MagicMock())
	with patch(f"{MAINT}.run_ladder", side_effect=Exception("boom")):
		ErosionPhase().execute(ctx)  # must not raise
	with patch(f"{MAINT}.run_rhizodb_washout_and_pruning", side_effect=Exception("boom")):
		WashoutPhase().execute(ctx)
	with patch(f"{EVO}.IdentityEvaluator.evaluate_set_point", side_effect=Exception("boom")):
		EvolutionPhase().execute(ctx)


# ── _check_llm_available reachability probe ─────────────────────────────────────


def test_check_llm_available_uds_ok():
	from red_pill.metabolism import ephemeral_server as es

	with (
		patch(f"{EPH}.os.path.exists", return_value=True),
		patch(f"{EPH}.socket.socket") as sock,
	):
		sock.return_value.connect.return_value = None
		assert es._check_llm_available() is True


def test_check_llm_available_uds_refused_no_tcp():
	from red_pill.metabolism import ephemeral_server as es

	with (
		patch(f"{EPH}.os.path.exists", return_value=True),
		patch(f"{EPH}.os.remove"),
		patch(f"{EPH}.socket.socket") as sock,
		patch.object(es.cfg, "MLX_LM_URL", "", create=True),
	):
		sock.return_value.connect.side_effect = OSError("refused")
		assert es._check_llm_available() is False


def test_check_llm_available_tcp_ok():
	from red_pill.metabolism import ephemeral_server as es

	with (
		patch(f"{EPH}.os.path.exists", return_value=False),
		patch.object(es.cfg, "MLX_LM_URL", "http://127.0.0.1:8760", create=True),
		patch(f"{EPH}.socket.create_connection") as conn,
	):
		conn.return_value = MagicMock()
		assert es._check_llm_available() is True


# ── Runner: partial deferral ────────────────────────────────────────────────────


def test_runner_clears_vram_busy_on_real_cycle():
	"""Ciclo real (hubs corre) → el aviso vram_busy se limpia."""
	mgr = MagicMock()
	with (
		patch(f"{CONS}._check_llm_available", return_value=True),
		patch(f"{CONS}._run_hub_and_thread", return_value=({"hubs_written": 0}, {"links": 0})) as hubs,
		patch(f"{MAINT}.run_ladder"),
		patch(f"{MAINT}.reap_leafless_branches"),
		patch(f"{MAINT}.run_rhizodb_washout_and_pruning"),
		patch(f"{EVO}.IdentityEvaluator.evaluate_set_point"),
		patch("red_pill.core.notifier.SovereignNotifier.clear_bunker_signal") as clear,
		# Fases de síntesis: Qdrant y LLM local caídos (nunca los reales)
		patch("red_pill.metabolism.phases.synthesis_common.urllib.request.urlopen", side_effect=OSError("offline (test)")),
	):
		perform_sleep_cycle(mgr)
		hubs.assert_called_once()
		cleared = [c.args[1] for c in clear.call_args_list]
		assert "vram_busy" in cleared


def test_finalize_keeps_local_llm_pain_raised_by_this_cycle():
	"""El ciclo que difiere los hubs no puede evaporar el dolor que él mismo deja."""
	ctx = SleepContext(memory_manager=MagicMock())
	ctx.llm_offline = True
	ctx.update_status = MagicMock()
	with (
		patch("red_pill.core.notifier.SovereignNotifier.clear_bunker_signal") as clear,
		patch("red_pill.metabolism.sleep.get_event_bus"),
	):
		finalize_sleep_cycle(ctx)
	cleared = [c.args[1] for c in clear.call_args_list]
	assert "local_llm_offline" not in cleared
	assert "ariadne_thread_running" in cleared


def test_finalize_clears_local_llm_pain_after_a_healthy_cycle():
	"""Un ciclo sano sí entierra el dolor de un ciclo anterior."""
	ctx = SleepContext(memory_manager=MagicMock())
	ctx.update_status = MagicMock()
	with (
		patch("red_pill.core.notifier.SovereignNotifier.clear_bunker_signal") as clear,
		patch("red_pill.metabolism.sleep.get_event_bus"),
	):
		finalize_sleep_cycle(ctx)
	cleared = [c.args[1] for c in clear.call_args_list]
	assert "local_llm_offline" in cleared


# ── EphemeralServer lifecycle ───────────────────────────────────────────────────


def _silence_notifier():
	return patch.multiple(
		"red_pill.core.notifier.SovereignNotifier",
		notify_os=MagicMock(),
		notify_bunker=MagicMock(),
		clear_bunker_signal=MagicMock(),
	)


def test_ephemeral_is_managed_service():
	from red_pill.metabolism.ephemeral_server import EphemeralServer

	srv = EphemeralServer()
	assert srv.is_managed_service is False  # None
	srv._process = "systemd_service"
	assert srv.is_managed_service is True
	srv._process = MagicMock()
	assert srv.is_managed_service is False  # a Popen is not a managed service


def test_ephemeral_start_missing_script():
	from red_pill.metabolism.ephemeral_server import EphemeralServer

	with (
		_silence_notifier(),
		patch(f"{EPH}.get_daemon_persistent_dir") as ddir,
		patch(f"{EPH}.os.path.exists", return_value=False),
	):
		ddir.return_value = MagicMock()
		assert EphemeralServer().start(MagicMock()) is False


def test_ephemeral_start_systemd_success():
	from red_pill.metabolism.ephemeral_server import EphemeralServer

	with (
		_silence_notifier(),
		patch(f"{EPH}.get_daemon_persistent_dir") as ddir,
		patch(f"{EPH}.os.path.exists", return_value=True),
		patch("shutil.which", return_value="/usr/bin/systemctl"),
		patch(f"{EPH}.subprocess.run"),
		patch(f"{EPH}._check_llm_available", return_value=True),
		patch("time.sleep"),
	):
		ddir.return_value = MagicMock()
		srv = EphemeralServer()
		assert srv.start(MagicMock()) is True
		assert srv._process == "systemd_service"


def test_ephemeral_stop_managed_service():
	from red_pill.metabolism.ephemeral_server import EphemeralServer

	srv = EphemeralServer()
	srv._process = "systemd_service"
	with patch("urllib.request.urlopen") as uo:
		uo.return_value.__enter__.return_value = MagicMock()
		srv.stop(MagicMock(), 3)  # triggers the /unload POST, no raise


def test_ephemeral_stop_popen():
	from red_pill.metabolism.ephemeral_server import EphemeralServer

	srv = EphemeralServer()
	proc = MagicMock()
	srv._process = proc
	with _silence_notifier():
		srv.stop(MagicMock(), 5)
	proc.terminate.assert_called_once()


def test_ephemeral_start_subprocess_fallback():
	from red_pill.metabolism.ephemeral_server import EphemeralServer

	def which(name):
		return "/usr/bin/systemd-run" if name == "systemd-run" else None

	with (
		_silence_notifier(),
		patch(f"{EPH}.get_daemon_persistent_dir") as ddir,
		patch(f"{EPH}.os.path.exists", return_value=True),
		patch("shutil.which", side_effect=which),
		patch(f"{EPH}.subprocess.Popen") as popen,
		patch(f"{EPH}._check_llm_available", return_value=True),
		patch("time.sleep"),
	):
		ddir.return_value = MagicMock()
		srv = EphemeralServer()
		assert srv.start(MagicMock()) is True
		popen.assert_called_once()


def test_ephemeral_start_timeout_failure():
	from red_pill.metabolism.ephemeral_server import EphemeralServer

	with (
		_silence_notifier(),
		patch(f"{EPH}.get_daemon_persistent_dir") as ddir,
		patch(f"{EPH}.os.path.exists", return_value=True),
		patch("shutil.which", return_value="/usr/bin/systemctl"),
		patch(f"{EPH}.subprocess.run"),
		patch(f"{EPH}._check_llm_available", return_value=False),
		patch("time.sleep"),
	):
		ddir.return_value = MagicMock()
		assert EphemeralServer().start(MagicMock()) is False  # never came online


# ── M5: retirada de la ingesta (SW_INGEST_RETIRED) ──────────────────────────────


def test_consolidation_solo_sintetiza_hubs(monkeypatch):
	"""La fase (única) sintetiza hubs+hilo y NO drena interaction_memories."""
	mgr = MagicMock()
	mgr.client.collection_exists.return_value = True
	ctx = SleepContext(memory_manager=mgr)

	called = {"hubs": 0}

	def fake_synth(mm, **kw):
		called["hubs"] += 1
		return {"enabled": True}

	with (
		patch(f"{CONS}._check_llm_available", return_value=True),
		patch("red_pill.metabolism.hub_synthesis.synthesize_session_hubs", side_effect=fake_synth),
		patch("red_pill.metabolism.thread_synthesis.weave_member_threads", return_value={"enabled": True}),
	):
		HubSynthesisPhase().execute(ctx)

	assert called["hubs"] == 1
	drain_scrolls = [c for c in mgr.client.scroll.call_args_list if c.kwargs.get("collection_name") == "interaction_memories"]
	assert drain_scrolls == []
