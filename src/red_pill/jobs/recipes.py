"""Recetas de job en YAML — la forma humana de encolar un trabajo.

Un payload declarativo completo es correcto para la máquina e ilegible para una
persona: nadie debería escribir a mano un JSON de veinte claves en una línea de
terminal. La receta es ese mismo payload en YAML, con comentarios, y viviendo
DONDE le corresponde: en el repositorio del proyecto satélite, junto al script
que describe (`<proyecto>/.red-pill/jobs/<nombre>.yaml`).

Eso completa la doctrina del RFC: si el kernel no debe conocer al satélite, la
receta para ejecutarlo tampoco es del kernel — es del satélite, versionada con
su código.

	red-pill job submit --recipe ~/Documents/IA/frankenswarm/configs/jobs/school.yaml
	red-pill job submit --recipe school          # busca subiendo directorios
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Orden de búsqueda deliberado: primero el directorio de estado local del kernel
# (sin versionar — sirve para ajustes puntuales sin ensuciar el repo), después
# los sitios VERSIONADOS, que son el hogar natural de la receta: describe cómo
# se ejecuta el proyecto, así que pertenece al proyecto y viaja con su historia.
RECIPE_DIRS = (Path(".red-pill") / "jobs", Path("configs") / "jobs", Path("jobs"))
# 'seed': True marca una receta PLANTILLA por-instalación (no una config activa).
# No viaja al payload: es metadata para que el caller distinga seeds de config real.
# `description`/`help`/`params` son metadatos de documentación para `job recipe-list`;
# tampoco viajan al payload (los drivers no los conocen).
RECIPE_DOC_KEYS = ("description", "help", "params")
_META_KEYS = ("source", "priority", "parent", "seed", *RECIPE_DOC_KEYS)


def resolve_recipe_path(reference: str, base_dir: Optional[Path] = None) -> Path:
	"""Acepta una ruta explícita o un nombre corto buscado en el workspace.

	El nombre corto se resuelve subiendo desde el directorio actual, igual que
	hacen el resto de convenciones de proyecto (`.agent/`, `.red-pill/memory/`):
	así `--recipe school` funciona desde cualquier punto del repo satélite.
	"""
	candidate = Path(reference).expanduser()
	if candidate.suffix in (".yaml", ".yml") or candidate.is_file():
		if not candidate.is_file():
			raise FileNotFoundError(f"receta no encontrada: {candidate}")
		return candidate.resolve()

	start = (base_dir or Path.cwd()).resolve()
	for directory in [start, *start.parents]:
		for recipe_dir in RECIPE_DIRS:
			for suffix in (".yaml", ".yml"):
				found = directory / recipe_dir / f"{reference}{suffix}"
				if found.is_file():
					return found.resolve()
	searched = ", ".join(str(d) for d in RECIPE_DIRS)
	raise FileNotFoundError(f"no hay ninguna receta '{reference}' en [{searched}] subiendo desde {start}")


def _load_yaml(path: Path) -> Tuple[str, Dict[str, Any]]:
	"""Lee el YAML de una receta y devuelve (texto, mapa)."""
	import yaml

	text = path.read_text(encoding="utf-8")
	data = yaml.safe_load(text) or {}
	if not isinstance(data, dict):
		raise ValueError(f"la receta {path} debe ser un mapa YAML de claves")
	return text, data


def _leading_comment(text: str) -> str:
	"""Bloque de comentarios de cabecera de una receta, sin los `#`.

	Es el fallback de `description`/`help` para las recetas históricas que ya
	traen su explicación en comentarios (todas las de `configs/jobs/`).
	"""
	lines: List[str] = []
	started = False
	for raw in text.splitlines():
		stripped = raw.strip()
		if not started:
			if not stripped:
				continue
			if not stripped.startswith("#"):
				break
			started = True
		if not stripped.startswith("#"):
			break
		lines.append(re.sub(r"^#\s?", "", raw.strip()))
	return "\n".join(lines).strip()


def _first_paragraph(help_text: str) -> str:
	for para in re.split(r"\n\s*\n", help_text):
		line = " ".join(para.split())
		if line:
			return line
	return ""


def _normalize_params(raw: Any) -> List[Dict[str, Any]]:
	"""Normaliza `params` a `[{"name", "description", ...}]`.

	Acepta un mapa `{nombre: descripción | {description, default, ...}}` o una
	lista de `{name, description, ...}` / strings (nombre a secas).
	"""
	if not raw:
		return []
	items: List[Dict[str, Any]] = []
	if isinstance(raw, dict):
		for name, value in raw.items():
			entry: Dict[str, Any] = {"name": str(name), "description": ""}
			if isinstance(value, dict):
				entry["description"] = str(value.get("description") or value.get("help") or "").strip()
				for key in ("type", "default", "required", "values"):
					if key in value:
						entry[key] = value[key]
			elif value is not None:
				entry["description"] = str(value).strip()
			items.append(entry)
	elif isinstance(raw, list):
		for idx, value in enumerate(raw, 1):
			if isinstance(value, str):
				items.append({"name": value.strip(), "description": ""})
				continue
			if not isinstance(value, dict) or not (value.get("name") or value.get("key")):
				raise ValueError(f"params[{idx}] debe ser un nombre o un mapa con `name`")
			entry = {"name": str(value.get("name") or value.get("key")), "description": str(value.get("description") or value.get("help") or "").strip()}
			for key in ("type", "default", "required", "values"):
				if key in value:
					entry[key] = value[key]
			items.append(entry)
	else:
		raise ValueError("`params` debe ser un mapa o una lista")
	return items


def recipe_metadata(path: Path, *, text: Optional[str] = None, data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
	"""Metadatos de catálogo de una receta (sin construir el payload ejecutable)."""
	if data is None or text is None:
		text, data = _load_yaml(path)
	name = path.stem
	title = str(data.get("title") or "").strip()
	header = _leading_comment(text)
	explicit_desc = data.get("description")
	description = str(explicit_desc).strip() if isinstance(explicit_desc, str) else ""
	if not description:
		description = title or _first_paragraph(header) or name
	explicit_help = data.get("help")
	help_text = str(explicit_help).strip() if isinstance(explicit_help, str) else ""
	if not help_text:
		help_text = header
	return {
		"name": name,
		"path": str(path),
		"source": str(data.get("source") or ""),
		"priority": int(data.get("priority", 5)),
		"parent": data.get("parent"),
		"seed": bool(data.get("seed", False)),
		"template": name.startswith("_TEMPLATE"),
		"title": title,
		"description": description,
		"help": help_text,
		"params": _normalize_params(data.get("params")),
		"mission_id": data.get("mission_id"),
	}


def load_recipe_metadata(reference: str, base_dir: Optional[Path] = None) -> Dict[str, Any]:
	path = resolve_recipe_path(reference, base_dir)
	return recipe_metadata(path)


def discover_recipe_paths(base_dir: Optional[Path] = None) -> Dict[str, Path]:
	"""Todas las recetas visibles desde `base_dir`, con la precedencia del submit.

	Recorre los mismos directorios que `resolve_recipe_path` (subiendo desde el
	cwd): la primera aparición de un nombre gana, igual que al encolarlo.
	"""
	start = (base_dir or Path.cwd()).resolve()
	found: Dict[str, Path] = {}
	for directory in [start, *start.parents]:
		for recipe_dir in RECIPE_DIRS:
			root = directory / recipe_dir
			if not root.is_dir():
				continue
			for suffix in (".yaml", ".yml"):
				for candidate in sorted(root.glob(f"*{suffix}")):
					if candidate.is_file() and candidate.stem not in found:
						found[candidate.stem] = candidate.resolve()
	return found


def list_recipes(
	base_dir: Optional[Path] = None,
	*,
	include_seed: bool = True,
	include_templates: bool = True,
	source: Optional[str] = None,
	pattern: Optional[str] = None,
) -> List[Dict[str, Any]]:
	"""Catálogo de recetas ordenado por nombre para `job recipe-list`."""
	needle = (pattern or "").strip().lower()
	out: List[Dict[str, Any]] = []
	for name, path in sorted(discover_recipe_paths(base_dir).items()):
		info = recipe_metadata(path)
		if not include_seed and info["seed"]:
			continue
		if not include_templates and info["template"]:
			continue
		if source and info["source"] != source:
			continue
		if needle and needle not in name.lower() and needle not in info["description"].lower():
			continue
		out.append(info)
	return out


def load_recipe(reference: str, base_dir: Optional[Path] = None) -> Tuple[str, Dict[str, Any], int, Optional[str], bool]:
	"""Lee una receta y devuelve (source, payload, priority, parent, is_seed).

	`source`, `priority` y `parent` son metadatos del encolado; todo lo demás es
	el payload tal cual, salvo `description`/`help`/`params` (documentación para
	`job recipe-list`, nunca viajan al driver). Un `cwd` ausente o relativo se
	resuelve contra la raíz del proyecto que aloja la receta, de modo que la
	receta es portable y no repite rutas absolutas.

	`is_seed` es True cuando la receta declara `seed: true` — una PLANTILLA
	genérica por-instalación, NO una config activa. El caller debe bloquear (o
	avisar) cuando una receta seed llega a producción sin config real activa.
	"""
	path = resolve_recipe_path(reference, base_dir)
	_text, data = _load_yaml(path)

	source = data.get("source")
	if not source:
		raise ValueError(f"la receta {path} no declara `source` (p.ej. script_job)")

	is_seed = bool(data.get("seed", False))
	payload = {k: v for k, v in data.items() if k not in _META_KEYS}

	# `<raíz>/<dir de recetas>/x.yaml` → la raíz está por encima del directorio
	# conocido (`configs/jobs`, `.red-pill/jobs`, `jobs`). Si la receta vive en
	# otro sitio, su propio directorio hace de raíz.
	project_root = path.parent
	for recipe_dir in RECIPE_DIRS:
		suffix_parts = recipe_dir.parts
		if path.parent.parts[-len(suffix_parts) :] == suffix_parts:
			project_root = Path(*path.parent.parts[: -len(suffix_parts)])
			break
	cwd = payload.get("cwd")
	payload["cwd"] = str(project_root) if not cwd else str((project_root / cwd).resolve() if not Path(cwd).is_absolute() else Path(cwd).expanduser())

	payload.setdefault("title", path.stem)
	return str(source), payload, int(data.get("priority", 5)), data.get("parent"), is_seed
