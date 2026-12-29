"""disk_report.py — recuento de espacio en disco por secciones (D-07).

Mapa canónico y medición real de dónde vive cada cosa: modelos (en todas sus
ubicaciones), memoria (Qdrant + Memento), desk, cajas del bench (Qdrant, estado,
desk, kernel), contenedores, backups, `~/opt`, workspaces, cachés y config.

- Mide como `du` (bloques reales, symlinks no seguidos, hardlinks deduplicados
dentro de cada nodo) y da un total único con hardlinks deduplicados entre
secciones (columna `hardlink_overlap_bytes`).
- Para volúmenes de cajas con uid mapeado (p. ej. `101000`), si el escaneo
directo no tiene permiso, recurre a `podman unshare du -sk` de forma
transparente (`method="podman-unshare"`).
- No modifica nada: es solo lectura.

Uso CLI: `red-pill disk [--section ID[,ID]] [--depth N] [--top N] [--json]`.
Documentación y normas: `docs/TECHNICAL/DISK_LAYOUT.md`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable

# Raíces que pueden requerir `podman unshare` (uid mapeado de las cajas).
_VOLUMES_MARKER = "/containers/storage/volumes/"


def fmt_bytes(n: int) -> str:
	"""Formatea bytes en unidades binarias cortas (G/M/K) como `du`."""
	for unit, size in (("T", 1 << 40), ("G", 1 << 30), ("M", 1 << 20), ("K", 1 << 10)):
		if n >= size:
			return f"{n / size:.1f} {unit}"
	return f"{n} B"


def _slug(text: str) -> str:
	return re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower() or "x"


@dataclass
class Node:
	id: str
	label: str
	paths: list[Path] = field(default_factory=list)
	children: list["Node"] = field(default_factory=list)
	note: str = ""
	bytes: int = 0
	owned: int = 0
	exists: bool = False
	method: str = ""
	# Hijos directos medidos durante el escaneo (nombre, ruta, bytes du-like).
	auto: list[tuple[str, Path, int]] = field(default_factory=list, repr=False)

	@property
	def is_group(self) -> bool:
		return bool(self.children)


class DiskScanner:
	"""Escáner de tamaños con deduplicación de hardlinks y fallback podman."""

	def __init__(self, podman_fallback: bool = True):
		self.podman = bool(podman_fallback) and shutil.which("podman") is not None
		self.global_seen: set[tuple[int, int]] = set()
		self._du_cache: dict[str, int] = {}
		self._breakdown_cache: dict[str, list[tuple[str, Path, int]]] = {}

	def _podman_du(self, path: Path) -> int | None:
		key = str(path)
		if key in self._du_cache:
			return self._du_cache[key]
		if not self.podman:
			return None
		try:
			res = subprocess.run(
				["podman", "unshare", "du", "-sk", key],
				capture_output=True,
				text=True,
				timeout=300,
			)
		except (OSError, subprocess.SubprocessError):
			return None
		if res.returncode != 0 or not res.stdout.strip():
			return None
		try:
			kb = int(res.stdout.strip().splitlines()[-1].split()[0])
		except (ValueError, IndexError):
			return None
		value = kb * 1024
		self._du_cache[key] = value
		return value

	def _podman_breakdown(self, path: Path) -> list[tuple[str, Path, int]]:
		key = str(path)
		if key in self._breakdown_cache:
			return self._breakdown_cache[key]
		if not self.podman:
			return []
		script = 'du -sk "$1"/* "$1"/.[!.]* 2>/dev/null'
		try:
			res = subprocess.run(
				["podman", "unshare", "sh", "-c", script, "sh", key],
				capture_output=True,
				text=True,
				timeout=300,
			)
		except (OSError, subprocess.SubprocessError):
			return []
		entries: list[tuple[str, Path, int]] = []
		for line in res.stdout.splitlines():
			parts = line.split("\t", 1)
			if len(parts) != 2:
				continue
			try:
				kb = int(parts[0].strip())
			except ValueError:
				continue
			child = Path(parts[1])
			if child.exists() or child.is_symlink():
				entries.append((child.name, child, kb * 1024))
		entries.sort(key=lambda item: item[2], reverse=True)
		self._breakdown_cache[key] = entries
		return entries

	def _account(
		self,
		st: os.stat_result,
		local_seen: set[tuple[int, int]],
		global_seen: set[tuple[int, int]] | None,
	) -> tuple[int, int]:
		"""Devuelve (bytes_du, bytes_owned) para un inodo; 0 si es hardlink repetido local."""
		blocks = getattr(st, "st_blocks", None)
		# st_blocks==0 en un fichero disperso (Qdrant WAL) significa 0 bloques
		# asignados: nunca caer a st_size, o se infla el tamaño aparente.
		size = blocks * 512 if blocks is not None else st.st_size
		key = (st.st_dev, st.st_ino)
		if st.st_nlink > 1:
			if key in local_seen:
				return 0, 0
			local_seen.add(key)
		owned = size
		if st.st_nlink > 1 and global_seen is not None:
			if key in global_seen:
				owned = 0
			else:
				global_seen.add(key)
		return size, owned

	def _walk(self, root: Path, global_seen: set[tuple[int, int]] | None) -> tuple[int, int, list[tuple[str, Path, int]], bool]:
		"""Recorre `root` y devuelve (bytes, owned, desglose_hijos_directos, had_error)."""
		local_seen: set[tuple[int, int]] = set()
		top_sizes: dict[str, int] = {}
		total = owned = 0
		had_error = False
		stack: list[tuple[Path, str | None]] = [(root, None)]
		while stack:
			current, top_name = stack.pop()
			batch: list[tuple[str, str, os.stat_result]] = []
			try:
				with os.scandir(current) as it:
					for entry in it:
						# El stat se hace con el fd del scandir aún abierto; tras
						# cerrarlo, entry.stat() puede leer un fd reutilizado.
						try:
							batch.append((entry.name, entry.path, entry.stat(follow_symlinks=False)))
						except OSError:
							continue
			except OSError:
				had_error = True
				continue
			for name, path_str, st in batch:
				is_dir = stat.S_ISDIR(st.st_mode)
				size, own = self._account(st, local_seen, global_seen)
				if size:
					total += size
					owned += own
					bucket = top_name if top_name is not None else name
					top_sizes[bucket] = top_sizes.get(bucket, 0) + size
				if is_dir:
					stack.append((Path(path_str), top_name if top_name is not None else name))
		breakdown = []
		for name, size in top_sizes.items():
			breakdown.append((name, root / name, size))
		breakdown.sort(key=lambda item: item[2], reverse=True)
		return total, owned, breakdown, had_error

	def _measure_path(self, path: Path, global_seen: set[tuple[int, int]] | None) -> tuple[int, int, list[tuple[str, Path, int]], str]:
		try:
			st = path.lstat()
		except OSError:
			return 0, 0, [], "missing"
		if not stat.S_ISDIR(st.st_mode):
			local_seen: set[tuple[int, int]] = set()
			size, own = self._account(st, local_seen, global_seen)
			return size, own, [], "file"
		total, owned, breakdown, had_error = self._walk(path, global_seen)
		if had_error:
			fallback = self._podman_du(path)
			if fallback is not None:
				return fallback, fallback, [], "podman-unshare"
			return total, owned, breakdown, "walk-partial"
		return total, owned, breakdown, "walk"

	def measure(self, node: Node) -> None:
		"""Mide un nodo (grupo o hoja) y rellena bytes/owned/exists/method/auto."""
		if node.children:
			for child in node.children:
				self.measure(child)
			node.exists = any(child.exists for child in node.children)
			node.bytes = sum(child.bytes for child in node.children)
			node.owned = sum(child.owned for child in node.children)
			node.method = "group"
			return
		node.exists = any(path.exists() or path.is_symlink() for path in node.paths)
		if not node.exists:
			return
		total = owned = 0
		auto: list[tuple[str, Path, int]] = []
		methods: list[str] = []
		for path in node.paths:
			if not (path.exists() or path.is_symlink()):
				continue
			size, own, breakdown, method = self._measure_path(path, self.global_seen)
			total += size
			owned += own
			methods.append(method)
			if len(node.paths) == 1 and breakdown:
				auto = breakdown
			elif len(node.paths) > 1:
				auto.append((path.name or str(path), path, size))
		node.bytes = total
		node.owned = owned
		node.auto = auto
		node.method = ",".join(sorted(set(methods)))

	def preview(self, path: Path) -> tuple[int, list[tuple[str, Path, int]]]:
		"""Mide una ruta para desglose visual (sin tocar el `seen` global)."""
		try:
			st = path.lstat()
		except OSError:
			return 0, []
		if not stat.S_ISDIR(st.st_mode):
			return self._measure_path(path, None)[0], []
		total, _owned, breakdown, had_error = self._walk(path, None)
		if had_error:
			fallback = self._podman_du(path)
			if fallback is not None:
				return fallback, self._podman_breakdown(path)
			return total, breakdown
		return total, breakdown


def _short_path(path: Path, home: Path) -> str:
	try:
		rel = path.resolve().relative_to(home.resolve())
		return "~/" + str(rel) if str(rel) != "." else "~"
	except Exception:
		return str(path)


def _dir_children(path: Path) -> list[Path]:
	try:
		with os.scandir(path) as it:
			entries = sorted((Path(e.path) for e in it), key=lambda p: p.name)
		return entries
	except OSError:
		return []


def _node_from_path(node_id: str, label: str, path: Path, note: str = "") -> Node:
	return Node(id=node_id, label=label, paths=[path], note=note)


def _section_children(section_id: str, entries: Iterable[tuple[str, str, object]], note: str = "") -> list[Node]:
	nodes: list[Node] = []
	for child_id, label, spec in entries:
		paths = [spec] if isinstance(spec, Path) else list(spec)  # type: ignore[arg-type]
		nodes.append(Node(id=f"{section_id}.{child_id}", label=label, paths=[Path(p) for p in paths]))
	return nodes


def build_forest(home: Path) -> list[Node]:
	"""Construye el árbol canónico de secciones/nodos para `home`."""
	home = Path(home)
	data = home / ".local" / "share" / "red-pill"
	dokime = home / ".local" / "share" / "dokime"
	storage = home / ".local" / "share" / "containers" / "storage"
	volumes = storage / "volumes"
	ia = home / "Documents" / "IA"
	opt = home / "opt"
	cache = home / ".cache"

	sections: list[Node] = []

	# ── Modelos (todas las ubicaciones) ──────────────────────────────────────
	sections.append(
		Node(
			id="models",
			label="Modelos",
			note="LLM kernel, PolyStrata, Fermión, media y caché HF",
			children=_section_children(
				"models",
				[
					("kernel-llm", "LLM kernel", data / "models"),
					("polystrata-llm", "LLM PolyStrata (Swift)", ia / "PolyStrata-data" / "models"),
					("polystrata-packs", "Packs PolyStrata", ia / "PolyStrata-data" / "packs"),
					("fermion", "Fermión (Neutrino)", home / ".fermion" / "models"),
					("image-forge", "Media: image-forge", opt / "image-forge"),
					("custom-image", "Media: custom image models", opt / "red-pill-custom-image-models"),
					("hf-cache", "Caché HuggingFace", cache / "huggingface"),
				],
			),
		)
	)

	# ── Memoria curada y crudo del Búnker ────────────────────────────────────
	sections.append(
		Node(
			id="memory",
			label="Memoria (Qdrant + Memento + crudo)",
			note="Búnker real; nunca se mezcla con los benches",
			children=_section_children(
				"memory",
				[
					("qdrant", "Qdrant Búnker", data / "db"),
					("memento", "Memento vivo", data / "memento"),
					("memento-archive", "Memento archivo", data / "memento_archive"),
					("memento-backups", "Memento backups", data / "memento_backups"),
					("memento-registry", "memento_registry.json", data / "memento_registry.json"),
					("conversations", "Conversaciones crudas", data / "unencrypted_conversations"),
					("telegram", "Telegram", data / "telegram_conversations"),
				],
			),
		)
	)

	# ── Estado operativo del Búnker ──────────────────────────────────────────
	state_children = []
	for name, label in (
		("state", "Estado"),
		("queue", "Cola"),
		("daemon", "Daemon"),
		("runtime_servers", "Servidores en runtime"),
		("prompts", "Prompts"),
		("pilots", "Pilots"),
		("curriculum", "Currículum"),
		("scribe-state", "Scribe"),
		("soundfonts", "Soundfonts"),
		("keys", "Claves (solo tamaño)"),
	):
		state_children.append(Node(id=f"state.{name}", label=label, paths=[data / name]))
	assigned_data = {
		"models",
		"db",
		"memento",
		"memento_archive",
		"memento_backups",
		"memento_registry.json",
		"unencrypted_conversations",
		"telegram_conversations",
		"state",
		"queue",
		"daemon",
		"runtime_servers",
		"prompts",
		"pilots",
		"curriculum",
		"scribe-state",
		"soundfonts",
		"keys",
		"backups",
		"venvs",
		"llmtools-venv",
		"laya-venv",
	}
	other_paths = [p for p in _dir_children(data) if p.name not in assigned_data]
	if other_paths:
		state_children.append(Node(id="state.other", label="Otros (raíz red-pill)", paths=other_paths))
	sections.append(
		Node(
			id="state",
			label="Estado operativo del Búnker",
			note="sesiones, cola, daemon, logs y restos de ~/.local/share/red-pill",
			children=state_children,
		)
	)

	# ── Venvs / entornos ─────────────────────────────────────────────────────
	sections.append(
		Node(
			id="venvs",
			label="Entornos y venvs",
			children=_section_children(
				"venvs",
				[
					("llmtools", "llmtools-venv", data / "llmtools-venv"),
					("laya", "laya-venv", data / "laya-venv"),
					("venvs", "venvs", data / "venvs"),
				],
			),
		)
	)

	# ── Desk ─────────────────────────────────────────────────────────────────
	sections.append(
		Node(
			id="desk",
			label="Desk",
			note="Aleth_Core: planner, notas, archivo y estado",
			children=_section_children("desk", [("aleth-core", "Aleth_Core", ia / "Aleth_Core")]),
		)
	)

	# ── Benchs: una caja por persona ─────────────────────────────────────────
	box_names: list[str] = []
	boxes_dir = dokime / "boxes"
	if boxes_dir.is_dir():
		box_names = sorted(p.stem for p in boxes_dir.glob("*.json") if p.is_file())
	bench_children: list[Node] = []
	for box in box_names:
		qdrant_data = volumes / f"{box}-qdrant" / "_data"
		state_data = volumes / f"{box}-state" / "_data"
		bench_children.append(
			Node(id=f"benches.{box}.qdrant", label=f"{box} · Qdrant", paths=[qdrant_data], note="memoria curada de la caja")
		)
		state_entries = [p for p in _dir_children(state_data)]
		if state_entries:
			state_node = Node(
				id=f"benches.{box}.state",
				label=f"{box} · estado",
				note="volumen <box>-state (home, xdg, tmp, workspace…)",
				children=[
					Node(id=f"benches.{box}.state.{_slug(p.name)}", label=p.name, paths=[p]) for p in state_entries
				],
			)
		else:
			state_node = Node(
				id=f"benches.{box}.state",
				label=f"{box} · estado",
				paths=[state_data],
				note="volumen <box>-state",
			)
		bench_children.append(state_node)
		bench_children.append(
			Node(
				id=f"benches.{box}.desk",
				label=f"{box} · desk",
				paths=[dokime / "desk" / box],
				note="inbox/outbox/notas (bind del host)",
			)
		)
		bench_children.append(
			Node(
				id=f"benches.{box}.kernel",
				label=f"{box} · kernel",
				paths=[dokime / "kernel" / box],
				note="worktree del kernel (código + .venv regenerable)",
			)
		)
	sections.append(
		Node(
			id="benches",
			label="Benchs (cajas)",
			note="una caja por persona: Qdrant, estado, desk y kernel propios",
			children=bench_children,
		)
	)

	# ── Contenedores (overlay + volúmenes no-caja) ───────────────────────────
	container_children = [
		Node(id="containers.overlay", label="overlay (imágenes/capas)", paths=[storage / "overlay"]),
		Node(id="containers.layers", label="overlay-layers", paths=[storage / "overlay-layers"]),
	]
	box_volume_names = {f"{box}-{kind}" for box in box_names for kind in ("state", "qdrant")}
	for vol in _dir_children(volumes):
		if vol.name in box_volume_names:
			continue
		container_children.append(
			Node(id=f"containers.vol.{_slug(vol.name)}", label=f"volumen {vol.name[:16]}", paths=[vol / "_data"], note=vol.name)
		)
	sections.append(
		Node(
			id="containers",
			label="Contenedores (overlay + volúmenes huérfanos)",
			note="capas/imágenes podman y volúmenes que no son de una caja",
			children=container_children,
		)
	)

	# ── Backups ──────────────────────────────────────────────────────────────
	sections.append(
		Node(
			id="backups",
			label="Backups",
			children=_section_children(
				"backups",
				[
					("documents-ia", "Documents/IA/backups (qdrant + export)", ia / "backups"),
					("redpill-data", "~/.local/share/red-pill/backups", data / "backups"),
					("dokime", "~/.local/share/dokime/backups", dokime / "backups"),
					("bkp-titanium", "Documents/bkpTitanium", home / "Documents" / "bkpTitanium"),
				],
			),
		)
	)

	# ── ~/opt (runtimes y apps; los modelos media ya están en `models`) ──────
	opt_excluded = {"image-forge", "red-pill-custom-image-models"}
	opt_children = [
		Node(id=f"opt.{_slug(p.name)}", label=p.name, paths=[p])
		for p in _dir_children(opt)
		if p.name not in opt_excluded
	]
	sections.append(
		Node(
			id="opt",
			label="~/opt (runtimes, apps y forges)",
			note="llama.cpp-*, k2-bench, apps… (media models en Models)",
			children=opt_children,
		)
	)

	# ── Workspaces / repos ───────────────────────────────────────────────────
	known_ia = {"Aleth_Core", "PolyStrata-data", "sharing", "frankenswarm", "polystrata", "backups"}
	ws_children = [
		Node(id="workspaces.sharing", label="sharing (repo kernel)", paths=[ia / "sharing"]),
		Node(id="workspaces.frankenswarm", label="frankenswarm", paths=[ia / "frankenswarm"]),
		Node(id="workspaces.polystrata", label="polystrata", paths=[ia / "polystrata"]),
	]
	other_ia = [p for p in _dir_children(ia) if p.name not in known_ia]
	for p in other_ia:
		ws_children.append(Node(id=f"workspaces.{_slug(p.name)}", label=p.name, paths=[p]))
	sections.append(
		Node(
			id="workspaces",
			label="Workspaces / repos (~/Documents/IA)",
			children=ws_children,
		)
	)

	# ── Cachés ───────────────────────────────────────────────────────────────
	cache_children = [
		Node(id="caches.uv", label="uv (fuente de hardlinks)", paths=[cache / "uv"]),
	]
	cache_children += [
		Node(id=f"caches.{_slug(p.name)}", label=p.name, paths=[p])
		for p in _dir_children(cache)
		if p.name not in {"uv", "huggingface"}
	]
	sections.append(
		Node(
			id="caches",
			label="Cachés",
			note="uv (podable), HF va en Models; resto de ~/.cache",
			children=cache_children,
		)
	)

	# ── Config ───────────────────────────────────────────────────────────────
	sections.append(
		Node(
			id="config",
			label="Config (~/.config/red-pill)",
			note="perfiles, catálogo y backups .bak",
			children=_section_children("config", [("red-pill", "~/.config/red-pill", home / ".config" / "red-pill")]),
		)
	)

	# ── Resto de datos de apps del home (fuera del ecosistema Red-Pill) ───────
	home_other_children: list[Node] = []
	for p in _dir_children(home / ".local" / "share"):
		if p.name in {"red-pill", "dokime", "containers"}:
			continue
		home_other_children.append(Node(id=f"home-other.share.{_slug(p.name)}", label=f"~/.local/share/{p.name}", paths=[p]))
	for p in _dir_children(home / ".config"):
		if p.name == "red-pill":
			continue
		home_other_children.append(Node(id=f"home-other.config.{_slug(p.name)}", label=f"~/.config/{p.name}", paths=[p]))
	for p in _dir_children(home / "Documents"):
		if p.name in {"IA", "bkpTitanium"}:
			continue
		home_other_children.append(Node(id=f"home-other.doc.{_slug(p.name)}", label=f"~/Documents/{p.name}", paths=[p]))
	sections.append(
		Node(
			id="home-other",
			label="Otras apps del home",
			note="~/.local/share, ~/.config y ~/Documents fuera del ecosistema",
			children=home_other_children,
		)
	)

	return sections


def _measure_selected(sections: list[Node], scanner: DiskScanner, only: set[str] | None) -> list[Node]:
	selected = []
	for section in sections:
		if only is not None and section.id not in only:
			continue
		scanner.measure(section)
		selected.append(section)
	return selected


def _sorted_children(node: Node) -> list[Node]:
	return sorted(node.children, key=lambda c: (-c.bytes, c.label.lower()))


def _cap(items: list, top: int) -> list:
	if top <= 0 or len(items) <= top:
		return items
	return items[:top]


def _export_auto(
	entries: list[tuple[str, Path, int]],
	node: Node,
	level: int,
	depth: int,
	top: int,
	scanner: DiskScanner,
	home: Path,
) -> list[dict]:
	children = []
	sorted_entries = sorted(entries, key=lambda item: (-item[2], item[0].lower()))
	visible = _cap(sorted_entries, top)
	hidden = sorted_entries[len(visible) :]
	for name, path, size in visible:
		child = {
			"id": f"{node.id}.{_slug(name)}",
			"label": name,
			"bytes": size,
			"owned": None,
			"exists": path.exists() or path.is_symlink(),
			"method": "auto",
			"note": "",
			"paths": [str(path)],
		}
		if level < depth:
			child_size, child_entries = scanner.preview(path)
			if child_entries:
				child["bytes"] = child_size
				child["children"] = _export_auto(
					child_entries,
					Node(id=child["id"], label=name, paths=[path]),
					level + 1,
					depth,
					top,
					scanner,
					home,
				)
		children.append(child)
	if hidden:
		children.append(
			{
				"id": f"{node.id}.more",
				"label": f"… {len(hidden)} más",
				"bytes": sum(item[2] for item in hidden),
				"owned": None,
				"exists": True,
				"method": "auto",
				"note": "",
				"paths": [],
			}
		)
	return children


def _export_node(node: Node, level: int, depth: int, top: int, scanner: DiskScanner, home: Path) -> dict:
	paths = [str(p) for p in node.paths]
	entry = {
		"id": node.id,
		"label": node.label,
		"bytes": node.bytes,
		"owned": node.owned,
		"exists": node.exists,
		"method": node.method,
		"note": node.note,
		"paths": paths,
	}
	if level >= depth:
		return entry
	if node.children:
		children = _sorted_children(node)
		visible = _cap(children, top)
		hidden = children[len(visible) :]
		entry["children"] = [_export_node(child, level + 1, depth, top, scanner, home) for child in visible]
		if hidden:
			entry["children"].append(
				{
					"id": f"{node.id}.more",
					"label": f"… {len(hidden)} más",
					"bytes": sum(child.bytes for child in hidden),
					"owned": sum(child.owned for child in hidden),
					"exists": True,
					"method": "group",
					"note": "",
					"paths": [],
				}
			)
	elif node.auto:
		entry["children"] = _export_auto(node.auto, node, level + 1, depth, top, scanner, home)
	return entry


def build_report(
	home: str | Path | None = None,
	only: Iterable[str] | None = None,
	depth: int = 2,
	top: int = 12,
	podman_fallback: bool = True,
) -> dict:
	"""Construye el informe (dict listo para JSON/monitor)."""
	home_path = Path(home).expanduser() if home else Path.home()
	forest = build_forest(home_path)
	valid_ids = {section.id for section in forest}
	only_set = set(only) if only else None
	if only_set is not None:
		unknown = sorted(only_set - valid_ids)
		if unknown:
			raise ValueError(f"sección desconocida: {', '.join(unknown)} (válidas: {', '.join(sorted(valid_ids))})")
	scanner = DiskScanner(podman_fallback=podman_fallback)
	sections = _measure_selected(forest, scanner, only_set)
	depth = max(1, int(depth))
	top = max(0, int(top))
	exported = [_export_node(section, 1, depth, top, scanner, home_path) for section in sections]
	exported.sort(key=lambda item: (-item["bytes"], item["label"].lower()))
	sum_sections = sum(item["bytes"] for item in exported)
	total = sum(item["owned"] or 0 for item in exported)
	overlap = max(0, sum_sections - total)
	return {
		"generated_at": datetime.now().isoformat(timespec="seconds"),
		"home": str(home_path),
		"depth": depth,
		"top": top,
		"filtered_sections": sorted(only_set) if only_set else [],
		"sections": exported,
		"sum_sections_bytes": sum_sections,
		"total_bytes": total,
		"hardlink_overlap_bytes": overlap,
		"podman_fallback": scanner.podman,
	}


def _node_info(entry: dict, home: Path, level: int) -> str:
	parts = []
	paths = entry.get("paths") or []
	if level <= 2 and paths:
		first = Path(paths[0])
		info_path = _short_path(first, home)
		if len(paths) > 1:
			info_path += f" (+{len(paths) - 1})"
		parts.append(info_path)
	if entry.get("note"):
		parts.append(entry["note"])
	if entry.get("method") == "walk-partial":
		parts.append("⚠ permisos: tamaño parcial")
	if entry.get("method") == "podman-unshare":
		parts.append("(medido con podman unshare)")
	return " · ".join(parts)


def format_report_text(report: dict) -> str:
	"""Renderiza el informe como tabla de texto legible."""
	home = Path(report["home"])
	rows: list[tuple[int, str, str, str]] = []

	def walk(entry: dict, level: int, is_section: bool) -> None:
		label = entry["label"]
		if is_section:
			label = f"{label} [{entry['id']}]"
		if not entry.get("exists", True) and level > 1:
			return
		info = _node_info(entry, home, level)
		rows.append((level, label, fmt_bytes(entry["bytes"]), info))
		for child in entry.get("children", []):
			walk(child, level + 1, False)

	for section in report["sections"]:
		walk(section, 1, True)

	label_width = min(44, max((len(label) for _, label, _, _ in rows), default=10))
	lines = [
		f"[disk] Red-Pill · {report['generated_at'].replace('T', ' ')}",
		f"Total real (hardlinks deduplicados): {fmt_bytes(report['total_bytes'])}"
		f" · suma de secciones: {fmt_bytes(report['sum_sections_bytes'])}"
		f" · solape hardlinks: {fmt_bytes(report['hardlink_overlap_bytes'])}",
	]
	if report.get("filtered_sections"):
		lines.append(f"Filtrado: {', '.join(report['filtered_sections'])} (depth={report['depth']})")
	lines.append("")
	for level, label, size, info in rows:
		indent = "  " * (level - 1)
		if level == 1:
			lines.append(f"{indent}{label} — {size}")
		else:
			line = f"{indent}{label.ljust(label_width)}  {size.rjust(9)}"
			if info:
				line += f"  {info}"
			lines.append(line)
	return "\n".join(lines)


def run_cli(args: argparse.Namespace) -> int:
	"""Punto de entrada desde `red-pill disk` (devuelve código de salida)."""
	only: list[str] = []
	for raw in getattr(args, "section", None) or []:
		only.extend(part.strip() for part in raw.split(",") if part.strip())
	try:
		report = build_report(
			only=only or None,
			depth=getattr(args, "depth", 2),
			top=getattr(args, "top", 12),
			podman_fallback=not getattr(args, "no_podman", False),
		)
	except ValueError as exc:
		print(f"[disk] {exc}", file=sys.stderr)
		return 2
	if getattr(args, "json", False):
		print(json.dumps(report, ensure_ascii=False, indent=2))
	else:
		print(format_report_text(report))
	return 0
