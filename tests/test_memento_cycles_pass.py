"""Adopción del pase por ciclos (T-01): enrutado, expansión y cierre."""

from __future__ import annotations

import json
from pathlib import Path

from red_pill.memento.agentic import cycles_pass

_DIR = "2026-01/opencode/ses_x"


def _mapa():
	return {
		"version": 2,
		"session": "opencode:ses_x",
		"source": {"turns_total": 4},
		"rule": {"soft_chars": 1000, "hard_chars": 2000, "bounds": "all"},
		"cycles": [
			{
				"id": "cycle-001",
				"level": "cycle",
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


class _Registry:
	def __init__(self, dir_rel=_DIR):
		self.dir_rel = dir_rel

	def get(self, source, sid):
		return {"dir": self.dir_rel}


def _part_file(root: Path, part_id: str, unit: str, **extra):
	p = root / _DIR / "annotate" / "_parts" / (part_id.replace("/", "__") + ".json")
	p.parent.mkdir(parents=True, exist_ok=True)
	data = {"part": part_id, "units": [unit], "notas": 1, "engine": "k2_horizon_7b", "prompt": "p1:x", "input_hash": "h"}
	data.update(extra)
	p.write_text(json.dumps(data), encoding="utf-8")


def test_expande_solo_hojas_pendientes(tmp_path, monkeypatch):
	base = tmp_path / _DIR
	(base / "annotate" / "_parts").mkdir(parents=True)
	(base / "cycles.json").write_text(json.dumps(_mapa()), encoding="utf-8")
	_part_file(tmp_path, "cycle-001/part-01", "0001-0002")
	monkeypatch.setattr(cycles_pass, "ensure_map", lambda *a, **k: True)
	from red_pill.memento.agentic import runtime

	monkeypatch.setattr(runtime, "served_engine", lambda: "k2_horizon_7b")
	monkeypatch.setattr(runtime, "annotate_prompt_version", lambda: "p1:x")
	items = cycles_pass.pending_part_items(tmp_path, _Registry(), [("opencode", "ses_x", "annotate")])
	assert items == ["opencode:ses_x#cycle-001/part-02"]


def test_sin_mapa_cae_a_la_sesion_entera(tmp_path, monkeypatch):
	monkeypatch.setattr(cycles_pass, "ensure_map", lambda *a, **k: False)
	items = cycles_pass.pending_part_items(tmp_path, _Registry(), [("opencode", "ses_x", "annotate")])
	assert items == ["opencode:ses_x"]


def test_una_hoja_pendiente_por_fallida(tmp_path, monkeypatch):
	base = tmp_path / _DIR
	(base / "annotate" / "_parts").mkdir(parents=True)
	(base / "cycles.json").write_text(json.dumps(_mapa()), encoding="utf-8")
	_part_file(tmp_path, "cycle-001/part-01", "0001-0002", degraded=True, failed_units=["0001-0002"])
	_part_file(tmp_path, "cycle-001/part-02", "0003-0004")
	monkeypatch.setattr(cycles_pass, "ensure_map", lambda *a, **k: True)
	from red_pill.memento.agentic import runtime

	monkeypatch.setattr(runtime, "served_engine", lambda: "k2_horizon_7b")
	monkeypatch.setattr(runtime, "annotate_prompt_version", lambda: "p1:x")
	items = cycles_pass.pending_part_items(tmp_path, _Registry(), [("opencode", "ses_x", "annotate")])
	assert items == ["opencode:ses_x#cycle-001/part-01"]


def test_una_hoja_herida_agota_intentos_y_deja_de_gastar_gpu(tmp_path, monkeypatch):
	"""S-06: el reintento de una hoja herida es acotado (`MEMENTO_PART_MAX_TRIES`)."""
	base = tmp_path / _DIR
	(base / "annotate" / "_parts").mkdir(parents=True)
	(base / "cycles.json").write_text(json.dumps(_mapa()), encoding="utf-8")
	_part_file(tmp_path, "cycle-001/part-01", "0001-0002", degraded=True, failed_units=["0001-0002"], tries={"0001-0002": 3})
	_part_file(tmp_path, "cycle-001/part-02", "0003-0004")
	monkeypatch.setattr(cycles_pass, "ensure_map", lambda *a, **k: True)
	from red_pill.memento.agentic import runtime

	monkeypatch.setattr(runtime, "served_engine", lambda: "k2_horizon_7b")
	monkeypatch.setattr(runtime, "annotate_prompt_version", lambda: "p1:x")
	items = cycles_pass.pending_part_items(tmp_path, _Registry(), [("opencode", "ses_x", "annotate")])
	assert items == []


def test_annotate_by_parts_hoja_y_cierre(monkeypatch):
	calls = []
	monkeypatch.setattr(cycles_pass, "ensure_map", lambda *a, **k: True)
	monkeypatch.setattr(cycles_pass, "_run", lambda args, **k: calls.append(args) or 0)

	assert cycles_pass.annotate_by_parts(Path("/r"), "opencode", "ses_x", _DIR, part_id="cycle-001/part-01") == 0
	assert len(calls) == 1 and "--part" in calls[0] and "cycle-001/part-01" in calls[0]

	calls.clear()
	assert cycles_pass.annotate_by_parts(Path("/r"), "opencode", "ses_x", _DIR) == 0
	assert "--all" in calls[0] and "--close-from-parts" in calls[1]


def test_una_parte_fallida_no_cierra(monkeypatch):
	calls = []

	def fake_run(args, **k):
		calls.append(args)
		return 1 if "--all" in args else 0

	monkeypatch.setattr(cycles_pass, "ensure_map", lambda *a, **k: True)
	monkeypatch.setattr(cycles_pass, "_run", fake_run)
	assert cycles_pass.annotate_by_parts(Path("/r"), "opencode", "ses_x", _DIR) == 1
	assert not any("--close-from-parts" in c for c in calls)


def test_ensure_map_no_contamina_el_stdout_del_discover(tmp_path, monkeypatch):
	base = tmp_path / "2026-01/opencode/ses_x"
	base.mkdir(parents=True)
	calls = []

	def fake_run(args, **k):
		calls.append(k)
		(base / "cycles.json").write_text("{}", encoding="utf-8")
		return 0

	monkeypatch.setattr(cycles_pass, "_run", fake_run)
	assert cycles_pass.ensure_map(tmp_path, "opencode", "ses_x", "2026-01/opencode/ses_x") is True
	assert calls and calls[0].get("quiet") is True


def test_ensure_map_falla_si_el_comando_no_escribe_el_mapa(tmp_path, monkeypatch):
	"""`pi` sale 0 sin escribir mapa: antes el caller creía que existía y moría
	en `memento_part` con "sin cycles.json" en vez de caer al pase whole."""
	monkeypatch.setattr(cycles_pass, "_run", lambda args, **k: 0)
	assert cycles_pass.ensure_map(tmp_path, "pi", "s1", "2026-10/pi/s1") is False


def _split(tmp_path, dir_rel, name):
	mdir = tmp_path / dir_rel / "memento"
	mdir.mkdir(parents=True, exist_ok=True)
	(mdir / name).write_text("> [!ref] memento/index.md#l1-10\ncontenido\n", encoding="utf-8")


def test_refresh_map_reconstruye_si_el_mapa_tiene_una_unidad_huerfana(tmp_path, monkeypatch):
	"""1-dic: el mapa pedía 0054-0079 y el render ya era 0054-0080. La hoja
	anotaba solo el resto en silencio; el discover debe realinear el mapa."""
	_split(tmp_path, _DIR, "001-mensajes-0001-0010.md")
	monkeypatch.setattr(
		cycles_pass,
		"load_map",
		lambda root, d: {"cycles": [{"parts": [{"units": ["0001-0010", "0054-0079"]}]}]},
	)
	llamadas = []
	monkeypatch.setattr(cycles_pass, "_rebuild_map", lambda *a, **k: llamadas.append(a) or True)
	assert cycles_pass.refresh_map(tmp_path, "opencode", "ses_x", _DIR) is True
	assert llamadas


def test_refresh_map_no_toca_el_mapa_si_las_unidades_cuadran(tmp_path, monkeypatch):
	import hashlib

	_split(tmp_path, _DIR, "001-mensajes-0001-0010.md")
	uh = "sha256:" + hashlib.sha256(b"contenido").hexdigest()
	monkeypatch.setattr(
		cycles_pass,
		"load_map",
		lambda root, d: {"cycles": [{"parts": [{"units": ["0001-0010"]}]}], "unit_hashes": {"0001-0010": uh}},
	)
	llamadas = []
	monkeypatch.setattr(cycles_pass, "_rebuild_map", lambda *a, **k: llamadas.append(a) or True)
	assert cycles_pass.refresh_map(tmp_path, "opencode", "ses_x", _DIR) is True
	assert not llamadas


def test_refresh_map_reconstruye_sesion_whole_si_el_index_cambio(tmp_path, monkeypatch):
	"""Sesión sin splits (`index` como única unidad): un index reescrito tras
	anotar deja el mapa viejo sin foto. Antes el fallback whole se saltaba el
	chequeo y la sesión no se re-anotaba (hueco 69-149, ses_d90e51fa)."""
	mdir = tmp_path / _DIR / "memento"
	mdir.mkdir(parents=True)
	(mdir / "index.md").write_text(
		"---\nsession_id: opencode:ses_x\n---\n\n# ses_x\n\n## 2026-01-01 — Usuario\nhola\n## 2026-01-01 — Asistente\nrespuesta\n",
		encoding="utf-8",
	)
	monkeypatch.setattr(
		cycles_pass,
		"load_map",
		lambda root, d: {
			"cycles": [{"parts": [{"units": ["index"]}]}],
			"unit_hashes": {"index": "sha256:viejo"},
			"source": {"index_hash": "viejo", "turns_total": 1},
		},
	)
	llamadas = []
	monkeypatch.setattr(cycles_pass, "_rebuild_map", lambda *a, **k: llamadas.append(a) or True)
	assert cycles_pass.refresh_map(tmp_path, "opencode", "ses_x", _DIR) is True
	assert llamadas


def test_refresh_map_respeta_sesion_whole_con_mapa_vigente(tmp_path, monkeypatch):
	from red_pill.memento.agentic.annotate import session_input_hash

	mdir = tmp_path / _DIR / "memento"
	mdir.mkdir(parents=True)
	(mdir / "index.md").write_text(
		"---\nsession_id: opencode:ses_x\n---\n\n# ses_x\n\n## 2026-01-01 — Usuario\nhola\n",
		encoding="utf-8",
	)
	index_hash, _ = session_input_hash(tmp_path, _DIR, [])
	monkeypatch.setattr(
		cycles_pass,
		"load_map",
		lambda root, d: {
			"cycles": [{"parts": [{"units": ["index"]}]}],
			"source": {"index_hash": index_hash, "turns_total": 1},
		},
	)
	llamadas = []
	monkeypatch.setattr(cycles_pass, "_rebuild_map", lambda *a, **k: llamadas.append(a) or True)
	assert cycles_pass.refresh_map(tmp_path, "opencode", "ses_x", _DIR) is True
	assert not llamadas


def test_refresh_map_anade_el_delta_y_es_idempotente(tmp_path):
	"""El mapa es una foto: si el detector ve un append, la unidad nueva entra
	en el mapa ANTES del fan-out; una segunda pasada no duplica la parte."""
	from red_pill.memento.cycles import turn_line_ranges
	from tests.test_memento_delta import _index, _meta, _sesion

	turns = [("Usuario", "hola"), ("Asistente", "respuesta")]
	base, _mapa, text, total = _sesion(tmp_path, turns)
	_meta(base, text, total)
	nuevo = _index(turns + [("Usuario", "sigo")])
	(base / "memento" / "index.md").write_text(nuevo, encoding="utf-8")
	ranges = turn_line_ranges(nuevo)
	a, b = ranges[-1]
	(base / "memento" / f"003-mensajes-{a:04d}-{b:04d}.md").write_text(f"> [!ref] memento/index.md#l{a}-{b}\n\nsigo\n", encoding="utf-8")

	assert cycles_pass.refresh_map(tmp_path, "opencode", "ses_x", _DIR) is True
	m1 = json.loads((base / "cycles.json").read_text(encoding="utf-8"))
	keys1 = cycles_pass._map_unit_keys(m1)
	assert len(keys1) == 3
	partes1 = len(m1["cycles"][-1]["parts"])

	assert cycles_pass.refresh_map(tmp_path, "opencode", "ses_x", _DIR) is True
	m2 = json.loads((base / "cycles.json").read_text(encoding="utf-8"))
	assert cycles_pass._map_unit_keys(m2) == keys1
	assert len(m2["cycles"][-1]["parts"]) == partes1


def test_refresh_map_reconstruye_si_el_prefijo_cambio(tmp_path, monkeypatch):
	from tests.test_memento_delta import _meta, _sesion

	turns = [("Usuario", "hola"), ("Asistente", "respuesta")]
	base, _mapa, text, total = _sesion(tmp_path, turns)
	_meta(base, text, total)
	(base / "memento" / "index.md").write_text(text.replace("hola", "adios"), encoding="utf-8")
	llamadas = []
	monkeypatch.setattr(cycles_pass, "_rebuild_map", lambda *a, **k: llamadas.append(a) or True)
	assert cycles_pass.refresh_map(tmp_path, "opencode", "ses_x", _DIR) is True
	assert llamadas


def test_rebuild_map_guarda_la_foto_previa_para_partes_legacy(tmp_path, monkeypatch):
	base = tmp_path / _DIR
	base.mkdir(parents=True)
	viejo = {"version": 2, "session": "opencode:ses_x", "unit_hashes": {"index": "sha256:viejo"}}
	(base / "cycles.json").write_text(json.dumps(viejo), encoding="utf-8")
	nuevo = {**viejo, "unit_hashes": {"index": "sha256:nuevo"}}

	def fake_run(args, **k):
		(base / "cycles.json").write_text(json.dumps(nuevo), encoding="utf-8")
		return 0

	monkeypatch.setattr(cycles_pass, "_run", fake_run)
	assert cycles_pass._rebuild_map(tmp_path, "opencode", "ses_x", _DIR) is True
	mapa = json.loads((base / "cycles.json").read_text(encoding="utf-8"))
	assert mapa["unit_hashes"] == {"index": "sha256:nuevo"}
	assert mapa["unit_hashes_prev"] == {"index": "sha256:viejo"}
	assert list(base.glob("cycles.json.bak-delta-*"))
