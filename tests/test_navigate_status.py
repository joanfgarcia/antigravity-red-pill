"""Tests de `navigate`/`status` (RFC-RAG-001 §2.4, IC F1).

Herméticos: construyen un workspace y un desk de mentira en `tmp_path`. No
tocan Qdrant, ni Memento, ni el registro real.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from red_pill.core import navigate


def _write(path: Path, text: str) -> Path:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")
	return path


def _workspace(tmp_path: Path) -> tuple[Path, Path]:
	root = tmp_path / "sharing"
	memory = root / ".red-pill" / "memory"
	_write(
		memory / "MEMORY.md",
		"# Memoria\n\n## Active Anchors\n- @arquitectura.md — guías\n- @decisiones.md — timeline\n- @extra.md — cuarto\n- @quinto.md — quinto\n\n## Kernel y memoria\n- @NOTE_2026-12-03_memento.md — nocturno\n",
	)
	_write(memory / "session_snapshot.md", "# Snapshot\n\nContexto activo.\n")
	return root, memory


def _desk(tmp_path: Path) -> Path:
	desk = tmp_path / "Aleth_Core"
	_write(
		desk / "planner" / "in_progress" / "MEMENTO-CIERRE-OPERATIVO" / "README.md",
		"""---
id: MEMENTO-CIERRE-OPERATIVO
title: "Memento: cierre operativo"
status: in-progress
updated: 2026-12-07
---

# Memento — cierre operativo

## 1. Estado y TODO

- [x] **P-01 · algo cerrado** — hecho
- [~] **P-08 · higiene** — quedan gaps
- [~] **P-09 · T-03 nocturno + 2 noches** — timer activo
    - [x] **noche 4 (4-dic)**: COMPLETED 44/44
    - [ ] **noche 5**: confirmar la segunda noche verde
- [~] **P-10 · Cierre documental** — ancla y auditoría
- [~] **S-07 · Por qué el nocturno sale DEGRADED (2-dic)** — tres causas
""",
	)
	_write(
		desk / "planner" / "in_progress" / "OTRO-PLAN" / "README.md",
		"""---
id: OTRO-PLAN
title: "Otra cosa"
status: in-progress
updated: 2026-12-06
---

# Otra cosa

- [~] **P-01 · blender** — nada que ver
""",
	)
	_write(
		desk / "planner" / "in_progress" / "VIEJO" / "README.md",
		"""---
id: VIEJO
title: "Memento viejo"
status: closed
updated: 2026-01-01
---

# Memento viejo

- [ ] **P-01 · no debe salir**
""",
	)
	return desk


def test_memory_map_lee_secciones_y_bullets(tmp_path):
	_, memory = _workspace(tmp_path)
	sections = navigate.memory_map(navigate.read_text(memory / "MEMORY.md"))
	assert list(sections) == ["Active Anchors", "Kernel y memoria"]
	assert len(sections["Active Anchors"]) == 4  # max_items por defecto
	assert "nocturno" in sections["Kernel y memoria"][0]


def test_latest_note_prefiere_el_tema_y_marca_no_match(tmp_path):
	_, memory = _workspace(tmp_path)
	_write(memory / "NOTE_2026-12-03_memento.md", "---\nstatus: closed\nupdated: 2026-12-04\n---\n\n# Memento verde\n\nnoche 4 OK\n")
	_write(memory / "NOTE_2026-11-01_blender.md", "---\nstatus: active\nupdated: 2026-11-01\n---\n\n# Blender\n\nmodelado\n")

	hit = navigate.latest_note(memory, "memento")
	assert hit is not None and hit["matched"] is True
	assert "memento" in hit["path"]

	fallback = navigate.latest_note(memory, "paella")
	assert fallback is not None and fallback["matched"] is False
	assert "memento" in fallback["path"]  # la más reciente, sin fingir match


def test_find_plan_ignora_cerrados_y_elige_por_tema(tmp_path):
	desk = _desk(tmp_path)
	plan = navigate.find_plan(desk, topic="memento")
	assert plan is not None
	assert plan.parent.name == "MEMENTO-CIERRE-OPERATIVO"

	by_id = navigate.find_plan(desk, plan_query="memento")
	assert by_id == plan

	assert navigate.find_plan(desk, topic="paella") is None
	assert navigate.find_plan(desk, plan_query="NO-EXISTE") is None
	assert "OTRO-PLAN" in navigate.list_live_plans(desk)
	assert "VIEJO" not in navigate.list_live_plans(desk)


def test_plan_summary_devuelve_la_arista_viva(tmp_path):
	desk = _desk(tmp_path)
	plan = navigate.find_plan(desk, plan_query="MEMENTO-CIERRE-OPERATIVO")
	assert plan is not None

	# Sin foco, gana la última arista viva del documento (S-07).
	generic = navigate.plan_summary(plan)
	assert "S-07" in generic["live"]

	# `status` enfoca el nocturno: gana P-09 aunque S-07 vaya después.
	summary = navigate.plan_summary(plan, focus=navigate.STATUS_FOCUS)
	assert summary["status"] == "in-progress"
	assert "P-09" in summary["live"]
	assert "noche 4" in summary["live"]
	assert "noche 5" in summary["live"]
	assert "P-10" not in summary["live"], "la arista viva no arrastra el siguiente item"
	assert any("S-07" in other for other in summary["others"])


def test_load_plan_sin_arista_usa_el_ultimo_item(tmp_path):
	plan = _write(
		tmp_path / "planner" / "in_progress" / "PLAN" / "README.md",
		"---\nid: PLAN\nstatus: in-progress\n---\n\n- [x] **P-01 · uno**\n- [x] **P-02 · dos**\n",
	)
	summary = navigate.plan_summary(plan)
	assert "P-02" in summary["live"]


def test_build_status_compone_el_recibo(tmp_path):
	root, memory = _workspace(tmp_path)
	desk = _desk(tmp_path)
	_write(memory / "NOTE_2026-12-03_memento.md", "---\nstatus: closed\nupdated: 2026-12-04\n---\n\n# Memento verde\n\nnoche 4 OK\n")
	diagnose = {"ok": True, "summary": "banco: 1578 sesiones · 0 heridas", "warnings": ["aviso: procedencia"]}

	data = navigate.build_status(
		workspace="red-pill-sharing",
		root=root,
		memory_dir=memory,
		agent_core=desk,
		topic="memento",
		focus=navigate.STATUS_FOCUS,
		diagnose=diagnose,
	)
	assert data["sources"] == ["index", "snapshot", "note", "plan", "memento_diagnose"]
	assert data["plan"]["id"] == "MEMENTO-CIERRE-OPERATIVO"
	assert "P-09" in data["plan"]["live"]
	assert data["note"]["matched"] is True


def test_render_status_muestra_recibo_y_arista(tmp_path):
	root, memory = _workspace(tmp_path)
	desk = _desk(tmp_path)
	_write(memory / "NOTE_2026-12-03_memento.md", "---\nstatus: closed\nupdated: 2026-12-04\n---\n\n# Memento verde\n\nnoche 4 OK\n")
	data = navigate.build_status(
		workspace="red-pill-sharing",
		root=root,
		memory_dir=memory,
		agent_core=desk,
		topic="memento",
		focus=navigate.STATUS_FOCUS,
		diagnose={"ok": True, "summary": "banco: 1578 sesiones", "warnings": []},
	)
	text = navigate.render_status(data)
	assert "STATUS red-pill-sharing" in text
	assert "arista viva" in text
	assert "noche 5" in text
	assert "otras aristas" in text
	assert "fuentes: index, snapshot, note, plan, memento_diagnose" in text


def test_status_incluye_limbo(tmp_path):
	root, memory = _workspace(tmp_path)
	desk = _desk(tmp_path)
	_write(memory / "NOTE_2026-12-03_memento.md", "---\nstatus: closed\nupdated: 2026-12-04\n---\n\n# Memento verde\n\nnoche 4 OK\n")
	limbo_report = {
		"clock_present": True,
		"clock": {"epoch": 100, "days": 100},
		"totals": {"total": 10, "active": 7, "cold": 2, "purgeable": 1, "unknown": 0, "immune": 0},
		"collections": {"work_memories": {"oldest_cold": {"id": "engrama-x", "since_active_days": 77}}},
	}
	data = navigate.build_status(
		workspace="red-pill-sharing",
		root=root,
		memory_dir=memory,
		agent_core=desk,
		topic="memento",
		focus=navigate.STATUS_FOCUS,
		limbo=limbo_report,
	)
	assert "limbo" in data["sources"]
	text = navigate.render_status(data)
	assert "limbo: 10" in text
	assert "cold 2" in text
	assert "engrama-x · 77 días activos" in text


def test_status_limbo_roto_no_bloquea(tmp_path):
	root, memory = _workspace(tmp_path)
	desk = _desk(tmp_path)
	data = navigate.build_status(
		workspace="red-pill-sharing",
		root=root,
		memory_dir=memory,
		agent_core=desk,
		limbo={"error": "qdrant caído"},
	)
	text = navigate.render_status(data)
	assert "limbo: ERROR · qdrant caído" in text


def test_status_incluye_panel_de_uso(tmp_path):
	root, memory = _workspace(tmp_path)
	desk = _desk(tmp_path)
	usage_report = {
		"knobs": {"used_signal": True, "min_exposure": 5, "high_exposure": 20},
		"totals": {
			"exposed": 12,
			"used": 3,
			"global_use_ratio": 0.08,
			"persistent_unused": 4,
			"used_cold": 1,
		},
	}
	data = navigate.build_status(
		workspace="red-pill-sharing",
		root=root,
		memory_dir=memory,
		agent_core=desk,
		usage=usage_report,
	)
	assert "usage" in data["sources"]
	text = navigate.render_status(data)
	assert "uso: señal ON · 12 con exposición · 3 usados · ratio 0.080" in text
	assert "popular-inútil 4" in text
	assert "usados en frío 1" in text


def test_status_uso_roto_no_bloquea(tmp_path):
	root, memory = _workspace(tmp_path)
	desk = _desk(tmp_path)
	data = navigate.build_status(
		workspace="red-pill-sharing",
		root=root,
		memory_dir=memory,
		agent_core=desk,
		usage={"error": "qdrant caído"},
	)
	text = navigate.render_status(data)
	assert "uso: ERROR · qdrant caído" in text


def test_resolve_workspace_acepta_alias_corto():
	pool = [
		SimpleNamespace(name="red-pill-sharing", root=Path("/home/joan/Documents/IA/sharing")),
		SimpleNamespace(name="frankenswarm", root=Path("/home/joan/Documents/IA/frankenswarm")),
	]
	assert navigate.resolve_workspace("sharing", pool).name == "red-pill-sharing"
	assert navigate.resolve_workspace("frankenswarm", pool).name == "frankenswarm"
	assert navigate.resolve_workspace("nope", pool) is None


def test_diagnose_bank_sin_script_no_bloquea(tmp_path):
	result = navigate.diagnose_bank(tmp_path, "python3")
	assert result["ok"] is False
	assert "no encontrado" in result["error"]


def test_navigate_workspace_desconocido_lista_registrados():
	from red_pill.mcp_server import handle_navigate

	result = asyncio.run(handle_navigate({"workspace": "__no_existe__"}))
	text = result[0].text
	assert "[ERROR] Workspace '__no_existe__' not found" in text
	assert "Registered:" in text or "No workspaces are registered" in text
