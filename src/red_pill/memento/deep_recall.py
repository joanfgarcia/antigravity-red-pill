"""Ledger de recuperación profunda por sesión (MEM-015 S-01 · HUB_RECALL_002 D-M12).

Un fichero `deep_recall.log` por sesión de Memento (`<session_dir>/deep_recall.log`),
JSONL append-only, que anota las recuperaciones/misses profundos para que la fase
`deep_sleep` (S-03) decida qué reascender. No confundir con el flag `deep_recall`
de `memory.py`, que es un modo de búsqueda en Qdrant: este módulo no toca Qdrant.

Decisiones de S-01:
- **Quién escribe**: `append_entry()` lo llaman el recall/CLI cuando se abstiene
  o recupera de Memento (`deep_recall`), una marca explícita (`operator`) o la
  propia compactación/pase nocturno (`sleep`).
- **Qué entra**: `ts` (UTC ISO), `session_id`, `note_ref` (`annotate/*.md`,
  legacy `refine/*.md`), `polaroid_ref` (`distill_ref`/`source_lines`),
  `query_hash` (sha256; nunca la query cruda), `weight` y `source`.
- **Peso**: decae con la misma curva exponencial que `polaroid_decay`
  (`tau` por defecto 90 días) desde su `ts`; no hay TTL de calendario. Se purga
  por debajo del `floor` o cuando la nota ya se reascendió (`resolved_*`).
- **Append barato**: una escritura `O_APPEND` por línea, sin lock global; el
  fichero no se reescribe durante el día. La compactación es atómica y borra el
  fichero si queda vacío.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

LEDGER_NAME = "deep_recall.log"
SOURCES = ("deep_recall", "operator", "sleep")

# Valores provisionales hasta la calibración fina de MEM-015 S-05.
DEFAULT_TAU_DAYS = 90.0
DEFAULT_WEIGHT = 1.0
DEFAULT_FLOOR = 0.25
NOTE_GATE = 2.0
POLAROID_GATE = 2.0
SESSION_GATE = 3.0
NOTE_BUDGET = 30
POLAROID_BUDGET = 20
SESSION_BUDGET = 3


def ledger_path(session_dir: Path | str) -> Path:
	"""Ruta del ledger de una sesión Memento."""
	return Path(session_dir) / LEDGER_NAME


def iter_ledgers(root: Path | str) -> List[Path]:
	"""Todos los `deep_recall.log` bajo la raíz Memento (lo que haría un `find`)."""
	base = Path(root)
	if not base.exists():
		return []
	return sorted(base.rglob(LEDGER_NAME))


def query_hash(query: str) -> str:
	"""Hash estable de la query; el ledger nunca guarda el texto crudo."""
	normalized = " ".join(str(query).split())
	return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _now_ts(now: Optional[Any]) -> float:
	if now is None:
		return datetime.now(timezone.utc).timestamp()
	if isinstance(now, datetime):
		dt = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
		return dt.timestamp()
	return float(now)


def _iso(ts: float) -> str:
	return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_ts(value: Any) -> Optional[float]:
	if isinstance(value, (int, float)):
		return float(value)
	if not isinstance(value, str) or not value.strip():
		return None
	try:
		dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
	except ValueError:
		return None
	if dt.tzinfo is None:
		dt = dt.replace(tzinfo=timezone.utc)
	return dt.timestamp()


def _clean_ref(value: Any) -> Optional[str]:
	if value is None:
		return None
	text = str(value).strip()
	if not text or "\n" in text or "\r" in text or "\x00" in text:
		raise ValueError("ref inválida para deep_recall.log")
	if text.startswith("/") or ".." in Path(text).parts:
		raise ValueError(f"ref debe ser relativa a la sesión: {text!r}")
	return text


def _decay_weight(weight: float, ts: float, now_ts: float, tau_days: float) -> float:
	"""Misma curva exponencial que `ascension.polaroid_decay`: w·e^(-Δt/τ)."""
	if weight <= 0:
		return 0.0
	dt_days = max(0.0, (now_ts - ts) / 86400.0)
	return weight * math.exp(-dt_days / max(tau_days, 0.1))


def append_entry(
	session_dir: Path | str,
	*,
	session_id: str,
	source: str = "deep_recall",
	note_ref: Optional[str] = None,
	polaroid_ref: Optional[str] = None,
	query: Optional[str] = None,
	query_hash_value: Optional[str] = None,
	weight: float = DEFAULT_WEIGHT,
	now: Optional[Any] = None,
) -> Dict[str, Any]:
	"""Añade una línea al ledger de la sesión con una sola escritura O_APPEND."""
	if source not in SOURCES:
		raise ValueError(f"source inválido: {source!r} (esperado {SOURCES})")
	clean_note = _clean_ref(note_ref)
	clean_polaroid = _clean_ref(polaroid_ref)
	if clean_note is None and clean_polaroid is None:
		raise ValueError("la entrada necesita note_ref o polaroid_ref")
	if query_hash_value is None:
		if query is None:
			raise ValueError("la entrada necesita query o query_hash_value")
		query_hash_value = query_hash(query)
	if float(weight) <= 0:
		raise ValueError("weight debe ser > 0")
	ts = _now_ts(now)
	entry = {
		"ts": _iso(ts),
		"session_id": str(session_id).strip(),
		"note_ref": clean_note,
		"polaroid_ref": clean_polaroid,
		"query_hash": str(query_hash_value).strip(),
		"weight": round(float(weight), 6),
		"source": source,
	}
	path = ledger_path(session_dir)
	path.parent.mkdir(parents=True, exist_ok=True)
	line = (json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
	fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
	try:
		os.fchmod(fd, 0o600)
		os.write(fd, line)
	finally:
		os.close(fd)
	return entry


def read_entries(path: Path | str) -> List[Dict[str, Any]]:
	"""Lee las entradas válidas; ignora líneas corruptas o incompletas."""
	target = Path(path)
	if target.is_dir():
		target = ledger_path(target)
	if not target.exists():
		return []
	entries: List[Dict[str, Any]] = []
	try:
		with target.open("r", encoding="utf-8") as fh:
			for raw in fh:
				raw = raw.strip()
				if not raw:
					continue
				try:
					item = json.loads(raw)
				except json.JSONDecodeError:
					continue
				if not isinstance(item, dict):
					continue
				if _parse_ts(item.get("ts")) is None or item.get("source") not in SOURCES:
					continue
				if item.get("note_ref") is None and item.get("polaroid_ref") is None:
					continue
				entries.append(item)
	except OSError:
		return []
	return entries


def entry_weight(entry: Dict[str, Any], *, now: Optional[Any] = None, tau_days: float = DEFAULT_TAU_DAYS) -> float:
	"""Peso actual de una entrada tras el decaimiento desde su `ts`."""
	ts = _parse_ts(entry.get("ts"))
	if ts is None:
		return 0.0
	try:
		weight = float(entry.get("weight", DEFAULT_WEIGHT))
	except (TypeError, ValueError):
		return 0.0
	return _decay_weight(weight, ts, _now_ts(now), tau_days)


def aggregate(
	entries: Iterable[Dict[str, Any]],
	*,
	now: Optional[Any] = None,
	tau_days: float = DEFAULT_TAU_DAYS,
	floor: float = 0.0,
) -> Dict[str, Dict[str, Dict[str, Any]]]:
	"""Agrega pesos decaídos por nota, polaroid y sesión (descarta < floor)."""
	now_ts = _now_ts(now)
	out: Dict[str, Dict[str, Dict[str, Any]]] = {"notes": {}, "polaroids": {}, "sessions": {}}
	for entry in entries:
		w = entry_weight(entry, now=now_ts, tau_days=tau_days)
		if w <= 0 or w < floor:
			continue
		for bucket, key_field in (("notes", "note_ref"), ("polaroids", "polaroid_ref"), ("sessions", "session_id")):
			key = entry.get(key_field)
			if not key:
				continue
			slot = out[bucket].setdefault(str(key), {"weight": 0.0, "count": 0})
			slot["weight"] += w
			slot["count"] += 1
	return out


def select_reascension(
	entries: Iterable[Dict[str, Any]],
	*,
	now: Optional[Any] = None,
	tau_days: float = DEFAULT_TAU_DAYS,
	floor: float = 0.0,
	note_gate: float = NOTE_GATE,
	polaroid_gate: float = POLAROID_GATE,
	session_gate: float = SESSION_GATE,
	note_budget: int = NOTE_BUDGET,
	polaroid_budget: int = POLAROID_BUDGET,
	session_budget: int = SESSION_BUDGET,
) -> Dict[str, List[Dict[str, Any]]]:
	"""Candidatos recurrentes: nota ≥2 o peso ≥ gate; polaroid ≥2; sesión ≥3.

	El presupuesto recorta por peso descendente. La significancia alta de sesión
	la aplica la fase `deep_sleep` (S-03), que conoce el frontmatter.
	"""
	agg = aggregate(entries, now=now, tau_days=tau_days, floor=floor)
	rules = (
		("notes", note_budget, lambda slot: slot["count"] >= 2 or slot["weight"] >= note_gate),
		("polaroids", polaroid_budget, lambda slot: slot["count"] >= 2 or slot["weight"] >= polaroid_gate),
		("sessions", session_budget, lambda slot: slot["count"] >= 3 or slot["weight"] >= session_gate),
	)
	result: Dict[str, List[Dict[str, Any]]] = {}
	for bucket, budget, eligible in rules:
		items = [{"ref": ref, "weight": round(slot["weight"], 6), "count": int(slot["count"])} for ref, slot in agg[bucket].items() if eligible(slot)]
		items.sort(key=lambda it: (-it["weight"], -it["count"], it["ref"]))
		result[bucket] = items[: max(0, int(budget))]
	return result


def compact_session(
	session_dir: Path | str,
	*,
	now: Optional[Any] = None,
	tau_days: float = DEFAULT_TAU_DAYS,
	floor: float = DEFAULT_FLOOR,
	resolved_notes: Iterable[str] = (),
	resolved_polaroids: Iterable[str] = (),
) -> Dict[str, Any]:
	"""Reescribe el ledger sin entradas resueltas ni por debajo del floor.

	No modifica `ts`/`weight` de las supervivientes (el decaimiento se recalcula
	siempre desde su `ts`, sin doble decaimiento). Si no queda nada, borra el
	fichero. Escritura atómica vía tmp + `os.replace`.
	"""
	path = ledger_path(session_dir)
	entries = read_entries(path)
	resolved_n = {str(x) for x in resolved_notes}
	resolved_p = {str(x) for x in resolved_polaroids}
	now_ts = _now_ts(now)
	kept: List[Dict[str, Any]] = []
	removed_resolved = 0
	removed_floor = 0
	for entry in entries:
		if entry.get("note_ref") in resolved_n or entry.get("polaroid_ref") in resolved_p:
			removed_resolved += 1
			continue
		if entry_weight(entry, now=now_ts, tau_days=tau_days) < floor:
			removed_floor += 1
			continue
		kept.append(entry)
	summary = {
		"before": len(entries),
		"after": len(kept),
		"removed_resolved": removed_resolved,
		"removed_below_floor": removed_floor,
		"deleted": False,
		"changed": False,
	}
	if not path.exists() and not kept:
		return summary
	if removed_resolved == 0 and removed_floor == 0 and len(kept) == len(entries):
		return summary
	summary["changed"] = True
	if not kept:
		try:
			path.unlink()
			summary["deleted"] = True
		except FileNotFoundError:
			pass
		return summary
	path.parent.mkdir(parents=True, exist_ok=True)
	fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
	try:
		with os.fdopen(fd, "w", encoding="utf-8") as fh:
			for entry in kept:
				fh.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
		os.chmod(tmp_name, 0o600)
		os.replace(tmp_name, path)
	except BaseException:
		try:
			os.unlink(tmp_name)
		except OSError:
			pass
		raise
	return summary


_RANGE_RE = re.compile(r"#l(\d+)-(\d+)")


def _read_frontmatter(path: Path) -> Dict[str, str]:
	"""Frontmatter mínimo (lectura corta, tolerante a fallos)."""
	fm: Dict[str, str] = {}
	try:
		with path.open("r", encoding="utf-8", errors="ignore") as fh:
			for i, line in enumerate(fh):
				if i == 0 and line.strip() == "---":
					continue
				if line.strip() == "---" or i > 40:
					break
				key, sep, value = line.partition(":")
				if sep:
					fm[key.strip()] = value.strip().strip('"')
	except OSError:
		pass
	return fm


def _session_distill_ref(session_dir: Path, fm: Dict[str, str]) -> Optional[str]:
	"""`distill_ref` del frontmatter normalizado a ruta relativa a la sesión."""
	raw = str(fm.get("distill_ref") or "").strip()
	if not raw:
		return None
	rel_session = session_dir.relative_to(session_dir.parent.parent).as_posix()
	try:
		if raw.startswith(rel_session + "/"):
			return raw[len(rel_session) + 1 :]
	except ValueError:
		pass
	if "/distill/" in raw:
		return "distill/" + raw.split("/distill/", 1)[1]
	if raw.startswith("distill/"):
		return raw
	return None


def _covering_note(session_dir: Path, line: int) -> Optional[Tuple[str, Optional[str]]]:
	"""Nota `annotate/` cuyo `source_lines` cubre la línea del índice."""
	for path in sorted((session_dir / "annotate").glob("[0-9][0-9][0-9]-*.md")):
		fm = _read_frontmatter(path)
		m = _RANGE_RE.search(str(fm.get("source_lines") or ""))
		if not m:
			continue
		if int(m.group(1)) <= line <= int(m.group(2)):
			return f"annotate/{path.name}", _session_distill_ref(session_dir, fm)
	return None


def _resolve_hit(root: Path, hit: Dict[str, Any]) -> Optional[Dict[str, Any]]:
	"""Mapea un hit de `search_memento` a (sesión, note_ref, polaroid_ref)."""
	raw_path = str(hit.get("path") or "").strip()
	if not raw_path:
		return None
	rel = Path(raw_path)
	if rel.is_absolute() or ".." in rel.parts or len(rel.parts) < 4:
		return None
	parts = rel.parts
	session_dir = root.joinpath(*parts[:3])
	stage = parts[3]
	note_ref: Optional[str] = None
	polaroid_ref: Optional[str] = None
	if stage in ("annotate", "refine"):
		note_ref = "/".join(parts[3:])
		fm = _read_frontmatter(session_dir / note_ref)
		polaroid_ref = _session_distill_ref(session_dir, fm)
	elif stage == "distill":
		polaroid_ref = "/".join(parts[3:])
	elif stage == "memento":
		try:
			line = int(hit.get("line") or 0)
		except (TypeError, ValueError):
			line = 0
		if line <= 0:
			return None
		covered = _covering_note(session_dir, line)
		if covered is not None:
			note_ref, polaroid_ref = covered
		else:
			polaroid_ref = f"memento/index.md#l{line}"
	else:
		return None
	if note_ref is None and polaroid_ref is None:
		return None
	session_id = str(hit.get("session_id") or "").strip() or f"{parts[1]}:{parts[2]}"
	return {
		"session_dir": session_dir,
		"session_id": session_id,
		"note_ref": note_ref,
		"polaroid_ref": polaroid_ref,
	}


def record_hits(
	root: Path | str,
	hits: Iterable[Dict[str, Any]],
	query: str,
	*,
	now: Optional[Any] = None,
	source: str = "deep_recall",
	weight: float = DEFAULT_WEIGHT,
) -> List[Dict[str, Any]]:
	"""Registra en el ledger de cada sesión los hits de una búsqueda Memento.

	Una línea por (sesión, nota, polaroid) distinta; los hits repetidos de la
	misma recuperación se deduplican. Un hit ilegible se ignora sin romper el
	recall (el llamante ya envuelve el fallo, pero aquí también se es tolerante).
	"""
	base = Path(root)
	recorded: List[Dict[str, Any]] = []
	seen: set[Tuple[str, Optional[str], Optional[str]]] = set()
	for hit in hits:
		if not isinstance(hit, dict):
			continue
		try:
			resolved = _resolve_hit(base, hit)
			if resolved is None:
				continue
			key = (str(resolved["session_dir"]), resolved["note_ref"], resolved["polaroid_ref"])
			if key in seen:
				continue
			seen.add(key)
			entry = append_entry(
				resolved["session_dir"],
				session_id=resolved["session_id"],
				source=source,
				note_ref=resolved["note_ref"],
				polaroid_ref=resolved["polaroid_ref"],
				query=query,
				weight=weight,
				now=now,
			)
		except (ValueError, OSError):
			continue
		recorded.append(entry)
	return recorded


def resolve_session_dir(root: Path | str, session_id: str, *, registry: Any = None) -> Optional[Path]:
	"""Localiza el directorio Memento de una sesión por id (registry o índice)."""
	base = Path(root)
	sid = str(session_id).strip()
	if not sid:
		return None
	if registry is None:
		try:
			from red_pill.memento.registry import MementoRegistry

			registry = MementoRegistry()
		except Exception:
			registry = None
	if registry is not None:
		reg = getattr(registry, "state", {}).get("registry") or {}
		for source, sessions in reg.items():
			if not isinstance(sessions, dict):
				continue
			for key in (sid, f"{source}:{sid}"):
				entry = sessions.get(key)
				if isinstance(entry, dict) and entry.get("dir"):
					candidate = base / str(entry["dir"])
					if candidate.is_dir():
						return candidate
	for index_file in sorted(base.glob("*/*/*/memento/index.md")):
		if _read_frontmatter(index_file).get("session_id") == sid:
			return index_file.parent.parent
	return None


def mark_operator(
	root: Path | str,
	session_id: str,
	*,
	note_ref: Optional[str] = None,
	polaroid_ref: Optional[str] = None,
	query: str = "operator-mark",
	weight: float = DEFAULT_WEIGHT,
	now: Optional[Any] = None,
	registry: Any = None,
) -> Dict[str, Any]:
	"""Marca explícita del Operador (`source=operator`) sobre nota/polaroid."""
	if note_ref is None and polaroid_ref is None:
		raise ValueError("la marca necesita note_ref o polaroid_ref")
	session_dir = resolve_session_dir(root, session_id, registry=registry)
	if session_dir is None:
		raise ValueError(f"sesión Memento no encontrada: {session_id!r}")
	return append_entry(
		session_dir,
		session_id=session_id,
		source="operator",
		note_ref=note_ref,
		polaroid_ref=polaroid_ref,
		query=query,
		weight=weight,
		now=now,
	)
