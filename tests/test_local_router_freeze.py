"""Freeze nativo de KV en el router local (RFC-S04 F1).

Cubre adaptador PolyStrata + manifiesto fail-closed, SAVE→unload→RESTORE con
lease/journal, fallback replay ante motor sin soporte/manifiesto corrupto,
guarda de disco (SessionRefused 503), aviso multi-sesión (D-19), endpoints
admin y recuperación por watchdog/arranque. Sin red, GPU ni systemd.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

import local_router.kv_freeze as kv
from local_router.router import (
	LocalRouter,
	ModelSpec,
	RouterConfig,
	SessionRefused,
	build_app,
	load_config,
)

PROPS = {
	"build_info": "PolyStrata 0.1.66",
	"model_path": "/models/qwen4.gguf",
	"model_alias": "qwen4-backend",
}


class FakeEngine:
	def __init__(self, freeze_dir: Path, *, save_error: int | None = None, restore_error: int | None = None, props_error: int | None = None):
		self.freeze_dir = freeze_dir
		self.save_error = save_error
		self.restore_error = restore_error
		self.props_error = props_error
		self.calls: list[tuple[str, str, str]] = []
		self.saved_files: list[str] = []
		self.restored_files: list[str] = []

	def __call__(self, request: httpx.Request) -> httpx.Response:
		path = request.url.path
		query = request.url.query.decode()
		self.calls.append((request.method, path, query))
		if path == "/props":
			if self.props_error:
				return _err(self.props_error, "props")
			return httpx.Response(200, json=PROPS)
		if path == "/slots/0":
			payload = json.loads(request.content or b"{}")
			filename = payload.get("filename")
			if query == "action=save":
				if self.save_error:
					return _err(self.save_error, "save error")
				blob = b"KV:" + filename.encode() + b":tokens"
				(self.freeze_dir / filename).write_bytes(blob)
				self.saved_files.append(filename)
				return httpx.Response(
					200,
					json={
						"id_slot": 0,
						"filename": filename,
						"n_saved": 4242,
						"n_written": len(blob),
						"timings": {"save_ms": 12.5},
					},
				)
			if query == "action=restore":
				if self.restore_error:
					return _err(self.restore_error, "restore error")
				file_path = self.freeze_dir / filename
				if not file_path.is_file():
					return _err(404, "no saved session")
				data = file_path.read_bytes()
				self.restored_files.append(filename)
				return httpx.Response(
					200,
					json={
						"id_slot": 0,
						"filename": filename,
						"n_restored": 4242,
						"n_read": len(data),
						"timings": {"restore_ms": 9.5},
					},
				)
			return _err(400, "action")
		if path == "/v1/chat/completions":
			return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
		if path == "/v1/models":
			return httpx.Response(200, json={"data": [{"id": "m1"}]})
		return _err(404, "no")


def _err(status: int, msg: str) -> httpx.Response:
	return httpx.Response(status, json={"error": {"message": msg, "type": "server_error"}})


def make_cfg(tmp_path: Path, *, freeze: bool = True, engine: str = "strata-poly", min_free: float = 4096.0, lease_ttl: float = 60.0):
	models = {
		"m1": ModelSpec(
			"m1",
			"unit1.service",
			9001,
			1024,
			card={"flavor": {"context": 1024, "kv": "basinkv", "index": "sphere", "kv_quant": "wht_int4"}},
			engine=engine,
		),
		"m2": ModelSpec("m2", "unit2.service", 9002, 2048),
	}
	return RouterConfig(
		host="127.0.0.1",
		port=8780,
		default_model="m1",
		idle_timeout_s=0.05,
		load_timeout_s=1.0,
		models=models,
		lease_ttl_s=lease_ttl,
		freeze_enabled=freeze,
		freeze_dir=str(tmp_path / "kv-freeze") if freeze else "",
		freeze_min_free_disk_mib=min_free,
		# Los tests F1 son el contrato histórico (plano y una sola sesión);
		# cifrado y multi-sesión tienen suite propia en test_local_router_freeze_f2.py.
		freeze_encryption=False,
		freeze_multi_session=False,
	)


def make_fakes(*, start_ok: bool = True):
	state = {"unit1.service": True, "unit2.service": False}
	calls: list[tuple[str, ...]] = []

	def systemctl(*args):
		calls.append(args)
		if args[0] == "stop":
			state[args[1]] = False
			return True
		if args[0] == "start":
			if start_ok:
				state[args[1]] = True
			return start_ok
		return True

	async def health(spec):
		return bool(state.get(spec.unit, False))

	return state, calls, systemctl, health


def _client(engine: FakeEngine) -> httpx.AsyncClient:
	return httpx.AsyncClient(transport=httpx.MockTransport(engine))


def _body(text: str = "hola") -> dict:
	return {
		"model": "m1",
		"messages": [
			{"role": "system", "content": "eres un asistente"},
			{"role": "user", "content": text},
		],
	}


def _record(router: LocalRouter, session: str, text: str = "hola") -> None:
	asyncio.run(router.proxy_chat(_body(text), session_id=session))


def _freeze_dir(cfg: RouterConfig) -> Path:
	return Path(cfg.freeze_dir)


@pytest.fixture(autouse=True)
def ample_disk(monkeypatch):
	monkeypatch.setattr(kv, "disk_free_bytes", lambda _path: 100 * 1024 * 1024 * 1024)


def test_freeze_save_unload_release_restore_roundtrip(tmp_path):
	cfg = make_cfg(tmp_path)
	engine = FakeEngine(_freeze_dir(cfg))
	client = _client(engine)
	_state, calls, systemctl, health = make_fakes()
	journal = tmp_path / "lease.json"
	router = LocalRouter(cfg, systemctl=systemctl, health=health, client=client, stats=lambda: None, journal_path=journal)
	router.active_model = "m1"
	_record(router, "opencode:ses_1")

	lease = asyncio.run(router.acquire_lease("job:media", purpose="image"))
	assert lease["previous_model"] == "m1"
	out = asyncio.run(router.unload(lease_id=lease["lease_id"]))
	assert out["unloaded"] == ["unit1.service", "unit2.service"]
	freeze = out["freeze"]
	assert freeze["ok"] is True and freeze["status"] == "frozen"
	assert freeze["session_id"] == "opencode:ses_1"
	assert freeze["tokens"] == 4242 and freeze["bytes"] > 0
	assert ("POST", "/slots/0", "action=save") in engine.calls
	assert ("stop", "unit1.service") in calls
	assert router.active_model is None

	manifest_path = _freeze_dir(cfg) / freeze["manifest_file"]
	blob_path = _freeze_dir(cfg) / freeze["blob_file"]
	assert manifest_path.is_file() and blob_path.is_file()
	assert (manifest_path.stat().st_mode & 0o777) == 0o600
	assert (blob_path.stat().st_mode & 0o777) == 0o600
	manifest = json.loads(manifest_path.read_text())
	assert manifest["schema"] == kv.MANIFEST_SCHEMA
	assert manifest["session_id"] == "opencode:ses_1"
	assert manifest["model_id"] == "m1"
	assert manifest["flavor"] == "basinkv/sphere/wht_int4/1024"
	assert manifest["kv"] == {"scheme": "basinkv", "index": "sphere", "quant": "wht_int4"}
	assert manifest["n_ctx"] == 1024
	assert manifest["engine"] == "strata-poly"
	assert manifest["engine_version"] == "PolyStrata 0.1.66"
	assert manifest["owner"] == "job:media"
	assert manifest["lease_id"] == lease["lease_id"]
	assert len(manifest["sha256"]) == 64

	journal_data = json.loads(journal.read_text())
	assert journal_data["restore_model"] == "m1"
	assert journal_data["pending_restore"]["m1"]["blob_file"] == freeze["blob_file"]
	status = router.status()
	assert status["swap"]["phase"] == "unloaded"
	assert status["swap"]["last_freeze"]["status"] == "frozen"
	assert [s["session_id"] for s in status["paused_sessions"]] == ["opencode:ses_1"]

	released = asyncio.run(router.release_lease(lease["lease_id"]))
	assert released["restored"] == "m1"
	assert released["restore"]["ok"] is True and released["restore"]["status"] == "restored"
	assert released["restore"]["session_id"] == "opencode:ses_1"
	assert released["restore"]["tokens"] == 4242
	assert engine.restored_files == [freeze["blob_file"]]
	assert ("start", "unit1.service") in calls
	assert not manifest_path.exists() and not blob_path.exists()
	assert router.active_model == "m1" and router.lease is None
	assert router.status()["paused_sessions"] == []
	assert router._last_recovery["ok"] is True
	assert router._last_recovery["kv_restore"]["status"] == "restored"
	assert asyncio.run(client.aclose()) is None


@pytest.mark.parametrize(
	"mutation,reason",
	[
		("flavor", "manifest_mismatch"),
		("sha", "sha256_mismatch"),
		("engine_version", "manifest_mismatch"),
	],
)
def test_manifest_incompatible_or_corrupt_falls_back_to_replay(tmp_path, mutation, reason):
	cfg = make_cfg(tmp_path)
	engine = FakeEngine(_freeze_dir(cfg))
	client = _client(engine)
	_state, _calls, systemctl, health = make_fakes()
	router = LocalRouter(cfg, systemctl=systemctl, health=health, client=client, stats=lambda: None, journal_path=tmp_path / "lease.json")
	router.active_model = "m1"
	_record(router, "opencode:ses_bad")
	lease = asyncio.run(router.acquire_lease("job:media"))
	unload = asyncio.run(router.unload(lease_id=lease["lease_id"]))
	freeze = unload["freeze"]
	manifest_path = _freeze_dir(cfg) / freeze["manifest_file"]
	blob_path = _freeze_dir(cfg) / freeze["blob_file"]
	if mutation == "flavor":
		manifest = json.loads(manifest_path.read_text())
		manifest["flavor"] = "basinkv/quest/int8/1024"
		manifest_path.write_text(json.dumps(manifest))
	elif mutation == "engine_version":
		manifest = json.loads(manifest_path.read_text())
		manifest["engine_version"] = "PolyStrata 0.0.1"
		manifest_path.write_text(json.dumps(manifest))
	else:
		raw = bytearray(blob_path.read_bytes())
		raw[0] ^= 0xFF
		blob_path.write_bytes(bytes(raw))

	released = asyncio.run(router.release_lease(lease["lease_id"]))
	assert released["restored"] == "m1"
	assert released["restore"]["ok"] is False
	assert released["restore"]["status"] == "fallback_replay"
	assert released["restore"]["reason"] == reason
	assert released["restore"]["fallback"] == "replay"
	assert engine.restored_files == []
	assert not manifest_path.exists() and not blob_path.exists()
	assert router.active_model == "m1"
	assert router.status()["paused_sessions"] == []
	assert asyncio.run(client.aclose()) is None


def test_engine_501_on_save_falls_back_replay_and_job_swaps(tmp_path):
	cfg = make_cfg(tmp_path)
	engine = FakeEngine(_freeze_dir(cfg), save_error=501)
	client = _client(engine)
	_state, calls, systemctl, health = make_fakes()
	router = LocalRouter(cfg, systemctl=systemctl, health=health, client=client, stats=lambda: None, journal_path=tmp_path / "lease.json")
	router.active_model = "m1"
	_record(router, "opencode:ses_1")
	lease = asyncio.run(router.acquire_lease("job:media"))
	out = asyncio.run(router.unload(lease_id=lease["lease_id"]))
	freeze = out["freeze"]
	assert freeze["ok"] is False
	assert freeze["status"] == "fallback_replay"
	assert freeze["reason"] == "slot_save_unsupported"
	assert "warning" in freeze
	assert ("stop", "unit1.service") in calls
	assert not list(_freeze_dir(cfg).glob("kv_*"))
	released = asyncio.run(router.release_lease(lease["lease_id"]))
	assert released["restored"] == "m1"
	assert released["restore"] is None
	assert engine.restored_files == []
	assert router.active_model == "m1"
	assert asyncio.run(client.aclose()) is None


def test_disk_shortfall_refuses_unload_with_503_and_keeps_state(tmp_path, monkeypatch):
	monkeypatch.setattr(kv, "disk_free_bytes", lambda _path: 1024 * 1024)
	cfg = make_cfg(tmp_path)
	engine = FakeEngine(_freeze_dir(cfg))
	client = _client(engine)
	_state, calls, systemctl, health = make_fakes()
	journal = tmp_path / "lease.json"
	router = LocalRouter(cfg, systemctl=systemctl, health=health, client=client, stats=lambda: None, journal_path=journal)
	router.active_model = "m1"
	_record(router, "opencode:ses_1")
	lease = asyncio.run(router.acquire_lease("job:media"))
	with pytest.raises(SessionRefused):
		asyncio.run(router.unload(lease_id=lease["lease_id"]))
	assert ("stop", "unit1.service") not in calls
	assert router.active_model == "m1"
	assert router.lease is not None
	assert router.status()["swap"]["last_freeze"]["status"] == "refused"
	assert not list(_freeze_dir(cfg).glob("kv_*"))
	journal_data = json.loads(journal.read_text())
	assert journal_data["lease"]["lease_id"] == lease["lease_id"]
	assert journal_data["restore_model"] is None
	assert asyncio.run(client.aclose()) is None


def test_engine_507_disk_shortfall_refuses_unload(tmp_path):
	cfg = make_cfg(tmp_path)
	engine = FakeEngine(_freeze_dir(cfg), save_error=507)
	client = _client(engine)
	_state, calls, systemctl, health = make_fakes()
	router = LocalRouter(cfg, systemctl=systemctl, health=health, client=client, stats=lambda: None, journal_path=tmp_path / "lease.json")
	router.active_model = "m1"
	_record(router, "opencode:ses_1")
	lease = asyncio.run(router.acquire_lease("job:media"))
	with pytest.raises(SessionRefused):
		asyncio.run(router.unload(lease_id=lease["lease_id"]))
	assert ("stop", "unit1.service") not in calls
	assert router.active_model == "m1"
	assert asyncio.run(client.aclose()) is None


def test_unsupported_engine_falls_back_replay(tmp_path):
	cfg = make_cfg(tmp_path, engine="llama.cpp")
	engine = FakeEngine(_freeze_dir(cfg))
	client = _client(engine)
	_state, calls, systemctl, health = make_fakes()
	router = LocalRouter(cfg, systemctl=systemctl, health=health, client=client, stats=lambda: None, journal_path=tmp_path / "lease.json")
	router.active_model = "m1"
	_record(router, "opencode:ses_1")
	lease = asyncio.run(router.acquire_lease("job:media"))
	out = asyncio.run(router.unload(lease_id=lease["lease_id"]))
	assert out["freeze"]["ok"] is False
	assert out["freeze"]["reason"] == "engine_unsupported"
	assert out["freeze"]["fallback"] == "replay"
	assert ("stop", "unit1.service") in calls
	assert engine.saved_files == []
	asyncio.run(router.release_lease(lease["lease_id"]))
	assert asyncio.run(client.aclose()) is None


def test_multi_session_discards_parked_with_explicit_warning(tmp_path):
	cfg = make_cfg(tmp_path)
	engine = FakeEngine(_freeze_dir(cfg))
	client = _client(engine)
	_state, _calls, systemctl, health = make_fakes()
	router = LocalRouter(cfg, systemctl=systemctl, health=health, client=client, stats=lambda: None, journal_path=tmp_path / "lease.json")
	router.active_model = "m1"
	_record(router, "opencode:principal", "primero")
	_record(router, "opencode:subagente", "segundo")
	lease = asyncio.run(router.acquire_lease("job:media"))
	out = asyncio.run(router.unload(lease_id=lease["lease_id"]))
	freeze = out["freeze"]
	assert freeze["ok"] is True
	assert freeze["session_id"] == "opencode:subagente"
	assert "opencode:principal" in freeze["discarded_sessions"]
	assert "D-19" in freeze["warning"]
	manifest = json.loads((_freeze_dir(cfg) / freeze["manifest_file"]).read_text())
	assert manifest["session_id"] == "opencode:subagente"
	status = router.status()
	assert status["swap"]["last_freeze"]["warning"] == freeze["warning"]
	asyncio.run(router.release_lease(lease["lease_id"]))
	assert asyncio.run(client.aclose()) is None


def test_session_fallback_prefix_hash_without_header(tmp_path):
	cfg = make_cfg(tmp_path)
	engine = FakeEngine(_freeze_dir(cfg))
	client = _client(engine)
	_state, _calls, systemctl, health = make_fakes()
	router = LocalRouter(cfg, systemctl=systemctl, health=health, client=client, stats=lambda: None, journal_path=tmp_path / "lease.json")
	router.active_model = "m1"
	asyncio.run(router.proxy_chat(_body("primera")))
	lease = asyncio.run(router.acquire_lease("job:media"))
	out = asyncio.run(router.unload(lease_id=lease["lease_id"]))
	freeze = out["freeze"]
	assert freeze["ok"] is True
	assert freeze["session_id"].startswith("prefix:")
	assert freeze["session_source"] == "prefix"
	# Misma conversación (mismo prefijo, otro turno) → misma referencia.
	ref1 = kv.session_ref(cfg.models["m1"], session_id=None, messages=_body("primera")["messages"])
	ref2 = kv.session_ref(
		cfg.models["m1"],
		session_id=None,
		messages=_body("primera")["messages"] + [{"role": "assistant", "content": "ok"}, {"role": "user", "content": "siguiente"}],
	)
	assert ref1["key"] == ref2["key"]
	other = kv.session_ref(cfg.models["m1"], session_id=None, messages=_body("otra")["messages"])
	assert other["key"] != ref1["key"]
	asyncio.run(router.release_lease(lease["lease_id"]))
	assert asyncio.run(client.aclose()) is None


def test_restore_engine_error_falls_back_and_keeps_model(tmp_path):
	cfg = make_cfg(tmp_path)
	engine = FakeEngine(_freeze_dir(cfg))
	client = _client(engine)
	_state, _calls, systemctl, health = make_fakes()
	router = LocalRouter(cfg, systemctl=systemctl, health=health, client=client, stats=lambda: None, journal_path=tmp_path / "lease.json")
	router.active_model = "m1"
	_record(router, "opencode:ses_1")
	lease = asyncio.run(router.acquire_lease("job:media"))
	unload = asyncio.run(router.unload(lease_id=lease["lease_id"]))
	engine.restore_error = 500
	released = asyncio.run(router.release_lease(lease["lease_id"]))
	assert released["restored"] == "m1"
	assert released["restore"]["ok"] is False
	assert released["restore"]["reason"] == "restore_http"
	assert router.active_model == "m1"
	assert router.lease is None
	assert not (_freeze_dir(cfg) / unload["freeze"]["blob_file"]).exists()
	assert asyncio.run(client.aclose()) is None


def test_watchdog_expiry_restores_model_and_kv(tmp_path):
	clock = {"t": 1000.0}
	cfg = make_cfg(tmp_path, lease_ttl=5.0)
	engine = FakeEngine(_freeze_dir(cfg))
	client = _client(engine)
	_state, _calls, systemctl, health = make_fakes()
	router = LocalRouter(
		cfg,
		systemctl=systemctl,
		health=health,
		client=client,
		stats=lambda: None,
		journal_path=tmp_path / "lease.json",
		now=lambda: clock["t"],
	)
	router.active_model = "m1"
	_record(router, "opencode:ses_wd")
	lease = asyncio.run(router.acquire_lease("job:media", ttl_s=5.0))
	asyncio.run(router.unload(lease_id=lease["lease_id"]))
	clock["t"] = 1010.0
	asyncio.run(router.watchdog())
	assert router.active_model == "m1"
	assert router.lease is None
	assert router._last_recovery["ok"] is True
	assert router._last_recovery["kv_restore"]["status"] == "restored"
	assert engine.restored_files
	assert router.status()["paused_sessions"] == []
	assert asyncio.run(client.aclose()) is None


def test_recover_journal_restores_model_and_kv(tmp_path):
	cfg = make_cfg(tmp_path)
	engine = FakeEngine(_freeze_dir(cfg))
	client = _client(engine)
	state, _calls, systemctl, health = make_fakes()
	journal = tmp_path / "lease.json"
	r1 = LocalRouter(cfg, systemctl=systemctl, health=health, client=client, stats=lambda: None, journal_path=journal)
	r1.active_model = "m1"
	_record(r1, "opencode:ses_crash")
	lease = asyncio.run(r1.acquire_lease("job:media"))
	asyncio.run(r1.unload(lease_id=lease["lease_id"]))
	assert journal.is_file() and r1.active_model is None
	# Simula reinicio del router: mismo journal/disco, unidad parada.
	r2 = LocalRouter(cfg, systemctl=systemctl, health=health, client=client, stats=lambda: None, journal_path=journal)
	asyncio.run(r2.recover_journal())
	assert r2.active_model == "m1"
	assert r2.lease is None
	assert r2._last_recovery["ok"] is True
	assert r2._last_recovery["kv_restore"]["status"] == "restored"
	assert engine.restored_files
	assert not journal.exists()
	assert not list(_freeze_dir(cfg).glob("kv_*"))
	assert state["unit1.service"] is True
	assert asyncio.run(client.aclose()) is None


def test_admin_freeze_restore_endpoints_with_lease_guard(tmp_path):
	cfg = make_cfg(tmp_path)
	engine = FakeEngine(_freeze_dir(cfg))
	client = _client(engine)
	_state, _calls, systemctl, health = make_fakes()
	app = build_app(
		cfg,
		systemctl=systemctl,
		health=health,
		client=client,
		stats=lambda: None,
		journal_path=tmp_path / "lease.json",
	)
	with TestClient(app) as c:
		# El lifespan adopta m1 (la unidad fake ya está arriba), pero aún no hay sesión.
		no_session = c.post("/admin/freeze", json={})
		assert no_session.status_code == 200
		assert no_session.json()["ok"] is False
		assert no_session.json()["freeze"]["reason"] == "no_active_session"
		r = c.post("/v1/chat/completions", json=_body("admin"), headers={"X-RedPill-Session-Id": "opencode:admin", "X-Inference-Continuity": "session"})
		assert r.status_code == 200
		lease = c.post("/admin/lease", json={"owner": "job:media"}).json()
		assert c.post("/admin/freeze", json={}).status_code == 409
		fr = c.post("/admin/freeze", json={"lease_id": lease["lease_id"]})
		assert fr.status_code == 200
		assert fr.json()["ok"] is True
		assert fr.json()["freeze"]["session_id"] == "opencode:admin"
		rs = c.post("/admin/restore", json={"model": "m1", "lease_id": lease["lease_id"]})
		assert rs.status_code == 200
		assert rs.json()["ok"] is True
		assert rs.json()["restore"]["status"] == "restored"
		missing = c.post("/admin/restore", json={"model": "m1", "lease_id": lease["lease_id"]})
		assert missing.status_code == 404
		assert missing.json()["error"]["code"] == "session_not_found"
		c.post("/admin/lease/release", json={"lease_id": lease["lease_id"]})
	assert asyncio.run(client.aclose()) is None


def test_load_config_reads_freeze_section(tmp_path):
	path = tmp_path / "router.json"
	path.write_text(
		json.dumps(
			{
				"default_model": "a",
				"freeze": {"enabled": True, "dir": str(tmp_path / "kv"), "min_free_disk_mib": 2048},
				"models": {"a": {"unit": "a.service", "port": 9001, "context": 1024, "engine": "strata-poly"}},
			}
		),
		encoding="utf-8",
	)
	cfg = load_config(path)
	assert cfg.freeze_enabled is True
	assert cfg.freeze_dir == str(tmp_path / "kv")
	assert cfg.freeze_min_free_disk_mib == 2048.0
	assert cfg.models["a"].engine == "strata-poly"


def test_request_after_unload_without_lease_restores_lazily(tmp_path):
	cfg = make_cfg(tmp_path)
	engine = FakeEngine(_freeze_dir(cfg))
	client = _client(engine)
	_state, _calls, systemctl, health = make_fakes()
	router = LocalRouter(cfg, systemctl=systemctl, health=health, client=client, stats=lambda: None, journal_path=tmp_path / "lease.json")
	router.active_model = "m1"
	_record(router, "opencode:ses_lazy")
	out = asyncio.run(router.unload())
	assert out["freeze"]["ok"] is True
	assert router.active_model is None
	# La siguiente petición recarga el modelo y restaura la KV congelada.
	asyncio.run(router.proxy_chat(_body("lazy"), session_id="opencode:ses_lazy"))
	assert router.active_model == "m1"
	assert engine.restored_files == [out["freeze"]["blob_file"]]
	assert router.status()["paused_sessions"] == []
	assert asyncio.run(client.aclose()) is None


def test_recover_frozen_manifests_sin_journal(tmp_path):
	cfg = make_cfg(tmp_path)
	engine = FakeEngine(_freeze_dir(cfg))
	client = _client(engine)
	_state, _calls, systemctl, health = make_fakes()
	router = LocalRouter(cfg, systemctl=systemctl, health=health, client=client, stats=lambda: None, journal_path=tmp_path / "lease.json")
	router.active_model = "m1"
	_record(router, "opencode:ses_disk")
	out = asyncio.run(router.unload())
	assert out["freeze"]["ok"] is True
	# Reinicio sin journal: el manifiesto de disco se recupera bajo demanda.
	r2 = LocalRouter(cfg, systemctl=systemctl, health=health, client=client, stats=lambda: None, journal_path=tmp_path / "lease.json")
	assert r2.recover_frozen_manifests() == 1
	# El modelo está parado; la primera petición lo carga y restaura bajo demanda.
	r2.active_model = None
	asyncio.run(r2.proxy_chat(_body("vuelve"), session_id="opencode:ses_disk"))
	summary = r2._last_restore
	assert summary is not None and summary["ok"] is True and summary["status"] == "restored"
	assert engine.restored_files
	assert r2.status()["paused_sessions"] == []
	assert asyncio.run(client.aclose()) is None
