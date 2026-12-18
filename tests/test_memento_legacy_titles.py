"""Sello determinista de títulos legacy pre-AD-148 (MEM-015 S-06)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import yaml


def _mod():
	spec = importlib.util.spec_from_file_location(
		"memento_seal_legacy_titles", Path(__file__).resolve().parents[1] / "scripts" / "memento_seal_legacy_titles.py"
	)
	assert spec and spec.loader
	mod = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(mod)
	return mod


def _write(path: Path, text: str) -> Path:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")
	return path


LEGACY = """---
session_id: opencode:ses_x
source: opencode
source_lines: memento/index.md#l1-10
title: Implementación del Sistema de Reservas
ascended: true
---

Cuerpo intacto del engrama.
"""

PROVISIONAL = """---
session_id: opencode:ses_x
source: opencode
source_lines: memento/index.md#l11-20
title: tema provisional
title_version: ""
ascended: false
---

Cuerpo provisional.
"""


def test_sella_solo_legacy_y_conserva_cuerpo_y_nombre(tmp_path):
	mod = _mod()
	root = tmp_path / "memento"
	legacy = _write(root / "2026-08/opencode/opencode-ses_x/annotate/001-reserva.md", LEGACY)
	prov = _write(root / "2026-11/opencode/opencode-ses_y/annotate/001-prov.md", PROVISIONAL)
	already = _write(
		root / "2026-11/opencode/opencode-ses_z/annotate/001-sellada.md",
		"---\ntitle: Ya sellada\ntitle_version: p1:abc\n---\n\ncuerpo\n",
	)

	stats = mod.seal_tree(root, dry_run=False, backup_dir=tmp_path / "backup")
	assert stats["sealed"] == 1
	assert stats["provisional_skipped"] == 1
	assert stats["already_sealed"] == 1

	text = legacy.read_text(encoding="utf-8")
	fm = yaml.safe_load(text.split("---", 2)[1])
	assert fm["title"] == "Implementación del Sistema de Reservas"
	assert fm["title_version"] == "legacy-annotate-v1"
	assert fm["title_engine"] == "legacy_annotate"
	assert text.endswith("\n---\n\nCuerpo intacto del engrama.\n")
	assert legacy.name == "001-reserva.md"
	assert prov.read_text(encoding="utf-8") == PROVISIONAL
	assert already.read_text(encoding="utf-8").endswith("\n---\n\ncuerpo\n")
	assert (tmp_path / "backup/2026-08/opencode/opencode-ses_x/annotate/001-reserva.md").read_text(encoding="utf-8") == LEGACY

	# Segunda pasada: idempotente, nada nuevo.
	again = mod.seal_tree(root, dry_run=False, backup_dir=tmp_path / "backup")
	assert again["sealed"] == 0
	assert again["already_sealed"] == 2


def test_dry_run_no_escribe_ni_copia(tmp_path):
	mod = _mod()
	root = tmp_path / "memento"
	legacy = _write(root / "2026-08/opencode/opencode-ses_x/annotate/001-reserva.md", LEGACY)
	stats = mod.seal_tree(root, dry_run=True, backup_dir=tmp_path / "backup")
	assert stats["would_seal"] == 1
	assert legacy.read_text(encoding="utf-8") == LEGACY
	assert not (tmp_path / "backup").exists()


def test_no_sella_nota_sin_titulo_ni_toca_ilegible(tmp_path):
	mod = _mod()
	root = tmp_path / "memento"
	sin_titulo = _write(
		root / "2026-08/opencode/opencode-ses_x/annotate/001-sin.md",
		"---\nsession_id: opencode:ses_x\nascended: true\n---\n\ncuerpo\n",
	)
	corrupta = _write(
		root / "2026-08/opencode/opencode-ses_x/annotate/002-rota.md",
		"---\ntitle: [roto\n---\n\ncuerpo\n",
	)
	stats = mod.seal_tree(root, dry_run=False, backup_dir=tmp_path / "backup")
	assert stats["no_title"] == 1
	assert stats["corrupt"] == 1
	assert "title_version" not in sin_titulo.read_text(encoding="utf-8")
	assert corrupta.read_text(encoding="utf-8") == "---\ntitle: [roto\n---\n\ncuerpo\n"


def test_retitula_solo_legacy_invalido_con_transport_fake(tmp_path):
	root = tmp_path / "memento"
	bad = _write(
		root / "2026-10/opencode/opencode-ses_x/annotate/005-joan-me-pide-que-haga-algo.md",
		"---\nsession_id: opencode:ses_x\ntitle: Joan me pide que haga algo\ntitle_version: legacy-annotate-v1\n---\n\nCuerpo de la nota.\n",
	)
	ok = _write(
		root / "2026-10/opencode/opencode-ses_x/annotate/006-buena.md",
		"---\nsession_id: opencode:ses_x\ntitle: Un título correcto\ntitle_version: legacy-annotate-v1\n---\n\nOtra nota.\n",
	)
	import importlib.util

	spec = importlib.util.spec_from_file_location(
		"memento_retitle_invalid_legacy", Path(__file__).resolve().parents[1] / "scripts" / "memento_retitle_invalid_legacy.py"
	)
	assert spec and spec.loader
	rmod = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(rmod)

	assert rmod.retitle(root, dry_run=True)["targets"] == 1
	called = []

	def fake_transport(system, user, max_tokens):
		called.append((system, user))
		return '[{"i": 0, "title": "Plan de trabajo revisado"}]'

	stats = rmod.retitle(root, dry_run=False, transport=fake_transport)
	assert stats["retitled"] == 1
	assert called
	newname = bad.parent / "005-plan-de-trabajo-revisado.md"
	assert newname.exists() and not bad.exists()
	assert not ok.exists() or ok.exists()
	assert ok.read_text(encoding="utf-8").startswith("---\nsession_id: opencode:ses_x\ntitle: Un título correcto")
	text = newname.read_text(encoding="utf-8")
	fm = yaml.safe_load(text.split("---", 2)[1])
	assert fm["title"] == "Plan de trabajo revisado"
	assert fm["title_version"] and fm["title_version"] != "legacy-annotate-v1"
	assert text.endswith("\n---\n\nCuerpo de la nota.\n")
	assert rmod.retitle(root, dry_run=True)["targets"] == 0
