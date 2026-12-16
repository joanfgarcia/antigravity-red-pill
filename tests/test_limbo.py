"""Tests del reporte de limbo (RFC-RAG-001 §3, IC F2).

Herméticos: reloj falso, puntos falsos y un cliente Qdrant de mentira. No tocan
la banca viva ni escriben nada.
"""

from __future__ import annotations

from typing import Any, Dict, List

from red_pill.core import limbo

DAY = 86_400
BASE = 1_700_000_000
CLOCK = {
	"epoch": 100,
	"days": [BASE + i * DAY for i in range(100)],
	"started_epoch": 0,
}
NOW = CLOCK["days"][-1] + 3600


def _payload(days_ago: int, *, score: float = 0.5, recall_count: int = 1, **extra: Any) -> Dict[str, Any]:
	last = CLOCK["days"][-days_ago]
	data: Dict[str, Any] = {
		"created_at": last,
		"last_recalled_at": last,
		"recall_count": recall_count,
		"reinforcement_score": score,
	}
	data.update(extra)
	return data


def test_estados_basicos():
	assert limbo.point_state(_payload(10), "work_memories", CLOCK, NOW)["state"] == "active"
	assert limbo.point_state(_payload(10, score=0.05), "work_memories", CLOCK, NOW)["state"] == "cold"
	assert limbo.point_state(_payload(40, recall_count=0), "work_memories", CLOCK, NOW)["state"] == "purgeable"
	assert limbo.point_state(_payload(10, permastore=True), "work_memories", CLOCK, NOW)["state"] == "immune"
	assert limbo.point_state(_payload(10, immune=True), "work_memories", CLOCK, NOW)["state"] == "immune"
	assert limbo.point_state(_payload(10, lazarus_phase="synthesis_hub"), "work_memories", CLOCK, NOW)["state"] == "structural"


def test_promocion_y_social():
	promoted = limbo.point_state(_payload(10, promoted_at=1.0), "work_memories", CLOCK, NOW)
	assert promoted["state"] == "active" and promoted["reason"] == "promoted"

	old = NOW - int(6 * 365.25 * DAY)
	frozen = limbo.point_state(
		{"created_at": old, "last_recalled_at": old, "recall_count": 2, "promoted_at": 1.0, "reinforcement_score": 0.5},
		"social_memories",
		CLOCK,
		NOW,
	)
	assert frozen["state"] == "immune" and frozen["reason"] == "social_permastore"


def test_unknown_por_fecha_o_reloj():
	no_date = limbo.point_state({"reinforcement_score": 0.5}, "work_memories", CLOCK, NOW)
	assert no_date["state"] == "unknown" and no_date["reason"] == "no_date"

	no_clock = limbo.point_state(_payload(10), "work_memories", None, NOW)
	assert no_clock["state"] == "unknown" and no_clock["reason"] == "no_clock"

	no_score = limbo.point_state({"created_at": CLOCK["days"][-10], "last_recalled_at": CLOCK["days"][-10]}, "work_memories", CLOCK, NOW)
	assert no_score["state"] == "unknown" and no_score["reason"] == "no_score"


def test_summarize_cuenta_y_guarda_el_frio_mas_antiguo():
	points = [
		("a", _payload(10)),
		("b", _payload(20, score=0.03)),
		("c", _payload(70, score=0.01, recall_count=2)),
		("d", _payload(40, recall_count=0)),
		("h", _payload(50, recall_count=0)),
		("e", _payload(10, permastore=True)),
		("f", _payload(10, lazarus_phase="synthesis_hub")),
		("g", {}),
	]
	summary = limbo.summarize(points, "work_memories", CLOCK, NOW, purge_cap=1)
	assert summary["total"] == 8
	assert summary["states"]["active"] == 1
	assert summary["states"]["cold"] == 2
	assert summary["states"]["purgeable"] == 2
	assert summary["states"]["immune"] == 1
	assert summary["states"]["structural"] == 1
	assert summary["states"]["unknown"] == 1
	assert summary["oldest_cold"]["id"] == "c"  # 70 días > 20
	assert summary["unknown_ids"] == ["g"]
	assert summary["near_purge"] == 2
	assert summary["over_cap"] == 1


def test_render_report_sin_reloj_lo_dice():
	report = limbo.build_report({"work_memories": [("a", {})]}, None, NOW, purge_cap=50)
	report["clock_present"] = False
	text = limbo.render_report(report)
	assert "SIN RELOJ" in text
	assert "unknown 1" in text


def test_render_report_resumen():
	report = limbo.build_report(
		{
			"work_memories": [("a", _payload(10)), ("b", _payload(20, score=0.01))],
			"social_memories": [("c", _payload(10))],
		},
		CLOCK,
		NOW,
		purge_cap=50,
	)
	report["clock_present"] = True
	text = limbo.render_report(report)
	assert "LIMBO" in text
	assert "work_memories: 2" in text
	assert "cold más antiguo" in text
	assert "TOTAL: 3" in text


class _Point:
	def __init__(self, pid: str, payload: Dict[str, Any]):
		self.id = pid
		self.payload = payload


class _Client:
	def __init__(self, data: Dict[str, List[tuple[str, Dict[str, Any]]]]):
		self.data = data
		self.writes: List[tuple[str, Dict[str, Any], List[str]]] = []

	def collection_exists(self, name: str) -> bool:
		return name in self.data

	def scroll(self, collection_name: str, limit: int, offset: Any, with_payload: bool, with_vectors: bool):
		return [_Point(pid, payload) for pid, payload in self.data[collection_name]], None

	def set_payload(self, collection_name: str, payload: Dict[str, Any], points: List[str]):
		self.writes.append((collection_name, payload, list(points)))


class _MM:
	def __init__(self, data):
		self.client = _Client(data)


def _fake_clock(monkeypatch):
	monkeypatch.setattr(limbo, "read_active_day_clock", lambda: CLOCK)


def test_scan_lee_y_no_escribe(monkeypatch):
	_fake_clock(monkeypatch)
	mm = _MM({"work_memories": [("a", _payload(10)), ("b", _payload(40, recall_count=0))]})
	report = limbo.scan(mm, collections=["work_memories"], now=NOW)
	assert report["clock_present"] is True
	assert report["collections"]["work_memories"]["total"] == 2
	assert report["collections"]["work_memories"]["states"]["purgeable"] == 1
	assert mm.client.writes == []


def test_backfill_dry_run_no_escribe_y_cuenta(monkeypatch):
	_fake_clock(monkeypatch)
	mm = _MM(
		{
			"work_memories": [
				("a", _payload(10)),
				("b", _payload(10, score=0.05)),
				("c", _payload(40, recall_count=0)),
				("d", {}),
				("e", _payload(10, lazarus_phase="synthesis_hub")),
			]
		}
	)
	result = limbo.backfill(mm, collections=["work_memories"], now=NOW, dry_run=True)
	coll = result["collections"]["work_memories"]
	assert coll["would_update"] == 2  # active + cold
	assert coll["updated"] == 0
	assert coll["skipped_purgeable"] == 1
	assert coll["skipped_unknown"] == 1
	assert coll["skipped_structural"] == 1
	assert mm.client.writes == []


def test_backfill_escribe_por_grupos_y_es_idempotente(monkeypatch):
	_fake_clock(monkeypatch)
	mm = _MM({"work_memories": [("a", _payload(10)), ("b", _payload(10, score=0.05))]})
	result = limbo.backfill(mm, collections=["work_memories"], now=NOW, dry_run=False)
	coll = result["collections"]["work_memories"]
	assert coll["updated"] == 2
	assert len(mm.client.writes) == 2  # active y cold: dos payloads distintos
	writes = {payload["memory_state"]: payload for _, payload, _ in mm.client.writes}
	assert set(writes) == {"active", "cold"}
	assert writes["cold"]["cold_since_source"] == "last_activity"
	assert writes["cold"]["state_updated_at"] == NOW

	# Idempotencia: los mismos puntos, ya con el estado escrito.
	data = {
		"work_memories": [
			(
				"a",
				_payload(
					10,
					memory_state="active",
					revive_on_use=False,
					cold_since=None,
					cold_since_source=None,
					cold_reason=None,
					state_updated_at=NOW,
				),
			),
			(
				"b",
				_payload(
					10,
					score=0.05,
					memory_state="cold",
					revive_on_use=True,
					cold_since=CLOCK["days"][-10],
					cold_since_source="last_activity",
					cold_reason="below_floor",
					state_updated_at=NOW,
				),
			),
		]
	}
	mm2 = _MM(data)
	again = limbo.backfill(mm2, collections=["work_memories"], now=NOW, dry_run=False)
	assert again["collections"]["work_memories"]["unchanged"] == 2
	assert again["collections"]["work_memories"]["would_update"] == 0
	assert mm2.client.writes == []


def test_backfill_omite_purgeable_salvo_que_se_pida(monkeypatch):
	_fake_clock(monkeypatch)
	mm = _MM({"work_memories": [("c", _payload(40, recall_count=0))]})
	skipped = limbo.backfill(mm, collections=["work_memories"], now=NOW, dry_run=True)
	assert skipped["collections"]["work_memories"]["skipped_purgeable"] == 1

	included = limbo.backfill(mm, collections=["work_memories"], now=NOW, dry_run=True, include_purgeable=True)
	assert included["collections"]["work_memories"]["would_update"] == 1
