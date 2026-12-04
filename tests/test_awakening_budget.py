"""AWAKEN-002 — tope diario de despertares y Derecho al Silencio.

Ejercita `_process_awakening` con el `get_connection` REAL sobre un events.db
temporal (así la migración de `execution_ledger.counted` corre de verdad):
- el silencio se clasifica por la frase canónica AL FINAL de la respuesta (con
  narración previa pegada por el bridge) o AL PRINCIPIO de una respuesta corta;
  un informe que solo la cita a mitad no es silencio;
- AWAKENING_SILENCE_COUNTS=True restaura el cómputo antiguo;
- los silencios no bloquean el siguiente despertar productivo;
- la frontera del día es la hora local;
- un error deja counted=1.
"""

from __future__ import annotations

import datetime
import json
import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import red_pill.core.agent_worker as aw
from red_pill.core.agent_worker import MAX_AWAKENINGS_PER_DAY, IDEWorker, is_silence_response

CANONICAL_SILENCE = "Ejercicio consciente del Derecho al Silencio. Estado del Búnker: calma."
REPORT = "Revisé el planner y dejé dos notas. " * 20
# Narración intermedia que el bridge de opencode pega (con "".join) delante del
# bloque final con la frase — la forma de 18 silencios reales que la regla
# "empieza por la frase" dejaba escapar a Telegram.
NARRATION = (
	"Reviso el inbox de minions: nada urgente. Los jobs frustrados son los mismos de "
	"la última vuelta, sin delta. No hay nada que proponer al planner, así que lo "
	"registro en el log del despertar y ejerzo silencio."
)
# Nota de estado breve tras la frase (~300 caracteres en total): forma de los
# 3 silencios reales de 247-369 caracteres.
STATUS_NOTE = (
	" Sin delta respecto a la vuelta anterior: `jobs_frustrated` sigue en los mismos "
	"valores, el inbox no trae nada nuevo y el log del despertar queda registrado en "
	"el desk. Nada que escalar al operador; vuelvo a mirar en la próxima ventana."
)


def _seed_events_db(db_path: Path) -> None:
	conn = sqlite3.connect(str(db_path))
	conn.executescript(
		"""
		CREATE TABLE inbox (id INTEGER PRIMARY KEY AUTOINCREMENT, message_id TEXT UNIQUE,
			channel TEXT NOT NULL, channel_user_id TEXT NOT NULL, cascade_id TEXT,
			payload TEXT NOT NULL, status TEXT DEFAULT 'PENDING', retries INTEGER DEFAULT 0,
			created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
		CREATE TABLE outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT,
			channel_user_id TEXT, cascade_id TEXT, payload TEXT);
		CREATE TABLE telegram_sessions (channel_user_id TEXT PRIMARY KEY, cascade_id TEXT,
			cascade_type TEXT, model TEXT, backend TEXT, accumulated_len INTEGER);
		CREATE TABLE dead_letters (id INTEGER PRIMARY KEY AUTOINCREMENT, original_table TEXT NOT NULL,
			original_id INTEGER NOT NULL, channel TEXT NOT NULL, channel_user_id TEXT NOT NULL,
			payload TEXT NOT NULL, error_reason TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
		INSERT INTO telegram_sessions (channel_user_id, cascade_id, cascade_type) VALUES ('op', 'c1', 'local_session');
		"""
	)
	conn.commit()
	conn.close()


class _Bridge:
	def __init__(
		self,
		response="",
		ok=True,
		error="boom",
		exc=None,
		*,
		failure_class=None,
		consumed=None,
		tokens_in=None,
		tokens_out=None,
	):
		self.response, self.ok, self.error, self.exc = response, ok, error, exc
		self.failure_class, self.consumed = failure_class, consumed
		self.tokens_in, self.tokens_out = tokens_in, tokens_out
		self.calls = 0
		self.last_prompt = None
		self.last_timeout = None

	def prompt(self, text, timeout=None, **kw):
		self.calls += 1
		self.last_prompt = text
		self.last_timeout = timeout
		if self.exc is not None:
			raise self.exc
		return SimpleNamespace(
			ok=self.ok,
			response=self.response,
			error=self.error,
			model="m",
			conversation_id="conv",
			failure_class=self.failure_class,
			consumed=self.consumed,
			tokens_in=self.tokens_in,
			tokens_out=self.tokens_out,
		)


@pytest.fixture
def events_db(tmp_path, monkeypatch):
	db_path = tmp_path / "events.db"
	_seed_events_db(db_path)
	monkeypatch.setattr(aw, "DB_PATH", db_path)
	return db_path


@pytest.fixture
def awaken(events_db, monkeypatch):
	"""Ejecuta un despertar con la respuesta dada y devuelve (fila del ledger, outbox, bridge)."""
	monkeypatch.setattr(aw, "_awakening_channel_directive", lambda operator=None: "CANAL")

	def _run(response="", ok=True, exc=None, failure_class=None, consumed=None, tokens_in=None, tokens_out=None):
		worker = IDEWorker.__new__(IDEWorker)
		worker._touch_lease = lambda: None
		worker._bridge_awakening = _Bridge(
			response=response,
			ok=ok,
			exc=exc,
			failure_class=failure_class,
			consumed=consumed,
			tokens_in=tokens_in,
			tokens_out=tokens_out,
		)
		conn = aw.get_connection()
		conn.execute("INSERT INTO inbox (channel, channel_user_id, payload) VALUES ('system', 'autonomous_awakening', '{}')")
		msg_id = conn.execute("SELECT max(id) FROM inbox").fetchone()[0]
		conn.commit()
		worker._process_awakening("despierta", [msg_id], conn.cursor(), conn)
		conn.commit()
		ledger = conn.execute(
			"SELECT status, counted, failure_class, failure_detail, consumed, tokens_in, tokens_out, "
			"message_id, deadline_at FROM execution_ledger ORDER BY id DESC LIMIT 1"
		).fetchone()
		outbox = [json.loads(r["payload"])["text"] for r in conn.execute("SELECT payload FROM outbox")]
		inbox = conn.execute("SELECT status, retries FROM inbox WHERE id = ?", (msg_id,)).fetchone()
		conn.close()
		return SimpleNamespace(
			ledger=ledger,
			outbox=outbox,
			inbox=inbox,
			bridge=worker._bridge_awakening,
			msg_id=msg_id,
		)

	return _run


def _set_silence_counts(monkeypatch, value: bool):
	monkeypatch.setenv("AWAKENING_SILENCE_COUNTS", "true" if value else "false")
	aw.cfg.get_config.cache_clear()


def _fill_ledger(db_path: Path, n: int, *, counted: int, started_at: str | None = None) -> None:
	conn = aw.get_connection()
	for _ in range(n):
		if started_at:
			conn.execute(
				"INSERT INTO execution_ledger (exec_type, status, counted, started_at) VALUES ('awakening', 'completed', ?, ?)",
				(counted, started_at),
			)
		else:
			conn.execute("INSERT INTO execution_ledger (exec_type, status, counted) VALUES ('awakening', 'completed', ?)", (counted,))
	conn.commit()
	conn.close()


# ── Clasificación del silencio ───────────────────────────────────────────────


@pytest.mark.parametrize(
	"text",
	[
		CANONICAL_SILENCE,
		f"  {CANONICAL_SILENCE}\n",
		f"**{CANONICAL_SILENCE}**",
		f"'{CANONICAL_SILENCE}'",
		"Ejercicio consciente del Derecho al Silencio.",
		"Ejercicio consciente del Derecho al Silencio. Estado del Bünker: calma.",
		f"{NARRATION}{CANONICAL_SILENCE}",  # narración + frase, pegadas por el bridge
		f"{NARRATION}\n\n**{CANONICAL_SILENCE}**\n",
		f"{REPORT}\nCierro con: {CANONICAL_SILENCE}",  # la respuesta TERMINA con la frase
		f"{CANONICAL_SILENCE}{STATUS_NOTE}",  # frase + nota breve
	],
)
def test_canonical_silence_is_silence(text):
	assert is_silence_response(text)


def test_status_note_fixture_is_in_the_measured_range():
	"""La nota breve de la vía (b) cae en el rango real (247-369 car.)."""
	assert 250 <= len(f"{CANONICAL_SILENCE}{STATUS_NOTE}") < aw.SILENCE_MAX_CHARS


def test_silence_survives_decomposed_unicode():
	"""NFD (ú = u + acento combinante) no rompe la cola "Estado del Búnker"."""
	import unicodedata

	assert is_silence_response(unicodedata.normalize("NFD", f"{NARRATION}{CANONICAL_SILENCE}"))


@pytest.mark.parametrize(
	"text",
	[
		f"Hoy no ejercí el «{CANONICAL_SILENCE}»: arreglé el janitor. {REPORT}",  # la cita a mitad
		f"{REPORT} Ayer cerré con '{CANONICAL_SILENCE}', hoy no. {REPORT}",
		f"{CANONICAL_SILENCE} {REPORT}",  # empieza con ella pero es un informe largo
		f"{CANONICAL_SILENCE}{STATUS_NOTE}{STATUS_NOTE}",  # frase + nota que ya es informe
		f"{REPORT}Mañana sigo con el janitor.",  # informe que termina con otra frase
		"",
		"Nada que reportar.",
	],
)
def test_report_quoting_the_phrase_is_not_silence(text):
	assert not is_silence_response(text)


def test_long_report_quoting_silence_is_delivered_and_counted(awaken):
	"""Regresión MEDIA: un despertar productivo que cita la frase a mitad de texto
	no queda counted=0 ni se pierde por el camino a Telegram."""
	run = awaken(response=f"Hoy no toca el «{CANONICAL_SILENCE}»: {REPORT}")
	assert run.ledger["counted"] == 1
	assert len(run.outbox) == 1 and REPORT.strip() in run.outbox[0]


def test_narrated_silence_not_counted_nor_delivered(awaken):
	"""Regresión ALTA: narración + frase final (lo que entrega el bridge de opencode)
	es silencio — ni va a Telegram ni consume el tope diario."""
	run = awaken(response=f"{NARRATION}{CANONICAL_SILENCE}")
	assert run.ledger["counted"] == 0
	assert run.outbox == []


def test_silence_not_counted_nor_delivered(awaken):
	run = awaken(response=CANONICAL_SILENCE)
	assert run.ledger["status"] == "completed" and run.ledger["counted"] == 0
	assert run.outbox == []
	assert run.inbox["status"] == "PROCESSED"


def test_silence_counts_flag_restores_old_accounting(awaken, monkeypatch):
	_set_silence_counts(monkeypatch, True)
	run = awaken(response=CANONICAL_SILENCE)
	assert run.ledger["counted"] == 1, "AWAKENING_SILENCE_COUNTS=True: el silencio consume tope"
	assert run.outbox == [], "aun contando, el silencio no va a Telegram"


def test_eight_silences_do_not_block_next_productive_awakening(awaken):
	for _ in range(MAX_AWAKENINGS_PER_DAY):
		assert awaken(response=CANONICAL_SILENCE).ledger["counted"] == 0
	run = awaken(response=REPORT)
	assert run.bridge.calls == 1, "el tope no debe descartar el despertar productivo"
	assert run.ledger["counted"] == 1 and len(run.outbox) == 1


def test_budget_exhausted_by_productive_awakenings(awaken, events_db):
	_fill_ledger(events_db, MAX_AWAKENINGS_PER_DAY, counted=1)
	run = awaken(response=REPORT)
	assert run.bridge.calls == 0
	assert run.inbox["status"] == "PROCESSED"


def test_error_leaves_counted(awaken):
	"""Un error consumió recursos: cuenta contra el tope (counted=1)."""
	run = awaken(ok=False)
	assert run.ledger["status"] == "error" and run.ledger["counted"] == 1
	assert run.outbox == []


# ── Frontera del día en hora local ───────────────────────────────────────────


@pytest.fixture
def local_tz():
	"""Fija TZ del proceso (SQLite 'localtime' usa la libc) y la restaura."""
	previous = os.environ.get("TZ")

	def _set(name: str) -> None:
		os.environ["TZ"] = name
		time.tzset()

	yield _set
	if previous is None:
		os.environ.pop("TZ", None)
	else:
		os.environ["TZ"] = previous
	time.tzset()


def test_daily_cap_resets_at_local_midnight(awaken, events_db, local_tz):
	"""El tope se reinicia a medianoche LOCAL, no UTC. Se elige una zona en la
	que la fecha local difiere de la UTC ahora mismo y se sitúan 8 despertares
	en el hueco entre ambas medianoches."""
	now_utc = datetime.datetime.now(datetime.timezone.utc)
	today_utc = now_utc.date()
	if now_utc.hour >= 10:
		# UTC+14: ya es "mañana" en local. Las 09:00 UTC de hoy son ayer en local
		# → no cuentan (con fecha UTC sí habrían agotado el tope).
		local_tz("Etc/GMT-14")
		started_at = f"{today_utc} 09:00:00"
		expect_exhausted = False
	else:
		# UTC-12: aún es "ayer" en local. Las 23:00 UTC de ayer son hoy en local
		# → cuentan (con fecha UTC no habrían contado).
		local_tz("Etc/GMT+12")
		started_at = f"{today_utc - datetime.timedelta(days=1)} 23:00:00"
		expect_exhausted = True

	_fill_ledger(events_db, MAX_AWAKENINGS_PER_DAY, counted=1, started_at=started_at)
	run = awaken(response=REPORT)
	assert (run.bridge.calls == 0) is expect_exhausted


# ── Migración de `counted` sobre un esquema antiguo ──────────────────────────

_OLD_LEDGER = (
	"CREATE TABLE execution_ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, exec_type TEXT NOT NULL, "
	"conversation_id TEXT, started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, duration_s REAL, "
	"response_len INTEGER DEFAULT 0, status TEXT DEFAULT 'started')"
)


def _old_schema_db(db_path: Path, rows: int = 0) -> None:
	"""events.db con el ledger previo a AWAKEN-002, en WAL como lo crea neon-link."""
	_seed_events_db(db_path)
	conn = sqlite3.connect(str(db_path))
	conn.execute("PRAGMA journal_mode=WAL")
	conn.execute(_OLD_LEDGER)
	for _ in range(rows):
		conn.execute("INSERT INTO execution_ledger (exec_type, status) VALUES ('awakening', 'completed')")
	conn.commit()
	conn.close()


def test_migration_adds_counted_to_old_schema(tmp_path, monkeypatch, awaken):
	"""El ALTER TABLE real (los fixtures antiguos precreaban la columna): las
	filas previas quedan counted=1 y siguen contando contra el tope."""
	db_path = tmp_path / "old.db"
	_old_schema_db(db_path, rows=MAX_AWAKENINGS_PER_DAY)
	monkeypatch.setattr(aw, "DB_PATH", db_path)

	conn = aw.get_connection()
	cols = {row[1] for row in conn.execute("PRAGMA table_info(execution_ledger)")}
	counted = {row[0] for row in conn.execute("SELECT counted FROM execution_ledger")}
	conn.close()
	assert "counted" in cols
	assert counted == {1}
	assert awaken(response=REPORT).bridge.calls == 0, "las filas migradas agotan el tope"


def test_concurrent_migration_does_not_fail(tmp_path, monkeypatch):
	"""Hallazgo BAJA: varios get_connection a la vez sobre un esquema antiguo
	competían por el ALTER y uno moría con `duplicate column name: counted`."""
	import threading

	errors: list = []
	for attempt in range(10):
		db_path = tmp_path / f"race_{attempt}.db"
		_old_schema_db(db_path)
		monkeypatch.setattr(aw, "DB_PATH", db_path)
		barrier = threading.Barrier(4)

		def _open():
			barrier.wait()
			try:
				aw.get_connection().close()
			except Exception as e:  # noqa: BLE001 — el test recoge cualquier fallo
				errors.append(e)

		threads = [threading.Thread(target=_open) for _ in range(4)]
		for t in threads:
			t.start()
		for t in threads:
			t.join()
	assert errors == []


# ── Check + insert del tope, atómicos ────────────────────────────────────────


class _ProbeCursor:
	"""Cursor real que, justo tras contar el tope, intenta escribir desde otra
	conexión (otro worker): debe encontrarse el lock de escritura tomado."""

	def __init__(self, cursor, db_path):
		self._cursor = cursor
		self._db_path = db_path
		self.probe = None

	def execute(self, sql, *args):
		result = self._cursor.execute(sql, *args)
		if "COUNT(DISTINCT" in sql and "FROM execution_ledger" in sql:
			other = sqlite3.connect(str(self._db_path), timeout=0)
			try:
				other.execute("BEGIN IMMEDIATE")
				self.probe = "acquired"
				other.rollback()
			except sqlite3.OperationalError as e:
				self.probe = str(e)
			finally:
				other.close()
		return result

	def __getattr__(self, name):
		return getattr(self._cursor, name)


def test_budget_check_and_insert_are_atomic(events_db, monkeypatch):
	monkeypatch.setattr(aw, "_awakening_channel_directive", lambda operator=None: "CANAL")
	worker = IDEWorker.__new__(IDEWorker)
	worker._touch_lease = lambda: None
	worker._bridge_awakening = _Bridge(response=REPORT)
	conn = aw.get_connection()
	conn.execute("INSERT INTO inbox (channel, channel_user_id, payload) VALUES ('system', 'autonomous_awakening', '{}')")
	conn.commit()
	cursor = _ProbeCursor(conn.cursor(), events_db)
	worker._process_awakening("despierta", [1], cursor, conn)
	conn.commit()
	conn.close()
	assert cursor.probe == "database is locked", "otro proceso no puede colarse entre el recuento y el INSERT"


# ── Reintentos acotados de un despertar fallido ──────────────────────────────


def _retry_same_awakening(events_db, monkeypatch, bridge, attempts: int):
	"""Reprocesa el MISMO mensaje de despertar `attempts` veces (un pulse por minuto)."""
	monkeypatch.setattr(aw, "_awakening_channel_directive", lambda operator=None: "CANAL")
	worker = IDEWorker.__new__(IDEWorker)
	worker._touch_lease = lambda: None
	worker._bridge_awakening = bridge
	conn = aw.get_connection()
	conn.execute("INSERT INTO inbox (channel, channel_user_id, payload) VALUES ('system', 'autonomous_awakening', '{}')")
	conn.commit()
	for _ in range(attempts):
		worker._process_awakening("despierta", [1], conn.cursor(), conn, channel_user_id="autonomous_awakening")
		conn.commit()
	state = SimpleNamespace(
		inbox=conn.execute("SELECT status, retries FROM inbox WHERE id = 1").fetchone(),
		ledger=conn.execute("SELECT status, counted FROM execution_ledger").fetchall(),
		dead=conn.execute("SELECT channel, channel_user_id, error_reason FROM dead_letters").fetchall(),
		outbox=conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0],
	)
	conn.close()
	return state


def test_first_failure_stays_pending_for_retry(events_db, monkeypatch):
	first = _retry_same_awakening(events_db, monkeypatch, _Bridge(ok=False, error="spawn failed"), attempts=1)
	assert first.inbox["status"] == "PENDING" and first.inbox["retries"] == 1


def test_transient_failures_capped_at_three_attempts(events_db, monkeypatch):
	"""Hallazgo BAJA: un despertar fallido quedaba PENDING sin límite y cada
	intento contaba: una caída del puente quemaba los 8 cupos en ~8 minutos."""
	state = _retry_same_awakening(events_db, monkeypatch, _Bridge(ok=False, error="spawn failed"), attempts=3)
	assert state.inbox["status"] == "DEAD"
	assert [tuple(r) for r in state.ledger] == [("error", 1)] * 3, "cada intento fallido consumió recursos"
	assert [tuple(r)[:2] for r in state.dead] == [("system", "autonomous_awakening")]
	assert state.outbox == 0, "el canal system no avisa por Telegram"


def test_timeout_gets_a_single_retry(events_db, monkeypatch):
	bridge = _Bridge(exc=RuntimeError("opencode timed out after 600s"))
	state = _retry_same_awakening(events_db, monkeypatch, bridge, attempts=2)
	assert state.inbox["status"] == "DEAD"
	assert len(state.ledger) == 2


def test_dead_awakening_stops_consuming_budget(events_db, monkeypatch):
	"""Tras morir, los pulses siguientes no lo reintentan (ni consumen tope):
	process_inbox solo recoge PENDING."""
	state = _retry_same_awakening(events_db, monkeypatch, _Bridge(ok=False, error="spawn failed"), attempts=3)
	assert state.inbox["status"] == "DEAD"
	conn = aw.get_connection()
	pending = conn.execute("SELECT COUNT(*) FROM inbox WHERE status = 'PENDING'").fetchone()[0]
	conn.close()
	assert pending == 0


def test_missing_bridge_is_capped_too(events_db, monkeypatch):
	state = _retry_same_awakening(events_db, monkeypatch, None, attempts=3)
	assert state.inbox["status"] == "DEAD"
	assert state.dead and state.dead[0]["error_reason"] == "no bridge available"


# ── Prompt del despertar: agnóstico y coherente ──────────────────────────────


def test_awakening_prompt_is_provider_agnostic(events_db, monkeypatch):
	"""El prompt nombraba herramientas de Antigravity y se contradecía: exigía
	`git worktree add` y a la vez prohibía `run_command`."""
	monkeypatch.setattr(aw, "_awakening_channel_directive", lambda operator=None: "CANAL")
	prompts: list = []

	class _Capture(_Bridge):
		def prompt(self, text, timeout=None, **kw):
			prompts.append(text)
			return super().prompt(text, timeout=timeout, **kw)

	worker = IDEWorker.__new__(IDEWorker)
	worker._touch_lease = lambda: None
	worker._bridge_awakening = _Capture(response=REPORT)
	conn = aw.get_connection()
	conn.execute("INSERT INTO inbox (channel, channel_user_id, payload) VALUES ('system', 'autonomous_awakening', '{}')")
	conn.commit()
	worker._process_awakening("despierta", [1], conn.cursor(), conn)
	conn.close()

	(prompt,) = prompts
	assert "`sovereign_handshake`" in prompt and "is_new_session=true" in prompt
	assert "git worktree add" in prompt and "non-interactive shell commands" in prompt
	assert "run them from the worktree root" in prompt
	for stale in ("run_command", "write_to_file", "replace_file_content", "mcp_RedPill-Kernel_"):
		assert stale not in prompt


# ── AWAKEN-003: presupuesto por consumo real ────────────────────────────────


def test_timeout_with_consumption_counts(awaken):
	run = awaken(ok=False, failure_class="generation_timeout", consumed=True, tokens_in=900, tokens_out=40)
	assert run.ledger["status"] == "error"
	assert run.ledger["failure_class"] == "generation_timeout"
	assert run.ledger["consumed"] == 1 and run.ledger["counted"] == 1
	assert run.ledger["tokens_in"] == 900


def test_quota_without_consumption_does_not_count(awaken):
	run = awaken(ok=False, failure_class="auth_quota", consumed=False)
	assert run.ledger["status"] == "error"
	assert run.ledger["failure_class"] == "auth_quota"
	assert run.ledger["consumed"] == 0 and run.ledger["counted"] == 0, "sin sesión/tokens no consume tope"


def test_spawn_error_does_not_count(awaken):
	from red_pill.swarm.bridges import NoModelsConfigured

	run = awaken(exc=NoModelsConfigured("sin modelos"))
	assert run.ledger["failure_class"] == "spawn_error"
	assert run.ledger["counted"] == 0


def test_cascade_failure_aggregates_consumption_evidence(awaken):
	"""Un target sin consumo + otro con tokens: el intento consumió (cuenta 1)."""
	from red_pill.config import BridgeTarget
	from red_pill.swarm.bridges.base import ConversationResult
	from red_pill.swarm.bridges.cascade import AllModelsExhausted

	t1 = BridgeTarget(backend="opencode", model="a")
	t2 = BridgeTarget(backend="opencode", model="b")
	failures = [
		(t1, ConversationResult("", "", error="429 quota", failure_class="auth_quota", consumed=False)),
		(
			t2,
			ConversationResult("", "", error="timed out", failure_class="generation_timeout", consumed=True, tokens_in=10, tokens_out=5),
		),
	]
	run = awaken(exc=AllModelsExhausted([(t1, "429 quota"), (t2, "timed out")], failures))
	assert run.ledger["failure_class"] == "generation_timeout"
	assert run.ledger["consumed"] == 1 and run.ledger["counted"] == 1
	assert run.ledger["tokens_in"] == 10 and run.ledger["tokens_out"] == 5


# ── AWAKEN-003: deadline total heredado por el retry ────────────────────────


def _run_same_message(worker, msg_id, conn):
	worker._process_awakening("despierta", [msg_id], conn.cursor(), conn)
	conn.commit()


def test_retry_inherits_deadline_and_half_rule_marks_dead(events_db, monkeypatch):
	monkeypatch.setattr(aw, "_awakening_channel_directive", lambda operator=None: "CANAL")
	worker = IDEWorker.__new__(IDEWorker)
	worker._touch_lease = lambda: None
	worker._bridge_awakening = _Bridge(response=REPORT)
	conn = aw.get_connection()
	conn.execute("INSERT INTO inbox (channel, channel_user_id, payload) VALUES ('system', 'autonomous_awakening', '{}')")
	msg_id = conn.execute("SELECT max(id) FROM inbox").fetchone()[0]
	conn.commit()
	_run_same_message(worker, msg_id, conn)

	# Quedan 100 s de 900 (11 %) → por debajo del 50 %: no hay segundo intento.
	conn.execute(
		"UPDATE execution_ledger SET deadline_at = ? WHERE message_id = ?",
		(time.time() + 100, msg_id),
	)
	conn.commit()
	retry_bridge = _Bridge(response=REPORT)
	worker._bridge_awakening = retry_bridge
	_run_same_message(worker, msg_id, conn)

	row = conn.execute("SELECT status FROM inbox WHERE id = ?", (msg_id,)).fetchone()
	conn.close()
	assert row["status"] == "DEAD"
	assert retry_bridge.calls == 0, "no se quema otro intento con las sobras"


def test_retry_prompt_reports_remaining_seconds(events_db, monkeypatch):
	import re

	monkeypatch.setattr(aw, "_awakening_channel_directive", lambda operator=None: "CANAL")
	worker = IDEWorker.__new__(IDEWorker)
	worker._touch_lease = lambda: None
	worker._bridge_awakening = _Bridge(response=REPORT)
	conn = aw.get_connection()
	conn.execute("INSERT INTO inbox (channel, channel_user_id, payload) VALUES ('system', 'autonomous_awakening', '{}')")
	msg_id = conn.execute("SELECT max(id) FROM inbox").fetchone()[0]
	conn.commit()
	_run_same_message(worker, msg_id, conn)

	conn.execute(
		"UPDATE execution_ledger SET deadline_at = ? WHERE message_id = ?",
		(time.time() + 600, msg_id),
	)
	conn.commit()
	retry_bridge = _Bridge(response=REPORT)
	worker._bridge_awakening = retry_bridge
	_run_same_message(worker, msg_id, conn)
	conn.close()

	match = re.search(r"TIME BUDGET: you have (\d+) seconds", retry_bridge.last_prompt or "")
	assert match, "el prompt del retry declara los segundos que quedan"
	assert 590 <= int(match.group(1)) <= 600
	assert 590 <= int(retry_bridge.last_timeout) <= 600


def test_expired_deadline_before_start_marks_dead(events_db, monkeypatch):
	monkeypatch.setattr(aw, "_awakening_channel_directive", lambda operator=None: "CANAL")
	worker = IDEWorker.__new__(IDEWorker)
	worker._touch_lease = lambda: None
	worker._bridge_awakening = _Bridge(response=REPORT)
	conn = aw.get_connection()
	conn.execute("INSERT INTO inbox (channel, channel_user_id, payload) VALUES ('system', 'autonomous_awakening', '{}')")
	msg_id = conn.execute("SELECT max(id) FROM inbox").fetchone()[0]
	conn.execute(
		"INSERT INTO execution_ledger (exec_type, status, message_id, deadline_at, counted, consumed) VALUES ('awakening', 'error', ?, ?, 0, 0)",
		(msg_id, time.time() - 10),
	)
	conn.commit()
	_run_same_message(worker, msg_id, conn)

	row = conn.execute("SELECT status FROM inbox WHERE id = ?", (msg_id,)).fetchone()
	conn.close()
	assert row["status"] == "DEAD"
	assert worker._bridge_awakening.calls == 0


# ── AWAKEN-003: el tope diario cuenta mensajes, no intentos ──────────────────


def _seed_retry_rows(db_path: Path, messages: int, attempts: int = 2) -> None:
	conn = aw.get_connection()
	for message_id in range(100000, 100000 + messages):
		for _ in range(attempts):
			conn.execute(
				"INSERT INTO execution_ledger (exec_type, status, counted, message_id) VALUES ('awakening', 'completed', 1, ?)",
				(message_id,),
			)
	conn.commit()
	conn.close()


def test_retries_do_not_multiply_the_daily_budget(awaken, events_db):
	"""4 mensajes × 2 intentos = 8 filas, pero solo 4 despertares: no bloquea."""
	_seed_retry_rows(events_db, messages=4)
	run = awaken(response=REPORT)
	assert run.bridge.calls == 1


def test_eight_messages_with_retries_do_block(awaken, events_db):
	_seed_retry_rows(events_db, messages=MAX_AWAKENINGS_PER_DAY)
	run = awaken(response=REPORT)
	assert run.bridge.calls == 0
