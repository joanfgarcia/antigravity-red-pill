"""Auditoría de calidad de annotate: umbrales, fugas y deriva (sin GPU)."""

from pathlib import Path

from scripts.memento_quality_audit import NoteAudit, audit_session, judge


def _audit(notes: int = 100, p50: float = 200.0, input_chars: int = 100_000, **kw) -> NoteAudit:
	engines = kw.pop("engines", ["k2_horizon_7b"])
	return NoteAudit(session_id="opencode:ses_test", notes=notes, p50=p50, input_chars=input_chars, engines=engines, **kw)


def test_sano_pasa():
	v = judge([_audit()])
	assert v.level == "ok", v.reasons
	assert v.code == 0


def test_bio_leak_es_fallo():
	v = judge([_audit(bio_leaks=1)])
	assert v.level == "fail"
	assert any("bio_leaks" in r for r in v.reasons)
	assert v.code == 2


def test_json_en_el_cuerpo_es_fallo():
	v = judge([_audit(json_leaks=1)])
	assert v.level == "fail"


def test_metadatos_y_dedup_avisan():
	v = judge([_audit(meta_leaks=2, dedup_colapsable=5)])
	assert v.level == "warn"
	assert {"meta_leaks=2", "dedup=5.0%"} <= set(v.reasons)


def test_longitud_y_densidad_fuera_de_rango():
	assert judge([_audit(p50=900)]).level == "warn"
	assert judge([_audit(notes=10, input_chars=100_000)]).level == "warn"  # 0,1 notas/1k
	assert judge([_audit(notes=500, input_chars=100_000)]).level == "warn"  # 5 notas/1k


def test_coro_unscored_engine():
	v = judge([_audit(coro_leaks=2, unscored=3, engines=["bonsai_25_27b"])])
	assert v.level == "warn"
	assert any("coro_leaks" in r for r in v.reasons)
	assert any("sin_puntuar" in r for r in v.reasons)
	assert any("engine" in r for r in v.reasons)


def test_deriva_de_p50_frente_a_la_anterior():
	v = judge([_audit(notes=300, p50=300)], previous={"p50": 200})
	assert v.level == "warn"
	assert any("deriva_p50" in r for r in v.reasons)
	# con poca muestra no se juzga deriva
	assert judge([_audit(notes=50, p50=300, input_chars=25_000)], previous={"p50": 200}).level == "ok"


def _session(tmp_path: Path, notes: list[str]) -> dict:
	session = tmp_path / "2026-11" / "opencode" / "opencode-ses_test"
	(session / "memento").mkdir(parents=True)
	(session / "memento" / "index.md").write_text("## 2026-11-01 10:00:00 — Usuario\nhola\n", encoding="utf-8")
	(session / "annotate").mkdir()
	for i, body in enumerate(notes, start=1):
		(session / "annotate" / f"{i:03d}-nota.md").write_text(
			f"---\nsession_id: opencode:ses_test\nwork_score: 0.9\nengine: k2_horizon_7b\n---\n\n{body}\n",
			encoding="utf-8",
		)
	return {"dir": str(session.relative_to(tmp_path)), "session_id": "opencode:ses_test"}


def test_audit_session_detecta_fugas_reales(tmp_path: Path):
	entry = _session(
		tmp_path,
		[
			"Joan me pidió revisar el daemon y anoté el hallazgo con detalle suficiente para que se entienda.",
			'Joan consultó y obtuvo un JSON con `{"turn": 13}` dentro de la prosa: es una cita, no una fuga.',
			'{"turn": 13, "identity_seen": true}',
			"[CORO notify] Recibí un encargo del buzón y lo tomé como tal.",
			"Reporté el resultado por MinionInbox y quedó en la traza del job: es prosa, no fuga.",
			"El sobre `[CORO]` que cité iba con retraso respecto al handshake: cita, no fuga.",
		],
	)
	a = audit_session(tmp_path, entry)
	assert a is not None
	assert a.notes == 6
	assert a.json_leaks == 1  # solo el que EMPIEZA por JSON
	assert a.coro_leaks == 1  # solo el que ABRE con el sobre; la cita no cuenta
	assert a.bio_leaks == 0


def test_bio_leak_no_cuenta_la_mencion_del_rol():
	"""MECH-001 (f): hablar del rol no es copiar la bio (3 falsos positivos reales)."""
	from red_pill.memento.agentic.annotation_quality import is_bio_leak

	prosa = [
		"Me di cuenta de que Joan era el Operador: ingeniero catalán, masculino, y que yo era Aleth, la narradora del Búnker.",
		"Joan, el operador catalán, me explicó los problemas detectados y propuso un orden bottom-up.",
		"Joan me explicó los detalles técnicos y, como narradora del Búnker, compartí la experiencia.",
	]
	for t in prosa:
		assert is_bio_leak(t) is False, t


def test_bio_leak_detecta_la_copia_y_la_presentacion():
	from red_pill.memento.agentic.annotation_quality import is_bio_leak

	bio = "Joan es el Operador: ingeniero catalán (Joan = Juan/John), MASCULINO. Concuerda SIEMPRE en masculino."
	copia = "Joan es el Operador: ingeniero catalán (Joan = Juan/John), MASCULINO. Concuerda SIEMPRE en masculino."
	assert is_bio_leak(copia, bio) is True
	assert is_bio_leak("Soy Aleth, la narradora del Búnker.") is True


def test_coro_solo_si_el_sobre_abre_linea():
	"""MECH-001 (f): citar el sobre o nombrar el canal es prosa, no una fuga."""
	from scripts.memento_quality_audit import _CORO

	assert _CORO.search("El `[CORO] 2 cartas sin abrir` del handshake iba con retraso.") is None
	assert _CORO.search("La sesión dejó contexto vía CORO notify hilo E-a46e76.") is None
	assert _CORO.search("[CORO] 3 cartas sin abrir\n\nresto") is not None
	assert _CORO.search("MENSAJE ENTRE ALMAS:\nhola") is not None
