"""Manifiesto HF y decisión de refresco: auto descarga, notify solo avisa."""

import asyncio
import json

from red_pill.core import hf_models


def _spec(repo="org/model", mode="notify"):
	return hf_models.ModelSpec(repo=repo, mode=mode)


def test_decide_matrix():
	assert hf_models.decide(_spec(mode="auto"), "a", "a") == "up-to-date"
	assert hf_models.decide(_spec(mode="auto"), "a", "b") == "download"
	assert hf_models.decide(_spec(mode="notify"), "a", "b") == "notify"
	assert hf_models.decide(_spec(mode="off"), "a", "b") == "skip"
	assert hf_models.decide(_spec(mode="auto"), None, "b") == "download"
	assert hf_models.decide(_spec(mode="notify"), None, None) == "missing"


def test_load_manifest_parses_and_normalizes(tmp_path):
	manifest = tmp_path / "hf_models.yaml"
	manifest.write_text(
		"models:\n"
		"  - repo: org/auto\n    mode: auto\n"
		"  - repo: org/weird\n    mode: banana\n"
		"  - not-a-repo: true\n",
		encoding="utf-8",
	)
	specs = hf_models.load_manifest(manifest)
	assert [s.repo for s in specs] == ["org/auto", "org/weird"]
	assert specs[0].mode == "auto"
	assert specs[1].mode == "notify"  # modo inválido degrada, no revienta


def test_load_manifest_missing_or_broken_returns_empty(tmp_path):
	assert hf_models.load_manifest(tmp_path / "nope.yaml") == []
	broken = tmp_path / "broken.yaml"
	broken.write_text("models: [", encoding="utf-8")
	assert hf_models.load_manifest(broken) == []


def test_cached_revision_searches_fastembed_cache_case_insensitive(tmp_path, monkeypatch):
	hf_root = tmp_path / "hf"
	fastembed_root = tmp_path / "fastembed"
	ref = fastembed_root / "models--qdrant--paraphrase" / "refs"
	ref.mkdir(parents=True)
	(ref / "main").write_text("faf4aa42\n", encoding="utf-8")

	monkeypatch.setattr(hf_models, "_cache_roots", lambda: [hf_root, fastembed_root])
	assert hf_models.cached_revision("Qdrant/paraphrase") == "faf4aa42"
	assert hf_models.cached_revision("org/missing") is None


def test_refresh_auto_downloads_only_auto():
	downloaded = []

	def downloader(repo, revision):
		downloaded.append((repo, revision))

	results = hf_models.refresh(
		apply=True,
		specs=[_spec("org/auto", "auto"), _spec("org/notify", "notify")],
		upstream_lookup=lambda repo, rev: "new",
		cached_lookup=lambda repo, rev: "old",
		downloader=downloader,
	)
	assert downloaded == [("org/auto", "new")]
	assert [r.action for r in results] == ["downloaded", "notify"]
	assert hf_models.summarize(results)["available"] == ["org/notify"]


def test_refresh_check_never_downloads():
	called = []
	results = hf_models.refresh(
		apply=False,
		specs=[_spec("org/auto", "auto")],
		upstream_lookup=lambda repo, rev: "new",
		cached_lookup=lambda repo, rev: "old",
		downloader=lambda *a: called.append(a),
	)
	assert called == []
	assert results[0].action == "would-download"


def test_refresh_records_error_without_raising():
	def boom(repo, rev):
		raise ConnectionError("hub caído")

	results = hf_models.refresh(
		apply=True,
		specs=[_spec("org/auto", "auto")],
		upstream_lookup=boom,
		cached_lookup=lambda repo, rev: "old",
		downloader=lambda *a: None,
	)
	assert results[0].action == "error"
	assert "ConnectionError" in results[0].error


def test_state_roundtrip(tmp_path, monkeypatch):
	state = tmp_path / "hf_model_refresh.json"
	monkeypatch.setattr(hf_models, "state_path", lambda: state)
	results = [hf_models.ModelResult(repo="org/model", mode="auto", action="downloaded")]
	hf_models.write_state(results, ran_at=1000.0)
	assert hf_models.last_run_ts() == 1000.0
	payload = json.loads(state.read_text(encoding="utf-8"))
	assert payload["results"][0]["action"] == "downloaded"


def test_janitor_plugin_respects_cadence(monkeypatch):
	from red_pill.swarm.agents.janitor_plugins import hf_model_refresh as plugin_mod

	plugin = plugin_mod.HFModelRefreshPlugin()
	# Pase de hace 1 día: por debajo de la cadencia de 7 → no debe lanzar worker.
	monkeypatch.setattr(hf_models, "last_run_ts", lambda: __import__("time").time() - 86400)

	class Janitor:
		def log(self, _msg):
			pass

	result = asyncio.run(plugin.execute(Janitor(), {"plugins": {"hf_model_refresh": {"interval_days": 7}}}))
	assert result["hf_refresh_status"] == "skipped"


def test_janitor_plugin_signals_available(monkeypatch):
	from red_pill.swarm.agents.janitor_plugins import hf_model_refresh as plugin_mod

	plugin = plugin_mod.HFModelRefreshPlugin()
	monkeypatch.setattr(hf_models, "last_run_ts", lambda: 0.0)

	summary = {"downloaded": [], "available": ["org/notify"], "errors": []}
	monkeypatch.setattr(plugin, "_run_worker", lambda cfg, janitor: summary)

	class Manager:
		def __init__(self):
			self.calls = []

		def inject_signal(self, *args, **kwargs):
			self.calls.append((args, kwargs))

	manager = Manager()

	class Janitor:
		def log(self, _msg):
			pass

	result = asyncio.run(
		plugin.execute(Janitor(), {"plugins": {"hf_model_refresh": {"interval_days": 7}}}, memory_manager=manager)
	)
	assert result["hf_refresh_status"] == "ran"
	assert result["hf_refresh_available"] == ["org/notify"]
	assert manager.calls and manager.calls[0][0][0] == plugin_mod.SIGNAL_NAME
	assert manager.calls[0][1]["signal_type"] == "info"


def test_janitor_plugin_worker_failure_is_not_a_crash(monkeypatch):
	from red_pill.swarm.agents.janitor_plugins import hf_model_refresh as plugin_mod

	plugin = plugin_mod.HFModelRefreshPlugin()
	monkeypatch.setattr(hf_models, "last_run_ts", lambda: 0.0)
	monkeypatch.setattr(plugin, "_run_worker", lambda cfg, janitor: None)

	class Janitor:
		def log(self, _msg):
			pass

	result = asyncio.run(plugin.execute(Janitor(), {"plugins": {"hf_model_refresh": {}}}))
	assert result["hf_refresh_status"] == "failed"
