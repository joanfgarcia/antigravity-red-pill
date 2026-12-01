"""Planificación de ciclos y partes (SESSION-002): árbol, límites y estimaciones."""

from datetime import datetime, timedelta, timezone

from scripts.memento_cycles import build_tree
from scripts.memento_segments import Turn


def _turn(i: int, ts: datetime, text: str = "x" * 400) -> Turn:
	return Turn(ts=ts, role="Usuario" if i % 2 else "Asistente", text=text, ordinal=i)


def _days(base: datetime, days: int, per_day: int = 4) -> list[Turn]:
	"""`per_day` turnos por día a las 12:00, 13:00… (sin cruzar el sueño de las 03:00)."""
	start = base.replace(hour=12, minute=0)
	turns: list[Turn] = []
	n = 1
	for d in range(days):
		for k in range(per_day):
			turns.append(_turn(n, start + timedelta(days=d, hours=k)))
			n += 1
	return turns


def test_un_ciclo_por_dia_y_partes_por_tamano():
	base = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
	turns = _days(base, 3)
	tree = build_tree(turns, sleep_cut="03:00", max_chars=0)
	assert [c["id"] for c in tree] == ["cycle-001", "cycle-002", "cycle-003"]
	assert [c["turns"] for c in tree] == [[1, 4], [5, 8], [9, 12]]
	assert all(len(c["children"]) == 1 for c in tree)  # sin tope, una parte por ciclo


def test_las_partes_respetan_el_tope_y_cubren_el_ciclo():
	base = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
	turns = _days(base, 1, per_day=8)  # un solo ciclo, 8 turnos
	tree = build_tree(turns, sleep_cut="03:00", max_chars=1200)
	assert len(tree) == 1
	cycle = tree[0]
	parts = cycle["children"]
	assert len(parts) > 1
	assert parts[0]["turns"][0] == 1 and parts[-1]["turns"][1] == 8
	for a, b in zip(parts, parts[1:]):
		assert a["turns"][1] + 1 == b["turns"][0]  # contiguo, sin huecos
	assert all(p["chars"] <= 1200 for p in parts)


def test_la_frontera_es_el_sueno_y_etiqueta_el_dia_de_sueno():
	base = datetime(2026, 11, 28, 23, 0, tzinfo=timezone.utc)
	turns = [_turn(1, base), _turn(2, base + timedelta(hours=2)), _turn(3, base + timedelta(hours=5))]
	tree = build_tree(turns, sleep_cut="03:00", max_chars=0)
	assert [c["turns"] for c in tree] == [[1, 2], [3, 3]]
	assert tree[0]["day"] == "2026-11-28"


def test_limites_del_agente_manda_sobre_la_regla():
	base = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
	turns = _days(base, 3)
	bounds = {"cycles": [[1, 6], [7, 12]], "rationale": ["cambio de proyecto", "cierre"]}
	tree = build_tree(turns, max_chars=0, boundaries=bounds)
	assert [c["turns"] for c in tree] == [[1, 6], [7, 12]]
	assert tree[0]["rationale"] == "cambio de proyecto"
	assert tree[1]["rationale"] == "cierre"


def test_limites_incompletos_o_con_hueco_se_rechazan():
	base = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
	turns = _days(base, 2, per_day=2)  # 4 turnos
	for bounds in (
		{"cycles": [[1, 2]]},  # no cubre todo
		{"cycles": [[1, 2], [4, 4]]},  # hueco
		{"cycles": [[1, 3], [2, 4]]},  # solape
	):
		try:
			build_tree(turns, max_chars=0, boundaries=bounds)
		except SystemExit:
			continue
		raise AssertionError(f"debía rechazar {bounds}")


def test_el_plan_es_determinista():
	base = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
	turns = _days(base, 2)
	a = build_tree(turns, max_chars=900)
	b = build_tree(turns, max_chars=900)
	assert a == b


def test_hay_estimaciones_de_notas_y_tiempo():
	base = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
	tree = build_tree(_days(base, 1, per_day=6), max_chars=0)
	cycle = tree[0]
	assert cycle["est_notes"] > 0
	assert cycle["est_seconds"] > 0
	assert cycle["children"][0]["est_seconds"] == cycle["est_seconds"]  # una parte = un ciclo


def test_un_turno_gigante_se_marca_indivisible():
	base = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
	turns = [_turn(1, base, "a" * 500), _turn(2, base + timedelta(minutes=1), "b" * 5000), _turn(3, base + timedelta(minutes=2), "c" * 500)]
	tree = build_tree(turns, max_chars=1000)
	parts = tree[0]["children"]
	assert [p["indivisible"] for p in parts] == [False, True, False]
	assert sum(1 for p in parts if p["indivisible"]) == 1


def test_soft_es_objetivo_y_hard_es_techo():
	base = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
	turns = _days(base, 1, per_day=10)  # ~435 chars por turno
	tree = build_tree(turns, sleep_cut="03:00", max_chars=1000, hard_chars=1500)
	parts = tree[0]["children"]
	assert all(p["chars"] <= 1000 for p in parts)  # el soft se respeta
	assert not any(p["over_hard"] for p in parts)


def test_un_turno_entre_soft_y_hard_queda_entero():
	base = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
	turns = [_turn(1, base, "a" * 800), _turn(2, base + timedelta(minutes=1), "b" * 1200)]
	tree = build_tree(turns, max_chars=1000, hard_chars=2000)
	parts = tree[0]["children"]
	assert [p["turns"] for p in parts] == [[1, 1], [2, 2]]
	assert not any(p["over_hard"] for p in parts)


def test_un_turno_sobre_hard_se_marca_y_no_se_trunca():
	base = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
	turns = [_turn(1, base, "a" * 500), _turn(2, base + timedelta(minutes=1), "b" * 9000)]
	tree = build_tree(turns, max_chars=1000, hard_chars=2000)
	parts = tree[0]["children"]
	big = [p for p in parts if p["over_hard"]]
	assert len(big) == 1 and big[0]["indivisible"]
	assert big[0]["chars"] > 9000  # el contenido está entero: no se trunca


def test_no_se_pierde_contenido_al_partir():
	base = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
	turns = _days(base, 2, per_day=6)
	tree = build_tree(turns, max_chars=1000, hard_chars=2000)
	total = sum(t.chars for t in turns) + 2 * (len(turns) - 1)
	partes = sum(p["chars"] for c in tree for p in c["children"])
	ciclos = sum(c["chars"] for c in tree)
	# Solo se pierden los separadores \n\n entre piezas (documentos independientes).
	assert ciclos == total - 2 * (len(tree) - 1)
	assert partes == ciclos - 2 * sum(len(c["children"]) - 1 for c in tree)
