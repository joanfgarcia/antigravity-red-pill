"""Anotación POR PARTES (SESSION-002 / D-15): unidades enteras, sin cerrar la sesión."""

from __future__ import annotations

import json

from red_pill.memento.agentic import annotate_session, work_units
from red_pill.memento.agentic.runner import _annotate_fresh
from scripts.memento_part import _part_node, _ya_hecha
from tests.test_memento_annotate_resume import _Transport, _tree


def _run(root, dir_rel, transport, **kw):
	return annotate_session(root, dir_rel, "s1", "opencode", transport, voice_rewrite=False, **kw)


def _mapa(tmp_path, dir_rel):
	"""Mapa mínimo: 1 ciclo, 2 partes de 2 unidades cada una."""
	units = work_units(tmp_path / dir_rel)
	m = {
		"version": 2,
		"session": "opencode:s1",
		"source": {"source": "opencode", "turns_total": 40, "raw_source": "units"},
		"rule": {"level2": "soft/hard", "soft_chars": 60_000, "hard_chars": 90_000, "bounds": "all"},
		"cycles": [
			{
				"id": "cycle-001",
				"level": "cycle",
				"parent": None,
				"raw": None,
				"turns": [1, 40],
				"chars": sum(len(u.content) for u in units),
				"hash": "sha256:cycle",
				"children": ["part-01", "part-02"],
				"parts": [
					{
						"id": "part-01",
						"level": "part",
						"parent": "cycle-001",
						"raw": None,
						"turns": [1, 20],
						"chars": 100,
						"hash": "sha256:p1",
						"indivisible": False,
						"over_hard": False,
						"units": [u.key for u in units[:2]],
					},
					{
						"id": "part-02",
						"level": "part",
						"parent": "cycle-001",
						"raw": None,
						"turns": [21, 40],
						"chars": 100,
						"hash": "sha256:p2",
						"indivisible": False,
						"over_hard": False,
						"units": [u.key for u in units[2:]],
					},
				],
			}
		],
		"history": [],
	}
	(tmp_path / dir_rel / "cycles.json").write_text(json.dumps(m), encoding="utf-8")
	return m


def test_una_parte_anota_solo_sus_unidades_y_no_cierra_la_sesion(tmp_path):
	dir_rel = _tree(tmp_path, 4)
	mapa = _mapa(tmp_path, dir_rel)
	p1 = _part_node(mapa, "cycle-001/part-01")

	_run(tmp_path, dir_rel, _Transport(), unit_keys=p1["units"], part_id="cycle-001/part-01")
	ann = tmp_path / dir_rel / "annotate"
	assert len(list(ann.glob("*.md"))) == 2  # una nota por unidad
	assert not (ann / "_meta.json").exists()  # la sesión NO está cerrada
	assert (ann / "_parts" / "cycle-001__part-01.json").exists()
	assert _annotate_fresh(tmp_path, dir_rel, "p1:test") is False


def test_la_segunda_parte_reutiliza_el_parcial_de_la_primera(tmp_path):
	dir_rel = _tree(tmp_path, 4)
	mapa = _mapa(tmp_path, dir_rel)
	p1 = _part_node(mapa, "cycle-001/part-01")
	p2 = _part_node(mapa, "cycle-001/part-02")

	_run(tmp_path, dir_rel, _Transport(), unit_keys=p1["units"], part_id="cycle-001/part-01")
	segundo = _Transport()
	_run(tmp_path, dir_rel, segundo, unit_keys=p2["units"], part_id="cycle-001/part-02")
	assert segundo.calls["extract"] == 4  # 2 unidades × (work + social), no las 4
	ann = tmp_path / dir_rel / "annotate"
	assert len(list(ann.glob("*.md"))) == 4
	assert not (ann / "_meta.json").exists()
	parcial = json.loads((ann / "_partial.json").read_text(encoding="utf-8"))
	assert len(parcial["splits"]) == 4  # el parcial acumula las dos partes


def test_el_cierre_escribe_meta_y_poda(tmp_path):
	dir_rel = _tree(tmp_path, 4)
	mapa = _mapa(tmp_path, dir_rel)
	for pid in ("cycle-001/part-01", "cycle-001/part-02"):
		p = _part_node(mapa, pid)
		_run(tmp_path, dir_rel, _Transport(), unit_keys=p["units"], part_id=pid)

	tercero = _Transport()
	_run(tmp_path, dir_rel, tercero)  # cierre: reutiliza splits, no re-extrae
	assert tercero.calls["extract"] == 0
	ann = tmp_path / dir_rel / "annotate"
	meta = json.loads((ann / "_meta.json").read_text(encoding="utf-8"))
	assert meta["notas"] == 4 and not meta.get("degraded")
	assert not (ann / "_partial.json").exists()


def test_ya_hecha_es_idempotente(tmp_path):
	dir_rel = _tree(tmp_path, 4)
	mapa = _mapa(tmp_path, dir_rel)
	p1 = _part_node(mapa, "cycle-001/part-01")
	_run(tmp_path, dir_rel, _Transport(), unit_keys=p1["units"], part_id="cycle-001/part-01")
	assert _ya_hecha(tmp_path, dir_rel, p1, "cycle-001/part-01") is True
	p2 = _part_node(mapa, "cycle-001/part-02")
	assert _ya_hecha(tmp_path, dir_rel, p2, "cycle-001/part-02") is False


def test_ya_hecha_detecta_un_render_nuevo(tmp_path):
	"""Un re-render cambia el material sin cambiar las claves: la parte NO está hecha.

	Medido el 2026-12-14 al arreglar el adaptador opencode: `part_done` miraba
	solo las claves de unidad, así que la parte vieja (anotada sobre un render
	hueco) se daba por buena, nadie la re-anotaba y el cierre se bloqueaba por
	«unidad cambiada» para siempre.
	"""
	dir_rel = _tree(tmp_path, 4)
	mapa = _mapa(tmp_path, dir_rel)
	p1 = _part_node(mapa, "cycle-001/part-01")
	_run(tmp_path, dir_rel, _Transport(), unit_keys=p1["units"], part_id="cycle-001/part-01")
	assert _ya_hecha(tmp_path, dir_rel, p1, "cycle-001/part-01") is True

	split = tmp_path / dir_rel / "memento" / "001-mensajes-0001-0010.md"
	split.write_text(split.read_text(encoding="utf-8") + "\nAsistente: turno nuevo del adaptador.\n", encoding="utf-8")
	assert _ya_hecha(tmp_path, dir_rel, p1, "cycle-001/part-01") is False


def test_ya_hecha_invalida_parte_legacy_sin_unit_hashes_si_cambio_el_material(tmp_path):
	"""Parte anterior a `unit_hashes` (1-dic): la foto es el mapa `cycles.json`.

	Sin el respaldo al mapa, una parte legacy se daba por hecha para siempre
	aunque el material hubiera cambiado, y `close_from_parts` la bloqueaba por
	«unidad cambiada» (ses_dd2a82, 1-dic → 2-dic).
	"""
	import hashlib

	dir_rel = _tree(tmp_path, 4)
	mapa = _mapa(tmp_path, dir_rel)
	mapa["unit_hashes"] = {u.key: "sha256:" + hashlib.sha256(u.content.encode("utf-8")).hexdigest() for u in work_units(tmp_path / dir_rel)}
	(tmp_path / dir_rel / "cycles.json").write_text(json.dumps(mapa), encoding="utf-8")
	p1 = _part_node(mapa, "cycle-001/part-01")

	_run(tmp_path, dir_rel, _Transport(), unit_keys=p1["units"], part_id="cycle-001/part-01")
	ficha = tmp_path / dir_rel / "annotate" / "_parts" / "cycle-001__part-01.json"
	data = json.loads(ficha.read_text(encoding="utf-8"))
	data.pop("unit_hashes", None)
	ficha.write_text(json.dumps(data), encoding="utf-8")
	assert _ya_hecha(tmp_path, dir_rel, p1, "cycle-001/part-01") is True

	split = tmp_path / dir_rel / "memento" / "001-mensajes-0001-0010.md"
	split.write_text(split.read_text(encoding="utf-8") + "\nAsistente: turno nuevo del adaptador.\n", encoding="utf-8")
	assert _ya_hecha(tmp_path, dir_rel, p1, "cycle-001/part-01") is False


def test_el_cierre_no_se_fia_del_mapa_rancio(tmp_path):
	"""El contrato es el hash guardado en la parte; el mapa puede quedar viejo.

	Tras un re-render, `cycles.json` conserva los `unit_hashes` del render
	anterior. Si el cierre prioriza el mapa, una parte ya re-anotada con el
	material nuevo queda bloqueada por «unidad cambiada» (2026-12-14).
	"""
	from red_pill.memento.agentic.annotate import close_from_parts

	dir_rel = _tree(tmp_path, 4)
	mapa = _mapa(tmp_path, dir_rel)
	for pid in ("cycle-001/part-01", "cycle-001/part-02"):
		p = _part_node(mapa, pid)
		_run(tmp_path, dir_rel, _Transport(), unit_keys=p["units"], part_id=pid)

	cj = tmp_path / dir_rel / "cycles.json"
	data = json.loads(cj.read_text(encoding="utf-8"))
	data["unit_hashes"] = {k: "sha256:rancio" for k in (data.get("unit_hashes") or {"x": 0})}
	cj.write_text(json.dumps(data), encoding="utf-8")

	close_from_parts(tmp_path, dir_rel, "s1", "opencode")
	meta = json.loads((tmp_path / dir_rel / "annotate" / "_meta.json").read_text(encoding="utf-8"))
	assert meta["notas"] == 4


def test_el_cierre_hereda_el_contrato_sin_task(tmp_path, monkeypatch):
	"""Sin RP_LLM_TASK el engine del daemon no es fiable: el cierre NO resetea.

	Medido 30-nov en el A/B: el finalize selló granite, tiró el parcial de K2 y
	re-anotó (39 notas → 34, 3 min de GPU por nada).
	"""
	from red_pill.memento.agentic import runtime

	monkeypatch.delenv("RP_LLM_TASK", raising=False)
	monkeypatch.setattr(runtime, "_LAST_SERVED", None, raising=False)
	monkeypatch.setattr(runtime, "engine_id", lambda: "k2_horizon_7b")
	dir_rel = _tree(tmp_path, 4)
	mapa = _mapa(tmp_path, dir_rel)
	for pid in ("cycle-001/part-01", "cycle-001/part-02"):
		p = _part_node(mapa, pid)
		_run(tmp_path, dir_rel, _Transport(), unit_keys=p["units"], part_id=pid)

	# El daemon ahora sirve otro modelo (engine_id ≠ contrato del parcial).
	monkeypatch.setattr(runtime, "engine_id", lambda: "granite_4_2_8b")
	cierre = _Transport()
	_run(tmp_path, dir_rel, cierre)
	assert cierre.calls["extract"] == 0  # reutiliza el parcial, no re-extrae
	meta = json.loads((tmp_path / dir_rel / "annotate" / "_meta.json").read_text(encoding="utf-8"))
	assert meta["engine"] == "k2_horizon_7b"


def test_la_poda_en_modo_parte_es_acotada(tmp_path):
	"""Re-anotar una parte borra SUS huérfanas, no las de las demás partes.

	Medido en el escalón 2: 433 ficheros para 261 notas (duplicados de la misma
	parte) porque la poda global no corre en modo parte.
	"""
	dir_rel = _tree(tmp_path, 4)
	mapa = _mapa(tmp_path, dir_rel)
	ann = tmp_path / dir_rel / "annotate"
	ann.mkdir(exist_ok=True)
	# Huérfanas: 001-* pertenece a la parte 1 (unidad 0001-0010); 003-* a la parte 2.
	(ann / "001-vieja.md").write_text("---\ntitle: vieja\n---\n\nvieja\n", encoding="utf-8")
	(ann / "003-otra-parte.md").write_text("---\ntitle: otra\n---\n\notra\n", encoding="utf-8")

	p1 = _part_node(mapa, "cycle-001/part-01")
	_run(tmp_path, dir_rel, _Transport(), unit_keys=p1["units"], part_id="cycle-001/part-01")

	assert not (ann / "001-vieja.md").exists()  # huérfana de ESTA parte: fuera
	assert (ann / "003-otra-parte.md").exists()  # de otra parte: intacta


def test_parte_con_unidad_sin_split_falla_en_vez_de_anotar_el_resto(tmp_path):
	"""1-dic: el mapa puede quedar una unidad por detrás del render (0054-0079
	frente a 0054-0080). Antes se anotaba el resto y la hoja se sellaba completa
	—la cobertura caía al 63 % y solo el invariante lo veía."""
	import pytest

	dir_rel = _tree(tmp_path, 4)
	_run(tmp_path, dir_rel, _Transport())
	with pytest.raises(ValueError, match="sin split"):
		_run(
			tmp_path,
			dir_rel,
			_Transport(),
			unit_keys=["0001-0010", "9999-9999"],
			part_id="cycle-001/part-01",
		)


def test_parte_vacia_explicita_se_cierra_sin_notas(tmp_path):
	"""0 notas por extracción limpia (`[]`) no es un fallo: se marca `empty`,
	se distingue de un pase roto y el cierre lo acepta."""
	from red_pill.memento.agentic.annotate import close_from_parts

	dir_rel = _tree(tmp_path, 4)
	dist = tmp_path / dir_rel / "distill"
	dist.mkdir()
	for i in range(1, 5):
		(dist / f"{i:03d}-polaroid.md").write_text("---\ntitle: p\n---\n\nmaterial\n", encoding="utf-8")
	def vacio(system, user, max_tokens):
		return "[]"

	mapa = _mapa(tmp_path, dir_rel)
	for pid in ("cycle-001/part-01", "cycle-001/part-02"):
		p = _part_node(mapa, pid)
		_run(tmp_path, dir_rel, vacio, unit_keys=p["units"], part_id=pid)
		node = json.loads((tmp_path / dir_rel / "annotate" / "_parts" / (pid.replace("/", "__") + ".json")).read_text(encoding="utf-8"))
		assert node["notas"] == 0 and node["empty"] is True and node["degraded"] is False

	close_from_parts(tmp_path, dir_rel, "opencode:s1", "opencode")
	meta = json.loads((tmp_path / dir_rel / "annotate" / "_meta.json").read_text(encoding="utf-8"))
	assert meta["notas"] == 0
	assert meta["empty"] is True and meta["empty_reason"] == "no_significant_ideas"
	assert meta["polaroid_missing"] == []


def test_part_done_tolera_otro_motor_salvo_estricto(tmp_path, monkeypatch):
	"""El motor es procedencia, no frescura (1-dic).

	Un delta no puede re-anotar la sesión entera porque el pase use otro motor
	(medido: 45 notas rehechas). Con `MEMENTO_PART_DONE_STRICT` el contrato
	estricto vuelve para migraciones deliberadas (la guarda de MECH-001).
	"""
	import red_pill.config as cfg

	dir_rel = _tree(tmp_path, 4)
	mapa = _mapa(tmp_path, dir_rel)
	p1 = _part_node(mapa, "cycle-001/part-01")
	_run(tmp_path, dir_rel, _Transport(), unit_keys=p1["units"], part_id="cycle-001/part-01")

	# Otro motor: se conserva (por defecto) y con estricto se rechaza.
	monkeypatch.setattr(cfg, "MEMENTO_PART_DONE_STRICT", False, raising=False)
	assert _ya_hecha(tmp_path, dir_rel, p1, "cycle-001/part-01", engine="otro_motor") is True
	monkeypatch.setattr(cfg, "MEMENTO_PART_DONE_STRICT", True, raising=False)
	assert _ya_hecha(tmp_path, dir_rel, p1, "cycle-001/part-01", engine="otro_motor") is False


class _TruncaLaPrimera:
	"""La unidad del split 1 se queda sin presupuesto; las demás anotan normal."""

	def __init__(self):
		from red_pill.memento.agentic.runtime import TruncatedResponseError

		self._err = TruncatedResponseError

	def __call__(self, system, user, max_tokens):
		from tests.test_memento_annotate_resume import ANNOTATE_SOCIAL_SYSTEM, ANNOTATE_WORK_SYSTEM

		if system == ANNOTATE_WORK_SYSTEM and "split 1." in user:
			raise self._err("finish_reason=length")
		if system == ANNOTATE_SOCIAL_SYSTEM:
			return "[]"
		return _Transport()(system, user, max_tokens)


def test_una_unidad_truncada_acumula_tries_y_el_exito_lo_resetea(tmp_path):
	"""1-dic: en modo parte `tries` no existía y la deuda dolía 3,0 para siempre.

	El informe leía `tries=1` en cada noche aunque el nocturno reintentara la
	misma unidad sin cambio: el contador que hace escalar el dolor (y encender
	`stuck`) tiene que vivir en el nodo de la parte.
	"""
	dir_rel = _tree(tmp_path, 4)
	mapa = _mapa(tmp_path, dir_rel)
	p1 = _part_node(mapa, "cycle-001/part-01")
	nodo = tmp_path / dir_rel / "annotate" / "_parts" / "cycle-001__part-01.json"

	for esperado in (1, 2):
		_run(tmp_path, dir_rel, _TruncaLaPrimera(), unit_keys=p1["units"], part_id="cycle-001/part-01")
		data = json.loads(nodo.read_text(encoding="utf-8"))
		assert data["degraded"] is True
		assert data["failed_units"] == ["0001-0010"]
		assert data["tries"] == {"0001-0010": esperado}

	# Reintento sano: la parte deja de estar herida y el contador se va con ella.
	_run(tmp_path, dir_rel, _Transport(), unit_keys=p1["units"], part_id="cycle-001/part-01")
	data = json.loads(nodo.read_text(encoding="utf-8"))
	assert data["degraded"] is False and not data.get("failed_units")
	assert not data.get("tries")


def test_seal_wound_cuenta_los_intentos_que_abortan(tmp_path):
	"""El nocturno anota por `memento_part --part`: si aborta, el nodo lo escribe
	`_seal_wound`. Sin contador, una herida que nunca se cura dolía 3,0 cada
	noche (`tries` leído siempre como 1) y el bucle era invisible."""
	from scripts.memento_part import _seal_wound

	dir_rel = _tree(tmp_path, 4)
	for esperado in (1, 2, 3):
		nodo = _seal_wound(tmp_path, dir_rel, "cycle-001/part-01", ["0001-0010", "0011-0020"], "k2", "p1:x", RuntimeError("respuesta sin array de ideas"))
		assert nodo["degraded"] is True
		assert nodo["tries"] == {"0001-0010": esperado, "0011-0020": esperado}
		assert "respuesta sin array" in nodo["error"]
	en_disco = json.loads((tmp_path / dir_rel / "annotate" / "_parts" / "cycle-001__part-01.json").read_text(encoding="utf-8"))
	assert en_disco == nodo


def test_ya_hecha_invalida_parte_legacy_cuando_el_mapa_se_reconstruyo(tmp_path):
	"""Mapa reconstruido (`unit_hashes_prev`): la foto de una parte legacy es la
	del mapa ANTERIOR; compararla con el mapa fresco la daba por hecha sin
	re-anotar (ses_dd2a82, 17-dic: 3 notas / cobertura 7,6 % cada noche)."""
	import hashlib

	dir_rel = _tree(tmp_path, 4)
	mapa = _mapa(tmp_path, dir_rel)
	uh = {u.key: "sha256:" + hashlib.sha256(u.content.encode("utf-8")).hexdigest() for u in work_units(tmp_path / dir_rel)}
	mapa["unit_hashes"] = uh
	(tmp_path / dir_rel / "cycles.json").write_text(json.dumps(mapa), encoding="utf-8")
	p1 = _part_node(mapa, "cycle-001/part-01")
	_run(tmp_path, dir_rel, _Transport(), unit_keys=p1["units"], part_id="cycle-001/part-01")
	ficha = tmp_path / dir_rel / "annotate" / "_parts" / "cycle-001__part-01.json"
	data = json.loads(ficha.read_text(encoding="utf-8"))
	data.pop("unit_hashes", None)
	ficha.write_text(json.dumps(data), encoding="utf-8")

	mapa["unit_hashes_prev"] = {k: "sha256:render-viejo" for k in uh}
	(tmp_path / dir_rel / "cycles.json").write_text(json.dumps(mapa), encoding="utf-8")
	assert _ya_hecha(tmp_path, dir_rel, p1, "cycle-001/part-01") is False

	mapa["unit_hashes_prev"] = dict(uh)
	(tmp_path / dir_rel / "cycles.json").write_text(json.dumps(mapa), encoding="utf-8")
	assert _ya_hecha(tmp_path, dir_rel, p1, "cycle-001/part-01") is True


def test_parte_legacy_whole_index_invalida_si_cambio_el_input_hash(tmp_path):
	"""Sesión whole (`index` es todo el cuerpo) con mapa ya reconstruido sin
	`unit_hashes_prev` (ses_dd2a82, 17-dic): el `input_hash` de la parte legacy
	delata que sus notas son de un render anterior del index."""
	import hashlib

	from red_pill.memento.agentic.annotate import session_input_hash
	from red_pill.memento.cycles import part_done

	dir_rel = "2026-01/opencode/ses_x"
	base = tmp_path / dir_rel
	(base / "memento").mkdir(parents=True)
	(base / "annotate" / "_parts").mkdir(parents=True)
	(base / "memento" / "index.md").write_text("# index\n\ncontenido nuevo del render\n", encoding="utf-8")
	uh = {u.key: "sha256:" + hashlib.sha256(u.content.encode("utf-8")).hexdigest() for u in work_units(base)}
	(base / "cycles.json").write_text(json.dumps({"unit_hashes": uh}), encoding="utf-8")
	ficha = base / "annotate" / "_parts" / "cycle-001__part-01.json"
	legacy = {"part": "cycle-001/part-01", "units": ["index"], "notas": 3, "engine": "k2", "prompt": "p1:x", "input_hash": "hash-de-render-viejo", "at": "2026-12-01T07:06:12+00:00"}
	ficha.write_text(json.dumps(legacy), encoding="utf-8")
	part = {"units": ["index"]}
	assert part_done(tmp_path, dir_rel, part, "cycle-001/part-01") is False

	hoy, _ = session_input_hash(tmp_path, dir_rel, [])
	legacy["input_hash"] = hoy
	ficha.write_text(json.dumps(legacy), encoding="utf-8")
	assert part_done(tmp_path, dir_rel, part, "cycle-001/part-01") is True
