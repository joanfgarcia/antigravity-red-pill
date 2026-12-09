"""Tests del router local S-06 (PoC).

No levantan modelos ni tocan systemd: prueban las piezas que deciden a qué
puerto va una petición, cuándo se puede cambiar de modelo y qué error ve el
cliente. La integración real (unidades + SSE) se prueba a mano contra
PolyStrata.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from scripts.local_router import (
	BackendUnavailable,
	LocalRouter,
	ModelBusy,
	ModelSpec,
	RouterConfig,
	UnknownModel,
	error_response,
	load_config,
)


def make_cfg(idle_timeout_s: float = 0.05) -> RouterConfig:
	models = {
		"m1": ModelSpec(
			"m1", "unit1.service", 9001, 1024, card={"effort": ["off", "low", "high"]}
		),
		"m2": ModelSpec("m2", "unit2.service", 9002, 2048),
	}
	return RouterConfig(
		host="127.0.0.1",
		port=8780,
		default_model="m1",
		idle_timeout_s=idle_timeout_s,
		load_timeout_s=1.0,
		models=models,
	)


def test_catalog_lists_all_and_marks_loaded():
	cfg = make_cfg()

	async def health(spec):
		return spec.id == "m1"

	router = LocalRouter(cfg, systemctl=lambda *a: True, health=health)
	router.active_model = "m1"
	out = asyncio.run(router.catalog())

	assert [m["id"] for m in out["data"]] == ["m1", "m2"]
	assert out["data"][0]["status"] == "loaded"
	assert out["data"][0]["active"] is True
	assert out["data"][1]["status"] == "available"
	assert out["data"][0]["context_length"] == 1024
	assert out["data"][0]["card"]["effort"] == ["off", "low", "high"]
	assert "card" not in out["data"][1]


def test_unknown_model_is_400():
	async def health(_spec):
		return False

	router = LocalRouter(make_cfg(), systemctl=lambda *a: True, health=health)
	with pytest.raises(UnknownModel):
		asyncio.run(router.ensure_model("nope"))


def test_switch_waits_for_idle_and_then_409():
	cfg = make_cfg(idle_timeout_s=0.05)

	async def health(_spec):
		return True

	router = LocalRouter(cfg, systemctl=lambda *a: True, health=health)
	router.active_model = "m1"
	router.active_requests["m1"] = 1

	with pytest.raises(ModelBusy):
		asyncio.run(router.ensure_model("m2"))

	# No se ha tocado systemd: no se expropia una generación en curso.
	assert router.active_model == "m1"


def test_switch_stops_old_and_starts_new():
	cfg = make_cfg()
	state = {"m1": True, "m2": False}
	calls: list[tuple[str, ...]] = []

	def systemctl(*args):
		calls.append(args)
		if args[0] == "stop":
			state["m1"] = False
		if args[0] == "start" and args[1] == "unit2.service":
			state["m2"] = True
		return True

	async def health(spec):
		return state[spec.id]

	router = LocalRouter(cfg, systemctl=systemctl, health=health)
	router.active_model = "m1"

	spec = asyncio.run(router.ensure_model("m2"))

	assert spec.id == "m2"
	assert router.active_model == "m2"
	assert router._last_switch_ms is not None
	assert ("stop", "unit1.service") in calls
	assert ("start", "unit2.service") in calls


def test_start_failure_clears_active_model():
	cfg = make_cfg()

	async def health(_spec):
		return False

	router = LocalRouter(cfg, systemctl=lambda *a: False, health=health)
	router.active_model = "m1"

	with pytest.raises(BackendUnavailable):
		asyncio.run(router.ensure_model("m2"))

	assert router.active_model is None
	assert router.loading is None


def test_same_model_does_not_switch():
	cfg = make_cfg()
	calls: list[tuple[str, ...]] = []

	async def health(_spec):
		return True

	router = LocalRouter(
		cfg, systemctl=lambda *a: calls.append(a) or True, health=health
	)
	router.active_model = "m1"

	spec = asyncio.run(router.ensure_model("m1"))

	assert spec.id == "m1"
	assert calls == []


def test_error_envelope():
	response = error_response(UnknownModel("modelo desconocido"))
	body = json.loads(response.body)

	assert response.status_code == 400
	assert body["error"]["code"] == "unknown_model"
	assert body["error"]["type"] == "invalid_request_error"


def test_load_config(tmp_path):
	path = tmp_path / "router.json"
	path.write_text(
		json.dumps(
			{
				"listen": {"host": "127.0.0.1", "port": 8780},
				"default_model": "a",
				"models": {
					"a": {"unit": "a.service", "port": 9001, "context": 1024},
					"b": {"unit": "b.service", "port": 9002, "context": 2048},
				},
			}
		),
		encoding="utf-8",
	)

	cfg = load_config(path)

	assert cfg.port == 8780
	assert cfg.default_model == "a"
	assert cfg.models["a"].context == 1024
	assert cfg.models["a"].model_name == "a"
	assert cfg.models["b"].port == 9002


def test_load_config_rejects_unknown_default(tmp_path):
	path = tmp_path / "router.json"
	path.write_text(
		json.dumps(
			{
				"default_model": "nope",
				"models": {
					"a": {"unit": "a.service", "port": 9001, "context": 1024},
				},
			}
		),
		encoding="utf-8",
	)

	with pytest.raises(SystemExit):
		load_config(path)


def test_healthy_flavor_matches_server_model_name():
	"""Un flavor se llama distinto que el modelo que sirve el backend."""
	spec = ModelSpec("flavor-32k", "unit.service", 9001, 32768, model_name="base")

	def handler(_request):
		return httpx.Response(200, json={"data": [{"id": "base"}]})

	async def run():
		async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
			router = LocalRouter(make_cfg(), client=client)
			return await router._healthy(spec)

	assert asyncio.run(run()) is True
