#!/usr/bin/env python3
"""
memento_migrate.py — Memento Chronicle backfill & delta render (RFC-002 §5.4, Fase 1).

Recorre los ChronicleSourcePlugin habilitados y vuelca cada sesión al árbol
Memento (`<memento>/<AAAA-MM>/<source>/<session>/memento/index.md`). Delta por
defecto (espejo del registry propio); `--all` fuerza el reproceso completo.
Si un provider store no responde, re-renderiza desde la copia `raw/` (verbatim).
La pasada agéntica (distill/refine) NO vive aquí
(Fase 3.5); Qdrant no se toca jamás en modo escritura.

Usage:
	uv run python scripts/memento_migrate.py              # delta (lo que corre la noche)
	uv run python scripts/memento_migrate.py --all        # backfill histórico completo
	uv run python scripts/memento_migrate.py --dry-run    # censo, sin escribir (incluye memory_queue)
	uv run python scripts/memento_migrate.py --cata       # informe de calibración Q8 (markdown a stdout)
"""

import argparse
import json
import logging
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("memento_migrate")

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))


def _originator_for(source: str, session_id: str) -> str:
	"""Originator real de una sesión (p.ej. `telegram`) desde `opencode_origins`.

	El registro de opencode usa el session id CRUDO; Memento usa el cualificado
	(`opencode:ses_x`). Se prueban ambos; fallback = `source`.
	"""
	try:
		from red_pill.swarm.bridges.opencode import read_opencode_origins

		origins = read_opencode_origins()
		candidates = [session_id]
		if ":" in session_id:
			candidates.append(session_id.split(":", 1)[1])
		for c in candidates:
			entry = origins.get(c)
			if isinstance(entry, dict) and entry.get("origin"):
				return str(entry["origin"])
	except Exception:
		pass
	return source


def _enabled_plugins(only: List[str]) -> List[Any]:
	import red_pill.config as cfg
	from red_pill.chronicle_sources.base import discover_source_plugins

	enabled = list(getattr(cfg, "MEMENTO_SOURCES", []) or []) or list(getattr(cfg, "CHRONICLE_ARCHIVE_SOURCES", []))
	enabled += list(getattr(cfg, "MEMENTO_EXTRA_SOURCES", []))
	plugins = [p for p in discover_source_plugins(only_enabled=False) if p.name in enabled]
	if only:
		plugins = [p for p in plugins if p.name in only]
	plugins.sort(key=lambda p: p.name)
	return plugins


def _write_reconstructed_raw(session_dir: Path, *, source: str, session_id: str, now: str) -> bool:
	"""Copia de emergencia cuando la fuente ya no expone la sesión (ni hay raw previo).

	NO es verbatim: se reconstruye desde el `index.md` renderizado y queda marcado
	como tal en `meta.json`. Es la diferencia entre "tengo copia con procedencia
	declarada" y "no tengo nada". Tres sesiones de telegram de mayo de 2026 están
	así: la fuente ya no las sirve y se renderizaron antes de que existiera el raw.
	"""
	index = session_dir / "memento" / "index.md"
	if not index.exists():
		return False
	import json as _json

	raw_dir = session_dir / "raw"
	raw_dir.mkdir(parents=True, exist_ok=True)
	(raw_dir / "reconstructed.md").write_text(index.read_text(encoding="utf-8"), encoding="utf-8")
	meta = {
		"session_id": session_id,
		"source": source,
		"verbatim": False,
		"reconstructed_from": "memento/index.md",
		"exported_at": now,
	}
	(raw_dir / "meta.json").write_text(_json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
	return True


def backfill_raw(registry: Any, plugins: List[Any], root: Path, now: str, verify_only: bool = False) -> Dict[str, int]:
	"""Garantía uniforme: **toda sesión registrada con `dir` debe llevar su `raw/`**.

	No es un efecto secundario del render: se ejecuta como pasada propia (el
	backfill antiguo vivía detrás de `if not pending: return`, así que no corría
	nunca cuando no había nada que renderizar). Para cada sesión sin copia:

	1. se pide a su plugin la copia **verbatim** (`export_raw`);
	2. si la fuente ya no la sirve (IDE que purga), se reconstruye desde
	`memento/index.md` y se marca `verbatim: false` en `meta.json`.

	Con `verify_only` no escribe: devuelve el censo y el llamante decide.
	"""
	stats = {"ok": 0, "copied": 0, "upgraded": 0, "reconstructed": 0, "missing": 0, "unexpected": 0}
	allow = _raw_allowlist()
	by_name = {p.name: p for p in plugins}
	for source, sessions in registry.state.get("registry", {}).items():
		plugin = by_name.get(source)
		for session_id, entry in sessions.items():
			session_dir = root / str(entry.get("dir") or "")
			if not entry.get("dir") or not session_dir.exists():
				continue
			kind = raw_kind(session_dir)
			if kind == "verbatim":
				stats["ok"] += 1
				continue
			if verify_only:
				key = f"{source}\t{session_id}"
				if key in allow:
					stats["missing"] += 1
					logger.info(f"[RAW-VERIFY] {source}:{session_id} — sin verbatim, en lista blanca ({allow[key]})")
				else:
					stats["missing"] += 1
					stats["unexpected"] += 1
					logger.error(f"[RAW-VERIFY] {source}:{session_id} — sin verbatim y SIN justificar (regresión)")
				continue
			copied = False
			if plugin is not None:
				cid = session_id.split(":", 1)[1] if ":" in session_id else session_id
				try:
					if plugin.export_raw(cid, session_dir / "raw") is not None:
						(session_dir / "raw" / "meta.json").write_text(
							json.dumps(
								{"session_id": session_id, "source": source, "verbatim": True, "exported_at": now},
								ensure_ascii=False,
								indent=2,
							),
							encoding="utf-8",
						)
						copied = True
						stats["copied"] += 1
						logger.info(f"[RAW] {source}:{session_id} — copia verbatim recuperada")
				except Exception as exc:
					logger.warning(f"[RAW] {source}:{session_id} — export_raw falló: {exc}")
			if copied:
				# Una reconstrucción que se puede sustituir por el raw real: se sustituye.
				if kind == "reconstructed":
					(session_dir / "raw" / "reconstructed.md").unlink(missing_ok=True)
					stats["upgraded"] += 1
					logger.info(f"[RAW] {source}:{session_id} — reconstrucción sustituida por el raw verbatim")
				continue
			if _write_reconstructed_raw(session_dir, source=source, session_id=session_id, now=now):
				stats["reconstructed"] += 1
				logger.warning(f"[RAW] {source}:{session_id} — sin fuente: reconstruida desde index (NO verbatim)")
			else:
				stats["missing"] += 1
				logger.error(f"[RAW] {source}:{session_id} — sin fuente, sin copia y sin index")
	return stats


RAW_ALLOWLIST = Path(__file__).resolve().parent.parent / "configs" / "memento_raw_allowlist.tsv"


def _raw_allowlist() -> Dict[str, str]:
	"""Sesiones que NUNCA tendrán raw verbatim (fuente desaparecida), con motivo."""
	out: Dict[str, str] = {}
	try:
		for line in RAW_ALLOWLIST.read_text(encoding="utf-8").splitlines():
			if not line.strip() or line.startswith("#"):
				continue
			parts = line.split("\t")
			if len(parts) >= 3:
				out[f"{parts[0]}\t{parts[1]}"] = parts[2]
	except Exception:
		pass
	return out


def raw_kind(session_dir: Path) -> str:
	"""Qué copia tiene la sesión: `verbatim`, `reconstructed` o `missing`.

	`_has_raw_file` basta para "hay algo", pero no distingue una copia del IDE de
	una reconstrucción desde `index.md`. Para re-sintetizar de verdad hace falta
	la primera: la reconstrucción es el último recurso, no el estado deseado.
	"""
	raw_dir = session_dir / "raw"
	if not raw_dir.is_dir():
		return "missing"
	if (raw_dir / "reconstructed.md").exists():
		return "reconstructed"
	if any(f.is_file() and f.name != "meta.json" for f in raw_dir.iterdir()):
		return "verbatim"
	return "missing"


def _has_raw_file(session_dir: Path) -> bool:
	"""¿La sesión tiene copia verbatim? (`raw/` con algo que no sea meta.json).

	Contar solo `raw.json` fue un error de medición el 2026-11-02: claude_code y pi
	exportan `raw.jsonl` y antigravity_export, `.md`. La red existe si hay fichero.
	"""
	raw_dir = session_dir / "raw"
	if not raw_dir.is_dir():
		return False
	return any(f.is_file() and f.name != "meta.json" for f in raw_dir.iterdir())


def _find_pending(
	registry: Any,
	plugins: List[Any],
	force_all: bool,
	force_missing_raw: bool = False,
	root: Optional[Path] = None,
	since: Optional[str] = None,
	record_ghosts: bool = True,
	force_ids: Optional[List[str]] = None,
) -> List[Tuple[Any, str, str, int]]:
	"""[(plugin, conversation_id, qualified_session_id, step_count)] pendientes de render.

	`force_missing_raw`: re-renderiza las sesiones ya registradas que **no tienen
	`raw/`**. Son las que se renderizaron antes de que existiera la copia verbatim:
	sin raw no hay red, y el raw es la base para regenerarlo todo (2026-11-02).

	`since` (YYYY-MM-DD): re-renderiza además las sesiones ya registradas creadas
	desde esa fecha, aunque su `step_count` no haya cambiado. Es la ventana de
	recuperación cuando el adaptador de una fuente se arregla a posteriori.

	MEM-014: las sesiones marcadas `ingest: skip` no entran; `decide()` deja el
	fantasma (provider, sesión, fingerprint) una vez por pase.
	"""
	from red_pill.chronicle_sources import policy as ingest_policy

	_forced = {str(x).strip() for x in (force_ids or []) if str(x).strip()}

	def _is_forced(cid: str, session_id: str) -> bool:
		if not _forced:
			return False
		plain = session_id.split(":", 1)[1] if ":" in session_id else session_id
		return session_id in _forced or cid in _forced or plain in _forced

	pending = []
	for plugin in plugins:
		try:
			discovered = plugin.discover()
		except Exception as e:
			logger.error(f"Source '{plugin.name}' discovery failed: {e}")
			continue
		known = registry.sessions_of(plugin.name)
		for cid, step_count in discovered:
			session_id = plugin.qualify(cid)
			_policy_id = getattr(plugin, "policy_id", None)
			pol = ingest_policy.decide(
				plugin.name,
				_policy_id(cid) if callable(_policy_id) else cid,
				fingerprint=str(step_count),
				ghost=record_ghosts,
			)
			if pol.ingest == "skip":
				logger.info(f"[{plugin.name}] {cid}: skip declarado (session_kind={pol.kind}) — fantasma, sin render.")
				continue
			entry = known.get(session_id)
			missing_raw = False
			if force_missing_raw and root is not None and entry and entry.get("dir"):
				missing_raw = not _has_raw_file(Path(root) / str(entry["dir"]))
			in_window = bool(since) and entry is not None and str(entry.get("created_at") or "")[:10] >= since
			# Cambio de política = re-render con el marco nuevo (p. ej. una sesión
			# de banco que se renderizó como chat antes de marcarse). Sin esto, la
			# marca no tendría efecto sobre lo ya ingestado.
			recorded_ingest = (entry or {}).get("ingest") or "full"
			policy_changed = entry is not None and recorded_ingest != pol.ingest
			if (
				force_all
				or missing_raw
				or in_window
				or policy_changed
				or _is_forced(cid, session_id)
				or entry is None
				or step_count > int(entry.get("step_count") or -1)
			):
				pending.append((plugin, cid, session_id, step_count))
	return pending


def _queue_census() -> Dict[str, int]:
	"""Filas de memory_queue por originator — expone superficies sin fuente (§5.4.5 / MUST 10)."""
	try:
		from red_pill.core.paths import get_queue_dir

		db = get_queue_dir() / "bunker_queue.db"
		if not db.exists():
			return {}
		con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
		try:
			rows = con.execute("SELECT COALESCE(originator, '(null)'), COUNT(*) FROM memory_queue GROUP BY 1").fetchall()
		finally:
			con.close()
		return {str(originator): int(count) for originator, count in rows}
	except Exception as e:
		logger.debug(f"memory_queue census unavailable: {e}")
		return {}


def _export_raw(
	plugin: Any,
	cid: str,
	session_id: str,
	step_count: Optional[int],
	workspace: Optional[str],
	session_dir: Path,
	now: str,
	models: Optional[Dict[str, int]] = None,
) -> None:
	"""Escribe `raw/raw.*` + `raw/meta.json`: la copia de respaldo autocontenida (§4.2).

	`models` (modelo → turnos del asistente) dice quién habló: el mismo hilo corre
	sobre modelos distintos según el arnés, y sin esto no había forma de saberlo.
	"""
	import json as _json

	try:
		raw_dir = session_dir / "raw"
		raw_dir.mkdir(parents=True, exist_ok=True)
		raw_path = plugin.export_raw(cid, raw_dir)
		if raw_path is None:
			return
		meta = {
			"session_id": session_id,
			"source": plugin.name,
			"conversation_id": cid,
			"step_count": step_count,
			"workspace": workspace,
			"models": models or {},
			"exported_at": now,
		}
		(raw_dir / "meta.json").write_text(_json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
	except Exception as e:
		logger.warning(f"[{plugin.name}] raw export failed for {cid}: {e}")


def _raw_file_of(raw_dir: Path) -> Optional[Path]:
	return next((f for f in sorted(raw_dir.glob("raw.*")) if f.name != "raw.meta"), None)


def _load_from_raw(root: Path, registry: Any, plugin: Any, session_id: str) -> Optional[List[Dict[str, Any]]]:
	"""Renormaliza desde la copia raw/ existente de una sesión ya renderizada antes."""
	entry = registry.get(plugin.name, session_id) or {}
	if not entry.get("dir"):
		return None
	raw_dir = root / entry["dir"] / "raw"
	raw_file = _raw_file_of(raw_dir) if raw_dir.is_dir() else None
	if raw_file is None:
		return None
	try:
		return plugin.load_raw(raw_file) or None
	except Exception as e:
		logger.warning(f"[{plugin.name}] raw reload failed for {session_id}: {e}")
		return None


def _regenerate_from_raw(root: Path, registry: Any, split_max_messages: int, split_max_chars: int, now: str) -> Tuple[int, int]:
	"""Regenera el árbol entero desde las copias raw/ (el respaldo ES la fuente). → (rendered, failed)."""
	import json as _json

	from red_pill.chronicle_sources.base import discover_source_plugins
	from red_pill.memento.registry import recompute_chain
	from red_pill.memento.render import render_session, write_session

	plugins = {p.name: p for p in discover_source_plugins(only_enabled=False)}
	rendered_count, failed = 0, 0
	touched_sources = set()
	for meta_file in sorted(root.glob("*/*/*/raw/meta.json")):
		try:
			meta = _json.loads(meta_file.read_text(encoding="utf-8"))
			plugin = plugins.get(meta.get("source", ""))
			raw_file = _raw_file_of(meta_file.parent)
			if plugin is None or raw_file is None:
				failed += 1
				continue
			# MEM-014: la política también manda al re-sintetizar desde raw. Sin esto,
			# un `--from-raw` resucitaría la conversación de una sesión `skip` y
			# volvería a destilar un banco como diálogo.
			from red_pill.chronicle_sources import policy as ingest_policy

			_pid = getattr(plugin, "policy_id", None)
			_cid = meta.get("conversation_id") or meta.get("session_id") or ""
			_pol_sid = _pid(_cid) if callable(_pid) else _cid
			pol = ingest_policy.get_policy(plugin.name, _pol_sid)
			if pol.ingest == "skip":
				logger.info(f"[{plugin.name}] {_pol_sid}: skip declarado — no se regenera desde raw.")
				continue
			messages = (
				ingest_policy.artifact_messages(pol, provider=plugin.name, session_id=_pol_sid)
				if pol.ingest == "artifacts"
				else plugin.load_raw(raw_file)
			)
			if not messages:
				failed += 1
				continue
			session_id = meta["session_id"]
			entry = registry.get(plugin.name, session_id) or {}
			month = entry.get("month") or meta_file.parents[3].name  # inmutabilidad §4.3: el path manda
			rendered = render_session(
				session_id,
				plugin.name,
				_originator_for(plugin.name, session_id),
				messages,
				workspace=meta.get("workspace"),
				prev_session=entry.get("prev_session"),
				next_session=entry.get("next_session"),
				step_count=meta.get("step_count"),
				split_max_messages=split_max_messages,
				split_max_chars=split_max_chars,
				month_override=month,
			)
			write_session(root, rendered)
			registry.upsert(
				plugin.name,
				session_id,
				{
					"dir": rendered.dir_rel,
					"month": rendered.month,
					"created_at": rendered.created_at,
					"rendered_at": now,
					"message_count": rendered.message_count,
					"step_count": meta.get("step_count"),
					"body_chars": rendered.body_chars,
					"has_splits": rendered.has_splits,
					"memento_hash": rendered.memento_hash,
					"ingest": pol.ingest,
					"policy_id": _pol_sid,
					"reconstructed": False,
				},
			)
			touched_sources.add(plugin.name)
			rendered_count += 1
		except Exception as e:
			logger.warning(f"from-raw regeneration failed for {meta_file.parent.parent}: {e}")
			failed += 1

	for source in sorted(touched_sources):
		recompute_chain(root, registry, source)
	return rendered_count, failed


def _percentiles(values: List[int]) -> str:
	if not values:
		return "—"
	ordered = sorted(values)

	def pct(q: float) -> int:
		return ordered[min(len(ordered) - 1, int(q * len(ordered)))]

	return f"{pct(0.50)} / {pct(0.90)} / {pct(0.99)} / {ordered[-1]}"


def _cata(registry: Any) -> str:
	"""Informe de calibración Q8: distribución del corpus + simulación de umbrales de split."""
	rows: List[Tuple[str, int, int]] = []  # (source, message_count, body_chars)
	for source, sessions in registry.state["registry"].items():
		for entry in sessions.values():
			if entry.get("dir"):
				rows.append((source, int(entry.get("message_count") or 0), int(entry.get("body_chars") or 0)))
	if not rows:
		return "# Cata Memento — sin corpus\n\nEl registry está vacío: ejecuta primero el backfill (`--all`).\n"

	lines = [f"# Cata Memento — calibración Q8 ({datetime.now(timezone.utc).date().isoformat()})", ""]
	lines += ["## Corpus", "", "| source | sesiones | mensajes p50/p90/p99/max | chars p50/p90/p99/max |", "|---|---|---|---|"]
	for source in sorted({source for source, _m, _c in rows}) + ["TOTAL"]:
		subset = rows if source == "TOTAL" else [r for r in rows if r[0] == source]
		lines.append(f"| {source} | {len(subset)} | {_percentiles([m for _s, m, _c in subset])} | {_percentiles([c for _s, _m, c in subset])} |")

	lines += ["", "## Simulación de umbrales de split (mensajes / chars)", "", "| umbral | sesiones con split | % |", "|---|---|---|"]
	for max_messages, max_chars in [(30, 8000), (200, 12000), (30, 24000), (50, 48000), (100, 96000), (200, 192000)]:
		hits = sum(1 for _s, messages, chars in rows if messages > max_messages or chars > max_chars)
		lines.append(f"| >{max_messages} msgs o >{max_chars} chars | {hits} | {hits * 100 // len(rows)}% |")

	lines += [
		"",
		"## Nota Q4",
		"",
		"La cata aporta la distribución de tamaños; el umbral de *significance* (Q4) necesita",
		"además el shadow-gate de la Fase 3.5 — no es decidible solo con volumetría.",
		"",
	]
	return "\n".join(lines)


def main() -> None:
	parser = argparse.ArgumentParser(description="Memento Chronicle backfill & delta render (RFC-002)")
	parser.add_argument("--all", action="store_true", help="Force full reprocess of every session of every enabled source")
	parser.add_argument("--dry-run", action="store_true", help="Report pending work and memory_queue census without writing")
	parser.add_argument(
		"--backfill-raw",
		action="store_true",
		help="Garantía de raw: toda sesión registrada con dir recupera su copia (verbatim si la fuente responde; reconstruida desde index si no)",
	)
	parser.add_argument(
		"--verify-raw",
		action="store_true",
		help="Solo comprueba: sale con 1 si alguna sesión registrada con dir no tiene copia de raw",
	)
	parser.add_argument("--source", action="append", default=[], help="Limit to a specific source (repeatable)")
	parser.add_argument(
		"--session",
		action="append",
		default=[],
		metavar="SOURCE:ID",
		help="Fuerza el render de UNA sesión concreta (SOURCE:ID, id o uuid; repetible)",
	)
	parser.add_argument(
		"--since",
		metavar="YYYY-MM-DD",
		help="Re-renderiza también las sesiones ya registradas creadas desde esa fecha (ventana de recuperación)",
	)
	parser.add_argument("--cata", action="store_true", help="Print the Q8 calibration report (markdown) and exit")
	parser.add_argument(
		"--from-raw",
		action="store_true",
		help="Regenerate the whole tree from the raw/ backup copies (no provider stores needed) and exit",
	)
	args = parser.parse_args()

	import red_pill.config as cfg
	from red_pill.memento import get_memento_root
	from red_pill.memento.registry import MementoRegistry, recompute_chain
	from red_pill.memento.render import render_session, write_session

	registry = MementoRegistry()
	if args.cata:
		print(_cata(registry))
		return

	if args.from_raw:
		root = get_memento_root()
		now = datetime.now(timezone.utc).isoformat()
		rendered_count, failed = _regenerate_from_raw(
			root, registry, int(getattr(cfg, "MEMENTO_SPLIT_MAX_MESSAGES", 30)), int(getattr(cfg, "MEMENTO_SPLIT_MAX_CHARS", 24000)), now
		)
		from red_pill.memento.indexes import rebuild_indexes

		rebuild_indexes(root, registry)
		registry.save()
		logger.info(f"From-raw regeneration complete: {rendered_count} session(s) rendered, {failed} failed.")
		return

	plugins = _enabled_plugins(args.source)
	if not plugins:
		logger.error("No Memento sources enabled (MEMENTO_SOURCES / CHRONICLE_ARCHIVE_SOURCES). Nothing to do.")
		return

	root = get_memento_root()
	pending = _find_pending(
		registry,
		plugins,
		force_all=args.all,
		force_missing_raw=args.backfill_raw,
		root=root,
		since=args.since,
		record_ghosts=not args.dry_run,
		force_ids=args.session,
	)
	per_source = Counter(plugin.name for plugin, _cid, _sid, _steps in pending)
	summary = ", ".join(f"{name}={count}" for name, count in sorted(per_source.items())) or "nada pendiente"
	logger.info(f"Memento root: {root} — pending: {summary}")

	if args.dry_run:
		census = _queue_census()
		if census:
			known = {plugin.name for plugin in plugins}
			logger.info("memory_queue census (originator → rows):")
			for originator, count in sorted(census.items(), key=lambda kv: -kv[1]):
				covered = any(name in originator.lower() for name in known)
				logger.info(f"  {originator}: {count}{'' if covered else '  ← sin fuente Memento (MUST 10)'}")
		logger.info("[DRY RUN] No changes made.")
		return

	# Garantía uniforme (decisión del Operador, 2026-11-16): la copia del raw NO
	# depende de que haya algo que renderizar. Se comprueba y se repara siempre.
	if args.verify_raw or args.backfill_raw:
		raw_stats = backfill_raw(registry, plugins, root, datetime.now(timezone.utc).isoformat(), verify_only=args.verify_raw)
		logger.info(
			f"Raw coverage: {raw_stats['ok']} verbatim · {raw_stats['copied'] + raw_stats['upgraded']} recuperadas/ascendidas · "
			f"{raw_stats['reconstructed']} reconstruidas · {raw_stats['missing']} sin nada"
		)
		if args.verify_raw and raw_stats["unexpected"]:
			registry.save()
			logger.error(f"RAW GATE: {raw_stats['unexpected']} sesión(es) sin raw verbatim y sin justificar")
			raise SystemExit(1)

	if not pending:
		registry.save()
		return

	split_max_messages = int(getattr(cfg, "MEMENTO_SPLIT_MAX_MESSAGES", 30))
	split_max_chars = int(getattr(cfg, "MEMENTO_SPLIT_MAX_CHARS", 24000))
	raw_enabled = bool(getattr(cfg, "MEMENTO_RAW_ENABLED", True))
	now = datetime.now(timezone.utc).isoformat()
	rendered_count, skipped = 0, 0
	touched_sources = set()

	for plugin, cid, session_id, step_count in pending:
		reconstructed = False
		from red_pill.chronicle_sources import policy as ingest_policy

		_policy_id = getattr(plugin, "policy_id", None)
		_pol_sid = _policy_id(cid) if callable(_policy_id) else cid
		pol = ingest_policy.get_policy(plugin.name, _pol_sid)
		artifact_mode = pol.ingest == "artifacts"
		if artifact_mode:
			messages = ingest_policy.artifact_messages(pol, provider=plugin.name, session_id=_pol_sid)
		else:
			try:
				messages = plugin.load(cid)
			except Exception as e:
				# Prioridad §5.1: store vivo > raw/ (verbatim). Sin ambos, se omite.
				messages = _load_from_raw(root, registry, plugin, session_id)
				if messages is None:
					logger.warning(f"[{plugin.name}] load({cid}) failed ({e}); sin store ni raw/ — se omite.")
				else:
					logger.info(f"[{plugin.name}] load({cid}) failed; re-rendered from raw/ backup.")

		if not messages:
			# Sin mensajes útiles también se registra (sin dir): no reintentar cada noche
			registry.upsert(plugin.name, session_id, {"step_count": step_count, "rendered_at": now})
			skipped += 1
			continue

		entry = registry.get(plugin.name, session_id) or {}
		workspace = plugin.workspace_of(cid)
		rendered = render_session(
			session_id,
			plugin.name,
			_originator_for(plugin.name, session_id),
			messages,
			workspace=workspace,
			prev_session=entry.get("prev_session"),
			next_session=entry.get("next_session"),
			reconstructed=reconstructed,
			step_count=step_count,
			split_max_messages=split_max_messages,
			split_max_chars=split_max_chars,
			month_override=entry.get("month"),
		)
		session_dir = write_session(root, rendered)
		# Fuera de la cabecera de index.md a propósito: una línea más desplazaría los
		# rangos `#lA-B` que las notas ascendidas usan para el recall híbrido.
		models = plugin.models_of(cid)
		if raw_enabled and not reconstructed and not artifact_mode:
			_export_raw(plugin, cid, session_id, step_count, workspace, session_dir, now, models)
		registry.upsert(
			plugin.name,
			session_id,
			{
				"dir": rendered.dir_rel,
				"month": rendered.month,
				"created_at": rendered.created_at,
				"rendered_at": now,
				"message_count": rendered.message_count,
				"step_count": step_count,
				"body_chars": rendered.body_chars,
				"has_splits": rendered.has_splits,
				"memento_hash": rendered.memento_hash,
				"ingest": pol.ingest,
				"policy_id": _pol_sid,
				"reconstructed": reconstructed,
				# Vacío = la fuente no lo sabe (o falló el store): no pisar lo que hubiera.
				**({"models": models} if models else {}),
			},
		)
		touched_sources.add(plugin.name)
		rendered_count += 1

	for source in sorted(touched_sources):
		updated = recompute_chain(root, registry, source)
		if updated:
			logger.info(f"[{source}] Thread chain updated on {updated} session(s).")

	if touched_sources:
		from red_pill.memento.indexes import rebuild_indexes

		logger.info(f"Rebuilt {rebuild_indexes(root, registry)} index file(s).")

	registry.save()
	logger.info(f"Memento render complete: {rendered_count} session(s) rendered, {skipped} empty/failed.")


if __name__ == "__main__":
	main()
