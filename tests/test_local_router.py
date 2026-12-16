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


def make_variant_cfg(idle_timeout_s: float = 0.05) -> RouterConfig:
	"""Tres entradas que comparten unidad y puerto (variantes por `inject`)."""
	base = dict(unit="gemma.service", port=9003, context=8192, model_name="gemma")
	models = {
		"g": ModelSpec("g", inject={"reasoning_budget_tokens": 1536}, **base),
		"g-low": ModelSpec("g-low", inject={"reasoning_budget_tokens": 512}, **base),
		"g-xhigh": ModelSpec("g-xhigh", **base),
	}
	return RouterConfig(
		host="127.0.0.1",
		port=8780,
		default_model="g",
		idle_timeout_s=idle_timeout_s,
		load_timeout_s=1.0,
		models=models,
	)


def test_inject_fills_missing_and_client_wins():
	"""`inject` rellena el body; lo que manda el cliente no se toca."""
	bodies: list[dict] = []

	def handler(request: httpx.Request):
		if request.method == "GET":
			return httpx.Response(200, json={"data": [{"id": "gemma"}]})
		bodies.append(json.loads(request.content))
		return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

	async def run():
		async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
			router = LocalRouter(make_variant_cfg(), systemctl=lambda *a: True, client=client)
			router.active_model = "g"
			await router.proxy_chat({"model": "g", "messages": []})
			await router.proxy_chat(
				{"model": "g", "messages": [], "reasoning_budget_tokens": 700}
			)
			await router.proxy_chat({"model": "g-xhigh", "messages": []})

	asyncio.run(run())

	assert bodies[0]["reasoning_budget_tokens"] == 1536
	assert bodies[1]["reasoning_budget_tokens"] == 700
	assert "reasoning_budget_tokens" not in bodies[2]
	assert bodies[0]["model"] == "gemma"


def test_variants_share_unit_without_switch():
	"""Cambiar de variante no para ni arranca la unidad compartida."""
	cfg = make_variant_cfg()
	calls: list[tuple[str, ...]] = []

	async def health(_spec):
		return True

	router = LocalRouter(
		cfg, systemctl=lambda *a: calls.append(a) or True, health=health
	)
	router.active_model = "g"

	spec = asyncio.run(router.ensure_model("g-low"))

	assert spec.id == "g-low"
	assert router.active_model == "g-low"
	assert calls == []


def test_stream_stays_counted_until_closed():
	"""Con `stream=true` la petición cuenta hasta cerrar el stream."""

	def handler(request: httpx.Request):
		if request.method == "GET":
			return httpx.Response(200, json={"data": [{"id": "m1"}]})

		async def chunks():
			yield b"data: hi\n\n"
			yield b"data: [DONE]\n\n"

		return httpx.Response(200, content=chunks())

	async def run():
		async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
			router = LocalRouter(make_cfg(), systemctl=lambda *a: True, client=client)
			router.active_model = "m1"
			resp = await router.proxy_chat({"model": "m1", "stream": True})
			in_flight = router.active_requests["m1"]
			chunks = [chunk async for chunk in resp.body_iterator]
			return router, in_flight, b"".join(chunks)

	router, in_flight, payload = asyncio.run(run())
	assert in_flight == 1
	assert payload.startswith(b"data: hi")
	assert router.active_requests["m1"] == 0


def test_load_config_allows_shared_port_between_variants(tmp_path):
	path = tmp_path / "router.json"
	path.write_text(
		json.dumps(
			{
				"default_model": "g",
				"models": {
					"g": {"unit": "gemma.service", "port": 9003, "context": 8192},
					"g-low": {
						"unit": "gemma.service",
						"port": 9003,
						"context": 8192,
						"inject": {"reasoning_budget_tokens": 512},
					},
				},
			}
		),
		encoding="utf-8",
	)

	cfg = load_config(path)

	assert cfg.models["g-low"].inject == {"reasoning_budget_tokens": 512}
	assert cfg.models["g"].inject == {}


def test_load_config_rejects_same_port_different_unit(tmp_path):
	path = tmp_path / "router.json"
	path.write_text(
		json.dumps(
			{
				"default_model": "a",
				"models": {
					"a": {"unit": "a.service", "port": 9003, "context": 1024},
					"b": {"unit": "b.service", "port": 9003, "context": 1024},
				},
			}
		),
		encoding="utf-8",
	)

	with pytest.raises(SystemExit):
		load_config(path)


def test_unload_stops_every_unit_and_reports_stats():
	cfg = make_cfg()
	state = {"unit1.service": True, "unit2.service": True}
	calls: list[tuple[str, ...]] = []

	def systemctl(*args):
		calls.append(args)
		if args[0] == "stop":
			state[args[1]] = False
		return True

	async def health(spec):
		return state[spec.unit]

	router = LocalRouter(
		cfg,
		systemctl=systemctl,
		health=health,
		stats=lambda: {"vram_mib": 7000, "ram_mb": 20000},
	)
	router.active_model = "m1"

	out = asyncio.run(router.unload())

	assert out["unloaded"] == ["unit1.service", "unit2.service"]
	assert ("stop", "unit1.service") in calls
	assert ("stop", "unit2.service") in calls
	assert router.active_model is None
	assert out["was_active"] == "m1"
	assert out["before"] == {"vram_mib": 7000, "ram_mb": 20000}


def test_unload_refuses_when_busy_unless_force():
	cfg = make_cfg()
	state = {"unit1.service": True, "unit2.service": True}
	calls: list[tuple[str, ...]] = []

	def systemctl(*args):
		calls.append(args)
		if args[0] == "stop":
			state[args[1]] = False
		return True

	async def health(spec):
		return state[spec.unit]

	router = LocalRouter(cfg, systemctl=systemctl, health=health, stats=lambda: None)
	router.active_requests["m1"] = 1

	with pytest.raises(ModelBusy):
		asyncio.run(router.unload())
	assert calls == []

	out = asyncio.run(router.unload(force=True))
	assert out["ok"] is True
	assert ("stop", "unit1.service") in calls


def test_admin_unload_endpoint():
	from starlette.testclient import TestClient

	from scripts.local_router import build_app

	cfg = make_cfg()
	state = {"unit1.service": True, "unit2.service": True}

	def systemctl(*args):
		if args[0] == "stop":
			state[args[1]] = False
		return True

	async def health(spec):
		return state[spec.unit]

	app = build_app(cfg, systemctl=systemctl, health=health, stats=lambda: None)
	with TestClient(app) as client:
		response = client.post("/admin/unload", json={})

	assert response.status_code == 200
	body = response.json()
	assert body["unloaded"] == ["unit1.service", "unit2.service"]
	assert state == {"unit1.service": False, "unit2.service": False}


def test_admin_load_endpoint_starts_model():
	from starlette.testclient import TestClient

	from scripts.local_router import build_app

	cfg = make_cfg()
	state = {"unit1.service": False, "unit2.service": False}
	calls: list[tuple[str, ...]] = []

	def systemctl(*args):
		calls.append(args)
		if args[0] == "start":
			state[args[1]] = True
		elif args[0] == "stop":
			state[args[1]] = False
		return True

	async def health(spec):
		return state[spec.unit]

	app = build_app(cfg, systemctl=systemctl, health=health, stats=lambda: None)
	with TestClient(app) as client:
		response = client.post("/admin/load", json={"model": "m2"})

	assert response.status_code == 200
	body = response.json()
	assert body["model"] == "m2"
	assert body["port"] == 9002
	assert state["unit2.service"] is True
	assert ("start", "unit2.service") in calls


def test_admin_load_unknown_model_is_400():
	from starlette.testclient import TestClient

	from scripts.local_router import build_app

	cfg = make_cfg()

	async def health(_spec):
		return False

	app = build_app(cfg, systemctl=lambda *a: True, health=health, stats=lambda: None)
	with TestClient(app) as client:
		response = client.post("/admin/load", json={"model": "nope"})

	assert response.status_code == 400
	assert response.json()["error"]["code"] == "unknown_model"


def test_status_incluye_unidades_y_metricas():
	cfg = make_cfg()

	async def health(_spec):
		return False

	router = LocalRouter(
		cfg,
		health=health,
		stats=lambda: {"vram_mib": 16, "ram_mb": 9000},
		unit_state=lambda unit: "active" if unit == "unit1.service" else "inactive",
	)

	out = router.status()

	assert out["units"] == {"unit1.service": "active", "unit2.service": "inactive"}
	assert out["stats"] == {"vram_mib": 16, "ram_mb": 9000}
	assert out["active_model"] is None
