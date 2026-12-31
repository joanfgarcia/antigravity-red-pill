"""Drivers de job + lease de GPU del router local (RFC-S04 F0).

Cubre C-04: admisión VRAM/RAM (si cabe no descarga; si no cabe unload por el
router con lease), JobDeferred ante lease ocupado/sin margen, env
`RP_GPU_LEASE_ID` y teardown que libera el lease. Sin red, systemd ni GPU.
"""

from __future__ import annotations

import pytest

import red_pill.core.local_router_gpu as gpu
from red_pill.core.vram_probe import VramProbe
from red_pill.jobs.drivers import JobDeferred, ResumableJobDriver
from red_pill.jobs.drivers.element import ElementJobDriver
from red_pill.jobs.drivers.script import ScriptJobDriver


@pytest.fixture(autouse=True)
def no_heartbeat(monkeypatch):
	monkeypatch.setattr(ResumableJobDriver, "_gpu_lease_heartbeat_start", lambda self: None)


def _lease(lease_id="L1", prev="qwen4"):
	return {
		"ok": True,
		"lease_id": lease_id,
		"fence": 1,
		"owner": "job:test",
		"purpose": "test",
		"ttl_s": 60.0,
		"acquired_at": 1.0,
		"expires_at": 61.0,
		"previous_model": prev,
	}


def _payload(**pre):
	base = {
		"title": "image job",
		"cwd": "/tmp",
		"preflight": {
			"gpu_lease": True,
			"vram_admission": True,
			"min_free_vram_mb": 6000,
			"vram_need_mb": 4707,
			"vram_margin_mb": 512,
			**pre,
		},
	}
	return base


def _bind(driver):
	driver.bind("job-abc12345", attempts=0, step_timeout_s=120)
	return driver


def _patch_gpu(monkeypatch, calls, *, acquire_side_effect=None, unload_resp=None):
	def fake_acquire(owner, *, purpose="", ttl_s=None, base_url=None, timeout=10.0):
		calls.append(("acquire", owner, purpose))
		if acquire_side_effect is not None:
			return acquire_side_effect(owner, purpose, ttl_s)
		return _lease()

	def fake_renew(lease_id, *, base_url=None, timeout=10.0):
		calls.append(("renew", lease_id))
		d = _lease(lease_id)
		d["expires_at"] = 999.0
		return d

	def fake_unload(lease_id, *, base_url=None, timeout=120.0):
		calls.append(("unload", lease_id))
		return unload_resp or {"ok": True, "unloaded": ["unit1.service"], "was_active": "qwen4", "restore_model": "qwen4", "lease_id": lease_id}

	def fake_release(lease_id, *, base_url=None, timeout=300.0):
		calls.append(("release", lease_id))
		return {"ok": True, "released": lease_id, "restored": "qwen4"}

	monkeypatch.setattr(gpu, "lease_acquire", fake_acquire)
	monkeypatch.setattr(gpu, "lease_renew", fake_renew)
	monkeypatch.setattr(gpu, "router_unload", fake_unload)
	monkeypatch.setattr(gpu, "lease_release", fake_release)


def test_admission_fits_does_not_unload_and_teardown_releases(monkeypatch):
	calls: list = []
	_patch_gpu(monkeypatch, calls)
	monkeypatch.setattr(VramProbe, "get_free_mb", staticmethod(lambda: 7000))
	monkeypatch.setattr(ResumableJobDriver, "_available_ram_mb", staticmethod(lambda: 20000))
	driver = _bind(ElementJobDriver())
	payload = _payload()
	state = driver._gpu_lease_enter(payload)
	assert state and state["lease_id"] == "L1"
	unloaded = driver._gpu_admission_and_unload(payload, state)
	assert unloaded is False
	assert ("unload", "L1") not in calls
	assert state["unloaded"] is False
	assert driver._gpu_lease_env() == {"RP_GPU_LEASE_ID": "L1"}
	driver.teardown(payload)
	assert ("release", "L1") in calls
	assert driver._gpu_lease is None


def test_preflight_element_with_gpu_lease_fits_no_unload_and_legacy_proxy_unused(monkeypatch):
	calls: list = []
	_patch_gpu(monkeypatch, calls)
	monkeypatch.setattr(VramProbe, "get_free_mb", staticmethod(lambda: 7000))
	monkeypatch.setattr(ResumableJobDriver, "_available_ram_mb", staticmethod(lambda: 20000))
	legacy: list = []
	monkeypatch.setattr(ElementJobDriver, "_request_vram_unload", lambda self: legacy.append(True))
	driver = _bind(ElementJobDriver())
	payload = _payload()
	driver.preflight(payload)
	assert legacy == []
	assert any(c[0] == "acquire" for c in calls)
	assert not any(c[0] == "unload" for c in calls)
	env = driver._build_env(payload, "/tmp", {"model": "x"}, 0)
	assert env["RP_GPU_LEASE_ID"] == "L1"
	driver.teardown(payload)
	assert any(c[0] == "release" for c in calls)


def test_admission_not_fits_unloads_via_router_with_lease(monkeypatch):
	calls: list = []
	_patch_gpu(monkeypatch, calls)
	seq = iter([800, 7900])
	monkeypatch.setattr(VramProbe, "get_free_mb", staticmethod(lambda: next(seq)))
	monkeypatch.setattr(ResumableJobDriver, "_available_ram_mb", staticmethod(lambda: 20000))
	driver = _bind(ElementJobDriver())
	payload = _payload()
	state = driver._gpu_lease_enter(payload)
	assert driver._gpu_admission_and_unload(payload, state) is True
	assert ("unload", "L1") in calls
	assert state["unloaded"] is True
	assert state["restore_model"] == "qwen4"
	driver.teardown(payload)
	assert ("release", "L1") in calls


def test_admission_short_after_unload_defers_and_teardown_releases(monkeypatch):
	calls: list = []
	_patch_gpu(monkeypatch, calls)
	seq = iter([800, 2000])
	monkeypatch.setattr(VramProbe, "get_free_mb", staticmethod(lambda: next(seq)))
	monkeypatch.setattr(ResumableJobDriver, "_available_ram_mb", staticmethod(lambda: 20000))
	driver = _bind(ElementJobDriver())
	payload = _payload()
	state = driver._gpu_lease_enter(payload)
	with pytest.raises(JobDeferred, match="insuficiente tras unload"):
		driver._gpu_admission_and_unload(payload, state)
	driver.teardown(payload)
	assert ("release", "L1") in calls


def test_ram_insufficient_triggers_unload_even_if_vram_fits(monkeypatch):
	calls: list = []
	_patch_gpu(monkeypatch, calls)
	monkeypatch.setattr(VramProbe, "get_free_mb", staticmethod(lambda: 8000))
	ram_seq = iter([4000, 20000])
	monkeypatch.setattr(ResumableJobDriver, "_available_ram_mb", staticmethod(lambda: next(ram_seq)))
	driver = _bind(ElementJobDriver())
	payload = {
		"title": "img",
		"preflight": {
			"gpu_lease": True,
			"vram_admission": True,
			"vram_need_mb": 100,
			"vram_margin_mb": 0,
			"ram_need_mb": 8000,
			"ram_margin_mb": 512,
		},
	}
	state = driver._gpu_lease_enter(payload)
	assert driver._gpu_admission_and_unload(payload, state) is True
	assert ("unload", "L1") in calls
	driver.teardown(payload)


def test_lease_busy_or_router_down_defers_without_legacy_proxy(monkeypatch):
	def busy(*_a, **_kw):
		raise gpu.GpuLeaseBusy("lease_held", status=409, code="lease_held")

	monkeypatch.setattr(gpu, "lease_acquire", busy)
	legacy: list = []
	monkeypatch.setattr(ScriptJobDriver, "_request_vram_unload", lambda self: legacy.append(True))
	driver = _bind(ScriptJobDriver())
	with pytest.raises(JobDeferred, match="GPU lease no disponible"):
		driver.preflight(_payload())
	assert legacy == []
	driver.teardown(_payload())

	def down(*_a, **_kw):
		raise gpu.GpuLeaseUnavailable("caído")

	monkeypatch.setattr(gpu, "lease_acquire", down)
	driver2 = _bind(ScriptJobDriver())
	with pytest.raises(JobDeferred, match="GPU lease no disponible"):
		driver2.preflight(_payload())


def test_second_preflight_renews_lease(monkeypatch):
	calls: list = []
	_patch_gpu(monkeypatch, calls)
	monkeypatch.setattr(VramProbe, "get_free_mb", staticmethod(lambda: 7000))
	monkeypatch.setattr(ResumableJobDriver, "_available_ram_mb", staticmethod(lambda: 20000))
	driver = _bind(ElementJobDriver())
	payload = _payload()
	s1 = driver._gpu_lease_enter(payload)
	s2 = driver._gpu_lease_enter(payload)
	assert s1["lease_id"] == s2["lease_id"] == "L1"
	assert [c[0] for c in calls].count("acquire") == 1
	assert [c[0] for c in calls].count("renew") == 1
	assert s2["expires_at"] == 999.0
	driver.teardown(payload)


def test_invalid_renew_reacquires_lease(monkeypatch):
	calls: list = []

	def fake_acquire(owner, *, purpose="", ttl_s=None, base_url=None, timeout=10.0):
		calls.append(("acquire",))
		return _lease("L2")

	def fake_renew(lease_id, *, base_url=None, timeout=10.0):
		calls.append(("renew", lease_id))
		raise gpu.GpuLeaseInvalid("lease_invalid", status=409, code="lease_invalid")

	def fake_release(lease_id, *, base_url=None, timeout=300.0):
		calls.append(("release", lease_id))
		return {"ok": True, "released": lease_id}

	monkeypatch.setattr(gpu, "lease_acquire", fake_acquire)
	monkeypatch.setattr(gpu, "lease_renew", fake_renew)
	monkeypatch.setattr(gpu, "lease_release", fake_release)
	driver = _bind(ElementJobDriver())
	payload = _payload()
	driver._gpu_lease = _lease("L1")
	state = driver._gpu_lease_enter(payload)
	assert state["lease_id"] == "L2"
	assert ("acquire",) in calls
	driver.teardown(payload)
	assert ("release", "L2") in calls


def test_legacy_vram_unload_without_lease_va_al_router(monkeypatch):
	monkeypatch.setattr(VramProbe, "get_free_mb", staticmethod(lambda: 8000))
	called: list = []
	driver = _bind(ScriptJobDriver())
	monkeypatch.setattr(driver, "_request_vram_unload", lambda: called.append(True))
	driver.preflight({"step_command": "echo hi", "preflight": {"vram_unload": True, "min_free_vram_mb": 3500}})
	assert called == [True]


# ── cliente HTTP mínimo (mapeo de errores) ────────────────────────────────


def _fake_client(**kwargs):
	return kwargs


def test_client_maps_lease_held_to_busy(monkeypatch):
	from red_pill.core.inference_client import InferenceError

	class _Client:
		def __init__(self, **_kw): pass
		def lease_acquire(self, *a, **kw):
			raise InferenceError("otro job", status=409, code="lease_held", type="server_error")

	monkeypatch.setattr(gpu, "InferenceClient", _Client)
	with pytest.raises(gpu.GpuLeaseBusy) as exc:
		gpu.lease_acquire("job:x")
	assert exc.value.status == 409 and exc.value.code == "lease_held"


def test_client_maps_lease_invalid_and_unreachable(monkeypatch):
	from red_pill.core.inference_client import InferenceError, InferenceUnavailable

	class _Invalid:
		def __init__(self, **_kw): pass
		def lease_renew(self, *a, **kw):
			raise InferenceError("caducado", status=409, code="lease_invalid", type="server_error")

	monkeypatch.setattr(gpu, "InferenceClient", _Invalid)
	with pytest.raises(gpu.GpuLeaseInvalid):
		gpu.lease_renew("L1")

	class _Down:
		def __init__(self, **_kw): pass
		def lease_acquire(self, *a, **kw):
			raise InferenceUnavailable("connection refused")

	monkeypatch.setattr(gpu, "InferenceClient", _Down)
	with pytest.raises(gpu.GpuLeaseUnavailable):
		gpu.lease_acquire("job:x")
