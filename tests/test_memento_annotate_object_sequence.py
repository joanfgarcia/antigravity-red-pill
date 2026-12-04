"""2026-12-03: K2 devuelve VARIAS ideas como objetos sueltos, sin `[]`.

Medido en el probe de `e87060c6` (`annotate_work_user_v3`, trozo 1/2, 14.349
chars): la respuesta entera era `{"text": …},{"text": …},…`. `_extract_json_array`
no ve array, `_object_as_ideas` no ve un único objeto y `_unclosed_json_object`
lo leía como corte: la escalera de rescate partía el material en dos llamadas y
sellaba la herida si no había suerte. Las filas, sin embargo, eran todas válidas.

Lo que se prueba aquí es la puerta nueva (`_objects_sequence`) y su vecindad:
una secuencia completa se acepta entera; prosa entre objetos, una fila sin
`text` o un JSON roto siguen siendo respuesta ilegible (nunca basura aceptada).
"""

import json

import pytest

from red_pill.memento.agentic import annotation_phases, runtime


def _idea(n: int) -> dict:
	return {
		"text": f"idea {n}",
		"significance": 0.5,
		"emotion": "gray",
		"intensity": 0.4,
		"theme": f"tema-{n}",
		"relics": 1,
	}


def _secuencia(*ns: int) -> str:
	return ",".join(json.dumps(_idea(n), ensure_ascii=False) for n in ns)


def test_objects_sequence_acepta_la_respuesta_real_de_k2():
	raw = _secuencia(1, 2, 3)
	ideas = annotation_phases._objects_sequence(raw)

	assert [i["text"] for i in ideas] == ["idea 1", "idea 2", "idea 3"]


def test_objects_sequence_tolera_valla_markdown_y_separadores():
	raw = "```json\n" + _secuencia(1, 2) + "\n```"
	ideas = annotation_phases._objects_sequence(raw)

	assert len(ideas) == 2


def test_ideas_or_raise_no_trocea_una_secuencia_completa(monkeypatch):
	monkeypatch.setattr(runtime, "last_truncated", lambda: False)
	ideas = annotation_phases._ideas_or_raise(_secuencia(1, 2, 3), "annotate_work_user_v3")

	assert [i["text"] for i in ideas] == ["idea 1", "idea 2", "idea 3"]


def test_objects_sequence_rechaza_prosa_entre_objetos():
	raw = '{"text": "una"}, aquí van las demás, {"text": "otra"}'

	assert annotation_phases._objects_sequence(raw) is None


def test_objects_sequence_rechaza_fila_sin_text():
	raw = '{"text": "una"},{"title": "sin texto"}'

	assert annotation_phases._objects_sequence(raw) is None


def test_objects_sequence_no_sustituye_al_array():
	raw = '[{"text": "una"}, {"text": "otra"}]'

	assert annotation_phases._objects_sequence(raw) is None
	assert annotation_phases._ideas_or_raise(raw, "p") == json.loads(raw)


def test_una_sola_idea_sigue_entrando_por_object_as_ideas(monkeypatch):
	monkeypatch.setattr(runtime, "last_truncated", lambda: False)
	raw = '{"text": "única"}'

	assert annotation_phases._objects_sequence(raw) is None
	assert annotation_phases._ideas_or_raise(raw, "p") == [{"text": "única"}]


def test_secuencia_rota_sigue_siendo_ilegible(monkeypatch):
	monkeypatch.setattr(runtime, "last_truncated", lambda: False)
	monkeypatch.setattr(runtime, "unclosed_json_array", lambda _raw: False)
	# Una comilla sin escapar dentro del `text` rompe el JSON: no se rescata.
	raw = '{"text": "dijo "hola" y siguió"},{"text": "otra"}'

	with pytest.raises(runtime.MalformedResponseError):
		annotation_phases._ideas_or_raise(raw, "p")
