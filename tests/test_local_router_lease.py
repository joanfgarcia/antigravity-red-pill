"""Lease de GPU y journal de swap del router local (RFC-S04 F0).

Pruebas herméticas: systemctl/health falsos, reloj inyectado y journal en tmp.
Cubren C-01 (lease exclusivo/renovación/caducidad), C-02 (protección de la GPU
durante el lease) y C-03 (restauración en release/watchdog/arranque).
"""

from __future__ import annotations

import asyncio
import json

import pytest
from starlette.testclient import TestClient

from scripts.local_router import (
	LeaseHeld,
	LeaseInvalid,
	LocalRouter,
	RestoreFailed,
	build_app,
	load_config,
)


def make_cfg(*, lease_ttl_s: float = 60.0):
	from scripts.local_router import ModelSpec, RouterConfig

	models = {
		"m1": ModelSpec("m1", "unit1.service", 9001, 1024),
		"m2": ModelSpec("m2", "unit2.service", 9002, 2048),
	}
	return RouterConfig(
		host="127.0.0.1",
		port=8780,
		default_model="m1",
		idle_timeout_s=0.05,
		load_timeout_s=1.0,
		models=models,
		lease_ttl_s=lease_ttl_s,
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


def test_lease_acquire_exclusive_renew_release_and_ttl(tmp_path):
	clock = {"t": 1000.0}
	cfg = make_cfg()
	_state, _calls, systemctl, health = make_fakes()
	router = LocalRouter(
		cfg,
		systemctl=systemctl,
		health=health,
		journal_path=tmp_path / "lease.json",
		now=lambda: clock["t"],
	)
	router.active_model = "m1"

	lease = asyncio.run(router.acquire_lease("job:a", purpose="media", ttl_s=10))
	assert lease["lease_id"]
	assert lease["owner"] == "job:a"
	assert lease["previous_model"] == "m1"
	assert lease["fence"] >= 1
	assert lease["expires_at"] == 1010.0

	with pytest.raises(LeaseHeld):
		asyncio.run(router.acquire_lease("job:b"))
	assert (tmp_path / "lease.json").is_file()

	clock["t"] = 1005.0
	renewed = asyncio.run(router.renew_lease(lease["lease_id"]))
	assert renewed["expires_at"] == 1015.0

	out = asyncio.run(router.release_lease(lease["lease_id"]))
	assert out["released"] == lease["lease_id"]
	assert out["restored"] is None
	assert not (tmp_path / "lease.json").exists()
	again = asyncio.run(router.release_lease(lease["lease_id"]))
	assert again["released"] is False

	# lease caducado sin modelo pendiente: se limpia y deja adquirir otro
	lease2 = asyncio.run(router.acquire_lease("job:c", ttl_s=5))
	clock["t"] = 1020.0
	lease3 = asyncio.run(router.acquire_lease("job:d", ttl_s=5))
	assert lease3["lease_id"] != lease2["lease_id"]
	assert lease3["owner"] == "job:d"


def test_lease_http_endpoints_and_status(tmp_path):
	clock = {"t": 100.0}
	cfg = make_cfg()
	_state, _calls, systemctl, health = make_fakes()
	journal = tmp_path / "lease.json"
	app = build_app(cfg, systemctl=systemctl, health=health, stats=lambda: None, journal_path=journal, now=lambda: clock["t"])
	with TestClient(app) as client:
		assert client.get("/status").json()["lease"] is None
		bad = client.post("/admin/lease", json={})
		assert bad.status_code == 400
		assert bad.json()["error"]["code"] == "invalid_request"

		resp = client.post("/admin/lease", json={"owner": "job:1", "purpose": "test", "ttl_s": 10})
		assert resp.status_code == 200
		lease = resp.json()
		assert lease["ok"] is True and lease["lease_id"]
		status = client.get("/status").json()
		assert status["lease"]["lease_id"] == lease["lease_id"]
		assert status["lease"]["active"] is True
		assert status["swap"]["phase"] == "leased"
		assert status["paused_sessions"] == []

		second = client.post("/admin/lease", json={"owner": "job:2"})
		assert second.status_code == 409
		assert second.json()["error"]["code"] == "lease_held"
		assert second.headers.get("retry-after") == "5"

		clock["t"] = 105.0
		ren = client.post("/admin/lease/renew", json={"lease_id": lease["lease_id"]})
		assert ren.status_code == 200
		assert ren.json()["expires_at"] == 115.0

		rel = client.post("/admin/lease/release", json={"lease_id": lease["lease_id"]})
		assert rel.status_code == 200 and rel.json()["released"] == lease["lease_id"]
		assert client.get("/status").json()["lease"] is None


def test_unload_and_chat_are_blocked_under_lease(tmp_path):
	cfg = make_cfg()
	_state, calls, systemctl, health = make_fakes()
	journal = tmp_path / "lease.json"
	router = LocalRouter(cfg, systemctl=systemctl, health=health, stats=lambda: None, journal_path=journal)
	router.active_model = "m1"
	lease = asyncio.run(router.acquire_lease("job:media", purpose="image", ttl_s=60))
	lid = lease["lease_id"]

	with pytest.raises(LeaseHeld):
		asyncio.run(router.ensure_model("m1"))
	with pytest.raises(LeaseHeld):
		asyncio.run(router.unload())
	with pytest.raises(LeaseHeld):
		asyncio.run(router.unload(force=True))
	with pytest.raises(LeaseInvalid):
		asyncio.run(router.unload(lease_id="no-es"))
	assert ("stop", "unit1.service") not in calls

	out = asyncio.run(router.unload(lease_id=lid))
	assert out["unloaded"] == ["unit1.service", "unit2.service"]
	assert out["restore_model"] == "m1"
	assert out["lease_id"] == lid
	assert router.active_model is None
	journal_data = json.loads(journal.read_text())
	assert journal_data["restore_model"] == "m1"
	assert journal_data["lease"]["lease_id"] == lid

	# load con lease válido permitido y marca restaurado
	spec = asyncio.run(router.ensure_model("m1", lease_id=lid))
	assert spec.id == "m1"
	assert router.active_model == "m1"
	assert router._restore_model is None
	assert router._swap_phase == "restored"


def test_chat_endpoint_returns_lease_held(tmp_path):
	cfg = make_cfg()
	_state, _calls, systemctl, health = make_fakes()
	app = build_app(cfg, systemctl=systemctl, health=health, stats=lambda: None, journal_path=tmp_path / "lease.json")
	with TestClient(app) as client:
		lease = client.post("/admin/lease", json={"owner": "job:media"}).json()
		resp = client.post("/v1/chat/completions", json={"model": "m1", "messages": []})
		assert resp.status_code == 409
		assert resp.json()["error"]["code"] == "lease_held"
		client.post("/admin/lease/release", json={"lease_id": lease["lease_id"]})


def test_release_restores_previous_model(tmp_path):
	cfg = make_cfg()
	state, calls, systemctl, health = make_fakes()
	router = LocalRouter(cfg, systemctl=systemctl, health=health, stats=lambda: None, journal_path=tmp_path / "lease.json")
	router.active_model = "m1"
	lease = asyncio.run(router.acquire_lease("job:media", purpose="image"))
	asyncio.run(router.unload(lease_id=lease["lease_id"]))
	assert router.active_model is None and state["unit1.service"] is False

	out = asyncio.run(router.release_lease(lease["lease_id"]))
	assert out["restored"] == "m1"
	assert router.active_model == "m1"
	assert state["unit1.service"] is True
	assert ("start", "unit1.service") in calls
	assert router.lease is None
	assert not (tmp_path / "lease.json").exists()
	assert router._last_recovery["ok"] is True


def test_release_restore_failure_keeps_lease_and_journal(tmp_path):
	cfg = make_cfg()
	state, calls, systemctl, health = make_fakes(start_ok=False)
	journal = tmp_path / "lease.json"
	router = LocalRouter(cfg, systemctl=systemctl, health=health, stats=lambda: None, journal_path=journal)
	router.active_model = "m1"
	lease = asyncio.run(router.acquire_lease("job:media", purpose="image"))
	asyncio.run(router.unload(lease_id=lease["lease_id"]))

	with pytest.raises(RestoreFailed):
		asyncio.run(router.release_lease(lease["lease_id"]))
	assert router.lease is not None
	assert journal.is_file()
	assert router._last_recovery["ok"] is False
	assert router.active_model is None
	assert ("start", "unit1.service") in calls


def test_watchdog_expiry_restores_and_clears_lease(tmp_path):
	clock = {"t": 1000.0}
	cfg = make_cfg(lease_ttl_s=5.0)
	state, calls, systemctl, health = make_fakes()
	journal = tmp_path / "lease.json"
	router = LocalRouter(cfg, systemctl=systemctl, health=health, stats=lambda: None, journal_path=journal, now=lambda: clock["t"])
	router.active_model = "m1"
	lease = asyncio.run(router.acquire_lease("job:media", purpose="image"))
	asyncio.run(router.unload(lease_id=lease["lease_id"]))
	assert router.active_model is None

	clock["t"] = 1010.0
	asyncio.run(router.watchdog())
	assert router.active_model == "m1"
	assert state["unit1.service"] is True
	assert router.lease is None
	assert router._last_recovery["ok"] is True
	assert not journal.exists()
	assert ("start", "unit1.service") in calls


def test_recover_journal_on_startup_restores_model(tmp_path):
	cfg = make_cfg()
	state, calls, systemctl, health = make_fakes()
	journal = tmp_path / "lease.json"
	r1 = LocalRouter(cfg, systemctl=systemctl, health=health, stats=lambda: None, journal_path=journal)
	r1.active_model = "m1"
	lease = asyncio.run(r1.acquire_lease("job:media", purpose="image"))
	asyncio.run(r1.unload(lease_id=lease["lease_id"]))
	assert journal.is_file() and r1.active_model is None

	r2 = LocalRouter(cfg, systemctl=systemctl, health=health, stats=lambda: None, journal_path=journal)
	asyncio.run(r2.recover_journal())
	assert r2.active_model == "m1"
	assert state["unit1.service"] is True
	assert r2.lease is None
	assert r2._last_recovery["ok"] is True
	assert not journal.exists()


def test_load_config_reads_lease_ttl(tmp_path):
	path = tmp_path / "router.json"
	path.write_text(
		json.dumps(
			{
				"lease_ttl_s": 90,
				"default_model": "a",
				"models": {"a": {"unit": "a.service", "port": 9001, "context": 1024}},
			}
		),
		encoding="utf-8",
	)
	cfg = load_config(path)
	assert cfg.lease_ttl_s == 90.0
	assert cfg.config_path == str(path)
