"""Cierre de una sesión desde sus partes (sin volver a llamar al modelo)."""

from __future__ import annotations

import json

import pytest

from red_pill.memento.agentic.annotate import close_from_parts

_DIR = "2026-01/opencode/ses_x"


def _nota(nnn: str, title: str, sig: float, route: str = "work") -> str:
	return (
		"---\n"
		'session_id: "opencode:ses_x"\n'
		'source: "opencode"\n'
		f'source_lines: "memento/index.md#l1-10"\n'
		f'title: "{title}"\n'
		f"significance: {sig}\n"
		f'dual_route: "{route}"\n'
		"quality_flags: []\n"
		"work_score: 0.7\n"
		"social_score: 0.1\n"
		"---\n\n"
		f"{title} en una frase.\n"
	)


def _sesion(tmp_path):
	base = tmp_path / _DIR
	(base / "memento").mkdir(parents=True)
	(base / "annotate" / "_parts").mkdir(parents=True)
	(base / "memento" / "index.md").write_text("# index\n\ncontenido de la sesión\n", encoding="utf-8")
	for i, key in enumerate(("0001-0002", "0003-0004"), 1):
		(base / "memento" / f"{i:03d}-mensajes-{key}.md").write_text(f"> [!ref] memento/index.md#l1-10\n\nbloque {i}\n", encoding="utf-8")
	mapa = {
		"version": 2,
		"session": "opencode:ses_x",
		"source": {"turns_total": 4, "units_total": 2},
		"rule": {"soft_chars": 1000, "hard_chars": 2000, "bounds": "all"},
		"cycles": [
			{
				"id": "cycle-001",
				"level": "cycle",
				"parent": None,
				"turns": [1, 4],
				"chars": 100,
				"units": ["0001-0002", "0003-0004"],
				"parts": [
					{"id": "part-01", "parent": "cycle-001", "level": "part", "turns": [1, 2], "chars": 50, "units": ["0001-0002"]},
					{"id": "part-02", "parent": "cycle-001", "level": "part", "turns": [3, 4], "chars": 50, "units": ["0003-0004"]},
				],
			}
		],
	}
	from red_pill.memento.agentic.fragments import work_units

	mapa["unit_hashes"] = {
		u.key: "sha256:" + __import__("hashlib").sha256(u.content.encode("utf-8")).hexdigest() for u in work_units(tmp_path / _DIR)
	}
	(base / "cycles.json").write_text(json.dumps(mapa), encoding="utf-8")
	from red_pill.memento.agentic.annotate import session_input_hash

	h, _ = session_input_hash(tmp_path, _DIR, [])
	for pid, unit in (("cycle-001/part-01", "0001-0002"), ("cycle-001/part-02", "0003-0004")):
		(base / "annotate" / "_parts" / (pid.replace("/", "__") + ".json")).write_text(
			json.dumps({"part": pid, "units": [unit], "notas": 1, "engine": "k2_horizon_7b", "prompt": "p1:x", "input_hash": h, "at": "2026-01-01T00:00:00+00:00"}),
			encoding="utf-8",
		)
	(base / "annotate" / "001-uno.md").write_text(_nota("001", "uno", 0.6), encoding="utf-8")
	(base / "annotate" / "002-dos.md").write_text(_nota("002", "dos", 0.4, route="social"), encoding="utf-8")
	(base / "annotate" / "999-huerfana.md").write_text(_nota("999", "huerfana", 0.9), encoding="utf-8")
	(base / "annotate" / "_partial.json").write_text("{}", encoding="utf-8")
	return tmp_path


def test_cierra_sin_modelo_y_poda_huerfanas(tmp_path):
	root = _sesion(tmp_path)
	maxsig = close_from_parts(root, _DIR, "opencode:ses_x", "opencode")
	base = root / _DIR
	meta = json.loads((base / "annotate" / "_meta.json").read_text(encoding="utf-8"))
	assert meta["notas"] == 2
	assert meta["degraded"] is False
	assert meta["failed_splits"] == {}
	assert meta["close_mode"] == "from_parts"
	assert meta["engine"] == "k2_horizon_7b"
	assert meta["splits"] == 2
	assert maxsig == pytest.approx(0.6)
	assert not (base / "annotate" / "_partial.json").exists()
	assert not (base / "annotate" / "999-huerfana.md").exists()


def test_aborta_si_falta_una_parte(tmp_path):
	root = _sesion(tmp_path)
	(root / _DIR / "annotate" / "_parts" / "cycle-001__part-02.json").unlink()
	with pytest.raises(RuntimeError, match="faltan partes"):
		close_from_parts(root, _DIR, "opencode:ses_x", "opencode")


def test_aborta_si_hay_engines_mezclados(tmp_path):
	root = _sesion(tmp_path)
	p = root / _DIR / "annotate" / "_parts" / "cycle-001__part-02.json"
	d = json.loads(p.read_text(encoding="utf-8"))
	d["engine"] = "granite_4_2_8b"
	p.write_text(json.dumps(d), encoding="utf-8")
	with pytest.raises(RuntimeError, match="engines mezclados"):
		close_from_parts(root, _DIR, "opencode:ses_x", "opencode")


def test_cierre_admite_cuarentena_declarada(tmp_path):
	"""Una unidad no anotable deja hueco explícito en _meta, no un degradado."""
	root = _sesion(tmp_path)
	p = root / _DIR / "annotate" / "_parts" / "cycle-001__part-02.json"
	d = json.loads(p.read_text(encoding="utf-8"))
	d["quarantined"] = {"0003-0004": {"reason": "bucle de repetición con K2", "at": "2026-12-01T00:00:00+00:00"}}
	p.write_text(json.dumps(d), encoding="utf-8")
	close_from_parts(root, _DIR, "opencode:ses_x", "opencode")
	meta = json.loads((root / _DIR / "annotate" / "_meta.json").read_text(encoding="utf-8"))
	assert meta["degraded"] is False
	assert meta["failed_splits"] == {}
	assert "0003-0004" in meta["unannotatable"]
	assert meta["unannotatable"]["0003-0004"]["reason"].startswith("bucle")


def test_no_cierra_si_una_parte_esta_degradada(tmp_path):
	root = _sesion(tmp_path)
	p = root / _DIR / "annotate" / "_parts" / "cycle-001__part-02.json"
	d = json.loads(p.read_text(encoding="utf-8"))
	d["degraded"] = True
	d["failed_units"] = ["0003-0004"]
	p.write_text(json.dumps(d), encoding="utf-8")
	with pytest.raises(RuntimeError, match="fallidas sin cuarentena"):
		close_from_parts(root, _DIR, "opencode:ses_x", "opencode")


def test_cierra_si_la_unidad_fallida_esta_en_cuarentena(tmp_path):
	root = _sesion(tmp_path)
	p = root / _DIR / "annotate" / "_parts" / "cycle-001__part-02.json"
	d = json.loads(p.read_text(encoding="utf-8"))
	d["degraded"] = True
	d["failed_units"] = ["0003-0004"]
	d["quarantined"] = {"0003-0004": {"reason": "bucle"}}
	p.write_text(json.dumps(d), encoding="utf-8")
	close_from_parts(root, _DIR, "opencode:ses_x", "opencode")
	meta = json.loads((root / _DIR / "annotate" / "_meta.json").read_text(encoding="utf-8"))
	assert meta["degraded"] is False
	assert "0003-0004" in meta["unannotatable"]


def test_cierre_admite_un_render_que_crecio(tmp_path):
	"""D-02: la parte vieja se anotó en un render anterior y el delta añade al final.

	Lo que invalida una parte es que SU material cambie, no que el render crezca.
	Antes esto abortaba el cierre de todo delta («partes de otro render»).
	"""
	root = _sesion(tmp_path)
	close_from_parts(root, _DIR, "opencode:ses_x", "opencode")
	# El render crece por el final (turno nuevo + su split).
	idx = root / _DIR / "memento" / "index.md"
	idx.write_text(idx.read_text(encoding="utf-8") + "## 2026-01-02 10:00:00 — Usuario\n\nnuevo turno\n", encoding="utf-8")
	(root / _DIR / "memento" / "003-mensajes-0005-0006.md").write_text(
		"> [!ref] memento/index.md#l20-22\n\nnuevo turno\n", encoding="utf-8"
	)

	close_from_parts(root, _DIR, "opencode:ses_x", "opencode")  # no lanza


def test_cierre_rechaza_una_unidad_cambiada(tmp_path):
	"""Si el material de la parte cambió de verdad, el cierre sigue negándose."""
	root = _sesion(tmp_path)
	split = root / _DIR / "memento" / "001-mensajes-0001-0002.md"
	split.write_text("> [!ref] memento/index.md#l1-10\n\nbloque REESCRITO\n", encoding="utf-8")
	with pytest.raises(RuntimeError, match="unidad cambiada"):
		close_from_parts(root, _DIR, "opencode:ses_x", "opencode")


def test_cierra_con_prompts_mezclados_y_deja_la_procedencia(tmp_path):
	"""2-dic (`ddf62`): un salto de prompt entre partes no invalida el material.

	Una parte se anotó antes del bump (S-05) y las demás después. Abortar dejaba
	la sesión bloqueada para siempre, con 46 notas en disco que `_meta` no
	declaraba. Se cierra; la versión que sella es la VIGENTE (frescura) y la
	procedencia real queda en `annotate_prompt_versions`.
	"""
	from red_pill.memento.agentic import runtime

	root = _sesion(tmp_path)
	p = root / _DIR / "annotate" / "_parts" / "cycle-001__part-02.json"
	d = json.loads(p.read_text(encoding="utf-8"))
	d["prompt"] = "p1:viejita"
	p.write_text(json.dumps(d), encoding="utf-8")

	close_from_parts(root, _DIR, "opencode:ses_x", "opencode")
	meta = json.loads((root / _DIR / "annotate" / "_meta.json").read_text(encoding="utf-8"))

	assert meta["notas"] == 2
	assert meta["annotate_prompt_versions"] == ["p1:viejita", "p1:x"]
	assert meta["annotate_prompt_version"] == runtime.annotate_prompt_version()


def test_cierre_bloquea_parte_legacy_tras_reconstruir_el_mapa(tmp_path):
	"""Tras un rebuild (`unit_hashes_prev`), una parte sin `unit_hashes` propios
	no se puede validar contra el mapa fresco: debe re-anotarse, no cerrar."""
	root = _sesion(tmp_path)
	cj = root / _DIR / "cycles.json"
	mapa = json.loads(cj.read_text(encoding="utf-8"))
	mapa["unit_hashes_prev"] = {k: "sha256:render-viejo" for k in (mapa.get("unit_hashes") or {})}
	cj.write_text(json.dumps(mapa), encoding="utf-8")
	with pytest.raises(RuntimeError, match="partes de otro render"):
		close_from_parts(root, _DIR, "opencode:ses_x", "opencode")
