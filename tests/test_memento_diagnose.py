"""Diagnóstico de Memento (`scripts/memento_diagnose.py`) — estado y probe.

El probe se prueba con un transporte falso: lo que se valida es que clasifica
como el parser real, que etiqueta el prompt que produjo cada respuesta y que
guarda los crudos. La GPU solo hace falta para el diagnóstico de verdad.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "memento_diagnose.py"
_spec = importlib.util.spec_from_file_location("memento_diagnose", _SCRIPT)
assert _spec and _spec.loader
diag = importlib.util.module_from_spec(_spec)
sys.modules["memento_diagnose"] = diag
_spec.loader.exec_module(diag)

_DIR = "2026-12/opencode/ses_diag"


def _arbol(tmp_path: Path) -> Path:
	"""Sesión mínima en modo parte: mapa de 2 hojas, una herida."""
	base = tmp_path / _DIR
	(base / "memento").mkdir(parents=True)
	(base / "annotate" / "_parts").mkdir(parents=True)
	(base / "memento" / "index.md").write_text("# sesión\n\ncontenido\n", encoding="utf-8")
	for i, key in enumerate(("0001-0002", "0003-0004"), 1):
		(base / "memento" / f"{i:03d}-mensajes-{key}.md").write_text(f"> [!ref] memento/index.md#l1-10\n\nbloque {i}\n", encoding="utf-8")
	mapa = {
		"version": 2,
		"session": "opencode:ses_diag",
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

	mapa["unit_hashes"] = {u.key: "sha256:" + hashlib.sha256(u.content.encode("utf-8")).hexdigest() for u in work_units(tmp_path / _DIR)}
	(base / "cycles.json").write_text(json.dumps(mapa), encoding="utf-8")
	from red_pill.memento.agentic.annotate import session_input_hash

	h, _ = session_input_hash(tmp_path, _DIR, [])
	partes = {
		"cycle-001/part-01": {"units": ["0001-0002"], "engine": "k2_horizon_7b", "prompt": "p1:a", "tries": {"0001-0002": 2}},
		"cycle-001/part-02": {"units": ["0003-0004"], "engine": "k2_horizon_7b", "prompt": "p1:b"},
	}
	for pid, extra in partes.items():
		nodo = {"part": pid, "input_hash": h, "at": "2026-12-02T00:00:00+00:00", "notas": 0, **extra}
		if pid.endswith("part-01"):
			nodo.update({"degraded": True, "failed_units": ["0001-0002"], "error": "ValueError: respuesta sin array de ideas"})
		(base / "annotate" / "_parts" / (pid.replace("/", "__") + ".json")).write_text(json.dumps(nodo), encoding="utf-8")
	# `_meta` viejo: declara menos notas de las que hay, y queda un parcial huérfano.
	(base / "annotate" / "001-uno.md").write_text("---\ntitle: uno\n---\n\nuno\n", encoding="utf-8")
	(base / "annotate" / "002-dos.md").write_text("---\ntitle: dos\n---\n\ndos\n", encoding="utf-8")
	(base / "annotate" / "_meta.json").write_text(json.dumps({"notas": 1, "degraded": True}), encoding="utf-8")
	(base / "annotate" / "_partial.json").write_text("{}", encoding="utf-8")
	return tmp_path


def test_estado_ve_la_herida_los_intentos_y_el_bloqueo(tmp_path):
	fila = diag.diagnose_session(_arbol(tmp_path), _DIR, "opencode", "ses_diag")

	assert fila["heridas"] == {"cycle-001/part-01": 2}
	assert fila["cierre"]["aplica"] is True
	assert fila["cierre"]["ok"] is False
	assert "intentos 2" in fila["cierre"]["blockers"][0]
	assert fila["fresh"] is False
	assert fila["fresh_reason"] in ("prompt distinto", "herida")
	avisos = " | ".join(fila["warnings"])
	assert "repetirá trabajo" in avisos  # _meta 1 vs 2 notas en disco


def _sesion_plana(tmp_path: Path, texto: str) -> Path:
	base = tmp_path / "2026-12/opencode/ses_probe"
	(base / "memento").mkdir(parents=True)
	(base / "memento" / "index.md").write_text("# probe\n", encoding="utf-8")
	(base / "memento" / "001-mensajes-0001-0002.md").write_text(f"> [!ref] memento/index.md#l1-10\n\n{texto}\n", encoding="utf-8")
	return tmp_path


def test_probe_clasifica_objeto_array_y_forma_invalida(tmp_path):
	"""El veredicto sale del parser real, y el prompt que falla queda etiquetado."""
	root = _sesion_plana(tmp_path, "material corto")
	respuestas = iter(
		[
			'{"text": "una idea suelta"}',
			'[{"text": "a"}, {"text": "b"}]',
			'{"text": "Joan dijo "esto" y rompió"}',
			'{"text": "Joan dijo "esto" y rompió"}',
		]
	)

	def falso(system, user, max_tokens):  # noqa: ARG001
		return next(respuestas)

	out = tmp_path / "dossier"
	rep = diag.probe_session(root, "2026-12/opencode/ses_probe", repeat=2, transport=falso, out=out)

	veredictos = [ll["verdict"] for c in rep["chunks"] for ll in c["llamadas"]]
	assert veredictos[0].startswith("objeto-suelto")
	assert veredictos[1].startswith("array(2)")
	assert veredictos[2].startswith("forma-invalida")
	# Etiqueta el prompt REAL del pase (v3 o la que diga el perfil), nunca "?".
	assert all(ll["prompt"] != "?" for c in rep["chunks"] for ll in c["llamadas"])
	assert rep["chunks"][0]["resultado"]["ok"] is True
	assert rep["chunks"][1]["resultado"]["ok"] is False
	assert "sin array" in rep["chunks"][1]["resultado"]["error"]
	# Los crudos quedan en el dossier, uno por llamada de verdad: el fallo del
	# futuro se puede mirar sin volver a reproducirlo.
	llamadas = sum(len(c["llamadas"]) for c in rep["chunks"])
	assert llamadas == 3  # la forma inválida corta la hoja: la 2.ª no llega a social
	assert len(list(out.glob("*.txt"))) == llamadas


def test_parcial_huerfano_solo_cuando_no_hay_herida(tmp_path):
	"""Con una herida abierta el parcial es normal; cerrada, es basura que avisar."""
	root = _arbol(tmp_path)
	p = root / _DIR / "annotate" / "_parts" / "cycle-001__part-01.json"
	d = json.loads(p.read_text(encoding="utf-8"))
	for clave in ("degraded", "failed_units", "error"):
		d.pop(clave, None)
	p.write_text(json.dumps(d), encoding="utf-8")

	fila = diag.diagnose_session(root, _DIR, "opencode", "ses_diag")

	assert any("parcial huérfano" in a for a in fila["warnings"])


def test_sin_mapa_no_se_inventa_un_bloqueo(tmp_path):
	"""Una sesión del pase whole no está "bloqueada": no aplica."""
	root = _sesion_plana(tmp_path, "material")
	fila = diag.diagnose_session(root, "2026-12/opencode/ses_probe", "opencode", "ses_probe")

	assert fila["cierre"]["aplica"] is False
	assert fila["cierre"]["blockers"] == []


def test_json_y_codigos_de_salida(tmp_path, monkeypatch, capsys):
	"""El modo `--json` es máquina y el código dice si hay heridas (1/2)."""
	root = _arbol(tmp_path)
	monkeypatch.setattr(diag, "get_memento_root", lambda: root)
	monkeypatch.setattr(diag, "_sesiones", lambda _reg, _sid: [("opencode", "ses_diag", _DIR)])

	rc = diag.main(["--session", "opencode:ses_diag", "--json"])
	datos = json.loads(capsys.readouterr().out)

	assert rc == 2  # cierre bloqueado
	assert datos["sessions"][0]["session"] == "opencode:ses_diag"
	assert datos["sessions"][0]["cierre"]["ok"] is False


def test_sesion_desconocida_falla_con_mensaje_util():
	with pytest.raises(SystemExit, match="desconocida"):
		diag._sesiones(type("R", (), {"state": {"registry": {"opencode": {}}}})(), "opencode:ses_x")
