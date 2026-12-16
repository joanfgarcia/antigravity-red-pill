"""Compuerta de coste de la síntesis de hubs (2026-11-10).

Un rechazo del hub YA sintetizado (summary sobre el tope duro, idioma, compuerta
de escritura) significa: el LLM corrió, el veredicto no cambió y el input
tampoco. Reintentarlo cada ciclo de sueño paga el mismo coste para el mismo
veredicto, para siempre. Tras `SW_HUB_SYNTH_MAX_REJECTIONS` intentos con el
mismo `hub_input_hash` la sesión queda EN ESPERA hasta que su entrada cambie.

Los fallos transitorios (LLM caído → fallback) NO se cuentan: son baratos y se
resuelven solos.
"""

from __future__ import annotations

from types import SimpleNamespace

from red_pill.metabolism.hub_synthesis import hub_point_id, synthesize_session_hubs


class MutableClient:
	"""Fake que aplica `set_payload` sobre los puntos: el marcador persiste."""

	def __init__(self, points):
		self.points = {pid: dict(payload) for pid, payload in points}
		self.written: dict = {}

	def collection_exists(self, c):
		return c == "work_memories"

	def scroll(self, c, limit=1000, offset=None, with_payload=True, with_vectors=False):
		return [SimpleNamespace(id=pid, payload=dict(pl)) for pid, pl in self.points.items()], None

	def retrieve(self, collection_name, ids):
		return [SimpleNamespace(id=i, payload=self.written[i]) for i in ids if i in self.written]

	def set_payload(self, collection_name, payload, points):
		for pid in points:
			self.points.setdefault(pid, {}).update(payload)


class FakeMM:
	def __init__(self, client, fail_write=False):
		self.client = client
		self.fail_write = fail_write
		self.added: list = []
		self.calls = 0

	def add_memory(self, **kw):
		if self.fail_write:
			return ""
		self.added.append(kw)
		self.client.written[kw["point_id"]] = dict(kw.get("metadata") or {})
		return kw["point_id"]


def _member(sid, content, cid):
	return (cid, {"origin": "memento", "node_type": "memento_engram", "session_id": sid, "content": content, "created_at": 100.0})


def _affect(chunks):
	return ("gray", 0.5)


def _over_policy(chunks, **kwargs):
	# 2.700 chars: supera la política (1.000) pero cabe en el esquema (4.096).
	return {"title": "T", "summary": "historia " * 300, "texture": "", "lang": "es"}


def _over_schema(chunks, **kwargs):
	# 5.400 chars: no cabe en el esquema; debe bloquear o partir.
	return {"title": "T", "summary": "historia " * 600, "texture": "", "lang": "es"}


def _ok(chunks, **kwargs):
	return {"title": "T", "summary": "S", "texture": "", "lang": "es"}


def _run(mm, synthesizer, collections=("work_memories",)):
	return synthesize_session_hubs(mm, collections=collections, synthesizer=synthesizer, affect_fn=_affect)


def _counting(synth):
	def wrapper(chunks, **kwargs):
		wrapper.calls += 1
		return synth(chunks, **kwargs)

	wrapper.calls = 0
	return wrapper


def test_entrada_rechazada_deja_de_pagar_tras_el_tope(monkeypatch):
	import red_pill.config as cfgmod

	monkeypatch.setattr(cfgmod, "SW_HUBS_ENABLED", True, raising=False)
	monkeypatch.setattr(cfgmod, "SLEEP_HUB_SUMMARY_HARD_LIMIT", 1000, raising=False)
	monkeypatch.setattr(cfgmod, "SW_HUB_SYNTH_MAX_REJECTIONS", 2, raising=False)
	client = MutableClient([_member("s", "idea 1", "m1"), _member("s", "idea 2", "m2")])
	synth = _counting(_fallback("invalid_output"))

	for _ in range(2):
		stats = _run(FakeMM(client), synth)
		assert stats["hubs_failed"] == 1 and stats["hubs_waiting"] == 0
	assert synth.calls == 2, "los dos primeros intentos SÍ pagan la síntesis"

	for _ in range(3):
		stats = _run(FakeMM(client), synth)
		assert stats["hubs_waiting"] == 1 and stats["hubs_failed"] == 0
	assert synth.calls == 2, "el input no cambió: la tercera no paga otra síntesis"


def test_entrada_nueva_reinicia_el_contador(monkeypatch):
	import red_pill.config as cfgmod

	monkeypatch.setattr(cfgmod, "SW_HUBS_ENABLED", True, raising=False)
	monkeypatch.setattr(cfgmod, "SLEEP_HUB_SUMMARY_HARD_LIMIT", 1000, raising=False)
	monkeypatch.setattr(cfgmod, "SW_HUB_SYNTH_MAX_REJECTIONS", 2, raising=False)
	members = [_member("s", "idea 1", "m1"), _member("s", "idea 2", "m2")]
	client = MutableClient(list(members))
	synth = _counting(_fallback("invalid_output"))

	for _ in range(2):
		_run(FakeMM(client), synth)
	assert _run(FakeMM(client), synth)["hubs_waiting"] == 1

	# Llega un miembro nuevo: otra entrada, otro veredicto posible.
	client.points["m3"] = dict(members[0][1])
	stats = _run(FakeMM(client), synth)
	assert stats["hubs_failed"] == 1 and stats["hubs_waiting"] == 0
	assert synth.calls == 3


def test_fallo_transitorio_no_gasta_intentos(monkeypatch):
	"""El LLM caído devuelve fallback: barato y cambia solo, nunca en espera."""
	import red_pill.config as cfgmod

	monkeypatch.setattr(cfgmod, "SW_HUBS_ENABLED", True, raising=False)
	monkeypatch.setattr(cfgmod, "SW_HUB_SYNTH_MAX_REJECTIONS", 1, raising=False)
	client = MutableClient([_member("s", "idea 1", "m1"), _member("s", "idea 2", "m2")])

	def fallback(chunks, **kwargs):
		return {"title": "", "summary": "concat", "_is_fallback": True}

	for _ in range(4):
		stats = _run(FakeMM(client), fallback)
		assert stats["hubs_failed"] == 1 and stats["hubs_waiting"] == 0


def test_hub_escrito_limpia_el_marcador(monkeypatch):
	import red_pill.config as cfgmod

	monkeypatch.setattr(cfgmod, "SW_HUBS_ENABLED", True, raising=False)
	monkeypatch.setattr(cfgmod, "SLEEP_HUB_SUMMARY_HARD_LIMIT", 1000, raising=False)
	monkeypatch.setattr(cfgmod, "SW_HUB_SYNTH_MAX_REJECTIONS", 2, raising=False)
	client = MutableClient([_member("s", "idea 1", "m1"), _member("s", "idea 2", "m2")])

	_run(FakeMM(client), _fallback("invalid_output"))
	assert client.points["m1"]["hub_synth_reject_count"] == 1

	# La causa desaparece (otro veredicto): el hub se escribe y el marcador
	# se limpia en el mismo set_payload que marca a los miembros.
	stats = _run(FakeMM(client), _ok)
	assert stats["hubs_written"] == 1
	assert client.points["m1"]["hubbed"] is True
	assert client.points["m1"]["hub_synth_reject_count"] == 0
	assert client.points["m1"]["hub_synth_reject_hash"] == ""
	assert hub_point_id("work_memories", "s") in client.written


def test_force_salta_la_compuerta(monkeypatch):
	"""La remediación forzada (re-síntesis de hubs truncados) no queda en espera."""
	import red_pill.config as cfgmod

	monkeypatch.setattr(cfgmod, "SW_HUBS_ENABLED", True, raising=False)
	monkeypatch.setattr(cfgmod, "SLEEP_HUB_SUMMARY_HARD_LIMIT", 1000, raising=False)
	monkeypatch.setattr(cfgmod, "SW_HUB_SYNTH_MAX_REJECTIONS", 1, raising=False)
	client = MutableClient([_member("s", "idea 1", "m1"), _member("s", "idea 2", "m2")])
	synth = _counting(_fallback("invalid_output"))

	_run(FakeMM(client), synth)
	stats = synthesize_session_hubs(
		FakeMM(client),
		collections=("work_memories",),
		synthesizer=synth,
		affect_fn=_affect,
		force_sessions={"s"},
	)
	assert synth.calls == 2, "forzada = se paga aunque el marcador diga espera"
	assert stats["hubs_failed"] == 1 and stats["hubs_waiting"] == 0


def _fallback(reason):
	"""Fallback del sintetizador con motivo explícito (`_fallback_reason`)."""

	def synth(chunks, **kwargs):
		return {
			"title": "",
			"summary": "agregado mecánico",
			"texture": "",
			"_is_fallback": True,
			"_fallback_reason": reason,
		}

	return synth


def test_fallback_determinista_cuenta_intento_y_termina_en_espera(monkeypatch):
	"""Un maestro que devuelve basura para ESTA entrada no se re-paga eternamente.

	Medido 2026-11-12: dos hubs con JSON roto quedaban en fallback cada noche, y
	como el fallback no contaba intento, la síntesis se pagaba para siempre. El
	motivo determinista (`invalid_output`) sí cuenta.
	"""
	import red_pill.config as cfgmod

	monkeypatch.setattr(cfgmod, "SW_HUBS_ENABLED", True, raising=False)
	monkeypatch.setattr(cfgmod, "SLEEP_HUB_SUMMARY_HARD_LIMIT", 1000, raising=False)
	monkeypatch.setattr(cfgmod, "SW_HUB_SYNTH_MAX_REJECTIONS", 2, raising=False)
	client = MutableClient([_member("s", "idea 1", "m1"), _member("s", "idea 2", "m2")])
	synth = _counting(_fallback("invalid_output"))

	for _ in range(2):
		stats = _run(FakeMM(client), synth)
		assert stats["hubs_failed"] == 1 and stats["hubs_waiting"] == 0
	assert synth.calls == 2
	assert client.points["m1"]["hub_synth_reject_count"] == 2
	assert client.points["m1"]["hub_synth_reject_reason"] == "sintesis_invalid_output"

	for _ in range(2):
		stats = _run(FakeMM(client), synth)
		assert stats["hubs_waiting"] == 1 and stats["hubs_failed"] == 0
	assert synth.calls == 2, "misma entrada, mismo veredicto: no se vuelve a pagar"


def test_fallback_transitorio_no_gasta_intentos(monkeypatch):
	"""El proveedor caído sí se resuelve solo: reintentar no cuesta y no se aparca."""
	import red_pill.config as cfgmod

	monkeypatch.setattr(cfgmod, "SW_HUBS_ENABLED", True, raising=False)
	monkeypatch.setattr(cfgmod, "SLEEP_HUB_SUMMARY_HARD_LIMIT", 1000, raising=False)
	monkeypatch.setattr(cfgmod, "SW_HUB_SYNTH_MAX_REJECTIONS", 1, raising=False)
	client = MutableClient([_member("s", "idea 1", "m1"), _member("s", "idea 2", "m2")])
	synth = _counting(_fallback("llm_unavailable"))

	for _ in range(4):
		stats = _run(FakeMM(client), synth)
		assert stats["hubs_failed"] == 1 and stats["hubs_waiting"] == 0
	assert synth.calls == 4, "siempre reintenta: el fallo transitorio no se aparca"
	assert "hub_synth_reject_count" not in client.points["m1"]


def test_summary_sobre_politica_se_escribe_y_marca(monkeypatch):
	"""El tope 1.000/3.000 es política, no esquema: si cabe en 4.096 se escribe.

	Antes un summary de 2.700 se rechazaba y se reintentaba cada 7 días con el
	mismo input. Ahora se escribe y queda marcado `hub_summary_over_policy`.
	"""
	import red_pill.config as cfgmod

	monkeypatch.setattr(cfgmod, "SW_HUBS_ENABLED", True, raising=False)
	monkeypatch.setattr(cfgmod, "SW_HUB_POLAROID_ENABLED", False, raising=False)
	monkeypatch.setattr(cfgmod, "SLEEP_HUB_SUMMARY_HARD_LIMIT", 1000, raising=False)
	client = MutableClient([_member("s", "idea 1", "m1"), _member("s", "idea 2", "m2")])
	stats = _run(FakeMM(client), _over_policy)

	assert stats["hubs_written"] == 1 and stats["hubs_failed"] == 0
	assert client.points["m1"]["hubbed"] is True
	assert client.points["m1"].get("hub_synth_reject_count", 0) == 0
	meta = client.written[hub_point_id("work_memories", "s")]
	assert meta["hub_summary_over_policy"] is True
	assert meta["hub_summary_policy_limit"] == 1000


def test_summary_sobre_esquema_bloquea_sin_reintento(monkeypatch, tmp_path):
	"""> 4.096 no cabe ni con política: se bloquea y NO se re-paga cada ciclo."""
	import red_pill.config as cfgmod
	import red_pill.metabolism.hub_parts as hp

	monkeypatch.setattr(hp, "_blocked_path", lambda: tmp_path / "hub_blocked.json")
	monkeypatch.setattr(cfgmod, "SW_HUBS_ENABLED", True, raising=False)
	monkeypatch.setattr(cfgmod, "SW_HUB_POLAROID_ENABLED", False, raising=False)
	client = MutableClient([_member("s", "idea 1", "m1"), _member("s", "idea 2", "m2")])
	synth = _counting(_over_schema)

	stats = _run(FakeMM(client), synth)
	assert stats["hubs_failed"] == 1
	assert synth.calls == 1
	assert client.points["m1"].get("hub_synth_reject_count", 0) == 0

	stats = _run(FakeMM(client), synth)
	assert stats["hubs_skipped"] >= 1
	assert synth.calls == 1, "bloqueada: el ciclo siguiente no paga la misma síntesis"


def test_parte_sobre_esquema_se_divide(monkeypatch):
	"""Una parte > 4.096 se divide en mitades, no se reintenta entera."""
	from red_pill.metabolism.distiller import HubBudgetError
	from red_pill.metabolism.hub_parts import PartPlan, _split_part

	client = MutableClient([_member("s", "idea 1", "m1"), _member("s", "idea 2", "m2")])
	part = PartPlan(
		index=0,
		polaroid_keys=["p1"],
		members=[_member("s", "idea 1", "m1"), _member("s", "idea 2", "m2")],
		chars=12,
	)

	def synth(chunks, **kwargs):
		if len(chunks) > 1:
			raise HubBudgetError("hub body > 4096")
		return {"title": "T", "summary": "S", "texture": "", "lang": "es"}

	subs = _split_part(FakeMM(client), "work_memories", "s", part, synth, _affect, True, [])
	assert subs is not None and len(subs) == 2
	assert all(len(p.members) == 1 for p in subs)
	assert all(p.part_key.startswith("p1~") for p in subs)
