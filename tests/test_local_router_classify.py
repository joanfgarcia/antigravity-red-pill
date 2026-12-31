"""Router `POST /v1/classify` + adaptador Laya CPU (RFC-INFER-001 R4, D-09).

Pruebas herméticas: adaptadores falsos inyectados y sidecar UDS de mentira.
Cubren contrato estable, sustitución de adaptador, errores/timeout explícito,
gestión de unidad del sidecar y el adaptador Laya real contra un socket NDJSON.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from scripts.local_router import (
	ClassifierAdapter,
	ClassifierSpec,
	ClassifyAdapterError,
	LocalRouter,
	ModelSpec,
	RouterConfig,
	build_app,
	load_config,
)


class FakeAdapter(ClassifierAdapter):
	def __init__(self, result=None, *, delay=0.0, ready_calls=0, error=None):
		self.name = "fake"
		self.result = result or {"label": "positivo", "score": 0.9}
		self.delay = delay
		self.ready_calls = ready_calls
		self.error = error
		self.seen: list[dict] = []
		self.ready_seen = 0

	async def ready(self, spec, timeout_s):
		self.ready_seen += 1
		return self.ready_seen > self.ready_calls

	async def classify(self, spec, value, labels, schema, timeout_s):
		self.seen.append({"value": value, "labels": labels, "schema": schema, "timeout_s": timeout_s})
		if self.delay:
			await asyncio.sleep(self.delay)
		if self.error is not None:
			raise self.error
		return {
			"result": self.result,
			"labels": [{"label": str(self.result.get("label")), "score": float(self.result.get("score", 0.0))}] if labels else None,
			"metadata": {"adapter": "fake"},
		}


def make_cfg(*, classifiers=None, timeout_ms=200):
	models = {"m1": ModelSpec("m1", "unit1.service", 9001, 1024)}
	if classifiers is None:
		classifiers = {
			"fake-clf": ClassifierSpec(id="fake-clf", adapter="fake", timeout_ms=timeout_ms),
		}
	return RouterConfig(
		host="127.0.0.1",
		port=8780,
		default_model="m1",
		idle_timeout_s=0.05,
		load_timeout_s=1.0,
		models=models,
		classifiers=classifiers,
	)


def make_client(cfg, adapters, *, unit_state=None, systemctl=None):
	async def health(_spec):
		return False

	return TestClient(
		build_app(
			cfg,
			systemctl=systemctl or (lambda *a: True),
			health=health,
			unit_state=unit_state or (lambda _u: "inactive"),
			classify_adapters=adapters,
		)
	)


def test_classify_ok_contrato_estable():
	fake = FakeAdapter()
	cfg = make_cfg()
	with make_client(cfg, {"fake": fake}) as client:
		r = client.post("/v1/classify", json={"model": "fake-clf", "input": "me encanta", "labels": ["pos", "neg"]})
	assert r.status_code == 200
	body = r.json()
	assert body["model"] == "fake-clf"
	assert isinstance(body["latency_ms"], int)
	assert body["result"] == {"label": "positivo", "score": 0.9}
	assert body["labels"] == [{"label": "positivo", "score": 0.9}]
	assert body["metadata"] == {"adapter": "fake"}
	assert fake.seen[0]["value"] == "me encanta"
	assert fake.seen[0]["labels"] == ["pos", "neg"]


def test_sustitucion_de_adaptador_conserva_contrato():
	"""Otro adaptador (mismo contrato) sustituye a Laya sin tocar red-pill."""
	cfg = make_cfg(
		classifiers={
			"fake-clf": ClassifierSpec(id="fake-clf", adapter="fake", timeout_ms=200),
			"otro-clf": ClassifierSpec(id="otro-clf", adapter="otro", timeout_ms=200),
		}
	)
	a = FakeAdapter(result={"label": "a", "score": 0.5})
	b = FakeAdapter(result={"label": "b", "score": 0.8})
	with make_client(cfg, {"fake": a, "otro": b}) as client:
		ra = client.post("/v1/classify", json={"model": "fake-clf", "input": "x"})
		rb = client.post("/v1/classify", json={"model": "otro-clf", "input": "x"})
	assert ra.status_code == rb.status_code == 200
	assert set(ra.json()) >= {"model", "latency_ms", "result"}
	assert set(rb.json()) >= {"model", "latency_ms", "result"}
	assert ra.json()["result"]["label"] == "a" and rb.json()["result"]["label"] == "b"
	assert ra.json()["model"] == "fake-clf" and rb.json()["model"] == "otro-clf"


def test_classify_errores_de_contrato():
	fake = FakeAdapter()
	cfg = make_cfg()
	with make_client(cfg, {"fake": fake}) as client:
		r = client.post("/v1/classify", json={"model": "nope", "input": "x"})
		assert r.status_code == 400 and r.json()["error"]["code"] == "unknown_model"
		r = client.post("/v1/classify", json={"model": "fake-clf", "input": "   "})
		assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"
		r = client.post("/v1/classify", json={"model": "fake-clf", "input": "x", "task": "dominio"})
		assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"
		r = client.post("/v1/classify", json={"model": "fake-clf", "input": "x", "timeout_ms": 0})
		assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"
		r = client.post("/v1/classify", json={"model": "fake-clf", "input": "x", "labels": []})
		assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"
		assert fake.seen == []


def test_classify_timeout_explicito_y_metricas():
	slow = FakeAdapter(delay=1.0)
	cfg = make_cfg(timeout_ms=50)
	with make_client(cfg, {"fake": slow}) as client:
		t0 = time.monotonic()
		r = client.post("/v1/classify", json={"model": "fake-clf", "input": "x", "timeout_ms": 50})
		elapsed = time.monotonic() - t0
		assert r.status_code == 504 and r.json()["error"]["code"] == "classify_timeout"
		assert elapsed < 0.8
		st = client.get("/status").json()
	clf = st["classifiers"]["fake-clf"]
	assert clf["requests"] == 1 and clf["errors"] == 1 and clf["last_status"] == "error"


def test_classify_backend_caido_es_502():
	bad = FakeAdapter(error=ClassifyAdapterError("sidecar-down"))
	cfg = make_cfg()
	with make_client(cfg, {"fake": bad}) as client:
		r = client.post("/v1/classify", json={"model": "fake-clf", "input": "x"})
	assert r.status_code == 502 and r.json()["error"]["code"] == "backend_unavailable"


def test_classify_arranca_unidad_y_espera_ready():
	fake = FakeAdapter(ready_calls=1)
	calls: list[tuple[str, ...]] = []

	def systemctl(*args):
		calls.append(args)
		return True

	cfg = make_cfg(
		classifiers={
			"fake-clf": ClassifierSpec(id="fake-clf", adapter="fake", unit="laya.service", timeout_ms=500),
		}
	)
	with make_client(cfg, {"fake": fake}, unit_state=lambda _u: "inactive", systemctl=systemctl) as client:
		r = client.post("/v1/classify", json={"model": "fake-clf", "input": "x"})
	assert r.status_code == 200
	assert ("start", "laya.service") in calls
	assert fake.ready_seen >= 2


def test_classify_ready_agotado_es_504():
	fake = FakeAdapter(ready_calls=99)
	cfg = make_cfg(
		classifiers={
			"fake-clf": ClassifierSpec(id="fake-clf", adapter="fake", unit="laya.service", timeout_ms=100),
		}
	)
	with make_client(cfg, {"fake": fake}, unit_state=lambda _u: "inactive") as client:
		r = client.post("/v1/classify", json={"model": "fake-clf", "input": "x"})
	assert r.status_code == 504 and r.json()["error"]["code"] == "classify_timeout"


def test_load_config_parsea_classifiers(tmp_path):
	p = tmp_path / "router.json"
	p.write_text(
		json.dumps(
			{
				"models": {"m1": {"unit": "u.service", "port": 9001, "context": 1024}},
				"classifiers": {
					"laya-multilingual": {
						"adapter": "laya",
						"unit": "redpill-laya-tag.service",
						"socket": "/tmp/laya.sock",
						"timeout_ms": 4000,
					}
				},
			}
		),
		encoding="utf-8",
	)
	cfg = load_config(p)
	spec = cfg.classifiers["laya-multilingual"]
	assert spec.adapter == "laya" and spec.unit == "redpill-laya-tag.service"
	assert spec.socket == "/tmp/laya.sock" and spec.timeout_ms == 4000

	bad = tmp_path / "bad.json"
	bad.write_text(
		json.dumps(
			{
				"models": {"m1": {"unit": "u.service", "port": 9001, "context": 1024}},
				"classifiers": {"x": {"adapter": "laya", "timeout_ms": 0}},
			}
		),
		encoding="utf-8",
	)
	with pytest.raises(SystemExit):
		load_config(bad)


class _FakeLayaSocket:
	"""Sidecar UDS NDJSON mínimo en un hilo para probar el adaptador Laya."""

	def __init__(self, path: str, *, mode: str = "ok", delay: float = 0.0):
		self.path = path
		self.mode = mode
		self.delay = delay
		self._stop = threading.Event()
		self.thread = threading.Thread(target=self._run, daemon=True)
		self.thread.start()
		deadline = time.time() + 5
		while time.time() < deadline:
			if Path(path).exists():
				return
			time.sleep(0.01)
		raise AssertionError("fake laya socket no apareció")

	def _run(self):
		srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
		srv.bind(self.path)
		srv.listen(4)
		srv.settimeout(0.2)
		try:
			while not self._stop.is_set():
				try:
					conn, _ = srv.accept()
				except socket.timeout:
					continue
				with conn:
					raw = b""
					while not raw.endswith(b"\n"):
						chunk = conn.recv(65536)
						if not chunk:
							break
						raw += chunk
					if not raw.strip():
						continue
					req = json.loads(raw.decode("utf-8"))
					if self.mode == "silent":
						time.sleep(0.6)
						continue
					if req.get("ping"):
						resp = {"id": req.get("id"), "ok": True, "pong": True}
					elif self.mode == "down":
						resp = {"id": req.get("id"), "ok": False, "error": "sidecar-error"}
					else:
						if self.delay:
							time.sleep(self.delay)
						resp = {
							"id": req.get("id"),
							"ok": True,
							"emotion": {"label": "calm", "confidence": 0.91},
							"theme": {"label": "work", "confidence": 0.8},
							"confidence": 0.8,
							"low_confidence": False,
							"lat_s": 0.01,
						}
					conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
		finally:
			srv.close()
			try:
				Path(self.path).unlink()
			except OSError:
				pass

	def close(self):
		self._stop.set()
		self.thread.join(2)


def _laya_cfg(sock: str, timeout_ms=300):
	from scripts.local_router import LayaClassifierAdapter

	cfg = make_cfg(
		classifiers={
			"laya-multilingual": ClassifierSpec(
				id="laya-multilingual", adapter="laya", socket=sock, timeout_ms=timeout_ms
			)
		}
	)
	router = LocalRouter(cfg, systemctl=lambda *a: True, classify_adapters={"laya": LayaClassifierAdapter()})
	return router


def test_laya_adapter_traduce_respuesta_y_listas(tmp_path):
	sock = str(tmp_path / "laya.sock")
	srv = _FakeLayaSocket(sock)
	try:
		router = _laya_cfg(sock)
		out = asyncio.run(router.classify({"model": "laya-multilingual", "input": "hola"}))
		assert out["model"] == "laya-multilingual"
		assert out["result"]["emotion"]["label"] == "calm"
		assert out["result"]["theme"]["label"] == "work"
		assert out["result"]["confidence"] == 0.8
		assert out["labels"][0] == {"label": "emotion:calm", "score": 0.91}
		assert out["metadata"]["adapter"] == "laya"
		out2 = asyncio.run(router.classify({"model": "laya-multilingual", "input": ["a", "b"]}))
		assert isinstance(out2["result"], list) and len(out2["result"]) == 2
	finally:
		srv.close()


def test_laya_adapter_socket_ausente_es_502(tmp_path):
	router = _laya_cfg(str(tmp_path / "missing.sock"))
	with pytest.raises(Exception) as exc:
		asyncio.run(router.classify({"model": "laya-multilingual", "input": "hola"}))
	assert getattr(exc.value, "code", "") == "backend_unavailable"


def test_laya_adapter_timeout_explicito_504(tmp_path):
	sock = str(tmp_path / "silent.sock")
	srv = _FakeLayaSocket(sock, mode="silent")
	try:
		router = _laya_cfg(sock, timeout_ms=100)
		t0 = time.monotonic()
		with pytest.raises(Exception) as exc:
			asyncio.run(router.classify({"model": "laya-multilingual", "input": "hola"}))
		assert getattr(exc.value, "code", "") == "classify_timeout"
		assert time.monotonic() - t0 < 0.8
	finally:
		srv.close()


def test_laya_adapter_error_sidecar_es_502(tmp_path):
	sock = str(tmp_path / "down.sock")
	srv = _FakeLayaSocket(sock, mode="down")
	try:
		router = _laya_cfg(sock)
		with pytest.raises(Exception) as exc:
			asyncio.run(router.classify({"model": "laya-multilingual", "input": "hola"}))
		assert getattr(exc.value, "code", "") == "backend_unavailable"
	finally:
		srv.close()
