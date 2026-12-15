"""`red-pill job recipe-list`: catálogo de recetas con metadatos en YAML (JOBS-006)."""

from __future__ import annotations

import json
from pathlib import Path

from red_pill.cli import main
from red_pill.jobs.recipes import list_recipes, load_recipe, recipe_metadata


def _write(path: Path, text: str) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")


def _project(tmp_path: Path) -> Path:
	root = tmp_path / "proj"
	_write(
		root / "configs" / "jobs" / "alpha.yaml",
		"# Alpha hace algo útil.\n#\n# Segunda línea de ayuda.\n"
		"source: script_job\npriority: 4\ntitle: Alpha\nstep_command: echo hola\n",
	)
	_write(
		root / "configs" / "jobs" / "beta.yaml",
		"source: script_job\npriority: 6\ntitle: Beta\n"
		"description: 'Beta con metadatos explícitos.'\n"
		"help: |\n  Ayuda de beta.\n  Dos líneas.\n"
		"params:\n"
		"  limit:\n"
		"    type: int\n"
		"    default: 10\n"
		"    description: 'Máximo de elementos.'\n"
		"  dry_run: 'Solo cuenta sin escribir.'\n"
		"seed: true\n"
		"step_command: echo beta\n",
	)
	# Override local: misma precedencia que usa `job submit --recipe`.
	_write(
		root / ".red-pill" / "jobs" / "alpha.yaml",
		"source: script_job\npriority: 9\ntitle: Alpha local\ndescription: 'Alpha desde .red-pill.'\nstep_command: echo local\n",
	)
	return root


def test_recipe_metadata_fallback_y_override(tmp_path):
	root = _project(tmp_path)
	alpha = recipe_metadata(root / ".red-pill" / "jobs" / "alpha.yaml")
	assert alpha["description"] == "Alpha desde .red-pill."
	# Sin `help` explícito, cae a la cabecera comentada (vacía en este override).
	fallback = recipe_metadata(root / "configs" / "jobs" / "alpha.yaml")
	assert fallback["description"] == "Alpha"
	assert "Alpha hace algo útil." in fallback["help"]

	beta = recipe_metadata(root / "configs" / "jobs" / "beta.yaml")
	assert beta["description"] == "Beta con metadatos explícitos."
	assert beta["help"].startswith("Ayuda de beta.")
	by_name = {p["name"]: p for p in beta["params"]}
	assert by_name["limit"] == {"name": "limit", "description": "Máximo de elementos.", "type": "int", "default": 10}
	assert by_name["dry_run"] == {"name": "dry_run", "description": "Solo cuenta sin escribir."}


def test_list_recipes_precedencia_filtros_y_all(tmp_path):
	root = _project(tmp_path)
	active = list_recipes(root, include_seed=False, include_templates=False)
	names = [r["name"] for r in active]
	assert names == ["alpha"]
	assert active[0]["source"] == "script_job"
	assert active[0]["priority"] == 9  # gana la receta local, como en el submit
	assert active[0]["description"] == "Alpha desde .red-pill."

	all_recipes = list_recipes(root)
	assert [r["name"] for r in all_recipes] == ["alpha", "beta"]
	assert next(r for r in all_recipes if r["name"] == "beta")["seed"] is True
	assert [r["name"] for r in list_recipes(root, source="dag_job")] == []
	assert [r["name"] for r in list_recipes(root, pattern="beta")] == ["beta"]


def test_metadata_no_viaja_al_payload(tmp_path):
	root = _project(tmp_path)
	source, payload, priority, parent, is_seed = load_recipe("beta", base_dir=root)
	assert source == "script_job"
	assert priority == 6
	assert parent is None
	assert is_seed is True
	assert "description" not in payload
	assert "help" not in payload
	assert "params" not in payload
	assert "seed" not in payload
	assert payload["step_command"] == "echo beta"


def test_cli_recipe_list_humano_long_json_y_all(tmp_path, monkeypatch, capsys):
	root = _project(tmp_path)
	monkeypatch.chdir(root)

	with monkeypatch.context() as m:
		m.setattr("sys.argv", ["red-pill", "job", "recipe-list"])
		main()
	out = capsys.readouterr().out
	assert "NAME" in out and "DESCRIPTION" in out
	assert "alpha" in out and "Alpha desde .red-pill." in out
	assert "beta" not in out  # seed oculto por defecto

	with monkeypatch.context() as m:
		m.setattr("sys.argv", ["red-pill", "job", "recipe-list", "beta", "--all", "--long"])
		main()
	long_out = capsys.readouterr().out
	assert "beta  [script_job · prio 6 · seed]" in long_out
	assert "Ayuda de beta." in long_out
	assert "limit (default: 10): Máximo de elementos." in long_out
	assert "dry_run: Solo cuenta sin escribir." in long_out
	assert "Parámetros comunes de submit" in long_out

	with monkeypatch.context() as m:
		m.setattr("sys.argv", ["red-pill", "job", "recipe-list", "--json"])
		main()
	data = json.loads(capsys.readouterr().out)
	assert data["count"] == 1
	assert data["recipes"][0]["name"] == "alpha"
	assert data["recipes"][0]["params"] == []


def test_cli_recipe_list_parse_error_si_no_existe_filtro(tmp_path, monkeypatch, capsys):
	root = _project(tmp_path)
	monkeypatch.chdir(root)
	with monkeypatch.context() as m:
		m.setattr("sys.argv", ["red-pill", "job", "recipe-list", "zzz"])
		main()
	assert "No hay recetas que coincidan." in capsys.readouterr().out
