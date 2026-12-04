"""Segmentación multi-día (SESSION-001): turnos, cortes, fixture y andamiaje del A/B."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts.memento_segments import (
	SessionView,
	Turn,
	blocks_body,
	blocks_chars,
	build_prototype,
	export_fixture,
	parse_turns,
	scaffold_arm,
	segment_turns,
)


def _turn(i: int, ts: datetime, role: str = "Usuario", text: str | None = None) -> Turn:
	return Turn(ts=ts, role=role, text=text or f"Mensaje {i} con contenido suficiente.", ordinal=i)


def _turns(base: datetime) -> list[Turn]:
	return [
		_turn(1, base),
		_turn(2, base + timedelta(minutes=2), "Asistente"),
		_turn(3, base + timedelta(days=1, hours=1)),
		_turn(4, base + timedelta(days=1, hours=1, minutes=3), "Asistente"),
		_turn(5, base + timedelta(days=2)),
	]


# ── Turnos ───────────────────────────────────────────────────────────────────


def test_parse_turns_lee_cabeceras_y_respeta_el_texto():
	body = (
		"# opencode:ses_x\n\n## Secciones\n- 001 — Mensajes 1–2 (l99) → [[001]]\n\n"
		"## 2026-08-10 20:18:08 — Usuario\nHola\n\n"
		"## 2026-08-10 20:18:09 — Asistente\nQué tal\n"
	)
	turns = parse_turns(body)
	assert [t.role for t in turns] == ["Usuario", "Asistente"]
	assert turns[0].ts == datetime(2026, 8, 10, 20, 18, 8, tzinfo=timezone.utc)
	assert turns[0].text == "Hola"
	assert turns[1].text == "Qué tal"
	assert [t.ordinal for t in turns] == [1, 2]


def test_blocks_chars_cuenta_cabeceras_y_separadores():
	turns = [_turn(1, datetime(2026, 8, 10, tzinfo=timezone.utc), text="abc")]
	turns.append(_turn(2, turns[0].ts, "Asistente", text="de"))
	assert blocks_chars(turns) == len(turns[0].header) + 1 + 3 + 2 + len(turns[1].header) + 1 + 2
	assert blocks_body(turns).startswith("## 2026-08-10 00:00:00 — Usuario\nabc\n\n## ")


# ── Cortes ───────────────────────────────────────────────────────────────────


def test_segmento_por_hueco_no_corta_por_medianoche():
	base = datetime(2026, 8, 10, 23, 50, tzinfo=timezone.utc)
	turns = [_turn(1, base), _turn(2, base + timedelta(minutes=20), "Asistente")]
	assert len(segment_turns(turns, rule="gap", gap_hours=6)) == 1
	assert len(segment_turns(turns, rule="day", gap_hours=6)) in (1, 2)  # depende del TZ local
	assert len(segment_turns(turns, rule="day+gap", gap_hours=6)) in (1, 2)


def test_segmento_por_hueco_corta_tras_el_silencio():
	base = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
	turns = [
		_turn(1, base),
		_turn(2, base + timedelta(minutes=5), "Asistente"),
		_turn(3, base + timedelta(days=1, hours=2)),
		_turn(4, base + timedelta(days=2)),
	]
	segs = segment_turns(turns, rule="gap", gap_hours=6)
	assert [len(s.turns) for s in segs] == [2, 1, 1]
	assert [s.index for s in segs] == [1, 2, 3]
	assert segs[0].seg_id.startswith("seg-001-")


def test_segmentos_conservan_todos_los_chars():
	base = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
	turns = _turns(base)
	segs = segment_turns(turns, rule="gap", gap_hours=6)
	# Cada corte pierde el `\n\n` que unía el último bloque de un segmento con el
	# primero del siguiente (2 chars por frontera): los documentos son independientes.
	perdido = blocks_chars(turns) - sum(s.chars for s in segs)
	assert perdido == 2 * (len(segs) - 1)
	assert len(segs) == 3


# ── Frontera de sueño (no medianoche) ────────────────────────────────────────


def test_la_frontera_es_el_sueno_no_la_medianoche():
	# 23:00 → 02:00 del día siguiente: NO cruza el sueño de las 03:00 → una pieza.
	base = datetime(2026, 11, 28, 23, 0, tzinfo=timezone.utc)
	turns = [
		_turn(1, base),
		_turn(2, base + timedelta(hours=1), "Asistente"),
		_turn(3, base + timedelta(hours=3)),  # 02:00
	]
	assert len(segment_turns(turns, rule="sleep", gap_hours=6, sleep_cut="03:00", tz=timezone.utc)) == 1
	# La regla de día natural sí la partiría: es justo lo que el Operador no quiere.
	assert len(segment_turns(turns, rule="day", gap_hours=6, tz=timezone.utc)) == 2


def test_la_frontera_corta_al_cruzar_el_sueno():
	# 02:00 → 04:00: cruza las 03:00 → dos piezas.
	base = datetime(2026, 11, 29, 2, 0, tzinfo=timezone.utc)
	turns = [_turn(1, base), _turn(2, base + timedelta(hours=2), "Asistente")]
	segs = segment_turns(turns, rule="sleep", gap_hours=6, sleep_cut="03:00", tz=timezone.utc)
	assert [len(s.turns) for s in segs] == [1, 1]


def test_el_dia_de_sueno_etiqueta_la_madrugada_con_el_dia_anterior():
	# Un turno a las 02:00 pertenece al ciclo que abrió la noche anterior.
	base = datetime(2026, 11, 29, 2, 0, tzinfo=timezone.utc)
	segs = segment_turns([_turn(1, base)], rule="sleep", gap_hours=6, sleep_cut="03:00", tz=timezone.utc)
	assert segs[0].day == "20261128"
	assert segs[0].seg_id.endswith("20261128")


def test_sleep_gap_corta_por_cualquiera_de_los_dos():
	base = datetime(2026, 11, 28, 4, 0, tzinfo=timezone.utc)
	turns = [
		_turn(1, base),
		_turn(2, base + timedelta(hours=8)),  # 04:00 → 12:00: hueco > 6 h sin cruzar 03:00
	]
	assert len(segment_turns(turns, rule="sleep", gap_hours=6, sleep_cut="03:00", tz=timezone.utc)) == 1
	assert (
		len(segment_turns(turns, rule="sleep+gap", gap_hours=6, sleep_cut="03:00", tz=timezone.utc)) == 2
	)


# ── Segunda capa: tope por tamaño (decisión del Operador, 2026-11-29) ────────


def test_max_chars_parte_un_dia_largo_en_frontera_de_turno():
	base = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
	# 10 turnos del mismo día, ~1.000 chars cada uno
	turns = [_turn(i, base + timedelta(minutes=i), text="x" * 1000) for i in range(1, 11)]
	day = segment_turns(turns, rule="day", gap_hours=6)
	assert len(day) == 1  # un solo día: sin la capa intra-día no hay corte
	capped = segment_turns(turns, rule="day", gap_hours=6, max_chars=3000)
	assert len(capped) == 5  # 2 turnos por pieza (~2,1k); 3 no caben en 3k
	assert all(s.chars <= 3000 for s in capped)
	total = sum(len(s.turns) for s in capped)
	assert total == len(turns)  # ningún turno perdido ni duplicado


def test_max_chars_no_corta_nunca_un_turno():
	base = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
	turns = [
		_turn(1, base, text="a" * 500),
		_turn(2, base + timedelta(minutes=1), "Asistente", text="b" * 5000),  # gigante solo
		_turn(3, base + timedelta(minutes=2), text="c" * 500),
	]
	segs = segment_turns(turns, rule="day", gap_hours=6, max_chars=2000)
	assert [len(s.turns) for s in segs] == [1, 1, 1]
	assert segs[1].chars > 2000  # el turno entero se respeta (annotate lo trocea a 8k)


# ── Fixture y andamiaje ──────────────────────────────────────────────────────


def _session(tmp_path: Path) -> SessionView:
	turns = _turns(datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc))
	return SessionView(
		source="opencode",
		session_id="opencode:ses_test",
		dir_rel="2026-08/opencode/opencode-ses_test",
		turns=turns,
		span_days=2.0,
		days=3,
		gaps=2,
	)


def test_export_fixture_escribe_manifest_y_segmentos(tmp_path: Path):
	sessions = build_prototype([_session(tmp_path)], rule="gap", gap_hours=6)
	manifest_path = export_fixture(sessions, tmp_path / "fix", "gap", 6)
	manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
	assert manifest["rule"] == "gap"
	entry = manifest["sessions"][0]
	assert len(entry["segments"]) == 3
	chars_file = 0
	for seg in entry["segments"]:
		text = (tmp_path / "fix" / "ses_test" / seg["file"]).read_text(encoding="utf-8").strip("\n")
		chars_file += len(text)
		assert seg["first_msg"] <= seg["last_msg"]
	assert entry["chars"] > 0


def test_scaffold_whole_y_segments_cubren_lo_mismo(tmp_path: Path):
	from red_pill.memento.agentic.fragments import work_units

	sessions = build_prototype([_session(tmp_path)], rule="gap", gap_hours=6)
	export_fixture(sessions, tmp_path / "fix", "gap", 6)
	manifest = json.loads((tmp_path / "fix" / "manifest.json").read_text(encoding="utf-8"))
	session = manifest["sessions"][0]
	expected = session["chars"]

	for arm in ("whole", "segments", "segments-thread"):
		root = tmp_path / arm
		dir_rel = scaffold_arm(root, session, arm, tmp_path / "fix")
		units = work_units(root / dir_rel)
		got = sum(len(u.content) for u in units)
		if arm == "segments-thread":
			# El hilo AÑADE contexto del segmento anterior: nunca puede perder texto.
			assert got > expected, (arm, got, expected)
			continue
		# Cada frontera entre splits pierde el `\n\n` de unión (2 chars), no contenido.
		assert 0 <= expected - got <= 2 * (len(units) - 1) + 2, (arm, got, expected)
		if arm == "whole":
			assert len(units) == 1
		else:
			assert len(units) == len(session["segments"])

	thread_units = work_units(tmp_path / "segments-thread" / scaffold_arm(tmp_path / "segments-thread", session, "segments-thread", tmp_path / "fix"))
	assert "[!contexto]" not in thread_units[0].content
	assert "[!contexto]" in thread_units[1].content


def test_annotate_session_acepta_el_andamiaje(tmp_path: Path):
	"""Humo sin GPU: el andamiaje entra por la puerta real de `annotate_session`."""
	from red_pill.memento.agentic.annotate import annotate_session

	sessions = build_prototype([_session(tmp_path)], rule="gap", gap_hours=6)
	export_fixture(sessions, tmp_path / "fix", "gap", 6)
	manifest = json.loads((tmp_path / "fix" / "manifest.json").read_text(encoding="utf-8"))
	session = manifest["sessions"][0]
	root = tmp_path / "work"
	dir_rel = scaffold_arm(root, session, "segments", tmp_path / "fix")

	def transport(system: str, user: str, max_tokens: int) -> str:
		# Sirve para extract (text/theme) y para score (i/work_score/social_score).
		return json.dumps(
			[
				{
					"i": 0,
					"text": "Joan me pidió segmentar la sesión.",
					"theme": "trabajo",
					"emotion": "gray",
					"intensity": 0.5,
					"work_score": 0.9,
					"social_score": 0.1,
				}
			]
		)

	annotate_session(root, str(dir_rel), session["session_id"], session["source"], transport, voice_rewrite=False, reason="test")
	notes = sorted((root / dir_rel / "annotate").glob("*.md"))
	assert notes, "annotate no escribió notas"
	head = notes[0].read_text(encoding="utf-8")
	assert 'session_id: "opencode:ses_test"' in head
	assert "Joan me pidió segmentar" in head
