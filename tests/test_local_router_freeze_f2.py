"""Supervisor multisesión de KV en el router local (RFC-S04 F2).

Cubre cifrado AES-256-GCM en reposo, checkpoints por sesión y restore bajo
demanda (principal + subagente), save_on_turn, TTL/LRU/presupuesto de disco,
cola de peticiones con prioridades mientras hay lease, rehidratación tras
reinicio, endpoints admin y config. Sin red, GPU ni systemd.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

import local_router.kv_freeze as kv
from local_router.router import (
	InvalidRequest,
	LeaseHeld,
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
FLAVOR = {"context": 1024, "kv": "basinkv", "index": "sphere", "kv_quant": "wht_int4"}


class FakeEngine:
	def __init__(self, freeze_dir: Path, *, blob_pad: int = 0, save_error: int | None = None, restore_error: int | None = None):
		self.freeze_dir = freeze_dir
		self.blob_pad = blob_pad
		self.save_error = save_error
		self.restore_error = restore_error
		self.calls: list[tuple[str, str, str]] = []
		self.saved_files: list[str] = []
		self.restored_files: list[str] = []
		self.restored_payloads: list[bytes] = []
		self.chat_requests: list[dict] = []

	def make_blob(self, filename: str) -> bytes:
		return b"KV:" + filename.encode() + b"|" + (b"x" * self.blob_pad)

	def __call__(self, request: httpx.Request) -> httpx.Response:
		path = request.url.path
		query = request.url.query.decode()
		self.calls.append((request.method, path, query))
		if path == "/props":
			return httpx.Response(200, json=PROPS)
		if path == "/slots/0":
			payload = json.loads(request.content or b"{}")
			filename = payload.get("filename")
			if query == "action=save":
				if self.save_error:
					return _err(self.save_error, "save error")
				blob = self.make_blob(str(filename))
				(self.freeze_dir / filename).write_bytes(blob)
				self.saved_files.append(str(filename))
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
				file_path = self.freeze_dir / str(filename)
				if not file_path.is_file():
					return _err(404, "no saved session")
				data = file_path.read_bytes()
				self.restored_files.append(str(filename))
				self.restored_payloads.append(data)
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
			payload = json.loads(request.content or b"{}")
			self.chat_requests.append(payload)
			if payload.get("stream"):

				async def chunks():
					yield b"data: hi\n\n"
					yield b"data: [DONE]\n\n"

				return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=chunks())
			return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
		if path == "/v1/models":
			return httpx.Response(200, json={"data": [{"id": "m1"}]})
		return _err(404, "no")


def _err(status: int, msg: str) -> httpx.Response:
	return httpx.Response(status, json={"error": {"message": msg, "type": "server_error"}})


def make_cfg(
	tmp_path: Path,
	*,
	encryption: bool = True,
	multi_session: bool = True,
	save_on_turn: bool = False,
	queue_timeout: float = 0.0,
	max_disk_mib: float = 20480.0,
	ttl_hours: float = 24.0,
) -> RouterConfig:
	models = {
		"m1": ModelSpec(
			"m1",
			"unit1.service",
			9001,
			1024,
			card={"flavor": FLAVOR},
			engine="strata-poly",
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
		lease_ttl_s=60.0,
		freeze_enabled=True,
		freeze_dir=str(tmp_path / "kv-freeze"),
		freeze_min_free_disk_mib=4096.0,
		freeze_max_disk_mib=max_disk_mib,
		freeze_ttl_hours=ttl_hours,
		freeze_encryption=encryption,
		freeze_key_file=str(tmp_path / "freeze.key"),
		freeze_multi_session=multi_session,
		freeze_save_on_turn=save_on_turn,
		freeze_queue_timeout_s=queue_timeout,
	)


def make_fakes(*, start_ok: bool = True, initial_unit1: bool = True):
	state = {"unit1.service": initial_unit1, "unit2.service": False}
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


def _body(text: str = "hola", model: str = "m1") -> dict:
	return {
		"model": model,
		"messages": [
			{"role": "system", "content": "eres un asistente"},
			{"role": "user", "content": text},
		],
	}


def _router(
	tmp_path: Path,
	cfg: RouterConfig,
	engine: FakeEngine,
	*,
	journal: Path | None = None,
	now=None,
	active: str | None = "m1",
):
	client = _client(engine)
	state, calls, systemctl, health = make_fakes(initial_unit1=True)
	router = LocalRouter(
		cfg,
		systemctl=systemctl,
		health=health,
		client=client,
		stats=lambda: None,
		journal_path=journal or (tmp_path / "lease.json"),
		now=now,
	)
	router.active_model = active
	return router, client, state, calls


def _chat(router: LocalRouter, session: str, text: str = "hola") -> None:
	asyncio.run(router.proxy_chat(_body(text), session_id=session))


def _freeze_dir(cfg: RouterConfig) -> Path:
	return Path(cfg.freeze_dir)


@pytest.fixture(autouse=True)
def ample_disk(monkeypatch):
	monkeypatch.setattr(kv, "disk_free_bytes", lambda _path: 100 * 1024 * 1024 * 1024)


def _lease_and_unload(router: LocalRouter) -> tuple[dict, dict]:
	lease = asyncio.run(router.acquire_lease("job:media", purpose="image"))
	out = asyncio.run(router.unload(lease_id=lease["lease_id"]))
	return lease, out


# ── cifrado + multi-sesión ──────────────────────────────────────────────────


def test_encryption_at_rest_and_multisesion_sobrevive_al_swap(tmp_path, caplog):
	caplog.set_level(logging.INFO)
	cfg = make_cfg(tmp_path)
	engine = FakeEngine(_freeze_dir(cfg))
	router, client, _state, _calls = _router(tmp_path, cfg, engine)

	_chat(router, "opencode:principal", "secreto PRINCIPAL-111")
	_chat(router, "opencode:subagente", "secreto SUBAGENTE-222")

	# El cambio de sesión hizo checkpoint de la principal, cifrado en reposo.
	status_after_switch = router.status()
	paused = {s["session_id"]: s for s in status_after_switch["paused_sessions"]}
	assert set(paused) == {"opencode:principal"}
	assert status_after_switch["swap"]["last_freeze"]["discarded_sessions"] == []
	assert status_after_switch["swap"]["last_freeze"]["warning"] is None
	principal = paused["opencode:principal"]
	assert principal["encrypted"] is True
	assert principal["priority"] == "interactive"
	assert "expires_at" in principal
	manifest_path = _freeze_dir(cfg) / principal["manifest_file"]
	blob_path = _freeze_dir(cfg) / principal["blob_file"]
	assert (manifest_path.stat().st_mode & 0o777) == 0o600
	assert (blob_path.stat().st_mode & 0o777) == 0o600
	manifest = json.loads(manifest_path.read_text())
	assert manifest["encryption"]["alg"] == "aes-256-gcm"
	assert manifest["encryption"]["key_source"] == "file"
	raw = blob_path.read_bytes()
	assert raw.startswith(kv.ENCRYPTION_MAGIC)
	assert b"KV:" not in raw and b"PRINCIPAL-111" not in raw
	assert manifest["plaintext_bytes"] == len(engine.make_blob(blob_path.name))
	assert manifest["bytes"] == len(raw)

	# Unload bajo lease: congela la subagente activa; la principal ya está en disco.
	lease, unload = _lease_and_unload(router)
	freeze = unload["freeze"]
	assert freeze["ok"] is True and freeze["status"] == "frozen"
	assert freeze["session_id"] == "opencode:subagente"
	assert freeze["encrypted"] is True
	assert freeze["discarded_sessions"] == []
	assert freeze["warning"] is None
	assert {s["session_id"] for s in router.status()["paused_sessions"]} == {
		"opencode:principal",
		"opencode:subagente",
	}

	# Release restaura la pendiente (subagente) descifrando a temporal.
	released = asyncio.run(router.release_lease(lease["lease_id"]))
	assert released["restored"] == "m1"
	assert released["restore"]["ok"] is True
	assert released["restore"]["status"] == "restored"
	assert released["restore"]["session_id"] == "opencode:subagente"
	assert released["restore"]["encrypted"] is True
	assert engine.restored_payloads[-1].startswith(b"KV:kv_")
	assert not list(_freeze_dir(cfg).glob("rp-restore-*.bin"))
	assert {s["session_id"] for s in router.status()["paused_sessions"]} == {"opencode:principal"}

	# La principal vuelve tras el load: mismo router, generación cambiada →
	# checkpoint de la restaurada (subagente) y restore bajo demanda de la principal.
	_chat(router, "opencode:principal", "vuelvo PRINCIPAL-111")
	restored = router._last_restore
	assert restored is not None and restored["ok"] is True
	assert restored["status"] == "restored"
	assert restored["session_id"] == "opencode:principal"
	assert restored["encrypted"] is True
	assert restored["reason_called"] == "request"
	assert any(b"PRINCIPAL" in p or b"KV:kv_" in p for p in engine.restored_payloads)
	assert not list(_freeze_dir(cfg).glob("rp-restore-*.bin"))
	# La subagente quedó re-checkpointeada al cambiar a la principal.
	paused_after = {s["session_id"] for s in router.status()["paused_sessions"]}
	assert "opencode:subagente" in paused_after
	assert "opencode:principal" not in paused_after
	# G9: ni el contenido ni los tokens KV aparecen en logs.
	assert "KV:kv_" not in caplog.text
	assert "PRINCIPAL-111" not in caplog.text
	assert asyncio.run(client.aclose()) is None


@pytest.mark.parametrize(
	"mutation,reason",
	[
		("tamper", "sha256_mismatch"),
		("unencrypted", "manifest_unencrypted"),
		("bad_alg", "encryption_unsupported"),
	],
)
def test_encryption_fail_closed_discards_blob_and_replays(tmp_path, mutation, reason):
	cfg = make_cfg(tmp_path)
	engine = FakeEngine(_freeze_dir(cfg))
	router, client, _state, _calls = _router(tmp_path, cfg, engine)
	_chat(router, "opencode:ses_bad")
	lease, unload = _lease_and_unload(router)
	freeze = unload["freeze"]
	manifest_path = _freeze_dir(cfg) / freeze["manifest_file"]
	blob_path = _freeze_dir(cfg) / freeze["blob_file"]
	manifest = json.loads(manifest_path.read_text())
	if mutation == "tamper":
		raw = bytearray(blob_path.read_bytes())
		raw[10] ^= 0xFF
		blob_path.write_bytes(bytes(raw))
	elif mutation == "unencrypted":
		manifest["encryption"] = None
		manifest_path.write_text(json.dumps(manifest))
	else:
		manifest["encryption"]["alg"] = "rot13"
		manifest_path.write_text(json.dumps(manifest))

	released = asyncio.run(router.release_lease(lease["lease_id"]))
	assert released["restored"] == "m1"
	restore = released["restore"]
	assert restore["ok"] is False
	assert restore["status"] == "fallback_replay"
	assert restore["reason"] == reason
	assert engine.restored_payloads == []
	assert not manifest_path.exists() and not blob_path.exists()
	assert router.active_model == "m1"
	assert router.status()["paused_sessions"] == []
	assert asyncio.run(client.aclose()) is None


def test_wrong_key_on_restart_fails_closed_and_cleans_temp(tmp_path):
	cfg = make_cfg(tmp_path)
	key_path = Path(cfg.freeze_key_file)
	key_path.write_bytes(b"clave-buena-0123456789abcdef012345")
	engine = FakeEngine(_freeze_dir(cfg))
	r1, client1, _state, _calls = _router(tmp_path, cfg, engine)
	_chat(r1, "opencode:ses_key")
	lease, unload = _lease_and_unload(r1)
	assert unload["freeze"]["ok"] is True
	blob_file = unload["freeze"]["blob_file"]
	assert (_freeze_dir(cfg) / blob_file).is_file()
	asyncio.run(client1.aclose())

	# Reinicio del router con otra clave: el manifiesto verifica sha pero el
	# descifrado falla → descarte fail-closed y replay.
	key_path.write_bytes(b"clave-mala-9876543210fedcba987654")
	r2, client2, _state2, _calls2 = _router(tmp_path, cfg, engine)
	assert r2.recover_frozen_manifests() == 1
	_chat(r2, "opencode:ses_key")
	restore = r2._last_restore
	assert restore is not None and restore["ok"] is False
	assert restore["status"] == "fallback_replay"
	assert restore["reason"] == "decrypt_failed"
	assert not (_freeze_dir(cfg) / blob_file).is_file()
	assert not list(_freeze_dir(cfg).glob("kv_*"))
	assert not list(_freeze_dir(cfg).glob("rp-restore-*.bin"))
	assert r2.active_model == "m1"
	assert asyncio.run(client2.aclose()) is None


def test_decrypt_file_rejects_wrong_key_direct(tmp_path):
	key1, _ = kv.resolve_freeze_key(tmp_path / "k1", config_dir=tmp_path)
	key2, _ = kv.resolve_freeze_key(tmp_path / "k2", config_dir=tmp_path)
	plain = tmp_path / "plain.bin"
	plain.write_bytes(b"KV:secreto" * 1000)
	info = kv.encrypt_file(plain, key1, blob_file="kv_x.bin")
	assert info["alg"] == "aes-256-gcm"
	assert info["plaintext_bytes"] == 10000
	out = tmp_path / "out.bin"
	with pytest.raises(kv.FreezeError) as excinfo:
		kv.decrypt_file(plain, key2, out, blob_file="kv_x.bin")
	assert excinfo.value.reason == "decrypt_failed"
	assert not out.exists()


# ── save_on_turn ────────────────────────────────────────────────────────────


def test_save_on_turn_checkpoints_non_stream_and_stream(tmp_path):
	cfg = make_cfg(tmp_path, save_on_turn=True)
	engine = FakeEngine(_freeze_dir(cfg))
	router, client, _state, _calls = _router(tmp_path, cfg, engine)
	_chat(router, "opencode:turn", "primero")
	paused = router.status()["paused_sessions"]
	assert [s["session_id"] for s in paused] == ["opencode:turn"]
	assert paused[0]["encrypted"] is True
	assert len(engine.saved_files) == 1
	assert router._loaded_session["m1"]["key"].startswith("opencode:turn|m1|")

	async def stream_turn():
		resp = await router.proxy_chat({**_body("segundo"), "stream": True}, session_id="opencode:turn")
		assert resp.status_code == 200
		chunks = [chunk async for chunk in resp.body_iterator]
		return b"".join(chunks)

	payload = asyncio.run(stream_turn())
	assert payload.startswith(b"data: hi")
	assert len(engine.saved_files) == 2
	assert [s["session_id"] for s in router.status()["paused_sessions"]] == ["opencode:turn"]
	assert asyncio.run(client.aclose()) is None


def test_save_on_turn_disabled_does_not_write_until_switch_or_unload(tmp_path):
	cfg = make_cfg(tmp_path, save_on_turn=False)
	engine = FakeEngine(_freeze_dir(cfg))
	router, client, _state, _calls = _router(tmp_path, cfg, engine)
	_chat(router, "opencode:quiet", "hola")
	assert router.status()["paused_sessions"] == []
	assert engine.saved_files == []
	assert asyncio.run(client.aclose()) is None


# ── TTL / LRU / presupuesto ─────────────────────────────────────────────────


def _make_entry(
	freeze_dir: Path,
	name: str,
	*,
	size: int = 1024,
	priority: str = "interactive",
	age_hours: float = 0.0,
	now_ts: float = 2_000_000_000.0,
) -> tuple[Path, Path]:
	freeze_dir.mkdir(parents=True, exist_ok=True)
	blob_file = f"kv_{name}.bin"
	blob = b"x" * size
	blob_path = freeze_dir / blob_file
	blob_path.write_bytes(blob)
	ts = datetime.fromtimestamp(now_ts - age_hours * 3600, tz=timezone.utc).isoformat(timespec="seconds")
	manifest = {
		"schema": kv.MANIFEST_SCHEMA,
		"session_id": f"opencode:{name}",
		"session_source": "header",
		"prefix_hash": "x" * 64,
		"model_id": "m1",
		"flavor": "basinkv/sphere/wht_int4/1024",
		"kv": {"scheme": "basinkv", "index": "sphere", "quant": "wht_int4"},
		"n_ctx": 1024,
		"engine": "strata-poly",
		"engine_version": "PolyStrata 0.1.66",
		"model_path": "/models/qwen4.gguf",
		"mtp": None,
		"tokens": 10,
		"bytes": len(blob),
		"sha256": hashlib.sha256(blob).hexdigest(),
		"blob_file": blob_file,
		"created_at": ts,
		"updated_at": ts,
		"last_used_at": ts,
		"priority": priority,
		"generation": 1,
		"encryption": None,
		"owner": "test",
	}
	manifest_path = freeze_dir / f"kv_{name}.json"
	kv.write_manifest(manifest_path, manifest)
	return manifest_path, blob_path


def test_prune_freeze_ttl_lru_prioridad_y_huérfanos(tmp_path):
	freeze_dir = tmp_path / "kv"
	now_ts = 2_000_000_000.0
	old_m, old_b = _make_entry(freeze_dir, "old", age_hours=30, now_ts=now_ts)
	fresh_m, fresh_b = _make_entry(freeze_dir, "fresh", age_hours=1, now_ts=now_ts)
	(freeze_dir / "kv_bad.json").write_text("{not json")
	(freeze_dir / "kv_orphan.bin").write_bytes(b"orphan")
	(freeze_dir / "rp-restore-dead.bin").write_bytes(b"temp")
	(freeze_dir / "kv_old.json").exists()

	report = kv.prune_freeze_dir(freeze_dir, ttl_hours=24, max_disk_mib=20480, now=now_ts)
	removed = {item["reason"]: item for item in report["removed"]}
	assert "ttl" in removed
	assert not old_m.exists() and not old_b.exists()
	assert fresh_m.exists() and fresh_b.exists()
	assert not (freeze_dir / "kv_bad.json").exists()
	assert not (freeze_dir / "kv_orphan.bin").exists()
	assert not (freeze_dir / "rp-restore-dead.bin").exists()
	assert report["invalid"] == ["kv_bad.json"]
	assert report["remaining_sessions"] == 1

	# LRU por prioridad: batch (más nueva) se evicta antes que foreground/interactive.
	dir2 = tmp_path / "kv2"
	size = 400 * 1024
	i_m, i_b = _make_entry(dir2, "inter", size=size, priority="interactive", age_hours=10, now_ts=now_ts)
	f_m, f_b = _make_entry(dir2, "fore", size=size, priority="foreground", age_hours=5, now_ts=now_ts)
	b_m, b_b = _make_entry(dir2, "batch", size=size, priority="batch", age_hours=0, now_ts=now_ts)
	report = kv.prune_freeze_dir(dir2, ttl_hours=24, max_disk_mib=1.0, now=now_ts)
	assert [item["reason"] for item in report["removed"]] == ["lru"]
	assert not b_m.exists() and not b_b.exists()
	assert i_m.exists() and f_m.exists()
	assert report["remaining_bytes"] <= 1024 * 1024

	# Con batch protegido se evicta foreground (menor prioridad que interactive).
	dir3 = tmp_path / "kv3"
	i_m, i_b = _make_entry(dir3, "inter", size=size, priority="interactive", age_hours=10, now_ts=now_ts)
	f_m, f_b = _make_entry(dir3, "fore", size=size, priority="foreground", age_hours=5, now_ts=now_ts)
	b_m, b_b = _make_entry(dir3, "batch", size=size, priority="batch", age_hours=0, now_ts=now_ts)
	report = kv.prune_freeze_dir(
		dir3,
		ttl_hours=24,
		max_disk_mib=1.0,
		protect_blob_ids={"batch"},
		now=now_ts,
	)
	assert not f_m.exists() and not f_b.exists()
	assert i_m.exists() and b_m.exists()
	assert report["remaining_sessions"] == 2


def test_budget_ejecta_sesion_antigua_al_guardar_y_rechaza_sesion_gigante(tmp_path):
	cfg = make_cfg(tmp_path, save_on_turn=True, max_disk_mib=1.0)
	engine = FakeEngine(_freeze_dir(cfg), blob_pad=600 * 1024)
	router, client, _state, _calls = _router(tmp_path, cfg, engine)
	_chat(router, "opencode:A", "a")
	assert len(router.status()["paused_sessions"]) == 1
	_chat(router, "opencode:B", "b")
	paused = router.status()["paused_sessions"]
	assert [s["session_id"] for s in paused] == ["opencode:B"]
	# A fue evicta por LRU al escribir el blob de B (presupuesto 1 MiB).
	assert not any(manifest.get("session_id") == "opencode:A" for manifest in (json.loads(p.read_text()) for p in _freeze_dir(cfg).glob("kv_*.json")))
	assert router.status()["freeze"]["last_gc"]["removed"]
	assert asyncio.run(client.aclose()) is None

	# Una sesión cuyo blob solo ya excede el techo → SessionRefused 503 en unload.
	cfg2 = make_cfg(tmp_path / "small", save_on_turn=False, max_disk_mib=0.0002)
	engine2 = FakeEngine(_freeze_dir(cfg2))
	router2, client2, _state2, calls2 = _router(tmp_path / "small", cfg2, engine2)
	_chat(router2, "opencode:big", "grande")
	lease = asyncio.run(router2.acquire_lease("job:media"))
	with pytest.raises(SessionRefused):
		asyncio.run(router2.unload(lease_id=lease["lease_id"]))
	assert ("stop", "unit1.service") not in calls2
	assert router2.active_model == "m1" and router2.lease is not None
	assert router2.status()["swap"]["last_freeze"]["status"] == "refused"
	assert router2.status()["swap"]["last_freeze"]["reason"] == "budget_exceeded"
	assert not list(_freeze_dir(cfg2).glob("kv_*"))
	assert asyncio.run(client2.aclose()) is None


# ── cola y prioridades ──────────────────────────────────────────────────────


def test_queue_prioridad_interactive_antes_que_batch_al_liberar_lease(tmp_path):
	cfg = make_cfg(tmp_path, queue_timeout=2.0)
	engine = FakeEngine(_freeze_dir(cfg))
	router, client, _state, _calls = _router(tmp_path, cfg, engine)

	async def scenario():
		lease = await router.acquire_lease("job:media", purpose="image", priority="foreground")
		assert lease["priority"] == "foreground"
		order: list[tuple[str, int]] = []

		async def call(label: str, prio: str, sid: str):
			resp = await router.proxy_chat(_body(label), session_id=sid, priority=prio)
			order.append((label, resp.status_code))

		t_batch = asyncio.create_task(call("batch", "batch", "opencode:b"))
		await asyncio.sleep(0.05)
		t_inter = asyncio.create_task(call("inter", "interactive", "opencode:i"))
		await asyncio.sleep(0.05)
		status = router.status()
		assert len(status["scheduler"]["queue"]) == 2
		assert {w["priority"] for w in status["scheduler"]["queue"]} == {"batch", "interactive"}
		await router.release_lease(lease["lease_id"])
		await asyncio.gather(t_batch, t_inter)
		return order

	order = asyncio.run(scenario())
	assert sorted(label for label, _code in order) == ["batch", "inter"]
	assert all(code == 200 for _label, code in order)
	assert [item["priority"] for item in router._admission_history] == ["interactive", "batch"]
	assert router.status()["scheduler"]["queue"] == []
	with pytest.raises(InvalidRequest):
		asyncio.run(router.acquire_lease("job:x", priority="urgent"))
	assert asyncio.run(client.aclose()) is None


def test_queue_timeout_devuelve_409_lease_held_con_retry_after(tmp_path):
	cfg = make_cfg(tmp_path, queue_timeout=0.15)
	engine = FakeEngine(_freeze_dir(cfg))
	router, client, _state, _calls = _router(tmp_path, cfg, engine)

	async def scenario():
		lease = await router.acquire_lease("job:media")
		with pytest.raises(LeaseHeld) as excinfo:
			await router.proxy_chat(_body("espera"), session_id="opencode:wait")
		assert excinfo.value.code == "lease_held"
		assert excinfo.value.status == 409
		assert excinfo.value.headers == {"Retry-After": "5", "X-RedPill-State": "paused"}
		assert router.status()["scheduler"]["queue"] == []
		await router.release_lease(lease["lease_id"])

	asyncio.run(scenario())
	assert engine.chat_requests == []
	assert asyncio.run(client.aclose()) is None


# ── rehidratación, endpoints y config ───────────────────────────────────────


def test_rehidratacion_multisesion_tras_reinicio(tmp_path):
	cfg = make_cfg(tmp_path)
	journal = tmp_path / "lease.json"
	engine = FakeEngine(_freeze_dir(cfg))
	r1, client1, _state, _calls = _router(tmp_path, cfg, engine, journal=journal)
	_chat(r1, "opencode:principal", "uno")
	_chat(r1, "opencode:subagente", "dos")
	lease, unload = _lease_and_unload(r1)
	assert unload["freeze"]["ok"] is True
	assert len(engine.saved_files) == 2
	assert {s["session_id"] for s in r1.status()["paused_sessions"]} == {
		"opencode:principal",
		"opencode:subagente",
	}
	asyncio.run(client1.aclose())

	# Reinicio del router con el mismo disco+journal.
	r2, client2, _state2, _calls2 = _router(tmp_path, cfg, engine, journal=journal, active=None)
	assert r2.recover_frozen_manifests() == 2
	assert r2._generation >= 2
	asyncio.run(r2.recover_journal())
	assert r2.active_model == "m1"
	assert r2.lease is None
	assert r2._last_recovery["kv_restore"]["session_id"] == "opencode:subagente"
	# La principal sigue aparcada; al volver se restaura bajo demanda.
	assert "opencode:principal" in {s["session_id"] for s in r2.status()["paused_sessions"]}
	_chat(r2, "opencode:principal", "vuelvo")
	assert r2._last_restore is not None
	assert r2._last_restore["ok"] is True
	assert r2._last_restore["session_id"] == "opencode:principal"
	assert any(b"KV:kv_" in payload for payload in engine.restored_payloads)
	assert "opencode:principal" not in {s["session_id"] for s in r2.status()["paused_sessions"]}
	assert asyncio.run(client2.aclose()) is None


def test_admin_restore_por_session_id_y_gc_endpoint(tmp_path):
	cfg = make_cfg(tmp_path, save_on_turn=True)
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
	with TestClient(app) as http:
		for sid, text in (("opencode:A", "a"), ("opencode:B", "b")):
			resp = http.post(
				"/v1/chat/completions",
				json=_body(text),
				headers={"X-RedPill-Session-Id": sid, "X-Inference-Continuity": "session"},
			)
			assert resp.status_code == 200
		status = http.get("/status").json()
		assert {s["session_id"] for s in status["paused_sessions"]} == {"opencode:A", "opencode:B"}
		assert status["freeze"]["encryption"] is True
		assert status["freeze"]["multi_session"] is True
		assert status["freeze"]["save_on_turn"] is True

		# Restore admin de una sesión concreta.
		rs = http.post("/admin/restore", json={"model": "m1", "session_id": "opencode:A"})
		assert rs.status_code == 200
		body = rs.json()
		assert body["ok"] is True
		assert body["restore"]["session_id"] == "opencode:A"
		assert body["restore"]["status"] == "restored"
		remaining = {s["session_id"] for s in http.get("/status").json()["paused_sessions"]}
		assert remaining == {"opencode:B"}
		missing = http.post("/admin/restore", json={"model": "m1", "session_id": "opencode:nope"})
		assert missing.status_code == 404
		assert missing.json()["error"]["code"] == "session_not_found"

		# GC admin: el manifiesto viejo (TTL) se evicta y se reporta.
		old_ts = datetime.now(timezone.utc) - timedelta(hours=48)
		_old_manifest_path, old_blob = _make_entry(
			_freeze_dir(cfg),
			"vieja",
			size=128,
			age_hours=48,
			now_ts=old_ts.timestamp(),
		)
		gc = http.post("/admin/freeze/gc", json={})
		assert gc.status_code == 200
		gc_body = gc.json()
		assert gc_body["ok"] is True
		assert any(item.get("reason") == "ttl" for item in gc_body["gc"]["removed"])
		assert not old_blob.exists()
		assert all(s["session_id"] != "opencode:vieja" for s in gc_body["paused_sessions"])

		# Lease con prioridad por HTTP (válida e inválida).
		bad = http.post("/admin/lease", json={"owner": "job:x", "priority": "urgent"})
		assert bad.status_code == 400
		good = http.post("/admin/lease", json={"owner": "job:x", "priority": "batch", "ttl_s": 10})
		assert good.status_code == 200
		assert good.json()["priority"] == "batch"
		http.post("/admin/lease/release", json={"lease_id": good.json()["lease_id"]})
	assert asyncio.run(client.aclose()) is None


def test_load_config_f2_campos_y_defaults(tmp_path):
	path = tmp_path / "router.json"
	path.write_text(
		json.dumps(
			{
				"default_model": "a",
				"freeze": {
					"enabled": True,
					"dir": str(tmp_path / "kv"),
					"min_free_disk_mib": 1024,
					"max_disk_mib": 5120,
					"ttl_hours": 6,
					"encryption": False,
					"key_file": str(tmp_path / "k.key"),
					"multi_session": False,
					"save_on_turn": True,
					"queue_timeout_s": 2.5,
				},
				"models": {"a": {"unit": "a.service", "port": 9001, "context": 1024}},
			}
		),
		encoding="utf-8",
	)
	cfg = load_config(path)
	assert cfg.freeze_enabled is True
	assert cfg.freeze_dir == str(tmp_path / "kv")
	assert cfg.freeze_min_free_disk_mib == 1024.0
	assert cfg.freeze_max_disk_mib == 5120.0
	assert cfg.freeze_ttl_hours == 6.0
	assert cfg.freeze_encryption is False
	assert cfg.freeze_key_file == str(tmp_path / "k.key")
	assert cfg.freeze_multi_session is False
	assert cfg.freeze_save_on_turn is True
	assert cfg.freeze_queue_timeout_s == 2.5

	path2 = tmp_path / "router2.json"
	path2.write_text(
		json.dumps(
			{
				"default_model": "a",
				"freeze": {"enabled": True},
				"models": {"a": {"unit": "a.service", "port": 9001, "context": 1024}},
			}
		),
		encoding="utf-8",
	)
	cfg2 = load_config(path2)
	assert cfg2.freeze_max_disk_mib == 20480.0
	assert cfg2.freeze_ttl_hours == 24.0
	assert cfg2.freeze_encryption is True
	assert cfg2.freeze_multi_session is True
	assert cfg2.freeze_save_on_turn is False
	assert cfg2.freeze_queue_timeout_s == 0.0

	bad = tmp_path / "bad.json"
	bad.write_text(
		json.dumps(
			{
				"default_model": "a",
				"freeze": {"enabled": True, "encryption": "yes"},
				"models": {"a": {"unit": "a.service", "port": 9001, "context": 1024}},
			}
		),
		encoding="utf-8",
	)
	with pytest.raises(SystemExit):
		load_config(bad)
	bad2 = tmp_path / "bad2.json"
	bad2.write_text(
		json.dumps(
			{
				"default_model": "a",
				"freeze": {"enabled": True, "max_disk_mib": -1},
				"models": {"a": {"unit": "a.service", "port": 9001, "context": 1024}},
			}
		),
		encoding="utf-8",
	)
	with pytest.raises(SystemExit):
		load_config(bad2)
