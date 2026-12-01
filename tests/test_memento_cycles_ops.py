"""Operaciones de forma del mapa (merge / split / unmerge) — SESSION-002 D-09/D-10."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from red_pill.memento.agentic.fragments import WorkUnit
from red_pill.memento.cycles import (
	MapError,
	build_map,
	build_map_from_units,
	canonical_hash,
	coverage,
	merge_nodes,
	resolve_ref,
	split_node,
	unmerge_node,
	validate,
)
from scripts.memento_cycles import build_tree
from tests.test_memento_cycles import _days

RULE = {"level1": "sleep+gap", "level2": "soft/hard", "soft_chars": 100_000, "hard_chars": 200_000, "bounds": "all"}


def _mapa_ciclos():
	base = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
	turns = _days(base, 2, per_day=3)
	tree = build_tree(turns, max_chars=100_000, hard_chars=200_000)
	return build_map("opencode:ses_x", source="opencode", turns=turns, tree=tree, rule=RULE)


def _mapa_unidades():
	"""Un ciclo de 4 turnos con 3 unidades; la primera ocupa los turnos 1-2."""
	turn_ranges = [(1, 10), (11, 20), (21, 30), (31, 40)]
	units = [
		WorkUnit("001", "memento/index.md#l1-20", "a" * 100, "0001-0020"),
		WorkUnit("002", "memento/index.md#l21-30", "b" * 100, "0021-0030"),
		WorkUnit("003", "memento/index.md#l31-40", "c" * 100, "0031-0040"),
	]
	return build_map_from_units(
		"opencode:ses_x",
		source="opencode",
		turns_total=4,
		units=units,
		turn_ranges=turn_ranges,
		cycle_spans=[(1, 4)],
		rule=RULE,
	)


def test_merge_de_ciclos_crea_serial_nuevo_y_conserva_cobertura():
	mapa = _mapa_ciclos()
	antes = coverage(mapa)
	nuevo = merge_nodes(mapa, ["c01", "c02"], rationale="un solo hilo")
	assert nuevo["id"] == "cycle-003"
	assert nuevo["turns"] == [1, mapa["source"]["turns_total"]]
	assert validate(mapa) == []
	assert coverage(mapa)["pct"] == antes["pct"] == 100.0
	assert [c["id"] for c in mapa["cycles"]] == ["cycle-003"]
	assert [p["id"] for p in mapa["cycles"][0]["parts"]] == ["part-01", "part-02"]
	assert mapa["history"][-1]["op"] == "merge"
	assert mapa["history"][-1]["rationale"] == "un solo hilo"


def test_merge_no_contiguo_se_rechaza():
	mapa = _mapa_ciclos()
	c2 = mapa["cycles"][1]
	c2["turns"] = [c2["turns"][0] + 1, c2["turns"][1]]
	with pytest.raises(MapError, match="no contiguo"):
		merge_nodes(mapa, ["c01", "c02"])


def test_merge_no_reutiliza_serial_ni_acepta_uno_usado():
	mapa = _mapa_ciclos()
	mapa["history"].append({"op": "merge", "nodes": ["cycle-003"]})
	with pytest.raises(MapError, match="serial ya usado"):
		merge_nodes(mapa, ["c01", "c02"], into="cycle-003")


def test_unmerge_restaura_los_ciclos_originales():
	mapa = _mapa_ciclos()
	original = canonical_hash(mapa)
	merge_nodes(mapa, ["c01", "c02"])
	assert canonical_hash(mapa) != original
	restaurados = unmerge_node(mapa, "c03")
	assert [c["id"] for c in mapa["cycles"]] == ["cycle-001", "cycle-002"]
	assert [c["turns"] for c in restaurados] == [[1, 3], [4, 6]]
	assert validate(mapa) == []
	assert mapa["history"][-1]["op"] == "unmerge"


def test_unmerge_sin_historial_avisa():
	mapa = _mapa_ciclos()
	with pytest.raises(MapError, match="no tiene un merge/split"):
		unmerge_node(mapa, "c01")


def test_split_parte_por_fronteras_sin_partir_unidades():
	mapa = _mapa_unidades()
	assert len(mapa["cycles"][0]["parts"]) == 1
	nuevas = split_node(
		mapa,
		"c01.p01",
		[(1, 2), (3, 4)],
		unit_turns={"0001-0020": (1, 2), "0021-0030": (3, 3), "0031-0040": (4, 4)},
		unit_chars={"0001-0020": 100, "0021-0030": 100, "0031-0040": 100},
	)
	assert [n["turns"] for n in nuevas] == [[1, 2], [3, 4]]
	assert [n["units"] for n in nuevas] == [["0001-0020"], ["0021-0030", "0031-0040"]]
	assert validate(mapa) == []
	assert coverage(mapa)["pct"] == 100.0


def test_split_que_parte_una_unidad_se_rechaza():
	mapa = _mapa_unidades()
	with pytest.raises(MapError, match="parte la unidad"):
		split_node(
			mapa,
			"c01.p01",
			[(1, 1), (2, 4)],
			unit_turns={"0001-0020": (1, 2), "0021-0030": (3, 3), "0031-0040": (4, 4)},
		)


def test_split_con_fronteras_que_no_cubren_se_rechaza():
	mapa = _mapa_unidades()
	with pytest.raises(MapError, match="cubrir"):
		split_node(mapa, "c01.p01", [(1, 2)], unit_turns={"0001-0020": (1, 2)})


def test_merge_de_partes_y_unmerge_devuelve_la_forma():
	mapa = _mapa_unidades()
	nuevas = split_node(
		mapa,
		"c01.p01",
		[(1, 2), (3, 4)],
		unit_turns={"0001-0020": (1, 2), "0021-0030": (3, 3), "0031-0040": (4, 4)},
		unit_chars={"0001-0020": 100, "0021-0030": 100, "0031-0040": 100},
	)
	fusion = merge_nodes(mapa, [f"c01.{n['id']}" for n in nuevas], rationale="vuelve a una")
	assert fusion["units"] == ["0001-0020", "0021-0030", "0031-0040"]
	assert validate(mapa) == []
	unmerge_node(mapa, "c01." + fusion["id"])
	assert len(mapa["cycles"][0]["parts"]) == 2
	assert validate(mapa) == []


def test_resolve_ref_acepta_las_dos_formas():
	mapa = _mapa_unidades()
	ciclo, parte = resolve_ref(mapa, "c01.p01")
	assert ciclo["id"] == "cycle-001" and parte["id"] == "part-01"
	ciclo, parte = resolve_ref(mapa, "cycle-001/part-01")
	assert ciclo["id"] == "cycle-001" and parte["id"] == "part-01"
	with pytest.raises(MapError):
		resolve_ref(mapa, "c09")


def test_unmerge_de_un_split_restaura_el_nodo_unico():
	mapa = _mapa_unidades()
	split_node(
		mapa,
		"c01.p01",
		[(1, 2), (3, 4)],
		unit_turns={"0001-0020": (1, 2), "0021-0030": (3, 3), "0031-0040": (4, 4)},
		unit_chars={"0001-0020": 100, "0021-0030": 100, "0031-0040": 100},
	)
	assert len(mapa["cycles"][0]["parts"]) == 2
	restaurados = unmerge_node(mapa, "c01.p02")
	assert [n["id"] for n in restaurados] == ["part-01"]
	assert [p["id"] for p in mapa["cycles"][0]["parts"]] == ["part-01"]
	assert validate(mapa) == []
	assert coverage(mapa)["pct"] == 100.0
