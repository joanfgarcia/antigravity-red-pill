"""MEM-014: marcar una sesión para no destilarla como conversación natural.

Dos ejes: `session_kind` (dialog/bench/ops/dry-run) e `ingest`
(full/artifacts/skip). El default es dialog/full: una marca olvidada pierde
memoria, así que el silencio no cambia nada.
"""

import json
import sqlite3

from red_pill.chronicle_sources import policy as ingest_policy


def test_default_dialog_full(tmp_path):
	pol = ingest_policy.get_policy("opencode", "ses_x", db_path=tmp_path / "session.db")
	assert (pol.kind, pol.ingest) == ("dialog", "full")
	assert pol.is_default


def test_roundtrip_y_derivacion_por_kind(tmp_path):
	db = tmp_path / "session.db"
	ingest_policy.set_policy("opencode", "ses_x", kind="bench", db_path=db)
	pol = ingest_policy.get_policy("opencode", "ses_x", db_path=db)
	assert (pol.kind, pol.ingest) == ("bench", "artifacts")

	ingest_policy.set_policy("opencode", "ses_x", kind="dialog", db_path=db)
	pol = ingest_policy.get_policy("opencode", "ses_x", db_path=db)
	assert (pol.kind, pol.ingest) == ("dialog", "full")


def test_env_var_red_pill_session_kind(tmp_path, monkeypatch):
	monkeypatch.setenv("RED_PILL_SESSION_KIND", "dry-run")
	pol = ingest_policy.get_policy("pi", "uuid", db_path=tmp_path / "session.db")
	assert (pol.kind, pol.ingest) == ("dry-run", "skip")


def test_skip_deja_fantasma(tmp_path):
	db = tmp_path / "session.db"
	ingest_policy.set_policy("pi", "uuid", kind="dry-run", db_path=db)
	ingest_policy.decide("pi", "uuid", fingerprint="42", db_path=db)
	con = sqlite3.connect(db)
	kind, ingest_, ghost_hash, ghost_at = con.execute(
		"SELECT session_kind, ingest, ghost_hash, ghost_at FROM session_policy WHERE provider='pi' AND session_id='uuid'"
	).fetchone()
	con.close()
	assert (kind, ingest_) == ("dry-run", "skip")
	assert ghost_hash.startswith("sha256:") and ghost_at


def test_artifact_messages_leen_el_informe_y_se_framean(tmp_path):
	report = tmp_path / "table.md"
	report.write_text("| modelo | OR-Bench |\n|---|---|\n| qwen4 | 88 |", encoding="utf-8")
	pol = ingest_policy.Policy("bench", "artifacts", str(report), "A/B abliterado")
	msgs = ingest_policy.artifact_messages(pol, provider="pi", session_id="uuid")
	body = msgs[0]["content"]
	assert "NO es una conversación" in body
	assert "A/B abliterado" in body
	assert "| qwen4 | 88 |" in body
	assert "session_kind" not in json.dumps(msgs)  # el mensaje es texto, no YAML


def test_hint_por_cwd_de_banco(tmp_path):
	"""Sin marca explícita, un cwd de herramienta de banco nace `bench` (MEM-014 §4.3)."""
	db = tmp_path / "session.db"
	con = sqlite3.connect(db)
	con.execute("CREATE TABLE session_registry (provider TEXT, session_id TEXT, worktree TEXT, mission_id TEXT, title TEXT)")
	con.execute(
		"INSERT INTO session_registry VALUES ('pi','uuid-ab','/home/joan/Documents/IA/Aleth_Core/tools/abliterated-ab','mission:x','A/B abliterado')"
	)
	con.execute(
		"INSERT INTO session_registry VALUES ('opencode','ses_normal','/home/joan/Documents/IA/sharing',NULL,NULL)"
	)
	con.commit()
	con.close()
	assert ingest_policy.get_policy("pi", "uuid-ab", db_path=db).kind == "bench"
	assert ingest_policy.get_policy("pi", "uuid-ab", db_path=db).ingest == "artifacts"
	assert ingest_policy.get_policy("opencode", "ses_normal", db_path=db).is_default


def test_artifact_dir_recoge_varias_corridas(tmp_path):
	base = tmp_path / "results"
	for run, row in (("20261213-benign550", "| qwen4 | 91 |"), ("20261213-32k", "| qwen4 | 87 |")):
		(base / run).mkdir(parents=True)
		(base / run / "table.md").write_text(f"| modelo | score |\n|---|---|\n{row}", encoding="utf-8")
	pol = ingest_policy.Policy("bench", "artifacts", str(base), "A/B abliterado")
	body = ingest_policy.artifact_messages(pol, provider="pi", session_id="uuid")[0]["content"]
	assert "## 20261213-benign550" in body and "## 20261213-32k" in body
	assert "| qwen4 | 91 |" in body and "| qwen4 | 87 |" in body


def test_session_id_for_traduce_claves_de_registro():
	# clave de Memento de pi: ruta + ts + uuid
	assert (
		ingest_policy.session_id_for("pi", "pi:--home-joan-Documents-IA-sharing--/2026-12-13T11-13-40-230Z_01a26f1b-c383-702d-91c0-fa8b5756b97b")
		== "01a26f1b-c383-702d-91c0-fa8b5756b97b"
	)
	# opencode: el id lleva guiones bajos y no debe tocarse
	assert ingest_policy.session_id_for("opencode", "opencode:ses_d8c590f8affeomh0hwB2gn2cvC") == "ses_d8c590f8affeomh0hwB2gn2cvC"


def test_resolve_target_last_y_provider(tmp_path):
	db = tmp_path / "session.db"
	con = sqlite3.connect(db)
	con.execute("CREATE TABLE session_registry (provider TEXT, session_id TEXT, updated_at REAL)")
	con.execute("INSERT INTO session_registry VALUES ('pi','uuid-2',2.0)")
	con.execute("INSERT INTO session_registry VALUES ('opencode','ses_2',1.0)")
	con.commit()
	con.close()
	assert ingest_policy.resolve_target("last", db_path=db) == ("pi", "uuid-2")
	assert ingest_policy.resolve_target("ses_2", db_path=db) == ("opencode", "ses_2")
	assert ingest_policy.resolve_target("pi:uuid-x", db_path=db) == ("pi", "uuid-x")
	assert ingest_policy.resolve_target("ses_nueva", provider="opencode", db_path=db) == ("opencode", "ses_nueva")
