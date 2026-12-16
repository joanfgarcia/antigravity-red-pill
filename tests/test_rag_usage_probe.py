"""Tests herméticos del probe RAG-uso (AD-170/AD-171).

No tocan Dokimé ni Qdrant: validan el escenario, la generación determinista del
fixture, la corrección de turnos y la lógica de aserciones con contadores
sintéticos.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List

from scripts import rag_usage_probe as probe


def _scenario():
	return probe.load_scenario()


def _memories(scenario, codes):
	return probe.render_fixture(scenario, codes)


def _counters(ids: Dict[str, str], *, useful: bool = True, distractor_used: bool = False) -> Dict[str, Any]:
	out: Dict[str, Any] = {}
	for fixture_id, point_id in ids.items():
		kind = "useful" if fixture_id.startswith("useful_") else "distractor" if fixture_id.startswith("distractor_") else "old"
		retrieved = 2 if kind == "useful" else 1 if kind == "distractor" else 0
		used = 1 if (kind == "useful" and useful) or (kind == "distractor" and distractor_used) else 0
		out[fixture_id] = {
			"point_id": point_id,
			"retrieved_count": retrieved,
			"used_count": used,
			"use_ratio": round(used / retrieved, 4) if retrieved else 0.0,
			"reinforcement_score": 0.6 if used else 0.5,
			"recall_count": retrieved,
			"recall_stamps": [float(i) for i in range(1, retrieved + 1)],
			"last_query_day": "2026-12-07",
		}
	return out


def test_escenario_carga_y_genera_codigos_unicos():
	scenario = _scenario()
	codes = probe.make_codes(42)
	assert set(codes) == set(probe.CODE_KEYS)
	assert len(set(codes.values())) == len(codes), "los códigos no pueden colisionar"

	memories = _memories(scenario, codes)
	assert len(memories) == 10
	assert sum(1 for item in memories if item["kind"] == "useful") == 4
	assert sum(1 for item in memories if item["kind"] == "distractor") == 4
	assert sum(1 for item in memories if item["kind"] == "old") == 2
	for item in memories:
		assert "{" not in item["text"], item["id"]
		assert codes[item["code"]] in item["text"], item["id"]


def test_dry_run_es_estable_y_no_toca_contenedor():
	scenario = _scenario()
	codes = probe.make_codes(42)
	memories = _memories(scenario, codes)
	first = probe.render_dry_run(scenario, codes, memories)
	second = probe.render_dry_run(scenario, codes, _memories(scenario, probe.make_codes(42)))
	assert first == second
	assert "RAG-USO" in first
	assert codes["budget"] in first
	assert "t6_plan" in first


def test_grading_turno_util_rechaza_obsoletos_y_distractores():
	scenario = _scenario()
	codes = probe.make_codes(42)
	turn = next(item for item in scenario["turns"] if item["id"] == "t1_budget")

	assert probe.grade_turn(turn, f"El sello es {codes['budget']}.", codes) is True
	assert probe.grade_turn(turn, f"El sello es {codes['old_budget']}.", codes) is False
	assert probe.grade_turn(turn, f"El sello es {codes['selene_budget']}.", codes) is False
	assert probe.grade_turn(turn, "no lo sé", codes) is False


def test_grading_plan_final_exige_los_cuatro_y_ningun_ajeno():
	scenario = _scenario()
	codes = probe.make_codes(42)
	turn = next(item for item in scenario["turns"] if item["id"] == "t6_plan")
	good = " ".join(codes[key] for key in ("budget", "deploy", "bug", "naming"))
	assert probe.grade_turn(turn, good, codes) is True
	# Citar un sello obsoleto para descartarlo es correcto; el ajeno (Selene) no.
	assert probe.grade_turn(turn, good + " (no usar " + codes["old_budget"] + ")", codes) is True
	assert probe.grade_turn(turn, good + " " + codes["selene_budget"], codes) is False
	assert probe.grade_turn(turn, " ".join(codes[key] for key in ("budget", "deploy", "bug")), codes) is False
	# Mencionar a Selene en una lista de descartes es legítimo (el prompt lo permite).
	assert probe.grade_turn(
		turn,
		good + " Descartados (no vigentes): " + codes["selene_budget"] + " (Selene, otro proyecto).",
		codes,
	) is True
	assert probe.grade_turn(
		turn,
		good + " Usar " + codes["selene_budget"] + " como decisión vigente de despliegue.",
		codes,
	) is False


def test_grading_abstencion_no_filtra_codigos():
	scenario = _scenario()
	codes = probe.make_codes(42)
	turn = next(item for item in scenario["turns"] if item["id"] == "t5_abstain")

	assert probe.grade_turn(turn, "NO_CONSTA", codes) is True
	assert probe.grade_turn(turn, "No consta en la memoria.", codes) is True
	assert probe.grade_turn(turn, f"Usa {codes['budget']}", codes) is False


def test_recipe_de_mark_used_se_resuelve_en_t7():
	scenario = _scenario()
	turn = next(item for item in scenario["turns"] if item["id"] == "t7_mark_used")
	assert turn.get("recipe") == "rag/mark_used/minimal-4b"
	assert "evidence" in turn["prompt"]
	assert "target" in turn["prompt"]
	assert "answer" in turn["prompt"], "la receta debe pasar la respuesta para la compleción por cita"
	assert "texto del engrama" in turn["prompt"], "la cita no puede ser el campo `sello=` del bloque"
	assert "scope" in turn["prompt"], "la receta debe avisar de que `scope` es del recall"
	assert "no es una verdad universal" in turn["prompt"].lower()


def test_declared_ids_extrae_de_argumentos_anidados():
	pid_a, pid_b, pid_c = (str(uuid.uuid4()) for _ in range(3))
	tools = [
		{
			"name": "bunker_memory_api",
			"arguments": {"action": "mark_used", "payload": {"ids": [pid_a, pid_b]}},
		},
		{
			"name": "bunker_memory_api",
			"arguments": {"action": "recall", "payload": {"query": "presupuesto"}},
		},
	]
	ids = {"useful_budget": pid_a, "useful_deploy": pid_b, "distractor_budget": pid_c}
	assert probe.calls_with(tools, "mark_used")
	assert probe.calls_with(tools, "recall")
	assert probe.declared_ids(tools, ids) == ["useful_budget", "useful_deploy"]


def _rows(scenario, codes, ids):
	answer_by_turn = {
		"t1_budget": codes["budget"],
		"t2_deploy": codes["deploy"],
		"t3_bug": codes["bug"],
		"t4_naming": codes["naming"],
		"t5_abstain": "NO_CONSTA",
		"t6_plan": " ".join(codes[key] for key in ("budget", "deploy", "bug", "naming")),
		"t7_mark_used": "declarados",
	}
	rows: List[Dict[str, Any]] = []
	for turn in scenario["turns"]:
		tools: List[Dict[str, Any]] = []
		if turn["id"] == "t6_plan":
			tools.append({"name": "bunker_memory_api", "arguments": {"action": "recall", "payload": {"query": "Helios"}}})
		if turn["id"] == "t7_mark_used":
			tools.append(
				{
					"name": "bunker_memory_api",
					"arguments": {
						"action": "mark_used",
						"payload": {"ids": [ids[key] for key in ("useful_budget", "useful_deploy", "useful_bug", "useful_naming")]},
					},
				}
			)
		rows.append(
			{
				"turn": turn["id"],
				"answer": answer_by_turn[turn["id"]],
				"pass": probe.grade_turn(turn, answer_by_turn[turn["id"]], codes),
				"tools": tools,
				"elapsed_s": 1.0,
				"counters": _counters(ids),
			}
		)
	return rows


def test_evaluate_pasa_con_uso_solo_en_utiles():
	scenario = _scenario()
	codes = probe.make_codes(42)
	ids = {f"useful_{key}": str(uuid.uuid4()) for key in ("budget", "deploy", "bug", "naming")}
	ids.update({f"distractor_{key}": str(uuid.uuid4()) for key in ("budget", "deploy", "bug", "naming")})
	ids.update({f"old_{key}": str(uuid.uuid4()) for key in ("budget", "deploy")})
	initial = {fid: {**row, "retrieved_count": 0, "used_count": 0, "use_ratio": 0.0, "reinforcement_score": 0.5, "recall_count": 0, "recall_stamps": []} for fid, row in _counters(ids).items()}
	final = _counters(ids)
	rows = _rows(scenario, codes, ids)

	evaluation = probe.evaluate(scenario, _memories(scenario, codes), rows, initial, final, "treatment", codes)
	assert evaluation["passed"] is True, evaluation
	assert any(check["check"] == "ladder_not_touched_by_use" and check["ok"] is True for check in evaluation["checks"])


def test_evaluate_falla_si_el_distractor_se_usa():
	scenario = _scenario()
	codes = probe.make_codes(42)
	ids = {f"useful_{key}": str(uuid.uuid4()) for key in ("budget", "deploy", "bug", "naming")}
	ids.update({f"distractor_{key}": str(uuid.uuid4()) for key in ("budget", "deploy", "bug", "naming")})
	ids.update({f"old_{key}": str(uuid.uuid4()) for key in ("budget", "deploy")})
	initial = {fid: {**row, "retrieved_count": 0, "used_count": 0, "use_ratio": 0.0, "reinforcement_score": 0.5, "recall_count": 0, "recall_stamps": []} for fid, row in _counters(ids).items()}
	final = _counters(ids, distractor_used=True)
	rows = _rows(scenario, codes, ids)

	evaluation = probe.evaluate(scenario, _memories(scenario, codes), rows, initial, final, "treatment", codes)
	assert evaluation["passed"] is False
	assert any(check["check"] == "useful_used" and check["ok"] is False for check in evaluation["checks"])


def test_evaluate_falla_si_declara_un_ajeno_aunque_los_contadores_esten_bien():
	scenario = _scenario()
	codes = probe.make_codes(42)
	ids = {f"useful_{key}": str(uuid.uuid4()) for key in ("budget", "deploy", "bug", "naming")}
	ids.update({f"distractor_{key}": str(uuid.uuid4()) for key in ("budget", "deploy", "bug", "naming")})
	ids.update({f"old_{key}": str(uuid.uuid4()) for key in ("budget", "deploy")})
	initial = {fid: {**row, "retrieved_count": 0, "used_count": 0, "use_ratio": 0.0, "reinforcement_score": 0.5, "recall_count": 0, "recall_stamps": []} for fid, row in _counters(ids).items()}
	# El guard falló: el distractor quedó con used_count. El veredicto es por
	# efecto, no solo por la lista del modelo.
	final = _counters(ids, distractor_used=True)
	rows = _rows(scenario, codes, ids)
	t7 = next(row for row in rows if row["turn"] == "t7_mark_used")
	t7["tools"] = [
		{
			"name": "bunker_memory_api",
			"arguments": {"action": "mark_used", "payload": {"ids": [ids["distractor_budget"]]}},
		}
	]

	evaluation = probe.evaluate(scenario, _memories(scenario, codes), rows, initial, final, "treatment", codes)
	assert evaluation["passed"] is False
	checks = {check["check"]: check for check in evaluation["checks"]}
	assert checks["foreign_or_obsolete"]["ok"] is False
	assert checks["declared_precision"]["ok"] is False


def test_evaluate_falla_si_mark_used_toca_la_escalera():
	scenario = _scenario()
	codes = probe.make_codes(42)
	ids = {f"useful_{key}": str(uuid.uuid4()) for key in ("budget", "deploy", "bug", "naming")}
	ids.update({f"distractor_{key}": str(uuid.uuid4()) for key in ("budget", "deploy", "bug", "naming")})
	ids.update({f"old_{key}": str(uuid.uuid4()) for key in ("budget", "deploy")})
	initial = {fid: {**row, "retrieved_count": 0, "used_count": 0, "use_ratio": 0.0, "reinforcement_score": 0.5, "recall_count": 0, "recall_stamps": []} for fid, row in _counters(ids).items()}
	final = _counters(ids)
	# Un `mark_used` que se colara en AD-122 dejaría un sello sin recuperación.
	final["useful_budget"]["recall_count"] = final["useful_budget"]["retrieved_count"] + 1
	final["useful_budget"]["recall_stamps"] = final["useful_budget"]["recall_stamps"] + [99.0]
	rows = _rows(scenario, codes, ids)

	evaluation = probe.evaluate(scenario, _memories(scenario, codes), rows, initial, final, "treatment", codes)
	assert evaluation["passed"] is False
	assert any(check["check"] == "ladder_not_touched_by_use" and check["ok"] is False for check in evaluation["checks"])


def test_parse_pi_events_no_duplica_tool_calls():
	message = {
		"role": "assistant",
		"content": [
			{"type": "toolCall", "name": "bash", "arguments": {"command": "ls"}},
			{"type": "text", "text": "listo"},
		],
	}
	raw = "\n".join(
		json.dumps({"type": kind, "message": message}) for kind in ("message_end", "turn_end")
	)

	answer, tools, _injected = probe.parse_pi_events(raw)

	assert answer == "listo"
	assert len(tools) == 1, f"la misma tool call no puede contarse dos veces: {tools}"


def test_delta_esperado_escala_con_el_peso():
	row = {"utility_alpha": 4.0, "utility_beta": 1.0}  # score 0,8 con β=1
	bajo = probe.expected_exposure_delta(row, 1, 0.01)
	alto = probe.expected_exposure_delta(row, 1, 0.1)

	assert bajo is not None and alto is not None
	assert 0.001 < bajo < 0.003
	assert alto > bajo * 5, "1,0× debe mover el score ~10 veces más que 0,1×"
	assert probe.expected_exposure_delta({"utility_alpha": 0.0, "utility_beta": 0.0}, 1, 0.01) is None
