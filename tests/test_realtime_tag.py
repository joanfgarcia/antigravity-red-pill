"""RFC-004 P2 + RFC-INFER-001 R4 — cliente de etiquetado sobre router.

`realtime_tag` ya no conoce ni habla el socket UDS de Laya: consume
`InferenceClient.classify` (`POST /v1/classify`). El protocolo real del sidecar
se prueba en `tests/test_laya_tag_server.py`; aquí se fija el contrato del
consumidor: `tag_status=ok|degraded|failed`, timeout y fail-visible.
"""

from __future__ import annotations

import time

import red_pill.config as cfg
from red_pill.core import realtime_tag
from red_pill.core.inference_client import InferenceError, InferenceResponse

CANNED = {
	"emotion": {"label": "calm", "confidence": 0.91},
	"theme": {"label": "work", "confidence": 0.8},
	"confidence": 0.8,
	"low_confidence": False,
}
LOWCONF = {
	"emotion": {"label": "neutral", "confidence": 0.3},
	"theme": {"label": "other", "confidence": 0.9},
	"confidence": 0.3,
	"low_confidence": True,
}


def _set_enabled(monkeypatch, enabled=True, timeout=None):
	monkeypatch.setattr(cfg, "MEMENTO_REALTIME_TAG_ENABLED", enabled)
	if timeout is not None:
		monkeypatch.setattr(cfg, "MEMENTO_REALTIME_TAG_TIMEOUT_S", timeout)


def _fake_classify(monkeypatch, *, result=None, error: Exception | None = None):
	seen: dict = {}

	def fake(self, input, **kwargs):
		seen["input"] = input
		seen.update(kwargs)
		if error is not None:
			raise error
		return InferenceResponse(
			{
				"model": kwargs.get("model"),
				"latency_ms": 5,
				"result": CANNED if result is None else result,
			}
		)

	monkeypatch.setattr("red_pill.core.inference_client.InferenceClient.classify", fake)
	return seen


class _FakeClient:
	def __init__(self, boom=False):
		self.calls = []
		self.boom = boom

	def set_payload(self, collection_name, payload, points):
		if self.boom:
			raise RuntimeError("qdrant down")
		self.calls.append({"collection": collection_name, "payload": payload, "points": points})


class _FakeMemory:
	def __init__(self, boom=False):
		self.client = _FakeClient(boom=boom)


def test_disabled_no_llama_router(monkeypatch):
	_set_enabled(monkeypatch, False)
	called = []
	monkeypatch.setattr("red_pill.core.inference_client.InferenceClient.classify", lambda *a, **k: called.append(a))
	assert realtime_tag.tag_turn("hola") == {"tag_status": "disabled"}
	assert realtime_tag.maybe_tag(_FakeMemory(), "u1", "hola") == {"tag_status": "disabled"}
	assert called == []


def test_classify_model_lee_config(monkeypatch):
	monkeypatch.setattr(cfg, "MEMENTO_REALTIME_TAG_MODEL", "otro-clf")
	assert realtime_tag.classify_model() == "otro-clf"
	monkeypatch.setattr(cfg, "MEMENTO_REALTIME_TAG_MODEL", "")
	assert realtime_tag.classify_model() == "laya-multilingual"


def test_ok_usa_seam_classify_con_model_y_timeout(monkeypatch):
	_set_enabled(monkeypatch, True, timeout=2.5)
	seen = _fake_classify(monkeypatch)
	tag = realtime_tag.tag_turn("hola")
	assert tag["tag_status"] == "ok"
	assert tag["tag_emotion"] == "calm" and tag["tag_theme"] == "work"
	assert tag["tag_confidence"] == 0.8
	assert seen["model"] == "laya-multilingual"
	assert seen["timeout_ms"] == 2500
	assert seen["timeout"] == 2.5
	assert seen["input"] == "hola"


def test_degraded_por_baja_confianza(monkeypatch):
	_set_enabled(monkeypatch, True)
	_fake_classify(monkeypatch, result=LOWCONF)
	tag = realtime_tag.tag_turn("hola")
	assert tag["tag_status"] == "degraded"
	assert tag["tag_reason"] == "low-confidence"
	assert tag["tag_emotion"] == "neutral"


def test_timeout_se_senializa_failed(monkeypatch):
	_set_enabled(monkeypatch, True, timeout=0.4)
	_fake_classify(monkeypatch, error=InferenceError("timeout", code="timeout", type="timeout_error"))
	t0 = time.time()
	tag = realtime_tag.tag_turn("hola")
	assert tag == {"tag_status": "failed", "tag_reason": "timeout"}
	assert time.time() - t0 < 1.0


def test_router_caido_se_senializa_failed(monkeypatch):
	_set_enabled(monkeypatch, True)
	_fake_classify(monkeypatch, error=InferenceError("router down", code="unavailable", type="connection_error"))
	tag = realtime_tag.tag_turn("hola")
	assert tag == {"tag_status": "failed", "tag_reason": "classifier-unavailable"}


def test_backend_unavailable_se_senializa_failed(monkeypatch):
	_set_enabled(monkeypatch, True)
	_fake_classify(
		monkeypatch,
		error=InferenceError("sidecar", status=502, code="backend_unavailable", type="server_error"),
	)
	tag = realtime_tag.tag_turn("hola")
	assert tag == {"tag_status": "failed", "tag_reason": "classifier-unavailable"}


def test_respuesta_invalida_se_senializa_failed(monkeypatch):
	_set_enabled(monkeypatch, True)
	_fake_classify(monkeypatch, result="no-es-objeto")
	tag = realtime_tag.tag_turn("hola")
	assert tag["tag_status"] == "failed"
	assert tag["tag_reason"].startswith("bad-response:")


def test_apply_tag_escribe_campos():
	mem = _FakeMemory()
	ok = realtime_tag.apply_tag(
		mem, "u1", {"tag_status": "ok", "tag_emotion": "calm", "tag_theme": "work", "tag_confidence": 0.9, "tag_reason": None}
	)
	assert ok is True
	c = mem.client.calls[0]
	assert c["collection"] == "interaction_memories" and c["points"] == ["u1"]
	assert c["payload"]["tag_status"] == "ok"
	assert c["payload"]["tag_emotion"] == "calm"
	assert c["payload"]["tag_engine"] == "laya-multilingual"
	assert "tagged_at" in c["payload"]
	assert "tag_reason" not in c["payload"] or c["payload"]["tag_reason"] is None


def test_apply_tag_no_lanza_si_falla():
	mem = _FakeMemory(boom=True)
	assert realtime_tag.apply_tag(mem, "u1", {"tag_status": "ok"}) is False


def test_maybe_tag_ok_escribe(monkeypatch):
	_set_enabled(monkeypatch, True)
	_fake_classify(monkeypatch)
	mem = _FakeMemory()
	tag = realtime_tag.maybe_tag(mem, "u9", "hola")
	assert tag["tag_status"] == "ok"
	assert mem.client.calls[0]["points"] == ["u9"]
	assert mem.client.calls[0]["payload"]["tag_status"] == "ok"


def test_maybe_tag_failed_escribe_fallo(monkeypatch):
	_set_enabled(monkeypatch, True)
	_fake_classify(monkeypatch, error=InferenceError("down", code="unavailable", type="connection_error"))
	mem = _FakeMemory()
	tag = realtime_tag.maybe_tag(mem, "u9", "hola")
	assert tag["tag_status"] == "failed"
	# el fallo SÍ se persiste (señalizado, no oculto)
	assert mem.client.calls[0]["payload"]["tag_status"] == "failed"
	assert mem.client.calls[0]["payload"]["tag_reason"] == "classifier-unavailable"


def test_sin_texto_no_llama_router(monkeypatch):
	_set_enabled(monkeypatch, True)
	called = []
	monkeypatch.setattr("red_pill.core.inference_client.InferenceClient.classify", lambda *a, **k: called.append(a))
	tag = realtime_tag.tag_turn("   ")
	assert tag == {"tag_status": "failed", "tag_reason": "empty-text"}
	assert called == []


def test_texto_largo_se_recorta_y_marca_degraded(monkeypatch):
	_set_enabled(monkeypatch, True)
	monkeypatch.setattr(cfg, "MEMENTO_REALTIME_TAG_MAX_CHARS", 100)
	seen = _fake_classify(monkeypatch)
	tag = realtime_tag.tag_turn("A" * 20000)
	assert tag["tag_status"] == "degraded"
	assert tag["tag_reason"] == "truncated"
	assert tag["tag_emotion"] == "calm"
	assert len(seen["input"]) < 20000


def test_clip_conserva_cabeza_y_cola():
	mod = realtime_tag
	text = "CABEZA" + "x" * 100 + "COLA"
	clipped, trunc = mod._clip(text, 20)
	assert trunc is True
	assert clipped.startswith("CABEZA")
	assert clipped.endswith("COLA")
	assert len(clipped) <= 20 + 5  # cap + separador "\n...\n"
	short, trunc2 = mod._clip("corto", 100)
	assert (short, trunc2) == ("corto", False)


def test_enabled_lee_flag(monkeypatch):
	monkeypatch.setattr(cfg, "MEMENTO_REALTIME_TAG_ENABLED", False)
	assert realtime_tag.enabled() is False
	monkeypatch.setattr(cfg, "MEMENTO_REALTIME_TAG_ENABLED", True)
	assert realtime_tag.enabled() is True


def test_timeout_s(monkeypatch):
	monkeypatch.setattr(cfg, "MEMENTO_REALTIME_TAG_TIMEOUT_S", 2.5)
	assert realtime_tag.timeout_s() == 2.5
	monkeypatch.setattr(cfg, "MEMENTO_REALTIME_TAG_TIMEOUT_S", "bad")
	assert realtime_tag.timeout_s() == 3.0


def test_max_chars(monkeypatch):
	monkeypatch.setattr(cfg, "MEMENTO_REALTIME_TAG_MAX_CHARS", 1200)
	assert realtime_tag.max_chars() == 1200
	monkeypatch.setattr(cfg, "MEMENTO_REALTIME_TAG_MAX_CHARS", "bad")
	assert realtime_tag.max_chars() == 1500


def test_maybe_tag_reporta_persistencia(monkeypatch):
	"""Un set_payload fallido no debe devolverse como si se hubiera escrito."""
	_set_enabled(monkeypatch, True)
	_fake_classify(monkeypatch)
	tag = realtime_tag.maybe_tag(_FakeMemory(boom=True), "u1", "hola")
	assert tag["tag_status"] == "ok"
	assert tag["tag_persisted"] is False


def test_tag_pair_preserva_dos_moods(monkeypatch):
	_set_enabled(monkeypatch, True)
	_fake_classify(monkeypatch)
	tag = realtime_tag.tag_pair("hola", "respuesta")
	assert tag["tag_status"] == "ok"
	assert tag["tag_emotion_operator"] == "calm"
	assert tag["tag_emotion_assistant"] == "calm"


# ── wiring del worker (comportamiento, no grep) ────────────────────────────


class _FakeQueue:
	def __init__(self, items):
		self.items = list(items)
		self.statuses = []

	def dequeue_pending(self, limit: int = 10):
		out = self.items[:limit]
		self.items = self.items[limit:]
		return out

	def update_status(self, item_id, status):
		self.statuses.append((item_id, status))


class _FakeWorkerMemory:
	def __init__(self, client):
		self.client = client
		self.recorded = []

	def record_interaction_pair(self, **kwargs):
		self.recorded.append(kwargs)
		return "u1"

	def record_interaction_turn(self, **kwargs):
		self.recorded.append(kwargs)
		return ("u1-op", "u1-agent")


_ITEM = {
	"id": "q1",
	"prompt": "Hola, necesito que revises el daemon porque no arranca bien.",
	"response": "Vale, lo miro ahora mismo y te confirmo en un momento.",
	"role": "assistant",
	"category": "mixed",
	"model": "m",
	"originator": "opencode",
}


def test_worker_gate_off_no_etiqueta(monkeypatch):
	"""Flag OFF: el drenaje no toca set_payload (RULE 4, comportamiento real)."""
	from red_pill.core.queue_worker import drain_memory_queue

	_set_enabled(monkeypatch, False)
	client = _FakeClient()
	mem = _FakeWorkerMemory(client)
	q = _FakeQueue([dict(_ITEM)])
	n = drain_memory_queue(q, mem, limit=10, max_batches=1)
	assert n == 1
	assert mem.recorded and client.calls == []
	assert ("q1", "completed") in q.statuses


def test_worker_gate_off_no_llama_maybe_tag(monkeypatch):
	"""Mutación-resistente: quitar `if _rt_tag.enabled()` haría llamar maybe_tag."""
	from red_pill.core import realtime_tag
	from red_pill.core.queue_worker import drain_memory_queue

	calls = []
	monkeypatch.setattr(realtime_tag, "maybe_tag", lambda *a, **k: calls.append(a) or {"tag_status": "ok"})
	_set_enabled(monkeypatch, False)
	client = _FakeClient()
	mem = _FakeWorkerMemory(client)
	q = _FakeQueue([dict(_ITEM)])
	drain_memory_queue(q, mem, limit=10, max_batches=1)
	assert calls == []


def test_worker_presupuesto_agotado_no_llama(monkeypatch):
	"""Presupuesto de drenaje 0 → no se llama al clasificador (acota N×timeout)."""
	from red_pill.core import realtime_tag
	from red_pill.core.queue_worker import drain_memory_queue

	calls = []
	monkeypatch.setattr(realtime_tag, "maybe_tag", lambda *a, **k: calls.append(a) or {"tag_status": "ok"})
	_set_enabled(monkeypatch, True)
	monkeypatch.setattr(cfg, "MEMENTO_REALTIME_TAG_BUDGET_S", 0.0)
	mem = _FakeWorkerMemory(_FakeClient())
	q = _FakeQueue([dict(_ITEM)])
	drain_memory_queue(q, mem, limit=10, max_batches=1)
	assert calls == []


def test_worker_gate_on_etiqueta(monkeypatch):
	"""Flag ON: se escribe tag_status=ok en el engrama vía classify del router."""
	from red_pill.core.queue_worker import drain_memory_queue

	_set_enabled(monkeypatch, True)
	_fake_classify(monkeypatch)
	client = _FakeClient()
	mem = _FakeWorkerMemory(client)
	q = _FakeQueue([dict(_ITEM)])
	n = drain_memory_queue(q, mem, limit=10, max_batches=1)
	assert n == 1
	# Dos engramas por turno → dos tags: el del Operador y el del agente.
	puntos = [c["points"][0] for c in client.calls]
	assert puntos == ["u1-op", "u1-agent"]
	assert client.calls[0]["payload"]["tag_status"] == "ok"
	assert client.calls[0]["payload"]["tag_emotion"] == "calm"
	assert ("q1", "completed") in q.statuses


def test_worker_clasificador_caido_no_rompe_drenaje(monkeypatch):
	"""Flag ON y router/capability caído: el engrama se escribe igual, tag failed."""
	from red_pill.core.queue_worker import drain_memory_queue

	_set_enabled(monkeypatch, True, timeout=1.0)
	_fake_classify(monkeypatch, error=InferenceError("down", code="unavailable", type="connection_error"))
	client = _FakeClient()
	mem = _FakeWorkerMemory(client)
	q = _FakeQueue([dict(_ITEM)])
	n = drain_memory_queue(q, mem, limit=10, max_batches=1)
	assert n == 1
	assert mem.recorded  # el registro ocurrió
	assert client.calls[0]["payload"]["tag_status"] == "failed"
	assert ("q1", "completed") in q.statuses
