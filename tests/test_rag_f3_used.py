"""Tests de F3: exposición vs uso (RFC-RAG-001 §4).

Herméticos salvo `mark_used`, que usa una colección temporal de Qdrant y la
borra al terminar. La invariante clave: usar refuerza, pero **no** toca
`recall_count`/`recall_stamps` (AD-122 no se enmienda en F3).
"""

from __future__ import annotations

import asyncio
import time
import uuid
from types import SimpleNamespace

import pytest
from qdrant_client import models

from red_pill.memory import MemoryManager, retrieval_stats


def test_exposure_increment_es_fraccion_del_incremento():
	mm = MemoryManager.__new__(MemoryManager)
	mm.cfg = SimpleNamespace(REINFORCEMENT_INCREMENT=0.1, RAG_EXPOSURE_WEIGHT=0.1, RAG_USED_SIGNAL_ENABLED=True)
	assert mm.exposure_increment() == pytest.approx(0.01)

	mm.cfg.RAG_USED_SIGNAL_ENABLED = False
	assert mm.exposure_increment() == pytest.approx(0.1)


def test_retrieval_stats_cuenta_dias_no_golpes():
	now = time.mktime(time.strptime("2026-12-07 12:00", "%Y-%m-%d %H:%M"))
	payload = {"retrieved_count": 4, "used_count": 1, "distinct_query_days": 3, "last_query_day": "2026-12-06"}
	stats = retrieval_stats(payload, now=now)
	assert stats["retrieved_count"] == 5
	assert stats["distinct_query_days"] == 4
	assert stats["use_ratio"] == pytest.approx(0.2)
	assert stats["last_query_day"] == "2026-12-07"

	same_day = retrieval_stats({**payload, **stats}, now=now + 3600)
	assert same_day["distinct_query_days"] == 4, "dos consultas el mismo día no cuentan dos"
	assert same_day["retrieved_count"] == 6


@pytest.fixture
def temp_collection():
	mm = MemoryManager()
	name = f"test_f3_{uuid.uuid4().hex[:8]}"
	mm.client.create_collection(name, vectors_config=models.VectorParams(size=4, distance=models.Distance.COSINE))
	try:
		yield mm, name
	finally:
		try:
			mm.client.delete_collection(name)
		except Exception:
			pass


def _point(pid: str, *, associations=None, score=0.5, retrieved=5, used=1):
	return models.PointStruct(
		id=pid,
		vector=[0.0, 0.0, 0.0, 0.0],
		payload={
			"content": "prueba F3",
			"reinforcement_score": score,
			"stability": 1.0,
			"recall_count": 1,
			"recall_stamps": [time.time() - 100],
			"retrieved_count": retrieved,
			"used_count": used,
			"associations": associations or [],
		},
	)


def _payloads(mm, collection, ids):
	return {str(p.id): (p.payload or {}) for p in mm.client.retrieve(collection_name=collection, ids=ids, with_payload=True)}


def test_mark_used_refuerza_sin_tocar_la_escalera(temp_collection, monkeypatch):
	monkeypatch.setattr("red_pill.metabolism.forgetting.active_day_clock", lambda *a, **k: None)
	mm, coll = temp_collection
	a, b = str(uuid.uuid4()), str(uuid.uuid4())
	mm.client.upsert(coll, points=[_point(a, associations=[b]), _point(b)])

	before = _payloads(mm, coll, [a])
	updated = mm.mark_used(coll, [a], operator_confirmed=False)
	assert len(updated) == 1

	payloads = _payloads(mm, coll, [a, b])
	a_payload, b_payload = payloads[a], payloads[b]
	assert a_payload["used_count"] == 2
	assert a_payload["use_ratio"] == pytest.approx(0.4)
	assert a_payload["last_used_at"] >= before[a]["recall_stamps"][0]
	assert a_payload["reinforcement_score"] == pytest.approx(0.6)
	assert a_payload["recall_count"] == 1, "usar no enmienda recall_count"
	assert a_payload["recall_stamps"] == before[a]["recall_stamps"], "usar no enmienda recall_stamps"
	assert b_payload["recall_count"] == 1, "la propagación tampoco toca la escalera"
	assert b_payload["reinforcement_score"] == pytest.approx(0.525), "propagación 0.25×"


def test_mark_used_con_confirmacion_del_operador(temp_collection, monkeypatch):
	monkeypatch.setattr("red_pill.metabolism.forgetting.active_day_clock", lambda *a, **k: None)
	mm, coll = temp_collection
	pid = str(uuid.uuid4())
	mm.client.upsert(coll, points=[_point(pid)])

	mm.mark_used(coll, [pid], operator_confirmed=True)
	payload = _payloads(mm, coll, [pid])[pid]
	assert payload["reinforcement_score"] == pytest.approx(0.65), "1.5× = 0.15"


def test_mark_used_handler_apagado_por_defecto(monkeypatch):
	from red_pill import mcp_server

	monkeypatch.setattr(mcp_server.cfg, "RAG_USED_SIGNAL_ENABLED", False, raising=False)
	result = asyncio.run(mcp_server.handle_mark_used({"ids": ["x"]}))
	assert "signal disabled" in result[0].text


def test_mark_used_ignora_ids_invalidos_sin_perder_los_buenos(temp_collection, monkeypatch):
	"""Un UUID corrupto no puede anular el refuerzo de los demás (medido en Dokimé)."""
	monkeypatch.setattr("red_pill.metabolism.forgetting.active_day_clock", lambda *a, **k: None)
	mm, coll = temp_collection
	pid = str(uuid.uuid4())
	mm.client.upsert(coll, points=[_point(pid)])

	updated = mm.mark_used(coll, [pid, "bd9acf1-8a7a-4f50-85a7-16a795a8992c", "no-es-uuid"], operator_confirmed=False)

	assert len(updated) == 1
	assert _payloads(mm, coll, [pid])[pid]["used_count"] == 2
	assert mm.mark_used(coll, ["basura"]) == []
