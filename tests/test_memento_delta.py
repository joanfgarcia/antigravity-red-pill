"""Delta de una sesión que crece (D-13/D-14)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from red_pill.memento.agentic.delta import append_part, mark_polaroid_unchanged, plan
from red_pill.memento.agentic.fragments import WorkUnit
from red_pill.memento.cycles import build_map_from_units, coverage, turn_line_ranges, validate

_DIR = "2026-01/opencode/ses_x"
_RULE = {"soft_chars": 100_000, "hard_chars": 200_000, "bounds": "all"}


def _index(turns: list[tuple[str, str]]) -> str:
	out = ["---", "session: x", "---"]
	for i, (role, text) in enumerate(turns, 1):
		out += [f"## 2026-01-01 10:{i:02d}:00 — {role}", text]
	return "\n".join(out) + "\n"


def _sesion(tmp_path, turns, rule=None):
	base = tmp_path / _DIR
	(base / "memento").mkdir(parents=True)
	(base / "annotate").mkdir(parents=True)
	text = _index(turns)
	(base / "memento" / "index.md").write_text(text, encoding="utf-8")
	ranges = turn_line_ranges(text)
	units = []
	for i, (a, b) in enumerate(ranges, 1):
		ref = f"memento/index.md#l{a}-{b}"
		key = f"{a:04d}-{b:04d}"
		(base / "memento" / f"{i:03d}-mensajes-{key}.md").write_text(f"> [!ref] {ref}\n\n{turns[i - 1][1]}\n", encoding="utf-8")
		units.append(WorkUnit(f"{i:03d}", ref, turns[i - 1][1], key))
	mapa = build_map_from_units("opencode:ses_x", source="opencode", turns_total=len(ranges), units=units, turn_ranges=ranges, cycle_spans=[(1, len(ranges))], rule=rule or _RULE)
	from red_pill.memento.render import compute_hash, extract_body

	mapa["source"]["index_hash"] = compute_hash(extract_body(text))
	(base / "cycles.json").write_text(json.dumps(mapa), encoding="utf-8")
	return base, mapa, text, len(ranges)


def _meta(base: Path, text: str, turns_total: int):
	from red_pill.memento.render import extract_body

	body = extract_body(text)
	(base / "annotate" / "_meta.json").write_text(
		json.dumps({"annotated_body_chars": len(body), "input_hash": hashlib.sha256(body.encode()).hexdigest(), "turns_total": turns_total}),
		encoding="utf-8",
	)


def test_append_puro_detecta_y_añade_parte(tmp_path):
	turns = [("Usuario", "hola"), ("Asistente", "respuesta")]
	base, mapa, text, total = _sesion(tmp_path, turns)
	_meta(base, text, total)
	# append: turno 3 y su unidad
	nuevo = _index(turns + [("Usuario", "sigo")])
	(base / "memento" / "index.md").write_text(nuevo, encoding="utf-8")
	ranges = turn_line_ranges(nuevo)
	a, b = ranges[-1]
	(base / "memento" / f"003-mensajes-{a:04d}-{b:04d}.md").write_text(f"> [!ref] memento/index.md#l{a}-{b}\n\nsigo\n", encoding="utf-8")

	info = plan(tmp_path, _DIR)
	assert info["kind"] == "append"
	assert len(info["units"]) == 1
	part_id = append_part(tmp_path, _DIR, info)
	assert part_id.startswith("cycle-001/part-")
	m = json.loads((base / "cycles.json").read_text(encoding="utf-8"))
	assert validate(m) == []
	assert coverage(m)["pct"] == 100.0
	assert any(part_id.endswith(p["id"]) for p in m["cycles"][-1]["parts"])


def test_rewrite_del_prefijo_se_detecta(tmp_path):
	turns = [("Usuario", "hola"), ("Asistente", "respuesta")]
	base, _mapa, text, total = _sesion(tmp_path, turns)
	_meta(base, text, total)
	(base / "memento" / "index.md").write_text(text.replace("hola", "adios"), encoding="utf-8")
	assert plan(tmp_path, _DIR)["kind"] == "rewritten"


def test_sin_delta_es_fresh(tmp_path):
	turns = [("Usuario", "hola")]
	base, _mapa, text, total = _sesion(tmp_path, turns)
	_meta(base, text, total)
	assert plan(tmp_path, _DIR)["kind"] == "fresh"


class _Reg:
	def __init__(self, entry):
		self.entry = entry
		self.saved = None

	def get(self, source, sid):
		return self.entry

	def upsert(self, source, sid, entry):
		self.saved = entry


def test_polaroid_solo_se_salta_con_delta_pequeño(tmp_path):
	reg = _Reg({"agentic": {"distill_hash": "viejo"}, "memento_hash": "nuevo"})
	assert mark_polaroid_unchanged(reg, "opencode", "ses_x", tmp_path, _DIR, units=3) is True
	assert reg.saved["agentic"]["polaroid_unchanged"] is True
	reg2 = _Reg({"agentic": {"distill_hash": "viejo"}, "memento_hash": "nuevo"})
	assert mark_polaroid_unchanged(reg2, "opencode", "ses_x", tmp_path, _DIR, units=5) is False


def _units_nuevas(base: Path, mapa: dict):
	from red_pill.memento.agentic.fragments import work_units

	viejo = {k for c in mapa["cycles"] for p in c["parts"] for k in p["units"]}
	return [u for u in work_units(base) if u.key not in viejo]


def _append_turn(base: Path, turns: list, texto: str = "sigo") -> None:
	"""Añade un turno al render Y su unidad (el render real las crea)."""
	nuevo = _index(turns + [("Usuario", texto)])
	(base / "memento" / "index.md").write_text(nuevo, encoding="utf-8")
	a, b = turn_line_ranges(nuevo)[-1]
	(base / "memento" / f"003-mensajes-{a:04d}-{b:04d}.md").write_text(
		f"> [!ref] memento/index.md#l{a}-{b}\n\n{texto}\n", encoding="utf-8"
	)


def _partes(mapa: dict):
	return [p for c in mapa["cycles"] for p in c["parts"]]


def test_delta_rellena_la_ultima_parte_si_tiene_hueco(tmp_path):
	"""(D-02) Con hueco en la ventana y la parte sin anotar, el delta se funde en ella."""
	turns = [("Usuario", "hola"), ("Asistente", "respuesta")]
	base, mapa, _text, _total = _sesion(tmp_path, turns)
	assert len(_partes(mapa)) == 1

	_append_turn(base, turns)
	ref = append_part(tmp_path, _DIR, {"units": _units_nuevas(base, mapa)})

	m2 = json.loads((base / "cycles.json").read_text(encoding="utf-8"))
	assert len(_partes(m2)) == 1  # se rellenó, no abrió parte nueva
	assert len(_partes(m2)[0]["units"]) == 3
	assert ref == f"{m2['cycles'][-1]['id']}/{_partes(m2)[0]['id']}"


def test_delta_no_toca_una_parte_ya_anotada(tmp_path):
	"""Rellenar una parte anotada dejaría sus notas colgando: abre parte nueva."""
	turns = [("Usuario", "hola"), ("Asistente", "respuesta")]
	base, mapa, _text, _total = _sesion(tmp_path, turns)
	(base / "annotate" / "_parts").mkdir(parents=True)
	(base / "annotate" / "_parts" / "cycle-001__part-01.json").write_text("{}", encoding="utf-8")

	_append_turn(base, turns)
	append_part(tmp_path, _DIR, {"units": _units_nuevas(base, mapa)})

	m2 = json.loads((base / "cycles.json").read_text(encoding="utf-8"))
	assert len(_partes(m2)) == 2


def test_delta_abre_parte_por_cada_ventana_y_no_parte_unidades(tmp_path):
	"""Con una ventana diminuta, cada unidad va sola (indivisible) y no se parten."""
	turns = [("Usuario", "hola"), ("Asistente", "respuesta")]
	base, mapa, _text, _total = _sesion(tmp_path, turns, rule={"soft_chars": 12, "hard_chars": 100_000, "bounds": "all"})
	assert len(_partes(mapa)) == 2  # cada unidad > 12 chars, indivisible

	_append_turn(base, turns)
	append_part(tmp_path, _DIR, {"units": _units_nuevas(base, mapa)})

	m2 = json.loads((base / "cycles.json").read_text(encoding="utf-8"))
	assert len(_partes(m2)) == 3


def test_meta_legacy_trata_el_crecimiento_como_append_sin_verificar(tmp_path):
	"""G-09 (decisión 1-dic): meta viejo sin `annotated_body_chars` no reconstruye.

	Se usa el `turns_total` del mapa como frontera, se crea parte nueva y el
	historial del mapa lo marca; reconstruir re-anotaría la sesión entera.
	"""
	turns = [("Usuario", "hola"), ("Asistente", "respuesta")]
	base, mapa, text, total = _sesion(tmp_path, turns)
	_meta(base, text, total)
	meta_path = base / "annotate" / "_meta.json"
	m = json.loads(meta_path.read_text(encoding="utf-8"))
	m.pop("annotated_body_chars", None)
	m.pop("turns_total", None)
	meta_path.write_text(json.dumps(m), encoding="utf-8")

	_append_turn(base, turns)
	info = plan(tmp_path, _DIR)
	assert info["kind"] == "append" and info.get("legacy") is True
	assert len(info["units"]) == 1

	append_part(tmp_path, _DIR, info)
	m2 = json.loads((base / "cycles.json").read_text(encoding="utf-8"))
	# Con hueco, el delta rellena la parte; lo que importa aquí es que NO se
	# reconstruyó el mapa y que el historial lo marca.
	assert len(_partes(m2)) == 1 and len(_partes(m2)[0]["units"]) == 3
	assert "legacy" in (m2.get("history") or [])[-1]["rationale"]


def test_mapa_con_body_chars_detecta_append_sin_meta(tmp_path):
	"""El mapa nuevo guarda `body_chars`: el append se detecta sin el meta."""
	turns = [("Usuario", "hola"), ("Asistente", "respuesta")]
	base, mapa, text, total = _sesion(tmp_path, turns)
	_meta(base, text, total)
	meta_path = base / "annotate" / "_meta.json"
	m = json.loads(meta_path.read_text(encoding="utf-8"))
	m.pop("annotated_body_chars", None)
	meta_path.write_text(json.dumps(m), encoding="utf-8")
	from red_pill.memento.render import extract_body

	mapa["source"]["body_chars"] = len(extract_body(text))
	(base / "cycles.json").write_text(json.dumps(mapa), encoding="utf-8")

	_append_turn(base, turns)
	info = plan(tmp_path, _DIR)
	assert info["kind"] == "append" and not info.get("legacy")


def test_append_sobre_mapa_sin_unit_hashes_no_fuerza_rebuild(tmp_path):
	"""Mapas anteriores a `unit_hashes`: el append rellena los hashes y la foto
	sigue siendo exacta (en la gigante, sin esto, 27 → 81 partes)."""
	from red_pill.memento.agentic.annotate import session_input_hash
	from red_pill.memento.agentic.cycles_pass import map_matches
	from red_pill.memento.agentic.fragments import work_units

	turns = [("Usuario", "hola"), ("Asistente", "respuesta")]
	base, mapa, _text, _total = _sesion(tmp_path, turns)
	mapa.pop("unit_hashes", None)
	(base / "cycles.json").write_text(json.dumps(mapa), encoding="utf-8")

	_append_turn(base, turns)
	append_part(tmp_path, _DIR, {"units": _units_nuevas(base, mapa)})

	m2 = json.loads((base / "cycles.json").read_text(encoding="utf-8"))
	ih, _ = session_input_hash(tmp_path, _DIR, [])
	assert map_matches(m2, work_units(base), ih) is True
