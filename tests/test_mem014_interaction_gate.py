"""MEM-014 Q4: una sesión marcada no se cuela por `interaction_memories`.

`memory_queue` alimenta el buffer crudo (`interaction_memories`, TTL 72 h),
el ánimo y el pre-heating. Si la sesión es `skip` o `artifacts` (no es
diálogo), sus turnos no deben entrar por esa puerta: ni al encolar ni al
drenar (por si se marcó después de encolar).
"""

from red_pill.chronicle_sources import policy as ingest_policy
from red_pill.core.queue_manager import MemoryQueueManager
from red_pill.core.queue_worker import drain_memory_queue


def _db(tmp_path, monkeypatch):
	sdb = tmp_path / "session.db"
	monkeypatch.setattr("red_pill.core.paths.get_session_db", lambda: sdb)
	return sdb


def _queue(tmp_path):
	return MemoryQueueManager(db_path=str(tmp_path / "bunker_queue.db"))


def _rows(q):
	import sqlite3

	with sqlite3.connect(q.db_path) as con:
		return con.execute("SELECT id, status, session_id FROM memory_queue ORDER BY id").fetchall()


def test_skip_no_entra_al_encolar(tmp_path, monkeypatch):
	sdb = _db(tmp_path, monkeypatch)
	ingest_policy.set_policy("opencode", "ses_skip", kind="dry-run", db_path=sdb)
	q = _queue(tmp_path)

	assert q.enqueue_memory("hola Joan, ¿cómo va todo?", "todo bien", role="user", originator="opencode", session_id="ses_skip") == 0
	assert _rows(q) == []


def test_artifacts_tampoco_entra_al_encolar(tmp_path, monkeypatch):
	sdb = _db(tmp_path, monkeypatch)
	ingest_policy.set_policy("pi", "uuid-bench", kind="bench", db_path=sdb)
	q = _queue(tmp_path)

	assert q.enqueue_memory("hola Joan, arrancamos la sonda", "ok", role="user", originator="pi", session_id="uuid-bench") == 0
	assert _rows(q) == []


def test_dialog_por_defecto_sigue_entrando(tmp_path, monkeypatch):
	_db(tmp_path, monkeypatch)
	q = _queue(tmp_path)

	assert q.enqueue_memory("hola Joan, ¿cómo va todo?", "todo bien", role="user", originator="opencode", session_id="ses_normal") > 0
	assert len(_rows(q)) == 1


class _FakeQueue:
	def __init__(self, items):
		self.items = items
		self.status = {}

	def dequeue_pending(self, limit=10):
		return self.items[:limit]

	def update_status(self, item_id, status):
		self.status[item_id] = status


class _FakeMemory:
	def __init__(self):
		self.turns = []

	def record_interaction_turn(self, **kw):
		self.turns.append(kw)
		return ("op", "agent")


def test_drain_descarta_fila_de_sesion_marcada_despues(tmp_path, monkeypatch):
	sdb = _db(tmp_path, monkeypatch)
	ingest_policy.set_policy("opencode", "ses_tarde", kind="dry-run", db_path=sdb)
	monkeypatch.setattr("red_pill.metabolism.situation_semaphore.update_situation", lambda m: {})
	q = _FakeQueue([
		{"id": 1, "prompt": "hola Joan, turno viejo", "response": "respuesta", "role": "user", "session_id": "ses_tarde", "originator": "opencode"},
		{"id": 2, "prompt": "hola Joan, turno normal", "response": "respuesta", "role": "user", "session_id": "ses_normal", "originator": "opencode"},
	])
	mem = _FakeMemory()

	processed = drain_memory_queue(q, mem, limit=10, max_batches=1)

	assert processed == 2
	assert q.status == {1: "completed", 2: "completed"}
	assert [t["prompt"] for t in mem.turns] == ["hola Joan, turno normal"]


def test_drain_ignora_env_si_la_sesion_no_tiene_marca(tmp_path, monkeypatch):
	"""El proceso del daemon no debe marcar todas las sesiones con su env."""
	_db(tmp_path, monkeypatch)
	monkeypatch.setenv("RED_PILL_SESSION_KIND", "dry-run")
	monkeypatch.setattr("red_pill.metabolism.situation_semaphore.update_situation", lambda m: {})
	q = _FakeQueue([
		{"id": 1, "prompt": "hola Joan, turno normal", "response": "respuesta", "role": "user", "session_id": "ses_normal", "originator": "opencode"},
	])
	mem = _FakeMemory()

	drain_memory_queue(q, mem, limit=10, max_batches=1)

	assert len(mem.turns) == 1
