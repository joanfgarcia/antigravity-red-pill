"""Gobernanza F2 del router local (RFC-INFER-001 §4.0.5 F2 #2/#3/#4).

Cubre placement D-08, sesión/continuidad D-10, `/admin/sessions/drop`, CLI
texto/`--json` y transporte dual UDS/TCP con el mismo resultado.
"""

from __future__ import annotations

import json
import json as jsonlib
import socket
import threading
import time
from pathlib import Path

import httpx
import uvicorn
from starlette.testclient import TestClient

from local_router import cli
from local_router.router import (
	ClassifierAdapter,
	ClassifierSpec,
	ModelSpec,
	RouterConfig,
	build_app,
	load_config,
)


def _cfg(tmp_path, *, freeze=True, devices=("gpu", "cpu"), classifier=True):
	models = {"m1": ModelSpec("m1", "unit1.service", 9001, 1024, card={"flavor": {"context": 1024}}, devices=tuple(devices))}
	return RouterConfig(
		host="127.0.0.1",
		port=8780,
		default_model="m1",
		idle_timeout_s=0.05,
		load_timeout_s=0.5,
		models=models,
		freeze_enabled=freeze,
		freeze_dir=str(tmp_path / "freeze") if freeze else "",
		freeze_min_free_disk_mib=0,
		freeze_max_disk_mib=10,
		freeze_ttl_hours=24,
		freeze_encryption=False,
		classifiers={"fake-clf": ClassifierSpec(id="fake-clf", adapter="fake", timeout_ms=200)} if classifier else {},
	)


class FakeAdapter(ClassifierAdapter):
	name = "fake"

	async def classify(self, spec, value, labels, schema, timeout_s):
		return {"result": {"label": "positivo", "score": 0.9}, "labels": [{"label": "positivo", "score": 0.9}]}


def _client_ok():
	class _FakeClient:
		async def get(self, url, timeout=None):
			return httpx.Response(200, json={"data": [{"id": "m1"}]})

		async def post(self, url, json=None):
			return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

		async def aclose(self):
			return None

	return _FakeClient()


def _body(text="hola"):
	return {"model": "m1", "messages": [{"role": "user", "content": text}]}


def _app(cfg, *, devices=None, client=None):
	available = {"gpu": True, "cpu": True}
	if devices is not None:
		available.update(devices)
	state = {spec.unit: True for spec in cfg.models.values()}

	def systemctl(*args):
		if args and args[0] == "stop":
			state[args[1]] = False
		elif args and args[0] == "start":
			state[args[1]] = True
		return True

	async def health(spec):
		return state.get(spec.unit, False)

	async def unit_state(unit):
		return "active" if state.get(unit) else "inactive"

	return build_app(
		cfg,
		systemctl=systemctl,
		health=health,
		client=client or _client_ok(),
		stats=lambda: {},
		unit_state=lambda u: "active" if state.get(u) else "inactive",
		journal_path=None,
		classify_adapters={"fake": FakeAdapter()},
		device_available=lambda dev: bool(available.get(dev, False)),
	)


def _freeze_client(freeze_dir: Path):
	props = {"build_info": "PolyStrata 0.1.66", "model_path": "/models/m1.gguf", "model_alias": "m1"}

	def handler(request: httpx.Request) -> httpx.Response:
		path = request.url.path
		query = request.url.query.decode()
		if path == "/props":
			return httpx.Response(200, json=props)
		if path == "/slots/0":
			payload = jsonlib.loads(request.content or b"{}")
			filename = payload.get("filename")
			if query == "action=save":
				blob = b"KV:" + filename.encode() + b":tokens"
				freeze_dir.mkdir(parents=True, exist_ok=True)
				(freeze_dir / filename).write_bytes(blob)
				return httpx.Response(200, json={"id_slot": 0, "filename": filename, "n_saved": 42, "n_written": len(blob), "timings": {"save_ms": 1.0}})
			if query == "action=restore":
				file_path = freeze_dir / filename
				if not file_path.is_file():
					return httpx.Response(404, json={"error": {"message": "no saved session"}})
				data = file_path.read_bytes()
				return httpx.Response(200, json={"id_slot": 0, "filename": filename, "n_restored": 42, "n_read": len(data), "timings": {"restore_ms": 1.0}})
		if path == "/v1/chat/completions":
			return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
		if path == "/v1/models":
			return httpx.Response(200, json={"data": [{"id": "m1"}]})
		return httpx.Response(404, json={"error": {"message": "no"}})

	return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_placement_require_no_cae_a_otro_device(tmp_path):
	cfg = _cfg(tmp_path)
	with TestClient(_app(cfg, devices={"gpu": False, "cpu": True})) as http:
		r = http.post(
			"/v1/chat/completions",
			json={**_body(), "placement": {"device": "gpu", "mode": "require", "wait_timeout_s": 0}},
		)
		assert r.status_code == 503
		assert r.json()["error"]["code"] == "placement_unavailable"


def test_placement_prefer_declara_device_y_no_cambia_modelo(tmp_path):
	cfg = _cfg(tmp_path)
	seen: list[dict] = []

	class _RecClient:
		async def get(self, url, timeout=None):
			return httpx.Response(200, json={"data": [{"id": "m1"}]})

		async def post(self, url, json=None):
			seen.append(jsonlib.loads(jsonlib.dumps(json)))
			return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

		async def aclose(self):
			return None

	with TestClient(_app(cfg, devices={"gpu": False, "cpu": True}, client=_RecClient())) as http:
		r = http.post(
			"/v1/chat/completions",
			json={**_body(), "placement": {"device": "gpu", "mode": "prefer", "wait_timeout_s": 0}},
		)
		assert r.status_code == 200
		assert r.headers["x-inference-device"] == "cpu"
		assert r.headers["x-inference-model"] == "m1"
		assert "placement" not in seen[0]
		assert seen[0]["model"] == "m1"


def test_placement_espera_agotada_es_load_timeout(tmp_path):
	cfg = _cfg(tmp_path)
	with TestClient(_app(cfg, devices={"gpu": False, "cpu": False})) as http:
		r = http.post(
			"/v1/chat/completions",
			json={**_body(), "placement": {"device": "gpu", "mode": "require", "wait_timeout_s": 0.15}},
		)
		assert r.status_code == 504
		assert r.json()["error"]["code"] == "load_timeout"


def test_placement_require_device_no_soportado_es_503(tmp_path):
	cfg = _cfg(tmp_path, devices=("gpu",))
	with TestClient(_app(cfg)) as http:
		r = http.post(
			"/v1/chat/completions",
			json={**_body(), "placement": {"device": "cpu", "mode": "require"}},
		)
		assert r.status_code == 503
		assert r.json()["error"]["code"] == "placement_unavailable"


def test_placement_validacion_y_campos_dominio(tmp_path):
	cfg = _cfg(tmp_path)
	with TestClient(_app(cfg)) as http:
		r = http.post("/v1/chat/completions", json={**_body(), "placement": {"device": "tpu"}})
		assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"
		r = http.post("/v1/chat/completions", json={**_body(), "placement": {"device": "gpu", "x": 1}})
		assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"
		r = http.post("/v1/chat/completions", json={**_body(), "task": "annotate"})
		assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"


def test_continuity_none_no_escribe_checkpoints(tmp_path):
	cfg = _cfg(tmp_path)
	with TestClient(_app(cfg)) as http:
		r = http.post(
			"/v1/chat/completions",
			json=_body("one-shot"),
			headers={"X-Inference-Session": "opencode:oneshot", "X-Inference-Continuity": "none"},
		)
		assert r.status_code == 200
		assert r.headers["x-inference-continuity"] == "none"
		un = http.post("/admin/unload", json={})
		assert un.status_code == 200
		freeze_dir = tmp_path / "freeze"
		assert not freeze_dir.exists() or not list(freeze_dir.glob("kv_*.json"))


def test_unload_por_lease_no_congela_sesion_none(tmp_path):
	cfg = _cfg(tmp_path)
	with TestClient(_app(cfg)) as http:
		r = http.post(
			"/v1/chat/completions",
			json=_body("none"),
			headers={"X-Inference-Continuity": "none"},
		)
		assert r.status_code == 200
		lease = http.post("/admin/lease", json={"owner": "job:x", "purpose": "test"}).json()
		un = http.post("/admin/unload", json={"lease_id": lease["lease_id"]})
		assert un.status_code == 200
		freeze_dir = tmp_path / "freeze"
		assert not freeze_dir.exists() or not list(freeze_dir.glob("kv_*.json"))


def test_sin_cabeceras_auto_sesion_por_prefijo(tmp_path):
	"""Cliente headerless (opencode /v1): continuidad=session con sesión prefix:… ."""
	cfg = _cfg(tmp_path)
	with TestClient(_app(cfg, client=_freeze_client(tmp_path / "freeze"))) as http:
		r = http.post("/v1/chat/completions", json=_body("sin cabeceras"))
		assert r.status_code == 200
		assert r.headers["x-inference-continuity"] == "session"
		status = http.get("/status").json()
		auto = [s for s in status["sessions"] if s["session_id"].startswith("prefix:")]
		assert auto, "debe registrar la sesión derivada del prefijo"
		un = http.post("/admin/unload", json={})
		assert un.status_code == 200
		assert list((tmp_path / "freeze").glob("kv_*.json")), "debe congelar la sesión automática"


def test_turnos_misma_conversacion_misma_sesion_prefijo(tmp_path):
	cfg = _cfg(tmp_path)
	msgs1 = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hola"}]
	msgs2 = msgs1 + [{"role": "assistant", "content": "oi"}, {"role": "user", "content": "otra"}]
	with TestClient(_app(cfg)) as http:
		r1 = http.post("/v1/chat/completions", json={"messages": msgs1, "model": "m1"})
		r2 = http.post("/v1/chat/completions", json={"messages": msgs2, "model": "m1"})
		assert r1.status_code == 200 and r2.status_code == 200
		sessions = http.get("/status").json()["sessions"]
		prefix_sessions = [s for s in sessions if s["session_id"].startswith("prefix:")]
		assert len(prefix_sessions) == 1, "los turnos de la misma conversación comparten sesión"


def test_continuity_session_congela_en_unload_y_session_drop_limpia(tmp_path):
	cfg = _cfg(tmp_path)
	with TestClient(_app(cfg, client=_freeze_client(tmp_path / "freeze"))) as http:
		r = http.post(
			"/v1/chat/completions",
			json=_body("larga"),
			headers={"X-Inference-Session": "opencode:ses_larga", "X-Inference-Continuity": "session"},
		)
		assert r.status_code == 200
		un = http.post("/admin/unload", json={})
		assert un.status_code == 200
		files = list((tmp_path / "freeze").glob("kv_*.json"))
		assert files, "continuity=session debe congelar al hacer unload"
		status = http.get("/status").json()
		assert any(s["session_id"] == "opencode:ses_larga" for s in status["sessions"])
		drop = http.post("/admin/sessions/drop", json={"session_id": "opencode:ses_larga"})
		assert drop.status_code == 200
		assert drop.json()["dropped"] >= 1
		assert not list((tmp_path / "freeze").glob("kv_*.json"))
		status2 = http.get("/status").json()
		assert not any(s["session_id"] == "opencode:ses_larga" for s in status2["sessions"])


def test_continuity_session_sin_session_id_es_400(tmp_path):
	cfg = _cfg(tmp_path)
	with TestClient(_app(cfg)) as http:
		r = http.post("/v1/chat/completions", json=_body(), headers={"X-Inference-Continuity": "session"})
		assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"
		r = http.post("/v1/chat/completions", json=_body(), headers={"X-Inference-Continuity": "otro"})
		assert r.status_code == 400


def test_session_drop_por_legacy_header_alias(tmp_path):
	cfg = _cfg(tmp_path)
	with TestClient(_app(cfg, client=_freeze_client(tmp_path / "freeze"))) as http:
		r = http.post(
			"/v1/chat/completions",
			json=_body("alias"),
			headers={"X-RedPill-Session-Id": "opencode:alias", "X-Inference-Continuity": "session"},
		)
		assert r.status_code == 200
		assert http.get("/status").json()["active_requests"] == {"m1": 0}
		assert http.post("/admin/unload", json={}).status_code == 200
		assert list((tmp_path / "freeze").glob("kv_*.json"))


def test_load_config_devices_y_socket(tmp_path):
	p = tmp_path / "router.json"
	p.write_text(
		json.dumps(
			{
				"listen": {"host": "127.0.0.1", "port": 8780},
				"socket": str(tmp_path / "r.sock"),
				"models": {"m1": {"unit": "u.service", "port": 9001, "context": 1024, "devices": ["gpu", "cpu"]}},
			}
		),
		encoding="utf-8",
	)
	cfg = load_config(p)
	assert cfg.models["m1"].devices == ("gpu", "cpu")
	assert cfg.socket == str(tmp_path / "r.sock")


# ── CLI (fachada de la API) ─────────────────────────────────────────────────


class FakeAPI:
	def __init__(self):
		self.calls: list[tuple[str, str, dict | None]] = []

	def request(self, method, path, body=None, *, timeout=None):
		self.calls.append((method, path, body))
		if path == "/status":
			return 200, {
				"active_model": "m1",
				"active_requests": {"m1": 0},
				"loading": None,
				"lease": None,
				"units": {"unit1.service": "active"},
				"stats": {},
				"classifiers": {"fake-clf": {"adapter": "fake", "unit_state": None, "requests": 1, "errors": 0}},
				"sessions": [{"session_id": "opencode:s1", "model_id": "m1", "continuity": "session", "bytes": 12, "active": False}],
			}
		if path == "/v1/models":
			return 200, {"object": "list", "data": [{"id": "m1", "context_length": 1024, "status": "loaded"}]}
		if path == "/v1/model-catalog":
			return 200, {"schema": "std", "models": [{"id": "m1", "context_window": 1024, "status": "loaded", "name": "M1"}]}
		if path == "/v1/classify":
			return 200, {"model": "fake-clf", "latency_ms": 3, "result": {"label": "pos"}, "labels": [{"label": "pos", "score": 0.9}]}
		if path == "/admin/load":
			return 200, {"ok": True, "model": "m1", "port": 9001, "context": 1024, "switch_ms": 1}
		if path == "/admin/unload":
			return 200, {"ok": True, "unloaded": ["unit1.service"], "before": {}, "after": {}}
		if path == "/admin/sessions/drop":
			return 200, {"ok": True, "session_id": body["session_id"], "dropped": 1, "removed": ["kv_x.json"]}
		if path == "/admin/lease":
			return 200, {"ok": True, "lease_id": "abc", "owner": "job:x", "ttl_s": 60, "expires_at": 123.0}
		if path == "/admin/lease/renew":
			return 200, {"ok": True, "lease_id": "abc", "expires_at": 456.0}
		if path == "/admin/lease/release":
			return 200, {"ok": True, "released": "abc", "restored": None}
		return 404, {"error": {"code": "unknown", "message": "no"}}


def _run_cli(argv, api):
	import io
	from contextlib import redirect_stdout

	buf = io.StringIO()
	with redirect_stdout(buf):
		code = cli.main(argv, client=api)
	return code, buf.getvalue()


def test_cli_json_y_texto_coinciden_con_api():
	api = FakeAPI()
	code, out = _run_cli(["--json", "status"], api)
	assert code == 0
	status_payload = json.loads(out)
	code, text = _run_cli(["status"], api)
	assert code == 0 and "modelo activo: m1" in text and "sesiones: 1" in text
	assert status_payload["active_model"] == "m1"

	for argv, path in (
		(["models"], "/v1/models"),
		(["catalog"], "/v1/model-catalog"),
		(["sessions"], "/status"),
		(["load", "m1"], "/admin/load"),
		(["unload", "--force"], "/admin/unload"),
		(["session", "drop", "opencode:s1"], "/admin/sessions/drop"),
		(["classify", "fake-clf", "hola", "--labels", "pos,neg", "--timeout-ms", "100"], "/v1/classify"),
		(["lease", "acquire", "job:x", "--purpose", "p", "--ttl-s", "60"], "/admin/lease"),
		(["lease", "renew", "abc"], "/admin/lease/renew"),
		(["lease", "release", "abc"], "/admin/lease/release"),
	):
		api2 = FakeAPI()
		code, out = _run_cli(["--json", *argv], api2)
		assert code == 0, argv
		payload = json.loads(out)
		assert api2.calls[-1][1] == path
		assert isinstance(payload, dict)
		code, text = _run_cli(argv, api2)
		assert code == 0 and text.strip(), argv

	api3 = FakeAPI()
	_run_cli(["--json", "classify", "fake-clf", "hola", "--labels", "pos,neg"], api3)
	method, path, body = api3.calls[-1]
	assert method == "POST" and body == {"model": "fake-clf", "input": "hola", "labels": ["pos", "neg"]}


# ── transporte dual UDS/TCP ─────────────────────────────────────────────────


def _free_port() -> int:
	s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
	s.bind(("127.0.0.1", 0))
	port = s.getsockname()[1]
	s.close()
	return port


def test_uds_y_tcp_dan_el_mismo_resultado(tmp_path):
	cfg = _cfg(tmp_path, freeze=False)
	cfg = RouterConfig(
		host="127.0.0.1",
		port=_free_port(),
		default_model="m1",
		idle_timeout_s=0.05,
		load_timeout_s=1.0,
		models=cfg.models,
		classifiers=cfg.classifiers,
		socket=str(tmp_path / "router.sock"),
	)
	app = _app(cfg)
	sockets = __import__("local_router.router", fromlist=["_make_sockets"])._make_sockets(cfg)
	server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
	thread = threading.Thread(target=server.run, kwargs={"sockets": sockets}, daemon=True)
	thread.start()
	deadline = time.time() + 10
	while time.time() < deadline and not server.started:
		time.sleep(0.02)
	assert server.started, "servidor de prueba no arrancó"
	try:
		tcp = cli.RouterAPIClient(url=f"http://127.0.0.1:{cfg.port}")
		uds = cli.RouterAPIClient(socket_path=cfg.socket)
		for path in ("/status", "/v1/models", "/v1/model-catalog"):
			st_t, body_t = tcp.request("GET", path)
			st_u, body_u = uds.request("GET", path)
			assert st_t == st_u == 200
			if path == "/status":
				for key in ("active_model", "models", "sessions"):
					assert body_t[key] == body_u[key]
			else:
				assert body_t == body_u
		st_t, out_t = tcp.request("POST", "/v1/classify", {"model": "fake-clf", "input": "hola"})
		st_u, out_u = uds.request("POST", "/v1/classify", {"model": "fake-clf", "input": "hola"})
		assert st_t == st_u == 200
		assert out_t["result"] == out_u["result"] == {"label": "positivo", "score": 0.9}
		# CLI real sobre UDS
		code, text = _run_cli(["--socket", cfg.socket, "--json", "classify", "fake-clf", "hola"], None)
		assert code == 0 and json.loads(text)["result"] == {"label": "positivo", "score": 0.9}
	finally:
		server.should_exit = True
		thread.join(timeout=5)
		for sock in sockets:
			try:
				sock.close()
			except OSError:
				pass
