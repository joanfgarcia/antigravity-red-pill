"""Receta `memento_drain`: drenaje excepcional de Memento sin techo.

El techo de pared (D-NB-12) solo corta fan-out y se lee por compuesto. La
receta compone `chronicle` como compuesto y pisa su `deadline_minutes: 180`
con 0 (sin techo); si el override no viajara al compound, el job heredaría el
corte de 3 h y no drenaría el backlog.
"""

from __future__ import annotations

from pathlib import Path

from red_pill.jobs.drivers.dag import DagJobDriver
from red_pill.jobs.drivers.dag_compose import expand_manifest
from red_pill.jobs.drivers.dag_validate import validate_payload
from red_pill.jobs.recipes import load_recipe

REPO_ROOT = Path(__file__).resolve().parents[1]


def _loader():
	return lambda ref: load_recipe(ref, base_dir=REPO_ROOT)


def test_memento_drain_recipe_reuses_chronicle_without_deadline():
	source, payload, priority, parent, is_seed = load_recipe("memento_drain", base_dir=REPO_ROOT)
	assert source == "dag_job"
	assert priority == 8
	assert parent is None
	assert not is_seed
	assert payload["mission_id"] == "memento-drain"
	assert payload["title"] == "Drenaje Memento sin techo (excepcional)"
	assert payload["nightly_exempt"] is True
	assert payload["control"]["deadline_minutes"] == 0

	validate_payload(payload, _loader())
	expanded = expand_manifest(payload, _loader())
	compound = expanded["manifest"]["stages"][0]
	assert compound["id"] == "chronicle"
	assert compound["type"] == "compound"
	assert compound["deadline_minutes"] == 0
	leaf_ids = {s["id"] for s in compound["sub_etapas"]}
	assert {
		"memento",
		"discover",
		"memento-distill",
		"discover-annotate",
		"discover-parts",
		"memento-annotate",
		"memento-close-parts",
		"memento-titles",
		"memento-reconcile",
		"memento-backlog",
		"memento-invariants",
	} <= leaf_ids

	driver = DagJobDriver()
	for prefix in ("chronicle/memento-distill", "chronicle/memento-annotate", "chronicle/memento-titles"):
		assert driver._compound_deadline(expanded, expanded["manifest"]["stages"], prefix) == ("chronicle", 0)
