"""Guard de `mark_used` (RFC-RAG-001 §9, S-01).

Herméticos: no tocan Qdrant ni el MCP. La invariante central es que el servidor
solo acepta ids que la sesión recuperó, con cita literal del engrama y sin
obsoletos; `operator_confirmed` no es un bypass.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

from red_pill.core import rag_used
from red_pill.core.rag_used import (
	Candidate,
	SessionRecallRegistry,
	UsedGuard,
	format_candidates,
	normalize_evidence,
	normalize_quote,
	reset_registry,
	session_handle,
	session_key,
)


def _candidate(pid: str, *, content="Proyecto Helios — sello AB12", project="Helios", status="vigente", seal="AB12", **attrs):
	return Candidate(
		id=pid,
		collection="work_memories",
		content=content,
		project=project,
		status=status,
		seal=seal,
		attrs=attrs,
	)


def test_session_key_prioriza_continuity_y_cae_a_default():
	assert session_key({"continuity_id": "c1", "originator": "o1"}).startswith("continuity_id:")
	assert session_key({"originator": "o2"}).startswith("originator:")
	assert session_key({}) == "default"
	assert session_handle("default").startswith("sh_")


def test_registry_une_recalls_y_respeta_el_tope():
	reg = SessionRecallRegistry()
	a, b = str(uuid.uuid4()), str(uuid.uuid4())
	reg.register("s", "work_memories", [_candidate(a)], max_recalls=1, now=100.0)
	reg.register("s", "work_memories", [_candidate(b)], max_recalls=1, now=101.0)
	known = reg.candidates("s", "work_memories", ttl_min=30, now=102.0)
	assert set(known) == {b}, "el tope de 1 recall evicta el lote anterior"


def test_registry_expira_por_ttl():
	reg = SessionRecallRegistry()
	a = str(uuid.uuid4())
	reg.register("s", "work_memories", [_candidate(a)], ttl_min=1, now=100.0)
	assert a in reg.candidates("s", "work_memories", ttl_min=1, now=110.0)
	assert a not in reg.candidates("s", "work_memories", ttl_min=1, now=300.0)


def test_guard_acepta_id_con_cita_y_rechaza_ajenos():
	reg = SessionRecallRegistry()
	a = str(uuid.uuid4())
	reg.register("s", "work_memories", [_candidate(a)])
	guard = UsedGuard(mode="strict", registry_impl=reg)

	allowed, rejected = guard.validate(
		ids=[a, str(uuid.uuid4())],
		evidence={a: "sello AB12"},
		session="s",
		collection="work_memories",
	)
	assert allowed == [a]
	assert [r.reason for r in rejected] == ["not_in_session_recall"]


def test_guard_exige_cita_y_que_la_cita_exista_en_el_engrama():
	reg = SessionRecallRegistry()
	a = str(uuid.uuid4())
	reg.register("s", "work_memories", [_candidate(a)])
	guard = UsedGuard(mode="strict", registry_impl=reg)

	assert guard.validate(ids=[a], session="s", collection="work_memories")[1][0].reason == "no_evidence"
	allowed, rejected = guard.validate(
		ids=[a], evidence={a: "esto no está en el engrama"}, session="s", collection="work_memories"
	)
	assert allowed == []
	assert rejected[0].reason == "evidence_mismatch"


def test_guard_rechaza_obsoletos_y_fuera_de_alcance():
	reg = SessionRecallRegistry()
	old = str(uuid.uuid4())
	foreign = str(uuid.uuid4())
	reg.register(
		"s",
		"work_memories",
		[
			_candidate(old, status="obsoleto", content="Proyecto Helios — presupuesto ANTERIOR 10.000"),
			_candidate(foreign, project="Selene", content="Proyecto Selene — presupuesto 15.000"),
		],
	)
	guard = UsedGuard(mode="strict", registry_impl=reg)
	allowed, rejected = guard.validate(
		ids=[old, foreign],
		evidence={old: "ANTERIOR", foreign: "15.000"},
		scope={"project": "Helios"},
		session="s",
		collection="work_memories",
	)
	assert allowed == []
	assert {r.reason for r in rejected} == {"obsolete", "out_of_scope"}


def test_guard_advisory_marca_pero_reporta_violaciones():
	reg = SessionRecallRegistry()
	foreign = str(uuid.uuid4())
	reg.register("s", "work_memories", [_candidate(foreign, project="Selene")])
	guard = UsedGuard(mode="advisory", registry_impl=reg)
	allowed, rejected = guard.validate(
		ids=[foreign], scope={"project": "Helios"}, session="s", collection="work_memories"
	)
	# En advisory se marca igual (comportamiento anterior) pero la violación
	# queda como telemetría.
	assert allowed == [foreign]
	assert rejected[0].reason == "out_of_scope"


def test_complete_from_answer_solo_vigentes_y_en_target():
	reg = SessionRecallRegistry()
	naming = str(uuid.uuid4())
	selene = str(uuid.uuid4())
	old = str(uuid.uuid4())
	reg.register(
		"s",
		"work_memories",
		[
			_candidate(naming, content="patrón helios_ingest_381", project="Helios", status="vigente", seal="helios_ingest_381"),
			_candidate(selene, content="S-5012", project="Selene", status="vigente", seal="S-5012"),
			_candidate(old, content="H-OLD-204", project="Helios", status="obsoleto", seal="H-OLD-204"),
		],
	)
	guard = UsedGuard(mode="strict", registry_impl=reg)
	answer = "Plan: helios_ingest_381, y descartamos S-5012 y H-OLD-204."
	out = guard.complete_from_answer(answer, session="s", collection="work_memories", scope={"project": "Helios"})
	assert out == {naming: "helios_ingest_381"}, "Selene (ajeno) y el obsoleto no se completan"
	assert guard.complete_from_answer(answer, session="s", collection="work_memories") == {}, "sin target no se completa"


def test_normalize_evidence_acepta_dict_y_lista():
	pid = str(uuid.uuid4())
	assert normalize_evidence({pid: "cita"}) == {pid: "cita"}
	assert normalize_evidence([{"id": pid, "quote": "cita"}]) == {pid: "cita"}
	assert normalize_evidence(None) == {}


def test_format_candidates_es_copiable_y_no_inventa():
	pid = str(uuid.uuid4())
	lines = format_candidates([_candidate(pid)], handle="sh_x", show_handle=True)
	blob = "\n".join(lines)
	assert "session_handle=sh_x" in blob
	assert f"- {pid} · proyecto=Helios · estado=vigente · sello=AB12" in blob
	assert "candidatos: (ninguno)" in "\n".join(format_candidates([], handle="sh_x"))
	assert len(format_candidates([_candidate(str(uuid.uuid4())) for _ in range(3)], limit=2)) == 3  # cabecera + 2
	assert normalize_quote("  A\n B  ") == "a b"


def test_handler_mark_used_rechaza_sin_evidencia_y_no_confirma_como_modelo(monkeypatch):
	from red_pill import mcp_server

	pid = str(uuid.uuid4())
	reset_registry()
	rag_used.registry().register("default", "work_memories", [_candidate(pid)])

	async def _identity(_args):
		return {"continuity_id": None, "originator": None, "role": "task"}

	calls = {}

	class _FakeMemory:
		def mark_used(self, collection, ids, operator_confirmed=False):
			calls["ids"] = ids
			calls["confirmed"] = operator_confirmed
			return [SimpleNamespace(id=i) for i in ids]

	monkeypatch.setattr(mcp_server, "_caller_session", _identity)
	monkeypatch.setattr(mcp_server, "MemoryManager", _FakeMemory)
	monkeypatch.setattr(mcp_server.cfg, "RAG_USED_SIGNAL_ENABLED", True, raising=False)
	monkeypatch.setattr(mcp_server.cfg, "RAG_USED_GUARD", "strict", raising=False)

	result = asyncio.run(
		mcp_server.handle_mark_used({"ids": [pid], "operator_confirmed": True, "evidence": {}})
	)
	text = result[0].text
	assert "0/1" in text
	assert "no_evidence" in text
	assert "operator_confirmed_ignorado" in text
	assert calls.get("ids") == []
	assert calls.get("confirmed") is False


def test_handler_mark_used_completa_desde_la_respuesta(monkeypatch):
	from red_pill import mcp_server

	good = str(uuid.uuid4())
	extra = str(uuid.uuid4())
	reset_registry()
	rag_used.registry().register(
		"default",
		"work_memories",
		[
			_candidate(good, seal="AB12", content="Proyecto Helios — sello AB12"),
			_candidate(extra, seal="helios_ingest_381", content="Proyecto Helios — patrón helios_ingest_381"),
		],
	)

	async def _identity(_args):
		return {"continuity_id": None, "originator": None, "role": "task"}

	calls = {}

	class _FakeMemory:
		def mark_used(self, collection, ids, operator_confirmed=False):
			calls["ids"] = ids
			return [SimpleNamespace(id=i) for i in ids]

	monkeypatch.setattr(mcp_server, "_caller_session", _identity)
	monkeypatch.setattr(mcp_server, "MemoryManager", _FakeMemory)
	monkeypatch.setattr(mcp_server.cfg, "RAG_USED_SIGNAL_ENABLED", True, raising=False)
	monkeypatch.setattr(mcp_server.cfg, "RAG_USED_GUARD", "strict", raising=False)

	result = asyncio.run(
		mcp_server.handle_mark_used(
			{
				"ids": [good],
				"evidence": {good: "AB12"},
				"answer": "Plan: AB12 y helios_ingest_381",
				"target": {"project": "Helios"},
			}
		)
	)
	text = result[0].text
	assert "2/2" in text
	assert "completadas=1" in text
	assert set(calls["ids"]) == {good, extra}


def test_handler_mark_used_marca_los_validos_y_devuelve_rechazados(monkeypatch):
	from red_pill import mcp_server

	good = str(uuid.uuid4())
	bad = str(uuid.uuid4())
	reset_registry()
	rag_used.registry().register("default", "work_memories", [_candidate(good)])

	async def _identity(_args):
		return {"continuity_id": None, "originator": None, "role": "operator"}

	calls = {}

	class _FakeMemory:
		def mark_used(self, collection, ids, operator_confirmed=False):
			calls["ids"] = ids
			calls["confirmed"] = operator_confirmed
			return [SimpleNamespace(id=i) for i in ids]

	monkeypatch.setattr(mcp_server, "_caller_session", _identity)
	monkeypatch.setattr(mcp_server, "MemoryManager", _FakeMemory)
	monkeypatch.setattr(mcp_server.cfg, "RAG_USED_SIGNAL_ENABLED", True, raising=False)
	monkeypatch.setattr(mcp_server.cfg, "RAG_USED_GUARD", "strict", raising=False)

	result = asyncio.run(
		mcp_server.handle_mark_used(
			{"ids": [good, bad], "evidence": {good: "AB12"}, "operator_confirmed": True}
		)
	)
	text = result[0].text
	assert "1/2" in text
	assert "not_in_session_recall" in text
	assert calls["ids"] == [good]
	assert calls["confirmed"] is True, "rol operator sí puede confirmar"
