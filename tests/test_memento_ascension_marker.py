"""MEM-014 §5 — marcador determinista de procedencia en la ascensión.

El engrama de una sesión `bench`/`ops`/`dry-run` nace con `session_kind` e
`ingest` (y `evidence_type` si es artefacto) para que el recall lo etiquete
(`[BENCH · ARTEFACTO]`) sin depender de que el LLM lo recuerde. Una sesión
`dialog/full` no añade nada: el default no engorda el payload.
"""

from __future__ import annotations

from pathlib import Path

from red_pill.chronicle_sources import policy as ingest_policy
from red_pill.memento.ascension import ascend_by_threshold, ascender
from red_pill.swarm.agents.oracle import render_report

QUALIFIED_PI = "pi:--home-joan-Documents-IA-sharing--/2026-12-13T11-13-40-230Z_01a26f1b-c383-702d-91c0-fa8b5756b97b"
PI_UUID = "01a26f1b-c383-702d-91c0-fa8b5756b97b"


class FakeMemoryManager:
	def __init__(self):
		self.calls: list[dict] = []

	def add_memory(self, **kwargs):
		self.calls.append(kwargs)
		return kwargs.get("point_id") or "generated-id"


class FakeRegistry:
	def __init__(self):
		self.data: dict = {}

	def get(self, source, session_id):
		return self.data.get((source, session_id))

	def upsert(self, source, session_id, entry):
		self.data.setdefault((source, session_id), {}).update(entry)

	def save(self):
		pass


def _note(root: Path, session_id: str, *, title: str = "medicion_ab", significance: float = 0.9) -> Path:
	d = root / "2026-12" / "pi" / "s" / "annotate"
	d.mkdir(parents=True, exist_ok=True)
	f = d / f"001-{title}.md"
	f.write_text(
		f"""---
session_id: {session_id}
source: pi
source_lines: memento/index.md#l1-20
significance: {significance}
emotion: gray
intensity: 0.4
texture: {{"theme": "medicion", "relics": []}}
dual_route: work
title: "{title}"
title_version: "p1:test"
ascended: false
ascended_at: null
ascended_to: null
ascended_point_id: null
---
Se midió el comportamiento del modelo en 550 sondas y se anotó la tabla.
""",
		encoding="utf-8",
	)
	return f


# ── marker_for_session ──


def test_sesion_sin_marca_no_anade_nada(tmp_path):
	assert ingest_policy.marker_for_session("pi", QUALIFIED_PI, db_path=tmp_path / "session.db") == {}


def test_bench_artifacts_marca_el_engrama(tmp_path):
	db = tmp_path / "session.db"
	ingest_policy.set_policy("pi", PI_UUID, kind="bench", db_path=db)
	assert ingest_policy.marker_for_session("pi", QUALIFIED_PI, db_path=db) == {
		"session_kind": "bench",
		"ingest": "artifacts",
		"evidence_type": "test",
	}


def test_ops_artifacts_es_artefacto_no_prueba(tmp_path):
	db = tmp_path / "session.db"
	ingest_policy.set_policy("opencode", "ses_ops", kind="ops", db_path=db)
	assert ingest_policy.marker_for_session("opencode", "opencode:ses_ops", db_path=db) == {
		"session_kind": "ops",
		"ingest": "artifacts",
		"evidence_type": "artifact",
	}


def test_dialog_explicito_es_default(tmp_path):
	db = tmp_path / "session.db"
	ingest_policy.set_policy("opencode", "ses_x", kind="dialog", db_path=db)
	assert ingest_policy.marker_for_session("opencode", "ses_x", db_path=db) == {}


def test_el_env_de_nacimiento_no_contamina_la_ascension(tmp_path, monkeypatch):
	"""`RED_PILL_SESSION_KIND` vale para abrir sesión, no para el proceso del sueño."""
	monkeypatch.setenv("RED_PILL_SESSION_KIND", "bench")
	assert ingest_policy.marker_for_session("opencode", "ses_x", db_path=tmp_path / "session.db") == {}


# ── recall_label ──


def test_recall_label():
	assert ingest_policy.recall_label({}) == ""
	assert ingest_policy.recall_label({"session_kind": "dialog", "ingest": "full"}) == ""
	assert ingest_policy.recall_label({"session_kind": "bench", "ingest": "artifacts"}) == "[BENCH · ARTEFACTO] "
	assert ingest_policy.recall_label({"session_kind": "ops", "ingest": "full"}) == "[OPS] "
	assert ingest_policy.recall_label({"session_kind": "dry-run", "ingest": "skip"}) == "[DRY-RUN] "


# ── ascensión: el marcador viaja al payload ──


def test_ascender_bench_escribe_marcador(tmp_path):
	root = tmp_path / "memento"
	db = tmp_path / "session.db"
	ingest_policy.set_policy("pi", PI_UUID, kind="bench", db_path=db)
	note = _note(root, QUALIFIED_PI)
	mm = FakeMemoryManager()

	result = ascender(root, FakeRegistry(), note, memory_manager=mm, policy_db=db)

	assert result["ascended"] is True
	metadata = mm.calls[0]["metadata"]
	assert metadata["session_kind"] == "bench"
	assert metadata["ingest"] == "artifacts"
	assert metadata["evidence_type"] == "test"


def test_ascender_dialog_no_escribe_marcador(tmp_path):
	root = tmp_path / "memento"
	note = _note(root, "pi:--home--/2026-12-13T10-00-00-000Z_aaaa")
	mm = FakeMemoryManager()

	result = ascender(root, FakeRegistry(), note, memory_manager=mm, policy_db=tmp_path / "session.db")

	assert result["ascended"] is True
	metadata = mm.calls[0]["metadata"]
	assert "session_kind" not in metadata and "ingest" not in metadata


def test_ascend_by_threshold_propaga_la_marca(tmp_path):
	"""El lote del sueño (ascenso estático) también marca cada engrama."""
	root = tmp_path / "memento"
	db = tmp_path / "session.db"
	ingest_policy.set_policy("pi", PI_UUID, kind="bench", db_path=db)
	_note(root, QUALIFIED_PI)
	_note(root, "pi:--home--/2026-12-13T10-00-00-000Z_bbbb", title="dialogo", significance=0.8)
	mm = FakeMemoryManager()

	stats = ascend_by_threshold(root, FakeRegistry(), min_significance=0.5, memory_manager=mm, policy_db=db)

	assert stats["ascendidos"] == 2
	marked = [c["metadata"] for c in mm.calls if c["metadata"].get("session_kind")]
	assert len(marked) == 1
	assert marked[0]["session_kind"] == "bench"
	assert marked[0]["evidence_type"] == "test"


# ── dossier de recall: la etiqueta se ve ──


def test_render_report_etiqueta_el_engrama_de_bench():
	result = {
		"mode": "raw",
		"query": "¿cómo se midió el abliterado?",
		"hits": [
			{
				"collection": "work_memories",
				"rank": 1,
				"score": 0.81,
				"point_id": "abcdef123456",
				"title": "medicion_ab",
				"content": "Se midió el comportamiento en 550 sondas.",
				"session_kind": "bench",
				"ingest": "artifacts",
			},
			{
				"collection": "work_memories",
				"rank": 2,
				"score": 0.6,
				"point_id": "999999999999",
				"title": "refactor",
				"content": "Se refactorizó el endpoint.",
			},
		],
	}
	report = render_report(result)
	lines = report.splitlines()
	bench_line = next(line for line in lines if "medicion_ab" in line)
	dialog_line = next(line for line in lines if "refactor" in line)
	assert bench_line.startswith("- [BENCH · ARTEFACTO] ")
	assert "[BENCH" not in dialog_line
