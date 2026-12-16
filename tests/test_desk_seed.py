"""El desk que se siembra en install/update trae el CLI, las recetas y los gates.

Regresión de la deriva local → seed: `desk.py`, `state.py --check` + hook,
`in-observation` en panel/families y la plantilla genérica deben viajar en
`seeds/desk/`, no quedarse solo en el desk de este puesto.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "seeds" / "desk"
SCAFFOLD = ROOT / "scripts" / "scaffold_desk.sh"


def test_seed_incluye_cli_recetas_y_gates_locales():
	assert (SEED / "planner" / "tools" / "desk.py").is_file()
	assert "def cmd_status" in (SEED / "planner" / "tools" / "desk.py").read_text(encoding="utf-8")
	recipes_readme = (SEED / "planner" / "recipes" / "README.md").read_text(encoding="utf-8")
	assert "planner/tools/desk.py" in recipes_readme
	assert (SEED / "planner" / "recipes" / "INDEX.md").is_file()
	assert "planner/recipes/README.md" in (SEED / ".blocks").read_text(encoding="utf-8")

	state_src = (SEED / "planner" / "tools" / "state.py").read_text(encoding="utf-8")
	assert "--check" in state_src and "def normalize" in state_src
	assert "in-observation" in (SEED / "planner" / "tools" / "panel.py").read_text(encoding="utf-8")
	assert "in-observation" in (SEED / "planner" / "tools" / "families.py").read_text(encoding="utf-8")
	assert "state.py" in (SEED / "planner" / "tools" / "hooks" / "pre-commit").read_text(encoding="utf-8")

	agents = (SEED / "AGENTS.md").read_text(encoding="utf-8")
	assert "planner/tools/desk.py" in agents
	assert "parked/*" in agents
	template = (SEED / "FRONTMATTER_TEMPLATE.md").read_text(encoding="utf-8")
	assert "in-observation" in template and "decisions:" in template and "observed_evidence" in template
	assert "Aleth_Core" not in template and "Hotetec" not in template


def test_scaffold_del_seed_real_siembra_y_state_check_funciona(tmp_path: Path):
	desk = tmp_path / "desk"
	env = dict(os.environ, REPO_ROOT=str(ROOT), AGENT_CORE_DIR=str(desk))
	res = subprocess.run(["bash", str(SCAFFOLD)], env=env, capture_output=True, text=True, timeout=60)
	assert res.returncode == 0, res.stdout + res.stderr

	assert (desk / "planner" / "tools" / "desk.py").is_file()
	assert (desk / "planner" / "tools" / "state.py").is_file()
	assert (desk / "planner" / "recipes" / "README.md").is_file()
	assert (desk / "planner" / "recipes" / "INDEX.md").is_file()
	assert (desk / "planner" / "tools" / "hooks" / "pre-commit").is_file()

	state = desk / "planner" / "tools" / "state.py"
	cli = desk / "planner" / "tools" / "desk.py"
	sync = subprocess.run([sys.executable, str(cli), "--root", str(desk), "sync"], capture_output=True, text=True)
	assert sync.returncode == 0, sync.stdout + sync.stderr
	check = subprocess.run([sys.executable, str(cli), "--root", str(desk), "check"], capture_output=True, text=True)
	assert check.returncode == 0, check.stdout + check.stderr
	ok = subprocess.run([sys.executable, str(state), "--check"], capture_output=True, text=True)
	assert ok.returncode == 0, ok.stderr
	(desk / "STATE.md").write_text("stale\n", encoding="utf-8")
	stale = subprocess.run([sys.executable, str(state), "--check"], capture_output=True, text=True)
	assert stale.returncode == 1
