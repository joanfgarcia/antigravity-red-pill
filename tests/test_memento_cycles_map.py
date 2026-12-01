"""Mapa `cycles.json` v2: esquema, cobertura seriada y hash canónico (MECH-001 → SESSION-002)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from red_pill.memento.cycles import (
	MapError,
	build_map,
	canonical_hash,
	coverage,
	from_json,
	leaves,
	next_cycle_id,
	to_json,
	validate,
)
from scripts.memento_cycles import build_tree
from tests.test_memento_cycles import _days, _turn

RULE = {"level1": "sleep+gap", "level2": "soft/hard", "soft_chars": 1000, "hard_chars": 2000, "bounds": "all"}


def _mapa(max_chars: int = 1000):
	base = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
	turns = _days(base, 2, per_day=6)
	tree = build_tree(turns, max_chars=max_chars, hard_chars=2000)
	return turns, build_map("opencode:ses_x", source="opencode", turns=turns, tree=tree, rule=RULE)


def test_un_mapa_recien_construido_es_valido():
	turns, mapa = _mapa()
	assert validate(mapa) == []
	assert mapa["version"] == 2
	assert mapa["source"]["turns_total"] == len(turns)
	assert [c["id"] for c in mapa["cycles"]] == ["cycle-001", "cycle-002"]
	assert [p["id"] for p in mapa["cycles"][0]["parts"]] == mapa["cycles"][0]["children"]


def test_cobertura_cuenta_y_no_deja_turnos_fuera():
	_turns, mapa = _mapa()
	cov = coverage(mapa)
	assert cov["pct"] == 100.0
	assert cov["covered"] == cov["turns_total"]
	assert cov["parts"] == sum(1 for _ in leaves(mapa))


def test_hueco_entre_partes_se_rechaza():
	_turns, mapa = _mapa()
	p = mapa["cycles"][0]["parts"][0]
	p["turns"] = [p["turns"][0] + 1, p["turns"][1] + 1]
	errs = validate(mapa)
	assert any("hueco/solape" in e for e in errs)


def test_hueco_de_serial_se_acepta_si_la_cobertura_sigue_contigua():
	# Las operaciones (merge/split/unmerge) dejan seriales permanentes con
	# huecos; lo que no puede haber es huecos de TURNOS ni ids repetidos.
	_turns, mapa = _mapa()
	mapa["cycles"][1]["id"] = "cycle-004"
	for p in mapa["cycles"][1]["parts"]:
		p["parent"] = "cycle-004"
	assert validate(mapa) == []


def test_serial_de_ciclo_decreciente_o_repetido_se_rechaza():
	_turns, mapa = _mapa()
	mapa["cycles"][0]["id"] = "cycle-003"
	mapa["cycles"][1]["id"] = "cycle-002"
	# Los hijos siguen a su padre para aislar el chequeo de serial.
	for c, cid in zip(mapa["cycles"], ("cycle-003", "cycle-002")):
		for p in c["parts"]:
			p["parent"] = cid
	assert any("no creciente" in e for e in validate(mapa))

	mapa["cycles"][1]["id"] = "cycle-003"
	for p in mapa["cycles"][1]["parts"]:
		p["parent"] = "cycle-003"
	assert any("repetido" in e for e in validate(mapa))


def test_children_incoherente_con_parts_se_rechaza():
	_turns, mapa = _mapa()
	mapa["cycles"][0]["children"] = ["part-99"]
	assert any("children" in e for e in validate(mapa))


def test_parte_sobre_soft_sin_indivisible_se_rechaza():
	_turns, mapa = _mapa()
	p = mapa["cycles"][0]["parts"][0]
	p["chars"] = 1500  # > soft, no indivisible
	assert any("soft" in e for e in validate(mapa))


def test_over_hard_exige_indivisible():
	_turns, mapa = _mapa()
	p = mapa["cycles"][0]["parts"][0]
	p["chars"], p["over_hard"], p["indivisible"] = 2500, True, False
	assert any("over_hard sin indivisible" in e for e in validate(mapa))


def test_el_hash_canonico_ignora_telemetria_e_historia():
	_turns, mapa = _mapa()
	h1 = canonical_hash(mapa)
	mapa["cycles"][0]["stats"] = {"notes": 10, "annotate_s": 120.0}
	mapa["history"].append({"op": "annotate", "at": "2026-11-30"})
	assert canonical_hash(mapa) == h1


def test_dos_generaciones_son_identicas():
	turns, a = _mapa()
	tree = build_tree(turns, max_chars=1000, hard_chars=2000)
	b = build_map("opencode:ses_x", source="opencode", turns=turns, tree=tree, rule=RULE)
	assert canonical_hash(a) == canonical_hash(b)
	assert to_json(a) == to_json(b)


def test_round_trip_y_error_con_mapa_invalido():
	_turns, mapa = _mapa()
	assert from_json(to_json(mapa))["session"] == mapa["session"]
	roto = json.loads(to_json(mapa))
	roto["cycles"] = []
	with pytest.raises(MapError):
		from_json(json.dumps(roto))


def test_los_seriales_no_se_reutilizan():
	_turns, mapa = _mapa()
	assert next_cycle_id(mapa) == "cycle-003"
	mapa["history"].append({"nodes": ["cycle-003", "cycle-004"]})
	assert next_cycle_id(mapa) == "cycle-005"


def test_un_turno_indivisible_queda_entero_y_marcado():
	base = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
	turns = [_turn(1, base, "a" * 500), _turn(2, base, "b" * 5000)]
	tree = build_tree(turns, max_chars=1000, hard_chars=2000)
	mapa = build_map("opencode:ses_x", source="opencode", turns=turns, tree=tree, rule=RULE)
	assert validate(mapa) == []
	p = list(leaves(mapa))[1]
	assert p["indivisible"] and p["over_hard"] and p["chars"] > 2000


def test_la_proyeccion_turno_a_lineas_respeta_el_index():
	"""El pase habla en líneas; el mapa en turnos: este es el puente."""
	from red_pill.memento.cycles import turn_line_ranges

	index = "---\nsession_id: s1\n---\n\n## 2026-11-26 12:00:00 — Usuario\nhola\n\n## 2026-11-26 12:01:00 — Asistente\nrespuesta\ncon dos lineas\n\n## 2026-11-26 12:02:00 — Usuario\nfin\n"
	ranges = turn_line_ranges(index)
	assert len(ranges) == 3
	assert ranges[0] == (5, 6)
	assert ranges[1] == (8, 10)
	assert ranges[2] == (12, 13)


def test_las_unidades_se_asignan_al_turno_que_las_contiene():
	"""Una unidad se anota con su parte solo si cae ENTERA dentro de sus turnos."""
	from red_pill.memento.cycles import turn_line_ranges, units_in_turns

	class U:
		def __init__(self, ref):
			self.ref = ref

	index = "---\ns---\n---\n## t — Usuario\na\n\n## t2 — Asistente\nb\n\n## t3 — Usuario\nc\n"
	ranges = turn_line_ranges(index)
	units = [U("memento/index.md#l4-5"), U("memento/index.md#l7-8"), U("memento/index.md#l10-11"), U("memento/index.md#l8-10")]
	got = units_in_turns(units, ranges, [2])
	assert [u.ref for u in got] == ["memento/index.md#l7-8"]
	# la que cruza dos turnos no entra en ninguno; las enteras sí
	got = units_in_turns(units, ranges, [2, 3])
	assert [u.ref for u in got] == ["memento/index.md#l7-8", "memento/index.md#l10-11"]


class _U:
	def __init__(self, key, a, b, chars=400):
		self.key = key
		self.ref = f"memento/index.md#l{a}-{b}"
		self.content = "x" * chars


def _unidades(n: int, chars: int = 400):
	"""n unidades de 2 líneas; turn_ranges = 1 turno por bloque de 2 líneas."""
	units = [_U(f"u{i}", i * 2 + 1, i * 2 + 2, chars) for i in range(n)]
	turn_ranges = [(i * 2 + 1, i * 2 + 2) for i in range(n)]
	return units, turn_ranges


def test_por_unidad_no_parte_ninguna_unidad():
	"""D-15: cada parte es un conjunto de unidades ENTERAS, nunca media."""
	from red_pill.memento.cycles import build_map_from_units

	units, ranges = _unidades(6, 400)  # 2.400 chars → 3 partes de 800
	m = build_map_from_units("opencode:ses_x", source="opencode", turns_total=6, units=units, turn_ranges=ranges, cycle_spans=[(1, 6)], rule=RULE)
	assert validate(m) == []
	partes = list(leaves(m))
	assert [len(p["units"]) for p in partes] == [2, 2, 2]
	assert all(p["chars"] <= 1000 for p in partes)
	asignadas = [u for p in partes for u in p["units"]]
	assert asignadas == [u.key for u in units]  # todas, en orden y una vez


def test_por_unidad_cubre_1_a_n_y_seria():
	from red_pill.memento.cycles import build_map_from_units, coverage

	units, ranges = _unidades(5, 400)
	m = build_map_from_units(
		"opencode:ses_x",
		source="opencode",
		turns_total=5,
		units=units,
		turn_ranges=ranges,
		cycle_spans=[(1, 2), (3, 5)],
		rule=RULE,
	)
	assert validate(m) == []
	cov = coverage(m)
	assert cov["pct"] == 100.0 and cov["covered"] == 5
	assert [c["id"] for c in m["cycles"]] == ["cycle-001", "cycle-002"]


def test_por_unidad_mayor_que_soft_es_indivisible():
	from red_pill.memento.cycles import build_map_from_units

	units = [_U("grande", 1, 2, 5000)]
	m = build_map_from_units("opencode:ses_x", source="opencode", turns_total=2, units=units, turn_ranges=[(1, 2)], cycle_spans=[(1, 2)], rule=RULE)
	assert validate(m) == []
	p = list(leaves(m))[0]
	assert p["indivisible"] and p["over_hard"] and p["chars"] == 5000


def test_por_unidad_se_asigna_al_ciclo_de_su_primer_turno():
	"""Una unidad que cruza ciclos no se parte: entra en el ciclo donde empieza."""
	from red_pill.memento.cycles import build_map_from_units

	units = [_U("a", 1, 2), _U("cruce", 3, 6), _U("b", 7, 8)]
	m = build_map_from_units(
		"opencode:ses_x",
		source="opencode",
		turns_total=8,
		units=units,
		turn_ranges=[(i, i) for i in range(1, 9)],
		cycle_spans=[(1, 4), (5, 8)],
		rule=RULE,
	)
	assert validate(m) == []
	assert [p["units"] for p in m["cycles"][0]["parts"]] == [["a", "cruce"]]
	assert [p["units"] for p in m["cycles"][1]["parts"]] == [["b"]]
