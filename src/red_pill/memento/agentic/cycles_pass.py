"""Adopción del pase por ciclos/partes en el pase real (T-01).

La lógica de anotar por partes vive en `scripts/memento_part.py` (probada con
datos reales); aquí solo se enruta el pase real a esa ruta, en vez de
reimplementarla. Un `--target` puede ser una sesión (`opencode:ses_x`, se anotan
todas sus hojas y se cierra) o una hoja (`opencode:ses_x#cycle-002/part-01`).
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[4]


def enabled() -> bool:
	import red_pill.config as cfg

	return bool(getattr(cfg, "MEMENTO_CYCLES_ENABLED", False))


def _run(script_args: Sequence[str], *, task: bool = True, quiet: bool = False) -> int:
	env = {**os.environ}
	if task:
		env["RP_LLM_TASK"] = "annotate"
	cmd = [sys.executable, *script_args]
	logger.info("[cycles] %s", " ".join(cmd))
	if quiet:
		# El contrato de una etapa `fan_out_from` es que su stdout sea SOLO el
		# JSON de items. `ensure_map` corre dentro del discover; si el mapa
		# imprime su resumen, contamina el reporte y el DAG ve 0 items (nocturno
		# 2599ac56, 1-dic).
		proc = subprocess.run(cmd, cwd=_REPO, env=env, check=False, capture_output=True, text=True)
		if proc.returncode != 0:
			logger.error("[cycles] %s falló (rc=%s): %s", " ".join(cmd[:3]), proc.returncode, (proc.stderr or proc.stdout or "")[-400:])
		return int(proc.returncode)
	return int(subprocess.run(cmd, cwd=_REPO, env=env, check=False).returncode)


def ensure_map(root: Path, source: str, sid: str, dir_rel: str) -> bool:
	"""Genera `cycles.json` si falta. Sin mapa no se inventa: se avisa y falla."""
	if (Path(root) / dir_rel / "cycles.json").exists():
		return True
	rc = _run(
		[
			str(_REPO / "scripts" / "memento_cycles.py"),
			"--root",
			str(root),
			"map",
			f"{source}:{sid}",
			"--write",
		],
		task=False,
		quiet=True,
	)
	if rc != 0:
		logger.error("[cycles] no se pudo generar el mapa de %s:%s (rc=%s)", source, sid, rc)
		return False
	# El comando puede salir 0 y NO escribir (p.ej. `pi`: `read_view` no
	# reconoce el index y lo salta). Sin esta comprobación el caller creía que
	# había mapa y `memento_part` moría con "sin cycles.json" en vez de caer al
	# pase whole (1-dic: 5 sesiones).
	if not (Path(root) / dir_rel / "cycles.json").exists():
		logger.warning("[cycles] el mapa no se escribió para %s:%s — se usa el pase whole", source, sid)
		return False
	return True


def load_map(root: Path, dir_rel: str) -> Optional[Dict[str, Any]]:
	import json

	path = Path(root) / dir_rel / "cycles.json"
	if not path.exists():
		return None
	try:
		data = json.loads(path.read_text(encoding="utf-8"))
		return data if isinstance(data, dict) else None
	except (OSError, json.JSONDecodeError):
		return None


def _rebuild_map(root: Path, source: str, sid: str, dir_rel: str) -> bool:
	"""Rehace el mapa desde el index actual (rewrite/edición, no append).

	Guarda la foto `unit_hashes` del mapa anterior en `unit_hashes_prev`: el
	mapa reconstruido describe el render nuevo, y sin esa foto una parte legacy
	(sin `unit_hashes` propios) se comparaba contra el hash fresco y se daba por
	hecha aunque sus notas fueran de un render viejo (ses_dd2a82, 2026-12-17:
	3 notas de 27 líneas sobre un index de 198 → cobertura 7,6 % y soft failure
	nocturno repetido).
	"""
	import shutil
	from datetime import datetime

	from red_pill.memento.record import write_json_atomic

	dest = Path(root) / dir_rel / "cycles.json"
	previo = load_map(root, dir_rel) or {}
	habia_mapa = dest.exists()
	prev_uh = {str(k): str(v) for k, v in (previo.get("unit_hashes") or {}).items()}
	if habia_mapa:
		shutil.copy2(dest, dest.parent / f"cycles.json.bak-delta-{datetime.now().strftime('%Y%m%d-%H%M%S')}")
	ok = (
		_run(
			[
				str(_REPO / "scripts" / "memento_cycles.py"),
				"--root",
				str(root),
				"map",
				f"{source}:{sid}",
				"--write",
			],
			task=False,
			quiet=True,
		)
		== 0
	)
	if ok and habia_mapa:
		nuevo = load_map(root, dir_rel)
		if nuevo is not None:
			nuevo["unit_hashes_prev"] = prev_uh
			write_json_atomic(dest, nuevo)
	return ok


def annotate_by_parts(
	root: Path,
	source: str,
	sid: str,
	dir_rel: str,
	*,
	part_id: Optional[str] = None,
	close: bool = True,
	force: bool = False,
) -> int:
	"""Anota una hoja (o todas) y, si toca, cierra desde las partes.

	Devuelve 0 OK · 1 fallo de alguna parte · 2 sin mapa (el caller puede caer
	al pase whole) · el rc del script en otros casos.
	"""
	if not ensure_map(root, source, sid, dir_rel):
		return 2
	target_part = part_id
	if not force and not part_id:
		from . import delta

		info = delta.plan(root, dir_rel)
		kind = info.get("kind")
		if kind == "fresh":
			return 0
		if kind == "append":
			try:
				target_part = delta.append_part(root, dir_rel, info)
			except Exception as exc:  # mapa incoherente: reconstruir antes que mentir
				logger.warning("[delta] no se pudo extender el mapa (%s): se reconstruye", exc)
				if not _rebuild_map(root, source, sid, dir_rel):
					return 2
				target_part = None
		elif kind == "rewritten":
			# Prefijo cambiado o unidad re-renderizada: el mapa viejo ya no
			# describe el contenido. Se reconstruye y `--all` salta las hojas
			# cuyas unidades no cambiaron.
			logger.info("[delta] %s: rewrite — se reconstruye el mapa", dir_rel)
			if not _rebuild_map(root, source, sid, dir_rel):
				return 2
			target_part = None
	base = [
		str(_REPO / "scripts" / "memento_part.py"),
		"--root",
		str(root),
		"--session",
		f"{source}:{sid}",
	]
	if target_part:
		return _run([*base, "--part", target_part])
	rc = _run([*base, "--all"])
	if rc != 0:
		# Alguna parte falló: NO se cierra. La sesión queda pendiente y el
		# split se reintenta; T-06 emite la señal.
		return rc
	if close:
		return _run([*base, "--close-from-parts"], task=False)
	return 0


def _map_unit_keys(mapa: Dict[str, Any]) -> set:
	return {str(u) for c in (mapa.get("cycles") or []) for p in (c.get("parts") or []) for u in (p.get("units") or [])}


def _unit_hash(u: Any) -> str:
	import hashlib

	return "sha256:" + hashlib.sha256(str(getattr(u, "content", "")).encode("utf-8")).hexdigest()


def map_matches(mapa: Dict[str, Any], units: Sequence[Any], index_hash: Optional[str] = None) -> bool:
	"""¿El mapa es la foto exacta de estas unidades? (claves, contenido y render).

	`index_hash` (si se conoce) cierra el último hueco: un cambio del index que
	todavía no ha tocado los splits invalida la foto igual — es un rewrite.
	"""
	actual = {str(getattr(u, "key", "")): _unit_hash(u) for u in units}
	if _map_unit_keys(mapa) != set(actual):
		return False
	uh = mapa.get("unit_hashes") or {}
	if uh and not all(uh.get(k) == v for k, v in actual.items()):
		return False
	# Sin `unit_hashes` (mapas anteriores al campo) la foto se sostiene por
	# claves + index_hash. Si no, cualquier append sobre un mapa legacy forzaba
	# un rebuild (medido en la gigante: 27 → 81 partes).
	stored = (mapa.get("source") or {}).get("index_hash")
	return not (stored and index_hash and stored != index_hash)


def refresh_map(root: Path, source: str, sid: str, dir_rel: str) -> bool:
	"""Deja el mapa como FOTO del render actual, antes del fan-out.

	Regla (1-dic): el mapa es una foto sellada al empezar el ciclo. Si el delta
	detecta segmentos nuevos se añaden al mapa (append) o se reconstruye si el
	prefijo cambió; el ciclo procesa SOLO esas unidades. Lo que llegue a la
	sesión después —mientras el ciclo corre— no está en el render/mapa y se
	procesa en el ciclo siguiente.

	Idempotente: si el mapa ya cubre las unidades actuales (claves + hash +
	render) no toca nada. `append_part` no es idempotente por sí solo, así que se
	le pasan solo las unidades que faltan.
	"""
	mapa = load_map(root, dir_rel)
	if not mapa:
		return True
	from . import delta
	from .annotate import session_input_hash
	from .fragments import work_units

	try:
		units = work_units(Path(root) / dir_rel)
	except OSError:
		return True  # árbol sin index ni splits: no hay nada que comparar
	# Sin splits la unidad es `index` (fallback whole): también es una foto y
	# debe compararse. Saltarla dejaba pasar re-escrituras del index (sesión
	# ses_d90e51fa, 14-dic: index reescrito a las 10:37 tras anotar a las
	# 09:49) con el mapa viejo por vigente → cobertura 40,4 % en invariantes.
	index_hash, _ = session_input_hash(root, dir_rel, [])
	if map_matches(mapa, units, index_hash):
		return True  # foto vigente
	info = delta.plan(root, dir_rel)
	kind = info.get("kind")
	if kind == "append":
		faltan = [u for u in (info.get("units") or []) if u.key not in _map_unit_keys(mapa)]
		if faltan:
			try:
				delta.append_part(root, dir_rel, {**info, "units": faltan})
			except Exception as exc:  # mapa incoherente: reconstruir antes que mentir
				logger.warning("[delta] no se pudo extender el mapa (%s): se reconstruye", exc)
				return _rebuild_map(root, source, sid, dir_rel)
		mapa2 = load_map(root, dir_rel)
		if mapa2 and map_matches(mapa2, units, index_hash):
			return True
		return _rebuild_map(root, source, sid, dir_rel)
	logger.warning(
		"[cycles] %s: el mapa no describe el render (%s: %s claves) — se reconstruye",
		dir_rel,
		kind,
		len(_map_unit_keys(mapa)),
	)
	return _rebuild_map(root, source, sid, dir_rel)


def pending_part_items(root: Path, registry: Any, rows: Sequence[Tuple[str, str, str]]) -> List[str]:
	"""Expande sesiones pendientes a hojas pendientes para el fan-out del DAG.

	Si una sesión no tiene mapa y no se puede generar, se emite la sesión entera
	(fallback al pase whole: mejor eso que dejarla fuera).
	"""
	from red_pill.memento.cycles import part_done

	from . import runtime

	engine, prompt = runtime.served_engine(), runtime.annotate_prompt_version()
	# S-06 (2-dic): una hoja herida vuelve a la cola, pero no para siempre. Con
	# los intentos agotados no se emite step (no gasta GPU cada noche); la
	# sesión sigue sin cerrarse y `close-parts` dice «intentos N»: la decisión
	# (cuarentena o subir techo) es del Operador, no del nocturno.
	import red_pill.config as cfg
	from red_pill.memento.cycles import degraded_parts

	max_tries = int(getattr(cfg, "MEMENTO_PART_MAX_TRIES", 3))
	items: List[str] = []
	for source, sid, _reason in rows:
		try:
			dir_rel = (registry.get(source, sid) or {}).get("dir") or ""
		except Exception:
			dir_rel = ""
		if not dir_rel or not ensure_map(root, source, sid, dir_rel):
			items.append(f"{source}:{sid}")
			continue
		if not refresh_map(root, source, sid, dir_rel):
			items.append(f"{source}:{sid}")
			continue
		mapa = load_map(root, dir_rel)
		if not mapa:
			items.append(f"{source}:{sid}")
			continue
		heridas = degraded_parts(root, dir_rel)
		pendientes = 0
		for c in mapa.get("cycles") or []:
			for p in c.get("parts") or []:
				pid = f"{c['id']}/{p['id']}"
				if not part_done(root, dir_rel, p, pid, engine=engine, prompt=prompt):
					if max_tries > 0 and int(heridas.get(pid, 0)) >= max_tries:
						logger.warning("[parts] %s#%s agotó %d intentos y sigue herida: no se emite (decisión pendiente)", sid, pid, max_tries)
						continue
					items.append(f"{source}:{sid}#{pid}")
					pendientes += 1
		if pendientes == 0:
			# Todas las hojas hechas pero la sesión puede no estar cerrada: el
			# cierre lo resuelve la etapa close-parts (no se emite step de GPU).
			continue
	return items
