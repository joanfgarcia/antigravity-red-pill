"""MECH-001 (g): invariantes de cierre — cobertura, parciales y estado."""

from __future__ import annotations

import json

from scripts.memento_invariants import audit_session, judge


def _tree(tmp_path, notas: int = 3, total: int = 30):
	dir_rel = "2026-11/opencode/s1"
	base = tmp_path / dir_rel
	(base / "memento").mkdir(parents=True)
	(base / "annotate").mkdir()
	cabecera = ["---", "session_id: s1", "source: opencode", "---"]
	cuerpo = [f"linea {i}" for i in range(len(cabecera) + 1, total + 1)]
	(base / "memento" / "index.md").write_text("\n".join(cabecera + cuerpo) + "\n", encoding="utf-8")
	paso = (total - len(cabecera)) // notas
	for i in range(notas):
		a = len(cabecera) + 1 + i * paso
		b = total if i == notas - 1 else min(total, a + paso - 1)
		(base / "annotate" / f"{i + 1:03d}-n.md").write_text(f"---\nsource_lines: memento/index.md#l{a}-{b}\n---\n\nnota {i + 1}\n", encoding="utf-8")
	(base / "annotate" / "_meta.json").write_text(json.dumps({"notas": notas}), encoding="utf-8")
	return dir_rel, base


def test_sesion_completa_pasa(tmp_path):
	dir_rel, _base = _tree(tmp_path, notas=3, total=30)
	rep = audit_session(tmp_path, "opencode:s1", dir_rel)
	assert rep.coverage >= 99.0
	assert rep.gaps == []
	assert judge([rep])[0] == "ok"


def test_un_hueco_grande_avisa(tmp_path):
	dir_rel, base = _tree(tmp_path, notas=3, total=40)
	(base / "annotate" / "002-n.md").unlink()  # 1/3 de la sesión sin notas
	rep = audit_session(tmp_path, "opencode:s1", dir_rel)
	assert rep.coverage < 95.0
	nivel, motivos = judge([rep])
	assert nivel == "warn" and any("cobertura" in m for m in motivos)


def test_huecos_pequenos_no_avisan(tmp_path):
	dir_rel, base = _tree(tmp_path, notas=1, total=100)
	# Dos notas con 2 líneas huérfanas en medio: separador, no contenido.
	(base / "annotate" / "001-n.md").write_text("---\nsource_lines: memento/index.md#l5-49\n---\n\nn\n", encoding="utf-8")
	(base / "annotate" / "002-n.md").write_text("---\nsource_lines: memento/index.md#l52-100\n---\n\nn\n", encoding="utf-8")
	(base / "annotate" / "_meta.json").write_text(json.dumps({"notas": 2}), encoding="utf-8")
	rep = audit_session(tmp_path, "opencode:s1", dir_rel)
	# 2-dic: el cociente cuenta material; esos huecos de 2 líneas son
	# separadores, así que la cobertura es 100 % (antes bajaba al 98 %).
	assert rep.coverage == 100.0
	assert rep.gaps == []
	assert judge([rep])[0] == "ok"


def test_tramo_corto_no_hunde_la_cobertura(tmp_path):
	"""2-dic: un tramo de 9 líneas daba 55 % y el nocturno salía DEGRADED por él.

	Era el WARN de `06c9bdff` (índice cifrado) y el de `pi:…2026-10-23` (94,2 %).
	El tramo ya se descartaba como hueco corto; ahora tampoco cuenta como
	material. Un hueco de verdad (≥ 10 líneas) sigue bajando el número.
	"""
	dir_rel = "2026-05/antigravity/s1"
	base = tmp_path / dir_rel
	(base / "memento").mkdir(parents=True)
	(base / "annotate").mkdir()
	frontmatter = [f"campo{i}: x" for i in range(10)]  # 12 líneas con los dos ---
	cuerpo = [f"linea {i}" for i in range(13, 33)]  # 20 líneas anotables
	(base / "memento" / "index.md").write_text("\n".join(["---", *frontmatter, "---", *cuerpo]) + "\n", encoding="utf-8")
	# Nota que cubre 13-23; la cola 24-32 (9 líneas) queda fuera: tramo corto.
	(base / "annotate" / "001-n.md").write_text("---\nsource_lines: memento/index.md#l13-23\n---\n\nn\n", encoding="utf-8")
	(base / "annotate" / "_meta.json").write_text(json.dumps({"notas": 1}), encoding="utf-8")

	rep = audit_session(tmp_path, "antigravity:s1", dir_rel)

	assert rep.coverage == 100.0
	assert rep.gaps == []
	assert judge([rep])[0] == "ok"


def test_notas_sin_meta_es_fallo(tmp_path):
	dir_rel, base = _tree(tmp_path)
	(base / "annotate" / "_meta.json").unlink()
	rep = audit_session(tmp_path, "opencode:s1", dir_rel)
	nivel, motivos = judge([rep])
	assert nivel == "fail" and any("sin _meta.json" in m for m in motivos)


def test_degraded_avisa_y_parcial_huerfano_tambien(tmp_path):
	dir_rel, base = _tree(tmp_path)
	(base / "annotate" / "_meta.json").write_text(json.dumps({"notas": 3, "degraded": True, "failed_splits": {"k": {}}}), encoding="utf-8")
	(base / "annotate" / "_partial.json").write_text("{}", encoding="utf-8")
	rep = audit_session(tmp_path, "opencode:s1", dir_rel)
	assert any("degraded" in w for w in rep.warnings)
	assert any("parcial huérfano" in w for w in rep.warnings)


def test_sesion_sin_anotar_no_es_un_problema(tmp_path):
	dir_rel = "2026-11/opencode/s2"
	(tmp_path / dir_rel / "memento").mkdir(parents=True)
	(tmp_path / dir_rel / "memento" / "index.md").write_text("---\nsession_id: s2\n---\n\nhola\n", encoding="utf-8")
	rep = audit_session(tmp_path, "opencode:s2", dir_rel)
	assert rep.notes == 0 and rep.problems == [] and rep.warnings == []


def _vacia(tmp_path, meta):
	dir_rel = "2026-11/opencode/s3"
	base = tmp_path / dir_rel
	(base / "memento").mkdir(parents=True)
	(base / "annotate").mkdir()
	(base / "memento" / "index.md").write_text("---\nsession_id: s3\n---\n\ncontenido\n", encoding="utf-8")
	(base / "annotate" / "_meta.json").write_text(json.dumps(meta), encoding="utf-8")
	return dir_rel


def test_vacio_explicito_con_polaroid_es_legitimo(tmp_path):
	"""P-04: `empty` + polaroid es categoría legítima, no anomalía (1-dic).

	Avisar aquí sellaba el nocturno DEGRADED cada noche con ~16 vacíos benignos.
	Sin embargo, un vacío SIN polaroid sigue siendo fallo (otro test).
	"""
	dir_rel = _vacia(tmp_path, {"notas": 0, "empty": True, "empty_reason": "no_significant_ideas", "polaroid_missing": []})
	rep = audit_session(tmp_path, "opencode:s3", dir_rel)
	nivel, _motivos = judge([rep])
	assert nivel == "ok"
	assert not any("sin notas" in w for w in rep.warnings)


def test_cero_notas_sin_marcar_avisa(tmp_path):
	dir_rel = _vacia(tmp_path, {"notas": 0})
	rep = audit_session(tmp_path, "opencode:s3", dir_rel)
	nivel, motivos = judge([rep])
	assert nivel == "warn" and any("SIN marcar" in m for m in motivos)


def test_vacio_explicito_sin_polaroid_falla(tmp_path):
	dir_rel = _vacia(tmp_path, {"notas": 0, "empty": True, "empty_reason": "no_significant_ideas", "polaroid_missing": ["001"]})
	rep = audit_session(tmp_path, "opencode:s3", dir_rel)
	nivel, motivos = judge([rep])
	assert nivel == "fail" and any("SIN polaroid" in m for m in motivos)


def test_meta_desincronizada_avisa(tmp_path):
	"""`_meta.notas` manda para el pase: si no cuadra con el disco, avisa.

	Medido 1-dic: el cierre no actualizó el meta tras un delta y el delta se
	habría repetido cada noche.
	"""
	dir_rel, base = _tree(tmp_path, notas=3, total=30)
	# El meta va POR DEBAJO de las notas (3 declaradas, 3 en disco): caso sano.
	rep = audit_session(tmp_path, "opencode:s1", dir_rel)
	assert not any("_meta.notas" in w for w in rep.warnings)
	# Un exceso en disco es lo peligroso: el pase volvería a procesarlas.
	(base / "annotate" / "004-extra.md").write_text("---\nsource_lines: memento/index.md#l1-2\n---\n\nx\n", encoding="utf-8")
	rep = audit_session(tmp_path, "opencode:s1", dir_rel)
	assert any("_meta.notas=3" in w for w in rep.warnings)
