#!/usr/bin/env python3
"""desk.py — mecánica determinista del desk (RECIPE-001).

El CLI no decide QUÉ hacer: ejecuta lo mecánico que siempre hacemos igual,
después de que el agente (con su receta delante) haya decidido. Tres verbos:

    desk.py new <idea|research|design|pending|in_progress|recipe> <ID> --title ...
    desk.py status <ruta|ID> <nuevo-status> [--reason ...] [--evidence ...]
    desk.py check
    desk.py sync

- `new`: crea la carpeta/fichero con frontmatter y plantilla, sin colisiones de ID.
- `status`: valida y aplica una transición (gate de `ratified`, `blocked/paused`
  con `reason`, archivo con motivo+evidencia, movimientos de cola y a archivo),
  y actualiza `updated`.
- `sync`: regenera los derivados del desk (`STATE.md`, `planner/design/INDEX.md`,
  `planner/recipes/INDEX.md`).
- `check`: comprueba decisiones, enlaces, `STATE.md` y el índice de recetas.

Todo acepta `--dry-run` (donde muta) y `--json` para recibo máquina-legible.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import unicodedata
from datetime import date
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
TOOLS = Path(__file__).resolve().parent

FM_BLOCK = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL | re.MULTILINE)
RECIPE_BLOCK = re.compile(r"```ya?ml\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)
HIDDEN = re.compile(r"(^|/)\.([^/]+)(/|$)")

KINDS = ("idea", "research", "design", "pending", "in_progress", "recipe")
VALID_STATUSES = {
	"spark",
	"llama",
	"maturing",
	"awaiting_operator",
	"parked",
	"dead",
	"superseded",
	"draft",
	"in-design",
	"ratified",
	"implemented",
	"in-observation",
	"closed",
	"active",
	"paused",
	"blocked",
	"archived",
	"pending",
	"in-progress",
}
IC_LABELS = ("Entradas", "Salidas", "Invariantes", "Errores", "Non-goals", "Acceptance")


GUIDE = """desk.py — mecánica determinista del desk (RECIPE-001).

El CLI ejecuta lo mecánico; tú decides QUÉ. No hace falta leer convenciones:
pide ayuda o lee el error, que dice exactamente qué falta.

  desk.py new <kind> <ID> --title "..." [--slug "..."]
      kind: idea | research | design | pending | in_progress | recipe

  desk.py status <ruta|ID> <nuevo-status> [--reason "..."] [--evidence "..."]
      ratified = 0 decisiones open >= medium + IC · paused/blocked = --reason
      archived = --reason + evidencia · pending→in_progress y archivo se mueven solos

  desk.py sync      regenera STATE.md, planner/design/INDEX.md y planner/recipes/INDEX.md
  desk.py check     decisions + links + state + recipes-index

Flags globales: --root DIR (pruebas), --json (recibo máquina-legible).
En cada verbo: --dry-run (no escribe); ayuda detallada: desk.py <verbo> --help.
"""


class DeskError(RuntimeError):
	"""Error mecánico con mensaje accionable (rc≠0)."""


def _today() -> str:
	return date.today().isoformat()


def _slug(text: str) -> str:
	raw = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
	raw = re.sub(r"[^a-zA-Z0-9]+", "-", raw.lower()).strip("-")
	return raw or "item"


def _read_fm(path: Path) -> tuple[str, dict[str, Any], str]:
	text = path.read_text(encoding="utf-8")
	m = FM_BLOCK.match(text)
	if not m:
		raise DeskError(f"{path}: sin frontmatter YAML")
	try:
		fm = yaml.safe_load(m.group(1)) or {}
	except yaml.YAMLError as exc:
		raise DeskError(f"{path}: frontmatter YAML inválido ({exc})") from None
	if not isinstance(fm, dict):
		raise DeskError(f"{path}: el frontmatter no es un mapa")
	return text, fm, text[m.end() :]


def _yaml_field(key: str, value: Any) -> str:
	if isinstance(value, list):
		items = []
		for item in value:
			if isinstance(item, str):
				items.append(json.dumps(item, ensure_ascii=False))
			else:
				items.append(json.dumps(item, ensure_ascii=False))
		return f"{key}: [{', '.join(items)}]"
	dumped = yaml.safe_dump({key: value}, allow_unicode=True, sort_keys=False, width=100000).strip()
	return dumped


def set_fm_fields(text: str, updates: dict[str, Any]) -> str:
	"""Cambia/inserta claves top-level del frontmatter conservando el resto y el cuerpo."""
	m = FM_BLOCK.match(text)
	if not m:
		raise DeskError("sin frontmatter YAML")
	lines = m.group(1).splitlines()
	block_end = m.end(1)
	for key, value in updates.items():
		new_lines = _yaml_field(key, value).splitlines()
		start = next((i for i, ln in enumerate(lines) if re.match(rf"^{re.escape(key)}:", ln)), None)
		if start is None:
			# Insertar antes de la primera lista/continuación no es trivial; al final del bloque.
			lines.extend(new_lines)
		else:
			end = start + 1
			while end < len(lines):
				ln = lines[end]
				if ln.startswith((" ", "\t")) or ln.startswith("- "):
					end += 1
				else:
					break
			lines[start:end] = new_lines
	# Reconstruir preservando delimitadores.
	head = text[: m.start(1)]
	updated = head + "\n".join(lines) + text[block_end:]
	return updated


def _iter_docs(root: Path):
	for p in sorted(root.rglob("*.md")):
		rel = p.relative_to(root).as_posix()
		if HIDDEN.search(rel) or rel in {"FRONTMATTER_TEMPLATE.md"}:
			continue
		try:
			_, fm, _ = _read_fm(p)
		except (DeskError, OSError, UnicodeDecodeError):
			continue
		if fm.get("id"):
			yield p, fm


def _find_by_id(root: Path, ident: str) -> Path | None:
	hits = [p for p, fm in _iter_docs(root) if str(fm.get("id")) == ident]
	if not hits:
		return None
	if len(hits) > 1:
		raise DeskError(f"ID ambiguo `{ident}`: {', '.join(str(p.relative_to(root)) for p in hits)}")
	return hits[0]


def _resolve_doc(root: Path, target: str) -> Path:
	p = Path(target)
	candidates = [p, root / p] if not p.is_absolute() else [p]
	for cand in candidates:
		if cand.exists():
			cand = cand.resolve()
			if cand.is_dir():
				for name in ("README.md", "INDEX.md"):
					if (cand / name).is_file():
						return cand / name
				raise DeskError(f"{cand}: carpeta sin README.md/INDEX.md")
			if cand.is_file():
				return cand
	found = _find_by_id(root, target)
	if found is not None:
		return found
	raise DeskError(f"no encuentro documento ni ID `{target}` en {root}")


def _item_container(root: Path, path: Path) -> tuple[Path, Path, str]:
	"""Devuelve (bandeja, contenedor-a-mover, nombre). Para README/INDEX mueve su carpeta."""
	rel = path.relative_to(root)
	for phase in ("planner/ideas", "planner/research", "planner/design", "planner/pending", "planner/in_progress"):
		if rel.as_posix().startswith(phase + "/"):
			base = root / phase
			if path.name in ("README.md", "INDEX.md"):
				container = path.parent
			else:
				container = path
			return base, container, container.name
	if rel.as_posix().startswith("archive/"):
		return root / "archive", path, path.name
	return root, path, path.name


def _find_by_id_safe(root: Path, ident: str) -> Path | None:
	try:
		hits = [p for p, fm in _iter_docs(root) if str(fm.get("id")) == ident]
	except Exception:
		return None
	return hits[0] if hits else None


def _template(kind: str, ident: str, title: str, slug: str) -> tuple[str, Path, dict[str, Any]]:
	"""Devuelve (contenido_md, ruta_relativa, kind-specific extras)."""
	today = _today()
	if kind == "recipe":
		slug_id = slug
		recipe = {
			"recipe": slug_id,
			"kind": "workflow",
			"status": "draft",
			"purpose": "",
			"applies_when": [],
			"does_not_apply_when": [],
			"steps": [],
			"validation": "",
			"evidence": "",
			"verified": today,
		}
		fm = {
			"type": "note",
			"id": f"RECIPE-{slug_id}",
			"title": title,
			"status": "draft",
			"created": today,
			"updated": today,
			"author": "Aleth (Netrunner) / Joan García",
			"project": "aleth-core",
			"related": ["../design/recipe_authoring/RFC_RECIPE-001-recetas-autoengendradas.md"],
			"tags": ["receta", "recipe-001"],
		}
		body = f"# Receta — {title}\n\n```yaml\n" + yaml.safe_dump(recipe, allow_unicode=True, sort_keys=False).strip() + "\n```\n"
		return _render_fm(fm) + body, Path("planner/recipes") / f"{slug_id}.md", {"recipe_slug": slug_id}

	prefix = {
		"idea": ("planner/ideas", "task", "spark"),
		"research": ("planner/research", "task", "maturing"),
		"design": ("planner/design", "rfc", "draft"),
		"pending": ("planner/pending", "task", "pending"),
		"in_progress": ("planner/in_progress", "task", "in-progress"),
	}[kind]
	base_rel, doc_type, status = prefix
	fm = {
		"type": doc_type,
		"id": ident,
		"title": title,
		"status": status,
		"priority": "Medium",
		"created": today,
		"updated": today,
		"author": "Aleth (Netrunner) / Joan García",
		"project": "aleth-core",
		"related": [],
		"tags": [kind.replace("_", "-")],
	}
	if kind == "idea":
		path = Path(base_rel) / f"{ident}-{slug}" / "README.md"
		body = (
			f"# {ident} — {title}\n\n**Fase**: ideas · **Estado**: `{status}`\n\n"
			"## La idea\n\n\n## Por qué ahora\n\n\n## Preguntas iniciales\n\n1. \n"
		)
	elif kind == "research":
		path = Path(base_rel) / f"{ident}-{slug}" / "README.md"
		body = (
			f"# {ident} — {title}\n\n**Fase**: research · **Estado**: `{status}`\n\n"
			"## La idea\n\n\n## Evidencia / contexto\n\n\n## Preguntas abiertas\n\n1. \n"
		)
	elif kind == "design":
		path = Path(base_rel) / slug / "README.md"
		body = f"# {ident} — {title}\n\n**Estado**: `{status}`\n\n## Motivación\n\n\n## Diseño propuesto\n\n\n## Decisiones abiertas\n\n1. \n"
	else:
		path = Path(base_rel) / f"{ident}-{slug}" / "README.md"
		body = (
			f"# {ident} — {title}\n\n**Fase**: {kind.replace('_', ' ')} · **Estado**: `{status}`\n\n"
			"## Intención\n\n\n## Criterio de hecho\n\n\n## Estado y TODO\n\n- [ ] S-01 \n"
		)
	return _render_fm(fm) + body, path, {}


def _render_fm(fm: dict[str, Any]) -> str:
	lines = ["---"]
	for key, value in fm.items():
		lines.append(_yaml_field(key, value))
	lines.append("---")
	return "\n".join(lines) + "\n\n"


def cmd_new(root: Path, args: argparse.Namespace) -> dict[str, Any]:
	kind = args.kind
	ident = args.id
	if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", ident):
		raise DeskError(f"ID inválido `{ident}`: usa letras, números, guion, punto o underscore")
	slug = args.slug or _slug(args.title)
	if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug):
		slug = _slug(slug)
	content, rel, extras = _template(kind, ident, args.title, slug)
	# ID de receta: `new recipe <slug>` — el argumento es el slug; validar colisión de fichero/slug.
	if kind == "recipe":
		recipe_slug = extras["recipe_slug"]
		for p, fm in _iter_docs(root):
			if str(fm.get("id")) in (f"RECIPE-{recipe_slug}", recipe_slug):
				raise DeskError(f"ya existe una receta con slug `{recipe_slug}`: {p.relative_to(root)}")
	else:
		if _find_by_id_safe(root, ident) is not None:
			p = _find_by_id_safe(root, ident)
			raise DeskError(f"ID `{ident}` ya existe en {p.relative_to(root)}")
		target = root / rel
		if target.exists():
			raise DeskError(f"ya existe la ruta {rel}")
	if (root / rel).exists():
		raise DeskError(f"ya existe la ruta {rel}")
	receipt = {"ok": True, "action": "new", "kind": kind, "id": ident, "path": rel.as_posix(), "dry_run": bool(args.dry_run)}
	if not args.dry_run:
		(root / rel).parent.mkdir(parents=True, exist_ok=True)
		(root / rel).write_text(content, encoding="utf-8")
	return receipt


def _ic_text(path: Path, fm: dict[str, Any], body: str) -> str:
	# IC como sección del propio documento...
	m = re.search(r"(?im)^#{1,4}\s*.*contrato de implementaci[oó]n.*$", body)
	if m:
		return body[m.start() :]
	# ...o fichero hermano (p. ej. rag_soberano/IMPLEMENTATION_CONTRACT.md).
	sibling = path.parent / "IMPLEMENTATION_CONTRACT.md"
	if sibling.is_file():
		return sibling.read_text(encoding="utf-8")
	raise DeskError(
		"no hay Contrato de Implementación (IC): añade una sección `## Contrato de implementación (IC)` "
		"en el documento o un `IMPLEMENTATION_CONTRACT.md` hermano"
	)


def _check_ic(path: Path, fm: dict[str, Any], body: str) -> list[str]:
	text = _ic_text(path, fm, body)
	missing: list[str] = []
	for label in IC_LABELS:
		pat = label.replace("-", r"[- ]")
		if not re.search(rf"(?im)(?:^|\s)[*_`#()\-]*{pat}\b", text):
			missing.append(label)
	return missing


def _decision_gate(fm: dict[str, Any]) -> list[str]:
	bad = []
	raw = fm.get("decisions") or []
	if not isinstance(raw, list):
		return bad
	for d in raw:
		if not isinstance(d, dict):
			continue
		status = str(d.get("status") or "open").lower()
		blast = str(d.get("blast_radius") or "low").lower()
		if status == "open" and blast in ("medium", "high"):
			bad.append(f"{d.get('id', '?')} ({status}/{blast})")
	return bad


def _evidence(fm: dict[str, Any], extra: str | None) -> bool:
	if extra and extra.strip():
		return True
	for key in ("evidence", "observed_evidence"):
		v = fm.get(key)
		if isinstance(v, list) and any(str(x).strip() for x in v):
			return True
		if isinstance(v, str) and v.strip():
			return True
	return False


def cmd_status(root: Path, args: argparse.Namespace) -> dict[str, Any]:
	new_status = args.new_status.strip()
	if new_status not in VALID_STATUSES:
		raise DeskError(f"status inválido `{new_status}`; válidos: {', '.join(sorted(VALID_STATUSES))}")
	path = _resolve_doc(root, args.target)
	text, fm, body = _read_fm(path)
	old_status = str(fm.get("status") or "")
	updates: dict[str, Any] = {"status": new_status, "updated": _today()}
	messages: list[str] = []

	if new_status in ("paused", "blocked"):
		reason = (args.reason or str(fm.get("reason") or "")).strip()
		if not reason:
			raise DeskError(f'`{new_status}` exige motivo: pasa --reason "..." o ten `reason:` ya escrito')
		updates["reason"] = reason
	if new_status == "ratified":
		bad = _decision_gate(fm)
		if bad:
			raise DeskError(f"`ratified` bloqueado por decisiones open de blast ≥ medium: {', '.join(bad)}")
		missing = _check_ic(path, fm, body)
		if missing:
			raise DeskError(f"`ratified` bloqueado: IC incompleto (faltan {', '.join(missing)})")
	if new_status == "archived":
		reason = (args.reason or str(fm.get("archive_reason") or fm.get("reason") or "")).strip()
		if not reason:
			raise DeskError('`archived` exige motivo: pasa --reason "..."')
		if not _evidence(fm, args.evidence):
			raise DeskError('`archived` exige evidencia: `evidence:`/`observed_evidence:` en frontmatter o --evidence "..."')
		updates["archive_reason"] = reason
		updates["archived"] = _today()
		if args.evidence and args.evidence.strip():
			ev = fm.get("evidence")
			items = ev if isinstance(ev, list) else ([ev] if isinstance(ev, str) and ev.strip() else [])
			items = [*items, args.evidence.strip()]
			updates["evidence"] = items
	# Movimientos mecánicos de cola/archivo.
	move_to: Path | None = None
	if new_status == "in-progress" and path.relative_to(root).as_posix().startswith("planner/pending/"):
		base, container, name = _item_container(root, path)
		move_to = root / "planner" / "in_progress" / name
		if move_to.exists():
			raise DeskError(f"destino ya existe: {move_to.relative_to(root)}")
	elif new_status == "archived" and not path.relative_to(root).as_posix().startswith("archive/"):
		_, container, name = _item_container(root, path)
		project = str(fm.get("project") or "aleth-core").strip() or "aleth-core"
		move_to = root / "archive" / project / name
		if move_to.exists():
			raise DeskError(f"destino ya existe: {move_to.relative_to(root)}")

	new_path = path
	container: Path | None = None
	if move_to is not None:
		_, container, name = _item_container(root, path)
		new_path = move_to / path.name if path.name in ("README.md", "INDEX.md") else move_to
	rel_new = new_path.relative_to(root).as_posix()
	receipt = {
		"ok": True,
		"action": "status",
		"path": path.relative_to(root).as_posix(),
		"new_path": rel_new,
		"from": old_status,
		"to": new_status,
		"moved": move_to is not None,
		"dry_run": bool(args.dry_run),
		"messages": messages,
	}
	if args.dry_run:
		return receipt

	new_text = set_fm_fields(text, updates)
	if move_to is not None and container is not None:
		move_to.parent.mkdir(parents=True, exist_ok=True)
		shutil.move(str(container), str(move_to))
	new_path.parent.mkdir(parents=True, exist_ok=True)
	new_path.write_text(new_text, encoding="utf-8")
	return receipt


def _recipe_info(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
	text, fm, _ = _read_fm(path)
	block: dict[str, Any] = {}
	last_err: str = ""
	for m in RECIPE_BLOCK.finditer(text):
		try:
			data = yaml.safe_load(m.group(1)) or {}
		except yaml.YAMLError as exc:
			last_err = str(exc)
			continue
		if isinstance(data, dict) and data.get("recipe"):
			block = data
			break
	if not block:
		extra = f" (YAML inválido: {last_err.splitlines()[0]})" if last_err else ""
		raise DeskError(f"{path}: sin bloque ```yaml``` válido con `recipe:`{extra}")
	return fm, block


def _index_created(path: Path) -> str | None:
	if not path.exists():
		return None
	m = re.search(r"^created:\s*(\S+)\s*$", path.read_text(encoding="utf-8"), re.MULTILINE)
	return m.group(1) if m else None


def recipes_index_text(root: Path, created: str | None = None) -> str:
	recipes_dir = root / "planner" / "recipes"
	rows: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
	if recipes_dir.is_dir():
		for p in sorted(recipes_dir.glob("*.md")):
			if p.name in ("README.md", "INDEX.md"):
				continue
			fm, block = _recipe_info(p)
			rows.append((p.name, fm, block))
	rows.sort(key=lambda r: (str(r[2].get("status") or ""), str(r[2].get("recipe") or r[0])))
	lines = [
		"---",
		"type: index",
		'title: "Recetas — índice perezoso (generado)"',
		"status: active",
		f"created: {created or _today()}",
		'author: "planner/tools/desk.py (generado)"',
		"project: aleth-core",
		"tags: [recipes, indice, generado]",
		"---",
		"",
		"> **Generado por `planner/tools/desk.py sync`** — NO editar a mano; regenéralo.",
		"> Índice ligero: disparadores y anti-casos visibles, cuerpo de la receta perezoso.",
		"> Solo `active` se ofrece; `draft` espera evidencia y `deprecated`/`superseded` quedan por trazabilidad.",
		"",
		f"**{len(rows)} receta(s)**",
		"",
		"| Receta | kind | status | Cuándo aplica | Anti-casos | Verificada |",
		"|---|---|---|---|---|---|",
	]

	def esc(value: Any) -> str:
		if isinstance(value, list):
			s = " · ".join(str(x) for x in value if str(x).strip())
		else:
			s = str(value or "").strip()
		return s.replace("|", "\\|").replace("\n", " ") or "—"

	for name, fm, block in rows:
		slug = str(block.get("recipe") or fm.get("id") or name)
		link = f"[`{slug}`]({name})"
		lines.append(
			f"| {link} | {esc(block.get('kind'))} | `{esc(block.get('status'))}` | "
			f"{esc(block.get('applies_when'))} | {esc(block.get('does_not_apply_when'))} | "
			f"{esc(block.get('verified') or fm.get('updated'))} |"
		)
	if not rows:
		lines.append("| — | — | — | — | — | — |")
	lines.append("")
	return "\n".join(lines)


def write_recipes_index(root: Path) -> tuple[Path, bool]:
	path = root / "planner" / "recipes" / "INDEX.md"
	text = recipes_index_text(root, _index_created(path))
	old = path.read_text(encoding="utf-8") if path.exists() else None
	if old == text:
		return path, False
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")
	return path, True


def _run_tool(name: str, args: list[str]) -> tuple[int, str]:
	script = TOOLS / name
	proc = subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True)
	return proc.returncode, (proc.stdout + proc.stderr).strip()


def cmd_sync(root: Path, args: argparse.Namespace) -> dict[str, Any]:
	report = {"ok": True, "action": "sync", "dry_run": bool(args.dry_run), "written": [], "errors": []}
	if args.dry_run:
		recipes_path, changed = write_recipes_index_check(root)
		if changed:
			report["written"].append(str(recipes_path.relative_to(root)))
		return report
	# Orden: recetas -> familias -> STATE (STATE lista los derivados ya escritos;
	# si no, se generaría sin el INDEX de diseño y --check lo daría por viejo).
	path, changed = write_recipes_index(root)
	if changed:
		report["written"].append(str(path.relative_to(root)))
	rc, out = _run_tool("families.py", ["-o", str(root / "planner" / "design" / "INDEX.md")])
	if rc != 0:
		report["ok"] = False
		report["errors"].append(f"families.py rc={rc}: {out}")
	else:
		report["written"].append("planner/design/INDEX.md")
	rc, out = _run_tool("state.py", ["-o", str(root / "STATE.md")])
	if rc != 0:
		report["ok"] = False
		report["errors"].append(f"state.py rc={rc}: {out}")
	else:
		report["written"].append("STATE.md")
	return report


def write_recipes_index_check(root: Path) -> tuple[Path, bool]:
	path = root / "planner" / "recipes" / "INDEX.md"
	text = recipes_index_text(root, _index_created(path))
	old = path.read_text(encoding="utf-8") if path.exists() else None
	return path, old != text


def cmd_check(root: Path, args: argparse.Namespace) -> dict[str, Any]:
	checks: list[dict[str, Any]] = []
	# Índice de recetas al día.
	try:
		rpath, stale = write_recipes_index_check(root)
		checks.append(
			{"name": "recipes-index", "ok": not stale, "detail": "" if not stale else f"{rpath.relative_to(root)} desfasado — corre desk.py sync"}
		)
	except DeskError as exc:
		checks.append({"name": "recipes-index", "ok": False, "detail": str(exc)})
	for tool, sub in (("decisions.py", "--check"), ("links.py", "--check"), ("state.py", "--check")):
		rc, out = _run_tool(tool, [sub])
		checks.append({"name": tool.removesuffix(".py"), "ok": rc == 0, "detail": out if rc != 0 else ""})
	ok = all(c["ok"] for c in checks)
	return {"ok": ok, "action": "check", "checks": checks}


def main(argv: list[str] | None = None) -> int:
	ap = argparse.ArgumentParser(
		description="Mecánica determinista del desk (RECIPE-001). El CLI ejecuta; tú decides.",
		epilog=GUIDE,
		formatter_class=argparse.RawDescriptionHelpFormatter,
	)
	ap.add_argument("--root", type=Path, default=ROOT, help="Raíz del desk (pruebas; por defecto la del tool)")
	ap.add_argument("--json", action="store_true", help="Recibo JSON")
	sub = ap.add_subparsers(dest="cmd", metavar="verbo")

	p_new = sub.add_parser(
		"new",
		help="Crear ítem/receta con plantilla y frontmatter",
		description="Crea la carpeta/fichero con frontmatter y plantilla; rechaza IDs duplicados.",
		epilog=(
			"Ejemplos:\n"
			'  desk.py new idea IDEA-001 --title "Mi idea"   → planner/ideas/IDEA-001-mi-idea/README.md\n'
			'  desk.py new design RFC-X-001 --title "..." --slug mi-familia → planner/design/mi-familia/README.md\n'
			'  desk.py new recipe mi-receta --title "..."   → planner/recipes/mi-receta.md'
		),
		formatter_class=argparse.RawDescriptionHelpFormatter,
	)
	p_new.add_argument("kind", choices=KINDS, help="tipo de documento a crear")
	p_new.add_argument("id", help="ID único (o slug para recipe)")
	p_new.add_argument("--title", required=True)
	p_new.add_argument("--slug", default="", help="slug de carpeta/nombre (si se omite, sale del título)")
	p_new.add_argument("--dry-run", action="store_true")

	p_status = sub.add_parser(
		"status",
		help="Validar y aplicar transición de estado (y mover cola/archivo)",
		description="Valida los gates mecánicos, actualiza status/updated y mueve si toca.",
		epilog=(
			"Estados frecuentes: draft→in-design→ratified (RFC); spark→llama (idea);\n"
			"pending→in-progress→archived (cola); paused/blocked (exigen --reason).\n"
			"Ejemplos:\n"
			"  desk.py status IDEA-001 llama\n"
			"  desk.py status RFC-X-001 ratified\n"
			'  desk.py status TASK-001 paused --reason "espera X"\n'
			'  desk.py status TASK-001 archived --reason "hecho" --evidence "repo:sha"'
		),
		formatter_class=argparse.RawDescriptionHelpFormatter,
	)
	p_status.add_argument("target", help="ruta al .md/carpeta o ID del frontmatter")
	p_status.add_argument("new_status", help="estado destino")
	p_status.add_argument("--reason", default="", help="motivo (obligatorio en paused/blocked/archived)")
	p_status.add_argument("--evidence", default="", help="evidencia (obligatoria al archivar si no está en frontmatter)")
	p_status.add_argument("--dry-run", action="store_true")

	p_sync = sub.add_parser(
		"sync",
		help="Regenerar derivados (STATE, INDEX de diseño y recetas)",
		description="Regenera STATE.md, planner/design/INDEX.md y planner/recipes/INDEX.md.",
	)
	p_sync.add_argument("--dry-run", action="store_true")

	sub.add_parser(
		"check",
		help="Comprobar decisiones, enlaces, STATE e índice de recetas",
		description="Corre decisions --check, links --check, state --check y comprueba recipes-index.",
	)

	args = ap.parse_args(argv)
	if not args.cmd:
		print(GUIDE)
		return 0
	root = args.root.resolve()
	try:
		if args.cmd == "new":
			res = cmd_new(root, args)
		elif args.cmd == "status":
			res = cmd_status(root, args)
		elif args.cmd == "sync":
			res = cmd_sync(root, args)
		else:
			res = cmd_check(root, args)
	except DeskError as exc:
		res = {"ok": False, "action": args.cmd, "error": str(exc)}
		if args.json:
			print(json.dumps(res, ensure_ascii=False, indent=2))
		else:
			print(f"desk.py: {exc}", file=sys.stderr)
		return 1
	if args.json:
		print(json.dumps(res, ensure_ascii=False, indent=2))
	else:
		if args.cmd == "new":
			print(f"[desk] {'(dry-run) ' if res.get('dry_run') else ''}crear {res['path']}")
		elif args.cmd == "status":
			moved = f" → {res['new_path']}" if res.get("moved") else ""
			print(f"[desk] {'(dry-run) ' if res.get('dry_run') else ''}{res['path']}: {res['from']} → {res['to']}{moved}")
		elif args.cmd == "sync":
			if res.get("ok"):
				print("[desk] sync OK: " + ", ".join(res.get("written") or ["sin cambios"]))
			else:
				print("[desk] sync con errores:", "; ".join(res.get("errors") or []), file=sys.stderr)
		else:
			for c in res.get("checks", []):
				print(f"[desk] {'OK' if c['ok'] else 'FAIL'} {c['name']}" + (f": {c['detail']}" if c["detail"] else ""))
			print("[desk] check OK" if res.get("ok") else "[desk] check con fallos", file=sys.stderr if not res.get("ok") else None)
	return 0 if res.get("ok") else 1


if __name__ == "__main__":
	raise SystemExit(main())
