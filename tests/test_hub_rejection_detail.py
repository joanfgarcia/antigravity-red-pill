"""La longitud del summary: política vs esquema (2026-12-05).

El tope relativo por ideas (1.000-3.000) es una POLÍTICA, no el contrato del
engrama. Si el summary cabe en el esquema (4.096), se escribe y se marca
`hub_summary_over_policy`; rechazarlo solo servía para reintentar el mismo input
cada 7 días con el mismo veredicto. Si supera el esquema, se bloquea (o se parte
en `synthesize_parts`), sin marcador de rechazo que alimente una espera inútil.
"""

from __future__ import annotations

from red_pill.metabolism.hub_synthesis import synthesize_session_hubs
from tests.test_sw_m4_hubs import FakeClient, FakeMM, _member


def test_summary_sobre_politica_se_escribe_y_marca(monkeypatch):
	"""2.700 chars: supera la política (1.000) pero cabe en el esquema (4.096)."""
	import red_pill.config as cfgmod

	monkeypatch.setattr(cfgmod, "SW_HUBS_ENABLED", True, raising=False)
	monkeypatch.setattr(cfgmod, "SLEEP_HUB_SUMMARY_HARD_LIMIT", 1000, raising=False)
	client = FakeClient([_member("s", "idea 1", "m1"), _member("s", "idea 2", "m2")])
	mm = FakeMM(client)

	def long_synth(chunks, **kwargs):
		return {
			"title": "T",
			"summary": "historia " * 300,
			"texture": "",
			"compaction_calls": 2,
			"summary_compaction_calls": 1,
			"summary_compacted": False,
		}

	stats = synthesize_session_hubs(
		mm, collections=("work_memories",), synthesizer=long_synth, affect_fn=lambda c: ("gray", 0.5)
	)
	assert stats["hubs_written"] == 1 and stats["hubs_failed"] == 0
	assert mm.added, "el hub se escribe: el contenido cabe en el esquema"
	payload = mm.added[0]["metadata"]
	assert payload["hub_summary_over_policy"] is True
	assert payload["hub_summary_policy_limit"] == 1000
	assert payload["hub_summary_compacted"] is False
	assert "hub_synth_reject_detail" not in payload


def test_summary_sobre_esquema_bloquea_sin_marcador(monkeypatch, tmp_path):
	"""> 4.096 no cabe: se bloquea y NO se escribe marcador de espera."""
	import red_pill.config as cfgmod
	import red_pill.metabolism.hub_parts as hp

	monkeypatch.setattr(hp, "_blocked_path", lambda: tmp_path / "hub_blocked.json")
	monkeypatch.setattr(cfgmod, "SW_HUBS_ENABLED", True, raising=False)
	client = FakeClient([_member("s", "idea 1", "m1"), _member("s", "idea 2", "m2")])
	mm = FakeMM(client)

	def too_long(chunks, **kwargs):
		return {"title": "T", "summary": "historia " * 600, "texture": ""}

	stats = synthesize_session_hubs(
		mm, collections=("work_memories",), synthesizer=too_long, affect_fn=lambda c: ("gray", 0.5)
	)
	assert stats["hubs_failed"] == 1 and not mm.added
	assert not client.marked.get("work_memories"), "el bloqueo no es un rechazo de espera"

	stats = synthesize_session_hubs(
		mm, collections=("work_memories",), synthesizer=too_long, affect_fn=lambda c: ("gray", 0.5)
	)
	assert stats["hubs_skipped"] >= 1


def test_hub_que_cabe_no_lleva_traza_de_rechazo(monkeypatch):
	import red_pill.config as cfgmod

	monkeypatch.setattr(cfgmod, "SW_HUBS_ENABLED", True, raising=False)
	client = FakeClient([_member("s", "idea 1", "m1"), _member("s", "idea 2", "m2")])
	mm = FakeMM(client)

	stats = synthesize_session_hubs(
		mm,
		collections=("work_memories",),
		synthesizer=lambda c, **kw: {"title": "T", "summary": "cabe", "texture": ""},
		affect_fn=lambda c: ("gray", 0.5),
	)
	assert stats["hubs_written"] == 1
	assert mm.added
	payload = mm.added[0]["metadata"]
	assert "hub_synth_reject_detail" not in payload
	assert payload["hub_summary_over_policy"] is False
	assert payload["hub_summary_compacted"] is False
