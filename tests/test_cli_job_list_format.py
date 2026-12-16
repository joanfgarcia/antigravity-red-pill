"""`red-pill job list`: columnas alineadas, PROGRESS con aire y fechas de la cola."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch

from red_pill.cli import main
from red_pill.cli_jobs import _format_job_list_table, _format_local_timestamp
from red_pill.cognitive.queue_manager import CognitiveQueueManager


def test_format_local_timestamp_converts_utc_to_local():
	raw = "2026-12-15 02:00:02"
	expected = datetime(2026, 12, 15, 2, 0, 2, tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
	assert _format_local_timestamp(raw) == expected
	assert _format_local_timestamp(raw).endswith(":02")
	assert _format_local_timestamp(None) == "-"
	assert _format_local_timestamp("") == "-"


def _task(**overrides):
	task = {
		"id": "42314f4d-899a-448c-a962-c0c42708a036",
		"source": "dag_job",
		"status": "PROCESSING",
		"priority": 8,
		"attempts": 0,
		"mission_id": "nightly-cycle",
		"progress": {"current": 16, "total": 127, "percent": 13, "stage_label": "distill", "stage_current": 25, "stage_total": 53},
		"created_at": "2026-12-15 02:00:02",
		"updated_at": "2026-12-15 10:55:45",
		"title": "Ciclo nocturno (chronicle → sleep)",
	}
	task.update(overrides)
	return task


def test_job_list_aligns_progress_and_shows_created_updated(monkeypatch):
	monkeypatch.setattr("red_pill.cli_jobs._progress_display", lambda t: t.get("progress") or {})
	tasks = [
		_task(),
		_task(
			id="3279649d-71ae-4f68-b1b6-6baea905cd7d",
			status="BLOCKED",
			priority=3,
			mission_id="mission:cloud-backup",
			progress=None,
			created_at="2026-12-15 02:00:04",
			updated_at="2026-12-15 02:00:04",
			title="Cloud backup completo (Qdrant + Memento)",
		),
	]
	lines = _format_job_list_table(tasks).splitlines()
	assert len(lines) == 3
	header, row1, row2 = lines
	assert "CREATED" in header and "UPDATED" in header
	# La cabecera y las filas empiezan TITLE en la misma columna.
	title_positions = [header.index("TITLE"), row1.index("Ciclo nocturno"), row2.index("Cloud backup")]
	assert len(set(title_positions)) == 1
	# PROGRESS no trunca su contenido y tiene al menos 34 columnas antes de TITLE.
	assert "16/127 (13%) · distill 25/53" in row1
	assert row1.index("Ciclo nocturno") - row1.index("16/127") >= 36
	# Fechas presentes en local (la helper es la fuente).
	assert _format_local_timestamp("2026-12-15 02:00:02") in row1
	assert _format_local_timestamp("2026-12-15 10:55:45") in row1
	assert _format_local_timestamp("2026-12-15 02:00:04") in row2


def test_job_list_progress_grows_column_when_needed(monkeypatch):
	monkeypatch.setattr("red_pill.cli_jobs._progress_display", lambda t: t.get("progress") or {})
	long_progress = {"current": 1234, "total": 5678, "percent": 22, "stage_label": "polaroids", "stage_current": 100, "stage_total": 101}
	lines = _format_job_list_table([_task(progress=long_progress)]).splitlines()
	header, row = lines
	expected = "1234/5678 (22%) · polaroids 100/101"
	assert expected in row
	assert header.index("TITLE") == row.index("Ciclo nocturno")
	assert row.index("Ciclo nocturno") - row.index("1234/5678") >= len(expected) + 2


def test_list_tasks_exposes_created_at(tmp_path):
	queue = CognitiveQueueManager(db_path=str(tmp_path / "bunker_queue.db"))
	job_id = queue.enqueue_task(source="script_job", payload={"title": "x"})
	rows = queue.list_tasks()
	assert len(rows) == 1
	assert rows[0]["id"] == job_id
	assert rows[0]["created_at"]
	assert rows[0]["updated_at"]


@patch("red_pill.cognitive.queue_manager.CognitiveQueueManager")
def test_cli_job_list_prints_new_columns(mock_qm, capsys):
	mock_qm.return_value.list_tasks.return_value = [_task()]
	with patch("sys.argv", ["red-pill", "job", "list"]):
		main()
	out = capsys.readouterr().out
	assert "PROGRESS" in out and "CREATED" in out and "UPDATED" in out
	assert "16/127 (13%) · distill 25/53" in out
