"""Tests del adapter Pi (scripts/inject/pi/inject.py).

Pi no soporta MCP: el injector despliega la extensión red-pill.ts en
`~/.pi/agent/extensions/` y fusiona los skills en `~/.pi/agent/skills/`
(genérico + override `seeds/pi/skills/`), sin tocar settings.json. Se ejecuta
con HOME aislado (sandbox) para no tocar el `~/.pi` real del operador.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys

import pytest

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
ADAPTER_PATH = os.path.join(REPO_ROOT, "scripts", "inject", "pi", "inject.py")


def _load_adapter() -> object:
	spec = importlib.util.spec_from_file_location("pi_inject_under_test", ADAPTER_PATH)
	mod = importlib.util.module_from_spec(spec)
	sys.modules["pi_inject_under_test"] = mod
	spec.loader.exec_module(mod)
	return mod


@pytest.fixture()
def adapter():
	return _load_adapter()


@pytest.fixture()
def sandbox_home(tmp_path, monkeypatch):
	monkeypatch.setenv("HOME", str(tmp_path))
	return tmp_path


def _args(**kw):
	base = dict(redpill_dir=REPO_ROOT, workspace=None, no_backup=True, update=False, remove=False, uv_path=None)
	base.update(kw)
	return argparse.Namespace(**base)


def test_inject_despliega_extension_y_skills(sandbox_home, adapter):
	pi_dir = sandbox_home / ".pi" / "agent"
	n = adapter.inject(_args())
	assert n > 0

	ext = pi_dir / "extensions" / "red-pill.ts"
	assert ext.exists()
	text = ext.read_text(encoding="utf-8")
	assert f'process.env.RED_PILL_DIR ?? "{REPO_ROOT}"' in text  # placeholder resuelto
	assert "${RED_PILL_DIR}" not in text

	for skill in ("job-manager", "workspace-memory", "memory-manager", "sovereign-handshake"):
		md = pi_dir / "skills" / skill / "SKILL.md"
		assert md.exists(), f"skill '{skill}' no desplegado"
		assert "${RED_PILL_CMD}" not in md.read_text(encoding="utf-8")  # invocación resuelta

	# No toca settings.json
	assert not (pi_dir / "settings.json").exists()


def test_inject_idempotente(sandbox_home, adapter):
	adapter.inject(_args())
	assert adapter.inject(_args()) == 0  # segunda pasada sin cambios


def test_inject_prunea_legados_snake_case(sandbox_home, adapter):
	pi_dir = sandbox_home / ".pi" / "agent"
	legacy = pi_dir / "skills" / "job_manager"
	legacy.mkdir(parents=True)
	(legacy / "SKILL.md").write_text("---\nname: job_manager\ndescription: x\n---\n", encoding="utf-8")
	adapter.inject(_args())
	assert not legacy.exists()  # legado pruned
	assert (pi_dir / "skills" / "job-manager" / "SKILL.md").exists()


def test_remove_borra_extension_y_skills(sandbox_home, adapter):
	adapter.inject(_args())
	removed = adapter.inject(_args(remove=True))
	assert removed > 0
	pi_dir = sandbox_home / ".pi" / "agent"
	assert not (pi_dir / "extensions" / "red-pill.ts").exists()
	assert not (pi_dir / "skills" / "job-manager").exists()


def test_inject_despliega_anchor_pi(sandbox_home, adapter):
	"""El ancla va a <workspace>/AGENTS.override.md (sombra CLAUDE.md) y usa la semilla Pi."""
	ws = sandbox_home / "ws"
	adapter.inject(_args(workspace=str(ws)))
	override = ws / "AGENTS.override.md"
	assert override.exists()
	text = override.read_text(encoding="utf-8")
	# Roster común: sovereign_handshake, agent_core, knowledge_access,
	# frontmatter_docs, job_dag_execution, identity_pact y plan_anchor (1-dic).
	assert text.count("<!-- REDPILL:BEGIN") == 7
	assert "bunker_search" in text
	assert "AUTOMÁTICO en Pi" in text  # semilla pi gana sobre la genérica
	assert "call the `sovereign_handshake`" not in text  # no hereda el ancla MCP de Claude
	assert "${AGENT_CORE_DIR}" not in text  # placeholder resuelto


def test_inject_skills_override_pi(sandbox_home, adapter):
	"""Los skills con MCP se sustituyen por las versiones Pi (tools/CLI)."""
	adapter.inject(_args())
	skills = sandbox_home / ".pi" / "agent" / "skills"
	job_mgr = (skills / "job-manager" / "SKILL.md").read_text(encoding="utf-8")
	assert "leer vía `check_minion_inbox`" not in job_mgr  # ya no se invoca el MCP
	assert "NO existe el MCP" in job_mgr
	assert "Adaptación Pi" in job_mgr
	wm = (skills / "workspace-memory" / "SKILL.md").read_text(encoding="utf-8")
	assert "list_workspace_memory" not in wm  # MCP fuera
	assert "bunker_save" in wm
	sh = (skills / "sovereign-handshake" / "SKILL.md").read_text(encoding="utf-8")
	assert "bunker_search" in sh
	assert "${RED_PILL_CMD}" not in sh  # invocación resuelta


def test_inject_idempotente_con_workspace(sandbox_home, adapter):
	ws = sandbox_home / "ws"
	adapter.inject(_args(workspace=str(ws)))
	assert adapter.inject(_args(workspace=str(ws))) == 0  # el override converge


def test_skill_frontmatter_valido_en_repo(adapter, tmp_path):
	"""Regresión: ningún SKILL.md (repo o seed) puede traer un frontmatter YAML inválido.

	Un `description:` plano con `: ` sin comillas rompía el arranque de Pi ([Skill
	conflicts]) tras un reseed; el injector ahora valida antes de desplegar.
	"""
	import glob

	skills = glob.glob(os.path.join(REPO_ROOT, "skills", "*", "SKILL.md"))
	skills += glob.glob(os.path.join(REPO_ROOT, "seeds", "pi", "skills", "*", "SKILL.md"))
	assert skills, "no se encontraron SKILL.md en el repo"
	for md in skills:
		assert adapter._skill_frontmatter_error(md) is None, md


def test_inject_aborta_skill_con_frontmatter_roto(adapter, tmp_path):
	"""Un skill con frontmatter inválido NO se despliega (fail-soft, sin propagar la bomba)."""
	src = tmp_path / "skills" / "broken-skill"
	src.mkdir(parents=True)
	(src / "SKILL.md").write_text(
		"---\nname: broken-skill\ndescription: no es un modelo: es una bomba\n---\n\n# x\n",
		encoding="utf-8",
	)
	dest = tmp_path / "out"
	changed = adapter._deploy_skills(str(tmp_path / "skills"), str(dest), {}, backup=False)
	assert changed == 0
	assert not (dest / "broken-skill" / "SKILL.md").exists()


def test_pi_knowledge_access_tiene_las_mismas_secciones_que_el_generico():
	"""El override Pi de knowledge_access no puede perder secciones del ancla genérica
	(le faltaba el §4 «Plans & RFCs — Desk-First»); solo adapta las herramientas."""
	import re

	def _sections(rel):
		with open(os.path.join(REPO_ROOT, rel), encoding="utf-8") as f:
			return re.findall(r"^## (\d+\.\s.+)$", f.read(), flags=re.M)

	generic = _sections("seeds/anchors/knowledge_access.md")
	pi = _sections("seeds/pi/anchors/knowledge_access.md")
	assert [s.split(" ", 1)[0] for s in pi] == [s.split(" ", 1)[0] for s in generic]
	assert any("Desk-First" in s for s in pi)
	with open(os.path.join(REPO_ROOT, "seeds/pi/anchors/knowledge_access.md"), encoding="utf-8") as f:
		text = f.read()
	assert "${AGENT_CORE_DIR}/planner/design/<family>/" in text
	# sin puntero colgante: RFC_FLUJO_RFCS solo se cita condicionado a que exista en el desk
	assert "if your desk carries `planner/design/governance/RFC_FLUJO_RFCS.md`" in text


def test_pi_siembra_el_roster_comun_de_anclas(adapter, tmp_path):
	"""La lista propia de pi se quedó sin `identity_pact` (deriva desde #100)."""
	import re

	sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))
	import inject_anchor

	adapter._seed_anchor(REPO_ROOT, argparse.Namespace(workspace=str(tmp_path), uv_path=None), backup=False)
	text = (tmp_path / "AGENTS.override.md").read_text(encoding="utf-8")
	assert set(re.findall(r"REDPILL:BEGIN (\w+) v=", text)) == set(inject_anchor.BLOCK_ANCHORS)
	assert "llegan en `CORE_RULES`" in text


def test_demote_unlisted_skills_solo_toca_lo_sembrado(tmp_path):
	"""Volver de `standard` a un rol acotado retira del anuncio las skills que
	sobran, pero nunca un skill propio del Operador (no está en los seeds)."""
	adapter = _load_adapter()
	dest = tmp_path / "skills"
	lib = tmp_path / "library"
	for name in ("scout", "job-manager", "mio-propio"):
		(dest / name).mkdir(parents=True)
		(dest / name / "SKILL.md").write_text("---\nname: x\n---\n", encoding="utf-8")
	moved = adapter._demote_unlisted_skills(str(dest), {"job-manager"}, str(lib), REPO_ROOT)
	assert moved == 1  # scout; `mio-propio` no es de red-pill
	assert (dest / "job-manager").is_dir()
	assert (lib / "scout").is_dir()
	assert (dest / "mio-propio").is_dir()
	assert not (dest / "scout").exists()
