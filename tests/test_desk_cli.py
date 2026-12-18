"""desk.py — mecánica determinista del desk (RECIPE-001).

Condensa en tests lo que antes se repetía releyendo convenciones:
- `new` crea plantilla + frontmatter sin colisión y respeta `--dry-run`;
- `status` aplica gates (ratified = decisiones + IC; paused/blocked = reason;
  archived = motivo + evidencia), mueve colas/archivo y actualiza `updated`;
- `sync` genera el índice perezoso de recetas con triggers y anti-casos.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DESK_TOOL = ROOT / "seeds" / "desk" / "planner" / "tools" / "desk.py"


def _desk():
	spec = importlib.util.spec_from_file_location("desk_cli_under_test", DESK_TOOL)
	assert spec and spec.loader
	module = importlib.util.module_from_spec(spec)
	sys.modules[spec.name] = module
	spec.loader.exec_module(module)
	return module


def _write(path: Path, text: str) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")


def _doc(fm: str, body: str = "\n# Doc\n\ncuerpo\n") -> str:
	return f"---\n{fm.strip()}\n---\n{body}"


def test_sin_verbo_el_cli_se_explica_solo(tmp_path: Path, capsys) -> None:
	desk = _desk()
	assert desk.main(["--root", str(tmp_path)]) == 0
	out = capsys.readouterr().out
	assert "desk.py new" in out and "desk.py status" in out
	assert "ratified" in out and "archived" in out and "desk.py sync" in out


def test_new_idea_crea_plantilla_y_actualiza_dry_run(tmp_path: Path) -> None:
	desk = _desk()
	rc = desk.main(["--root", str(tmp_path), "new", "idea", "IDEA-001", "--title", "Mi idea bonita"])
	assert rc == 0
	p = tmp_path / "planner" / "ideas" / "IDEA-001-mi-idea-bonita" / "README.md"
	assert p.is_file()
	_, fm, body = desk._read_fm(p)
	assert fm["id"] == "IDEA-001"
	assert fm["type"] == "task"
	assert fm["status"] == "spark"
	assert fm["title"] == "Mi idea bonita"
	assert fm["author"] and fm["created"] and fm["project"] == "aleth-core"
	assert "## La idea" in body and "## Preguntas iniciales" in body

	# duplicar ID se rechaza (mecánica, sin sobrescribir)
	assert desk.main(["--root", str(tmp_path), "new", "idea", "IDEA-001", "--title", "Otra"]) == 1
	assert "Mi idea bonita" in p.read_text(encoding="utf-8")

	# dry-run no crea nada
	assert desk.main(["--root", str(tmp_path), "--json", "new", "pending", "TASK-001", "--title", "Tarea", "--dry-run"]) == 0
	assert not (tmp_path / "planner" / "pending" / "TASK-001-tarea").exists()

	# recipe usa slug y crea bloque recipe parseable
	assert desk.main(["--root", str(tmp_path), "new", "recipe", "my-recipe", "--title", "Mi receta", "--slug", "mi-receta"]) == 0
	rec = tmp_path / "planner" / "recipes" / "mi-receta.md"
	assert rec.is_file()
	fm2, block = desk._recipe_info(rec)
	assert fm2["id"] == "RECIPE-mi-receta"
	assert block["recipe"] == "mi-receta" and block["status"] == "draft"


def test_status_ratified_exige_decisiones_cerradas_e_ic_completo(tmp_path: Path) -> None:
	desk = _desk()
	p = tmp_path / "planner" / "design" / "demo" / "README.md"
	_write(
		p,
		_doc(
			"""type: rfc
id: RFC-DEMO-001
title: Demo
status: draft
project: red-pill
decisions:
  - id: D-01
    question: "¿A o B?"
    status: open
    blast_radius: medium""",
		),
	)
	assert desk.main(["--root", str(tmp_path), "status", "RFC-DEMO-001", "ratified"]) == 1
	text, fm, _ = desk._read_fm(p)
	assert fm["status"] == "draft"

	# Cerrar la decisión y añadir IC incompleto sigue bloqueado
	fm["decisions"][0]["status"] = "closed"
	fm["decisions"][0]["chosen"] = "A"
	_write(p, desk._render_fm(fm) + "\n# Demo\n\n## Contrato de implementación (IC)\n\n- **Entradas**: x\n")
	assert desk.main(["--root", str(tmp_path), "status", "RFC-DEMO-001", "ratified"]) == 1

	# IC completo -> ratified y updated tocado
	ic = (
		"\n# Demo\n\n## Contrato de implementación (IC)\n\n"
		"- **Entradas**: x\n- **Salidas**: y\n- **Invariantes**: z\n"
		"- **Errores**: no\n- **Non-goals**: nada\n- **Acceptance**: C-01 x\n"
	)
	_write(p, desk._render_fm(fm) + ic)
	assert desk.main(["--root", str(tmp_path), "status", "RFC-DEMO-001", "ratified"]) == 0
	_, fm2, body2 = desk._read_fm(p)
	assert fm2["status"] == "ratified"
	assert fm2["updated"] == desk._today()
	assert "## Contrato de implementación" in body2
	assert "decisions:" in p.read_text(encoding="utf-8")  # conserva el resto del frontmatter


def test_status_paused_blocked_exigen_reason(tmp_path: Path) -> None:
	desk = _desk()
	p = tmp_path / "planner" / "pending" / "T-001" / "README.md"
	_write(p, _doc("type: task\nid: T-001\ntitle: T\nstatus: pending\nproject: aleth-core"))
	assert desk.main(["--root", str(tmp_path), "status", "T-001", "paused"]) == 1
	assert desk.main(["--root", str(tmp_path), "status", "T-001", "blocked", "--reason", "espera X"]) == 0
	_, fm, _ = desk._read_fm(p)
	assert fm["status"] == "blocked" and fm["reason"] == "espera X"


def test_status_mueve_cola_y_archivo(tmp_path: Path) -> None:
	desk = _desk()
	src = tmp_path / "planner" / "pending" / "JOB-001-x" / "README.md"
	_write(src, _doc('type: task\nid: JOB-001\ntitle: X\nstatus: pending\nproject: red-pill\nevidence: ["sharing:abc"]'))
	assert desk.main(["--root", str(tmp_path), "status", "JOB-001", "in-progress"]) == 0
	dst = tmp_path / "planner" / "in_progress" / "JOB-001-x" / "README.md"
	assert dst.is_file() and not src.exists()
	_, fm, _ = desk._read_fm(dst)
	assert fm["status"] == "in-progress"

	# archivar exige motivo (la evidencia ya está en frontmatter) -> mueve a archive/<project>/
	assert desk.main(["--root", str(tmp_path), "status", "JOB-001", "archived"]) == 1
	assert desk.main(["--root", str(tmp_path), "status", "JOB-001", "archived", "--reason", "hecho"]) == 0
	arc1 = tmp_path / "archive" / "red-pill" / "JOB-001-x" / "README.md"
	assert arc1.is_file() and not dst.exists()
	_, fm_arc1, _ = desk._read_fm(arc1)
	assert fm_arc1["status"] == "archived" and fm_arc1["archive_reason"] == "hecho"
	assert fm_arc1["archived"] == desk._today()

	# Sin evidencia en frontmatter, --evidence la aporta y se persiste.
	src2 = tmp_path / "planner" / "pending" / "JOB-002-y" / "README.md"
	_write(src2, _doc("type: task\nid: JOB-002\ntitle: Y\nstatus: pending\nproject: red-pill"))
	assert desk.main(["--root", str(tmp_path), "status", "JOB-002", "archived", "--reason", "hecho"]) == 1
	assert desk.main(["--root", str(tmp_path), "status", "JOB-002", "archived", "--reason", "hecho", "--evidence", "sharing:abc"]) == 0
	arc = tmp_path / "archive" / "red-pill" / "JOB-002-y" / "README.md"
	assert arc.is_file()
	_, fm_arc, _ = desk._read_fm(arc)
	assert fm_arc["status"] == "archived" and fm_arc["archive_reason"] == "hecho"
	assert fm_arc["archived"] == desk._today() and "sharing:abc" in fm_arc["evidence"]


def test_recipe_index_ligero_con_triggers_y_anticasos(tmp_path: Path) -> None:
	desk = _desk()
	rec = tmp_path / "planner" / "recipes"
	_write(
		rec / "demo.md",
		_doc(
			"""type: note
id: RECIPE-demo
title: "Receta demo"
status: active
project: aleth-core""",
			"""
# Receta demo

```yaml
recipe: demo
kind: workflow
status: active
purpose: algo
applies_when:
  - toco el arnés
does_not_apply_when:
  - cambio cosmético
steps:
  - hacer
validation: ok
evidence: prueba
verified: 2026-12-16
```
""",
		),
	)
	_write(
		rec / "vieja.md",
		_doc(
			"""type: note
id: RECIPE-vieja
title: "Receta vieja"
status: deprecated
project: aleth-core""",
			"""
# Receta vieja

```yaml
recipe: vieja
kind: workflow
status: deprecated
applies_when: [x]
does_not_apply_when: [y]
```
""",
		),
	)
	path, changed = desk.write_recipes_index(tmp_path)
	assert changed and path.is_file()
	text = path.read_text(encoding="utf-8")
	assert "demo.md" in text and "vieja.md" in text
	assert "toco el arnés" in text and "cambio cosmético" in text
	assert "2026-12-16" in text
	assert "Solo `active` se ofrece" in text
	assert not desk.write_recipes_index(tmp_path)[1]  # idempotente
	created_at = re.search(r"created: (\d{4}-\d{2}-\d{2})", text).group(1)

	# El día siguiente no vuelve a escribir el índice ni lo marca desfasado.
	original_today = desk._today
	try:
		desk._today = lambda: "2099-01-01"
		assert not desk.write_recipes_index(tmp_path)[1]
		assert not desk.write_recipes_index_check(tmp_path)[1]
		assert f"created: {created_at}" in path.read_text(encoding="utf-8")
	finally:
		desk._today = original_today
