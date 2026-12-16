"""Navegación simbólica del Búnker: `navigate` / `status` (RFC-RAG-001 §2.4).

El fallo que originó el RFC no fue de contenido: fue de **política de
recuperación**. `recall` dice *qué* recuerdas; no dice *dónde* está la decisión.
`MEMORY.md` dice dónde, pero es un archivo lateral que hay que recordar leer.
Este módulo devuelve en una sola llamada determinista el mapa del workspace y el
estado actual: índice, snapshot, plan vivo, última nota y (en `status`) el
diagnóstico del banco.

No usa embeddings y no escribe nada. La frontera es deliberada:

- **navegación** (este módulo): símbolos y rutas.
- **recall** (Qdrant): vecindad semántica.
- **Memento** (archivo literal): contenido exacto.

El contrato de producción vive en el desk, no en este repo:
``planner/design/rag_soberano/IMPLEMENTATION_CONTRACT.md`` (F1).
"""

from __future__ import annotations

import re
import subprocess
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

import yaml

# Estados de plan que cuentan como "vivos" para `navigate`/`status`.
LIVE_PLAN_STATUS = frozenset({"in-progress", "implemented", "in-observation"})

_TOP_ITEM = re.compile(r"^- \[([ xX~!?])\]\s+\*\*(.+?)\*\*")
_HEADING = re.compile(r"^##\s+(.*)$")
_SECTION_BULLET = re.compile(r"^\s*-\s+(.*)$")
_DATE_IN_NAME = re.compile(r"(\d{4}-\d{2}-\d{2})")
_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---", re.DOTALL)

# Presupuesto de la "arista viva" del plan: lo que se está tocando ahora.
_LIVE_EDGE_MAX_LINES = 40
_LIVE_EDGE_MAX_CHARS = 3_500
_NOTE_LEAD_CHARS = 700
_MAP_ITEM_CHARS = 240

# `status` es, por contrato, el estado del banco y del nocturno (RFC-RAG-001
# §2.4): entre varias aristas vivas, manda la que habla de la noche. `navigate`
# no usa foco: devuelve punteros, no el detalle del plan.
STATUS_FOCUS = ("noche", "nocturno", "nightly", "verde", "degraded", "cobertura", "cierre")

_STOPWORDS = frozenset(
	{
		"que",
		"como",
		"esta",
		"está",
		"este",
		"esto",
		"para",
		"porque",
		"cuando",
		"donde",
		"dónde",
		"sobre",
		"desde",
		"hasta",
		"entre",
		"pero",
		"más",
		"mas",
		"los",
		"las",
		"del",
		"una",
		"uno",
		"con",
		"por",
		"sin",
		"hay",
		"está",
		"estan",
		"están",
	}
)


def normalize(text: str) -> str:
	"""Minúsculas y sin acentos, para comparar sin falsos negativos."""
	decomposed = unicodedata.normalize("NFKD", text)
	return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def tokenize(text: str, *, min_len: int = 3) -> set[str]:
	"""Tokens significativos de una consulta (`¿está estable Memento?` → `{memento}`)."""
	tokens = re.findall(r"[a-z0-9_]+", normalize(text))
	return {t for t in tokens if len(t) >= min_len and t not in _STOPWORDS}


def read_text(path: Path) -> str:
	try:
		return path.read_text(encoding="utf-8")
	except (OSError, UnicodeError):
		return ""


def frontmatter(text: str) -> dict[str, Any]:
	if not text.startswith("---"):
		return {}
	match = _FRONTMATTER.match(text)
	if not match:
		return {}
	try:
		data = yaml.safe_load(match.group(1)) or {}
	except yaml.YAMLError:
		return {}
	return data if isinstance(data, dict) else {}


def body_without_frontmatter(text: str) -> str:
	match = _FRONTMATTER.match(text)
	if not match:
		return text
	return text[match.end() :].lstrip("\n")


def memory_map(text: str, *, max_items: int = 4, max_item_chars: int = _MAP_ITEM_CHARS) -> dict[str, list[str]]:
	"""Secciones de `MEMORY.md` con sus bullets: el mapa, no el contenido.

	Cada bullet se recorta: un puntero de 3.000 caracteres no es un mapa, es
	contenido colado en la navegación. El texto completo sigue en la nota.
	"""
	sections: dict[str, list[str]] = {}
	current: Optional[str] = None
	for line in text.splitlines():
		heading = _HEADING.match(line)
		if heading:
			current = heading.group(1).strip()
			sections[current] = []
			continue
		if current:
			bullet = _SECTION_BULLET.match(line)
			if bullet:
				item = bullet.group(1).strip()
				if len(item) > max_item_chars:
					item = item[: max_item_chars - 1].rstrip() + "…"
				sections[current].append(item)
	return {name: items[:max_items] for name, items in sections.items() if items}


def _note_date(path: Path) -> str:
	match = _DATE_IN_NAME.search(path.name)
	if match:
		return match.group(1)
	try:
		return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")
	except OSError:
		return ""


def _note_matches(path: Path, tokens: set[str]) -> bool:
	if not tokens:
		return True
	blob = normalize(path.name + " " + read_text(path)[:4_000])
	return any(token in blob for token in tokens)


def latest_note(memory_dir: Path, topic: str = "") -> Optional[dict[str, Any]]:
	"""La nota fechada más reciente que toca el tema (con `matched` explícito).

	Si ninguna coincide, devuelve la más reciente con ``matched: False``: es
	contexto útil, pero el recibo no finge que respondía a la pregunta.
	"""
	notes = sorted(list(memory_dir.glob("NOTE_*.md")) + list(memory_dir.glob("HANDOFF_*.md")))
	if not notes:
		return None
	tokens = tokenize(topic)
	matched = [p for p in notes if _note_matches(p, tokens)]
	pool = matched or notes
	chosen = max(pool, key=lambda p: (_note_date(p), p.stat().st_mtime))
	text = read_text(chosen)
	fm = frontmatter(text)
	body = body_without_frontmatter(text)
	body = re.sub(r"(?m)^#{1,6}\s*", "", body)
	lines = body.splitlines()
	if lines and lines[0].startswith("# "):
		body = "\n".join(lines[1:]).strip()
	return {
		"path": str(chosen),
		"status": str(fm.get("status", "")),
		"updated": str(fm.get("updated", "")),
		"title": str(fm.get("title", "")) or (lines[0][2:].strip() if lines and lines[0].startswith("# ") else chosen.stem),
		"lead": " ".join(body.split())[:_NOTE_LEAD_CHARS],
		"matched": bool(matched),
	}


def _plan_matches(path: Path, tokens: set[str], text: str) -> bool:
	if not tokens:
		return True
	blob = normalize(path.parent.name + " " + text[:4_000])
	return any(token in blob for token in tokens)


def find_plan(agent_core: Path, topic: str = "", plan_query: str = "") -> Optional[Path]:
	"""Plan vivo del desk: por id/nombre (`plan_query`) o por tema.

	Devuelve el candidato con mejor puntuación y, a igualdad, el `updated` más
	reciente. No devuelve planes cerrados: para eso está el archivo.
	"""
	planner = agent_core / "planner" / "in_progress"
	if not planner.is_dir():
		return None
	tokens = tokenize(topic)
	query = normalize(plan_query).strip()
	candidates: list[tuple[int, str, Path]] = []
	for path in planner.glob("*/README.md"):
		text = read_text(path)
		fm = frontmatter(text)
		if str(fm.get("status", "")) not in LIVE_PLAN_STATUS:
			continue
		name = normalize(path.parent.name)
		title = normalize(str(fm.get("title", "")))
		if query:
			if query not in name and query not in title:
				continue
			score = 10
		elif tokens:
			if not _plan_matches(path, tokens, text):
				continue
			score = 10 if any(token in name for token in tokens) else 1
		else:
			score = 1
		candidates.append((score, str(fm.get("updated", "")), path))
	if not candidates:
		return None
	return max(candidates)[2]


def list_live_plans(agent_core: Path) -> list[str]:
	planner = agent_core / "planner" / "in_progress"
	if not planner.is_dir():
		return []
	out: list[str] = []
	for path in sorted(planner.glob("*/README.md")):
		fm = frontmatter(read_text(path))
		if str(fm.get("status", "")) in LIVE_PLAN_STATUS:
			out.append(path.parent.name)
	return out


def _plan_item_block(lines: list[str], items: list[tuple[int, str, str]], position: int) -> str:
	"""El item y sus hijos, cortado en el siguiente item o sección."""
	start = items[position][0]
	end = items[position + 1][0] if position + 1 < len(items) else len(lines)
	block = lines[start:end]
	for offset, line in enumerate(block[1:], start=1):
		if _HEADING.match(line):
			block = block[:offset]
			break
	return "\n".join(block[:_LIVE_EDGE_MAX_LINES]).rstrip()[:_LIVE_EDGE_MAX_CHARS]


def plan_summary(path: Path, *, focus: Iterable[str] = ()) -> dict[str, Any]:
	"""Frontmatter + **arista viva**: el item abierto que responde “¿cómo va?”.

	Con `focus` (p. ej. `noche`, `nocturno`, `verde`), gana el item abierto que
	más términos del foco contiene: en un plan con varias ramas vivas, el orden
	del documento no es prioridad. Sin foco, gana el último `[~]`/`[!]`/`[?]`
	(o el último item si no hay ninguno vivo). El resto de aristas vivas se
	devuelve en `others`, para no fingir que solo hay una.
	"""
	text = read_text(path)
	fm = frontmatter(text)
	lines = text.splitlines()
	items: list[tuple[int, str, str]] = []
	for index, line in enumerate(lines):
		match = _TOP_ITEM.match(line)
		if match:
			items.append((index, match.group(1), match.group(2).strip()))

	live_position: Optional[int] = None
	focus_terms = {normalize(term) for term in focus if term}
	if focus_terms:
		best = -1
		for position, item in enumerate(items):
			if item[1] not in "~!?":
				continue
			block = normalize(_plan_item_block(lines, items, position))
			score = sum(1 for term in focus_terms if term in block)
			if score >= best:  # empate: gana el más reciente en el documento
				best = score
				live_position = position
	if live_position is None:
		for position, item in enumerate(items):
			if item[1] in "~!?":
				live_position = position
	if live_position is None and items:
		live_position = len(items) - 1

	live = ""
	if live_position is not None:
		live = _plan_item_block(lines, items, live_position)

	others = [item[2][:80] for position, item in enumerate(items) if position != live_position and item[1] in "~!?"][:5]

	return {
		"path": str(path),
		"id": str(fm.get("id", "")) or path.parent.name,
		"status": str(fm.get("status", "")),
		"updated": str(fm.get("updated", "")),
		"title": str(fm.get("title", "")) or path.parent.name,
		"live": live,
		"others": others,
	}


def build_status(
	*,
	workspace: str,
	root: Path,
	memory_dir: Path,
	agent_core: Path,
	topic: str = "",
	plan_query: str = "",
	focus: Iterable[str] = (),
	diagnose: Optional[dict[str, Any]] = None,
	limbo: Optional[dict[str, Any]] = None,
	usage: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
	"""Compone el estado sin tocar la red ni Qdrant (el diagnóstico se inyecta)."""
	index = memory_dir / "MEMORY.md"
	snapshot = memory_dir / "session_snapshot.md"
	plan = find_plan(agent_core, topic=topic, plan_query=plan_query)
	note = latest_note(memory_dir, topic)

	data: dict[str, Any] = {
		"workspace": workspace,
		"root": str(root),
		"topic": topic,
		"index": str(index) if index.exists() else None,
		"index_map": memory_map(read_text(index)) if index.exists() else {},
		"snapshot": str(snapshot) if snapshot.exists() else None,
		"note": note,
		"plan": plan_summary(plan, focus=focus) if plan else None,
		"diagnose": diagnose,
		"limbo": limbo,
		"usage": usage,
		"sources": [],
	}
	if data["index"]:
		data["sources"].append("index")
	if data["snapshot"]:
		data["sources"].append("snapshot")
	if note:
		data["sources"].append("note")
	if plan:
		data["sources"].append("plan")
	if diagnose:
		data["sources"].append("memento_diagnose")
	if limbo is not None:
		data["sources"].append("limbo")
	if usage is not None:
		data["sources"].append("usage")
	return data


def render_status(data: dict[str, Any], *, now: Optional[datetime] = None) -> str:
	"""Salida humana con recibo: si falta una fuente, se ve."""
	stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
	lines = [f"STATUS {data['workspace']} · {stamp}", f"root: {data['root']}"]

	if data.get("topic"):
		lines.append(f"tema: {data['topic']}")

	index_map = data.get("index_map") or {}
	if index_map:
		lines.append("mapa:")
		for section, items in index_map.items():
			lines.append(f"  [{section}]")
			for item in items:
				lines.append(f"    - {item}")

	plan = data.get("plan")
	if plan:
		lines.append(f"plan: {plan['path']} · status={plan['status']} · updated={plan['updated']}")
		if plan.get("live"):
			lines.append("  arista viva:")
			for line in plan["live"].splitlines():
				lines.append(f"  {line}")
		others = plan.get("others") or []
		if others:
			lines.append(f"  otras aristas: {' | '.join(others)}")
	else:
		lines.append("plan: (no encontrado)")

	note = data.get("note")
	if note:
		mark = "" if note.get("matched", True) else " · (no coincide con el tema)"
		lines.append(f"última nota: {note['path']} · status={note['status']} · updated={note['updated']}{mark}")
		lines.append(f"  {note['title']}")
		lines.append(f"  {note['lead']}")
	else:
		lines.append("última nota: (no encontrada)")

	diagnose = data.get("diagnose")
	if diagnose:
		if diagnose.get("summary"):
			lines.append(f"diagnóstico: {diagnose['summary']}")
		if diagnose.get("warnings"):
			lines.append(f"avisos: {' | '.join(diagnose['warnings'])}")
		if diagnose.get("error"):
			lines.append(f"diagnóstico: ERROR · {diagnose['error']}")
	elif diagnose is not None:
		lines.append("diagnóstico: (sin datos)")

	limbo = data.get("limbo")
	if limbo:
		if limbo.get("error"):
			lines.append(f"limbo: ERROR · {limbo['error']}")
		else:
			totals = limbo.get("totals") or {}
			lines.append(
				f"limbo: {totals.get('total', 0)} → active {totals.get('active', 0)} · "
				f"cold {totals.get('cold', 0)} · purgeable {totals.get('purgeable', 0)} · "
				f"unknown {totals.get('unknown', 0)} · immune {totals.get('immune', 0)}"
			)
			olds = [c["oldest_cold"] for c in (limbo.get("collections") or {}).values() if c.get("oldest_cold")]
			if olds:
				old = max(olds, key=lambda item: item["since_active_days"])
				lines.append(f"  cold más antiguo: {old['id']} · {old['since_active_days']} días activos")
			if not limbo.get("clock_present"):
				lines.append("  (sin reloj de días activos: todo unknown, fail-closed)")

	usage = data.get("usage")
	if usage:
		if usage.get("error"):
			lines.append(f"uso: ERROR · {usage['error']}")
		else:
			totals = usage.get("totals") or {}
			knobs = usage.get("knobs") or {}
			flag = "ON" if knobs.get("used_signal") else "OFF"
			lines.append(
				f"uso: señal {flag} · {totals.get('exposed', 0)} con exposición · {totals.get('used', 0)} usados · "
				f"ratio {float(totals.get('global_use_ratio') or 0):.3f} · "
				f"popular-inútil {totals.get('persistent_unused', 0)} "
				f"(≥{knobs.get('min_exposure', 5)} rec) · usados en frío {totals.get('used_cold', 0)}"
			)

	sources = ", ".join(data.get("sources") or []) or "(ninguna)"
	lines.append(f"fuentes: {sources}")
	return "\n".join(lines)


def diagnose_bank(project_root: Path, python: str, *, timeout: float = 90.0) -> dict[str, Any]:
	"""`memento_diagnose.py --bank` como subproceso; nunca bloquea `status`."""
	script = project_root / "scripts" / "memento_diagnose.py"
	if not script.exists():
		return {"ok": False, "error": f"no encontrado: {script}", "warnings": []}
	try:
		proc = subprocess.run(
			[python, str(script), "--bank"],
			cwd=str(project_root),
			capture_output=True,
			text=True,
			timeout=timeout,
		)
	except (OSError, subprocess.TimeoutExpired) as exc:
		return {"ok": False, "error": str(exc), "warnings": []}
	output = (proc.stdout or "") + (proc.stderr or "")
	summary = ""
	warnings: list[str] = []
	for line in output.splitlines():
		stripped = line.strip()
		if stripped.startswith("banco:"):
			summary = stripped
		elif stripped.startswith("aviso:"):
			warnings.append(stripped)
	return {"ok": bool(summary), "summary": summary, "warnings": warnings[:5], "returncode": proc.returncode}


def resolve_workspace(name: str, workspaces: Iterable[Any]) -> Optional[Any]:
	"""Resuelve nombre exacto o alias corto (`sharing` → `red-pill-sharing`).

	`find_workspace` ya cubre nombre y ruta; este fallback evita el callejón sin
	salida que midió el 2026-11-18: el registro lo llama `red-pill-sharing` y el
	agente pidió `sharing`.
	"""
	wanted = normalize(name).strip()
	if not wanted:
		return None
	pool = list(workspaces)
	for ws in pool:
		if normalize(ws.name) == wanted:
			return ws
	for ws in pool:
		if normalize(ws.name).endswith("-" + wanted) or normalize(Path(ws.root).name) == wanted:
			return ws
	return None
