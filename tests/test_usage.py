"""Tests del panel de uso (RFC-RAG-001 §4, F3).

Herméticos: puntos falsos y reloj falso. El barrido real se prueba con una
colección temporal de Qdrant que se borra al terminar.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict

import pytest
from qdrant_client import models

from red_pill.core import usage
from red_pill.memory import MemoryManager

DAY = 86_400
BASE = 1_700_000_000
CLOCK = {
	"epoch": 100,
	"days": [BASE + i * DAY for i in range(100)],
	"started_epoch": 0,
}
NOW = CLOCK["days"][-1] + 3600


def _payload(**extra: Any) -> Dict[str, Any]:
	data: Dict[str, Any] = {
		"created_at": CLOCK["days"][-2],
		"last_recalled_at": CLOCK["days"][-1],
		"recall_count": 2,
		"reinforcement_score": 0.5,
		"content": "memoria de prueba",
	}
	data.update(extra)
	return data


def test_point_usage_calcula_ratio_y_deriva():
	row = usage.point_usage(
		"a",
		{"retrieved_count": 4, "used_count": 1, "use_ratio": 0.25, "distinct_query_days": 3, "reinforcement_score": 0.4},
	)
	assert row["ratio"] == pytest.approx(0.25)
	assert row["days"] == 3
	assert row["drift"] is False

	drifted = usage.point_usage("b", {"retrieved_count": 4, "used_count": 1, "use_ratio": 0.9})
	assert drifted["drift"] is True

	empty = usage.point_usage("c", {})
	assert empty["ratio"] == 0.0
	assert empty["retrieved"] == 0

	corrupt = usage.point_usage("d", {"retrieved_count": "n/a", "used_count": None, "distinct_query_days": "?"})
	assert corrupt["retrieved"] == 0
	assert corrupt["used"] == 0
	assert corrupt["days"] == 0


def test_summarize_separa_exposicion_uso_y_riesgo():
	points = [
		(
			"used",
			_payload(retrieved_count=3, used_count=2, reinforcement_score=0.5, content="memoria útil"),
		),
		(
			"popular",
			_payload(retrieved_count=20, used_count=0, reinforcement_score=0.7, content="memoria ubicua"),
		),
		(
			"risk",
			_payload(
				retrieved_count=2,
				used_count=1,
				reinforcement_score=0.11,
				content="usada una vez",
			),
		),
		("hub", {"lazarus_phase": "synthesis_hub", "retrieved_count": 99, "used_count": 1}),
	]
	summary = usage.summarize(
		points,
		"work_memories",
		CLOCK,
		now=NOW,
		total=10,
		hubs=1,
		min_exposure=5,
		high_exposure=20,
	)
	metrics = summary["metrics"]

	assert summary["total"] == 10
	assert metrics["engrams"] == 9
	assert metrics["hubs"] == 1
	assert metrics["exposed"] == 4, "el hub también se mide, con desglose"
	assert metrics["used"] == 3
	assert metrics["hub_exposed"] == 1
	assert metrics["hub_used"] == 1
	assert metrics["never_exposed"] == 6
	assert metrics["persistent_unused"] == 1
	assert metrics["unused_high"] == 1
	assert metrics["used_cold"] == 1, "el usado con score 0.11 sigue frío"
	assert metrics["exposure_events"] == 124
	assert metrics["use_events"] == 4
	assert metrics["global_use_ratio"] == pytest.approx(0.0323)
	assert summary["top_popular_useless"][0]["id"] == "popular"
	assert summary["at_risk"][0]["id"] == "risk"
	assert summary["top_used"][0]["id"] == "used"


def test_diff_detecta_nuevos_expuestos_usados_y_cluster_limpiado():
	prev = usage.build_report(
		{"work_memories": [("a", _payload(retrieved_count=5, used_count=0)), ("b", _payload(retrieved_count=2, used_count=0))]},
		CLOCK,
		now=NOW,
		counts={"work_memories": {"total": 3}},
	)
	cur = usage.build_report(
		{
			"work_memories": [
				("a", _payload(retrieved_count=6, used_count=1)),
				("b", _payload(retrieved_count=2, used_count=0)),
				("c", _payload(retrieved_count=1, used_count=0)),
			]
		},
		CLOCK,
		now=NOW + 3600,
		counts={"work_memories": {"total": 3}},
	)

	diff = usage.diff_reports(usage.snapshot(prev), usage.snapshot(cur))
	assert diff["exposure_delta"] == 2
	assert diff["use_delta"] == 1
	assert diff["new_exposed"] == 1
	assert diff["new_used"] == 1
	assert diff["became_popular_useless"] == 0
	assert diff["cleared_popular_useless"] == 1
	assert diff["cleared_ids"] == ["work_memories:a"]


def test_snapshot_roundtrip(tmp_path):
	report = usage.build_report(
		{"work_memories": [("a", _payload(retrieved_count=4, used_count=1))]},
		CLOCK,
		now=NOW,
		counts={"work_memories": {"total": 1}},
	)
	path = usage.save_snapshot(report, path=tmp_path / "usage.json.gz")
	loaded = usage.load_snapshot(path)
	assert loaded["entries"]["work_memories:a"]["r"] == 4
	assert loaded["entries"]["work_memories:a"]["u"] == 1
	assert loaded["totals"]["exposed"] == 1


def test_render_report_muestra_clusters_y_brecha():
	report = usage.build_report(
		{
			"work_memories": [
				("used", _payload(retrieved_count=3, used_count=2, reinforcement_score=0.6)),
				("popular", _payload(retrieved_count=20, used_count=0, reinforcement_score=0.7)),
				("risk", _payload(retrieved_count=2, used_count=1, reinforcement_score=0.11)),
			]
		},
		CLOCK,
		now=NOW,
		counts={"work_memories": {"total": 3}},
	)
	text = usage.render_report(report)
	assert "USO" in text
	assert "popular-inútil" in text
	assert "usados en frío" in text
	assert "brecha" in text
	assert "barrido: filtrado" in text


@pytest.fixture
def temp_collection():
	mm = MemoryManager()
	name = f"test_usage_{uuid.uuid4().hex[:8]}"
	mm.client.create_collection(name, vectors_config=models.VectorParams(size=4, distance=models.Distance.COSINE))
	try:
		yield mm, name
	finally:
		try:
			mm.client.delete_collection(name)
		except Exception:
			pass


def test_scan_filtra_puntos_sin_exposicion_y_cuenta_el_total(temp_collection):
	mm, name = temp_collection
	a, b, c, h = (str(uuid.uuid4()) for _ in range(4))
	mm.client.upsert(
		collection_name=name,
		points=[
			models.PointStruct(id=a, vector=[1, 0, 0, 0], payload=_payload(retrieved_count=5, used_count=0)),
			models.PointStruct(id=b, vector=[0, 1, 0, 0], payload=_payload(retrieved_count=2, used_count=1)),
			models.PointStruct(id=c, vector=[0, 0, 1, 0], payload=_payload(content="nunca recuperada")),
			models.PointStruct(
				id=h,
				vector=[0, 0, 0, 1],
				payload=_payload(retrieved_count=1, used_count=1, lazarus_phase="synthesis_hub"),
			),
		],
	)

	report = usage.scan(mm, collections=[name], clock=CLOCK, now=NOW, min_exposure=2)
	metrics = report["totals"]
	assert report["collections"][name]["total"] == 4
	assert metrics["engrams"] == 3
	assert metrics["hubs"] == 1
	assert metrics["exposed"] == 3, "el punto sin contadores no se recorre"
	assert metrics["used"] == 2
	assert metrics["hub_exposed"] == 1
	assert metrics["hub_used"] == 1
	assert metrics["never_exposed"] == 1
	assert metrics["persistent_unused"] == 1
	assert metrics["exposure_events"] == 8
