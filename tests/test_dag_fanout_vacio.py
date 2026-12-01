"""Fan-out con 0 items dentro de un compuesto (1-dic).

La plantilla vacía se marcaba done con la ruta SIN el prefijo del compuesto
(`fan` en vez de `c/fan`): el nodo desaparecía del árbol y la etapa que dependía
de él (`depends_on: [fan]` → `c/fan`) quedaba imposible. El DAG se cerraba con
«deps imposibles» y el job quedaba FRUSTRATED. Lo destapó el nocturno `2599ac56`
(1-dic) y lo reproduce cualquier noche sin partes pendientes de anotar.
"""

from __future__ import annotations

import json

from red_pill.jobs.drivers.dag import DagJobDriver


def _payload(items, tmp_path):
	rep = tmp_path / ".cell" / "reports" / "c"
	rep.mkdir(parents=True)
	(rep / "src.json").write_text(json.dumps({"status": "success", "stdout": json.dumps({"items": items})}), encoding="utf-8")
	return [
		{
			"id": "c",
			"type": "compound",
			"sub_etapas": [
				{"id": "src", "type": "command"},
				{"id": "fan", "type": "command", "fan_out_from": "src", "depends_on": ["src"]},
				{"id": "after", "type": "command", "depends_on": ["fan"]},
			],
		}
	]


def test_fanout_vacio_anidado_marca_la_ruta_completa(tmp_path):
	stages = _payload([], tmp_path)
	tree, items, skipped = DagJobDriver._expand_fanout(stages, ["c/src"], {}, {"src": "c/src"}, tmp_path)

	assert skipped == ["c/fan"]
	assert items["c/fan"] == []
	# La plantilla desaparece del árbol (no se ejecuta) pero el skip lleva el
	# path completo, que es el que resuelven las deps de `after`.
	subs = [s.get("id") for s in tree[0].get("sub_etapas", [])]
	assert "fan" not in subs


def test_fanout_con_items_anidado_usa_la_ruta_completa(tmp_path):
	stages = _payload(["a", "b"], tmp_path)
	tree, items, skipped = DagJobDriver._expand_fanout(stages, ["c/src"], {}, {"src": "c/src"}, tmp_path)

	assert skipped == []
	assert items["c/fan"] == ["a", "b"]
	fan = next(s for s in tree[0]["sub_etapas"] if s.get("id") == "fan")
	assert fan["type"] == "compound"
	assert [s["id"] for s in fan["sub_etapas"]] == ["fan-0", "fan-1"]
