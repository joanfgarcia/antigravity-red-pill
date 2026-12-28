"""Política de ingesta por sesión (MEM-014).

Una sesión no siempre es una conversación: una corrida de benchmark o una
sesión de operación no deben destilarse como diálogo natural. Aquí vive el
marcador (`session_kind` + `ingest`) y su resolución para el chronicle.

Ejes (no un booleano):

- `session_kind`: `dialog` | `bench` | `ops` | `dry-run`
- `ingest`: `full` (turnos) | `artifacts` (una nota de artefacto) | `skip`

Default por kind: dialog→full, bench→artifacts, ops→artifacts, dry-run→skip.
`skip` deja fantasma (fila con `ghost_hash`/`ghost_at`): se sabe que existió
aunque no qué dijo.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

KINDS = ("dialog", "bench", "ops", "dry-run")
INGESTS = ("full", "artifacts", "skip")
DEFAULT_BY_KIND: Dict[str, str] = {
	"dialog": "full",
	"bench": "artifacts",
	"ops": "artifacts",
	"dry-run": "skip",
}
# El artefacto puede ser grande: se recorta al entrar en la nota.
ARTIFACT_MAX_CHARS = 8000

# Default automático por cwd/misión (MEM-014 §4.3): una sesión que nace dentro
# de una herramienta de banco no debería parecer una conversación. El marcador
# explícito (fila) siempre gana; esto solo cubre el caso mayoritario sin paso
# manual, venga del arnés que venga.
BENCH_CWD_MARKERS = (
	"tools/abliterated-ab",
	"tools/bench",
	"-bench",
)
BENCH_MISSION_PREFIXES = ("bench", "ab-bench")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS session_policy (
	provider TEXT NOT NULL,
	session_id TEXT NOT NULL,
	session_kind TEXT NOT NULL DEFAULT 'dialog',
	ingest TEXT NOT NULL DEFAULT 'full',
	artifact TEXT,
	title TEXT,
	marked_by TEXT,
	marked_at REAL NOT NULL,
	ghost_hash TEXT,
	ghost_at REAL,
	PRIMARY KEY (provider, session_id)
)
"""


@dataclass(frozen=True)
class Policy:
	kind: str = "dialog"
	ingest: str = "full"
	artifact: Optional[str] = None
	title: Optional[str] = None
	marked_by: Optional[str] = None
	marked_at: Optional[float] = None
	provider: Optional[str] = None
	session_id: Optional[str] = None

	@property
	def is_default(self) -> bool:
		return self.kind == "dialog" and self.ingest == "full" and not self.artifact


def _db_path(path: Optional[Path] = None) -> Path:
	if path is not None:
		return Path(path)
	from red_pill.core.paths import get_session_db

	return get_session_db()


def _connect(path: Optional[Path] = None, *, write: bool = False) -> Optional[sqlite3.Connection]:
	db = _db_path(path)
	if not write and not db.exists():
		return None
	if write:
		db.parent.mkdir(parents=True, exist_ok=True)
	con = sqlite3.connect(str(db))
	if write:
		con.execute(_SCHEMA)
	return con


def _normalize(kind: str, ingest: Optional[str]) -> Tuple[str, str]:
	kind = (kind or "dialog").strip().lower()
	if kind not in KINDS:
		raise ValueError(f"session_kind inválido: {kind!r} (usa {', '.join(KINDS)})")
	ingest = (ingest or DEFAULT_BY_KIND[kind]).strip().lower()
	if ingest not in INGESTS:
		raise ValueError(f"ingest inválido: {ingest!r} (usa {', '.join(INGESTS)})")
	return kind, ingest


def get_policy(provider: str, session_id: str, *, db_path: Optional[Path] = None, allow_env: bool = True) -> Policy:
	"""Política vigente de una sesión; default dialog/full si no hay marca.

	`allow_env=False` ignora `RED_PILL_SESSION_KIND`: ese env vale para el
	NACIMIENTO de una sesión, no para procesos de fondo (p. ej. la ascensión del
	sueño, que corre con el entorno del daemon y marcaría todas las sesiones).
	"""
	con = _connect(db_path)
	if con is not None:
		try:
			row = con.execute(
				"SELECT session_kind, ingest, artifact, title, marked_by, marked_at FROM session_policy WHERE provider = ? AND session_id = ?",
				(str(provider), str(session_id)),
			).fetchone()
		except sqlite3.OperationalError:
			row = None
		finally:
			con.close()
		if row:
			kind, ingest, artifact, title, marked_by, marked_at = row
			kind, ingest = _normalize(kind, ingest)
			return Policy(kind, ingest, artifact, title, marked_by, marked_at, str(provider), str(session_id))
	# Nacimiento de sesión: `RED_PILL_SESSION_KIND=bench` sin fila todavía.
	if allow_env:
		env_kind = (os.environ.get("RED_PILL_SESSION_KIND") or "").strip().lower()
		if env_kind in KINDS:
			kind, ingest = _normalize(env_kind, None)
			return Policy(kind, ingest)
	hint = _registry_hint(provider, session_id, db_path=db_path)
	if hint is not None:
		return hint
	return Policy()


def allows_interaction(
	provider: Optional[str],
	session_id: Optional[str],
	*,
	db_path: Optional[Path] = None,
	allow_env: bool = True,
) -> bool:
	"""¿Los turnos de esta sesión pueden entrar al buffer de interacción (MEM-014 Q4)?

	`interaction_memories` (TTL 72 h), el ánimo y el pre-heating leen turnos
	crudos de `memory_queue`: una sesión `skip` o `artifacts` no es diálogo
	natural y no debe colarse por esa puerta. Default dialog/full → True.
	Fail-open ante error: perder memoria es peor que una fila de más.
	"""
	if not provider or not session_id:
		return True
	try:
		pol = get_policy(str(provider), str(session_id), db_path=db_path, allow_env=allow_env)
	except Exception as exc:
		logger.warning("[MEM-014] sin política de interacción para %s:%s: %s", provider, session_id, exc)
		return True
	return pol.ingest == "full"


def _registry_hint(provider: str, session_id: str, *, db_path: Optional[Path] = None) -> Optional[Policy]:
	"""Kind inferido del registro (cwd de banco o misión `bench`) si no hay marca.

	Aditivo y conservador: solo devuelve algo cuando el cwd/misión lo dicen. Un
	`bench` explícito del Operador siempre gana (la fila se lee antes).
	"""
	con = _connect(db_path)
	if con is None:
		return None
	try:
		row = con.execute(
			"SELECT worktree, mission_id, title FROM session_registry WHERE provider = ? AND session_id = ? LIMIT 1",
			(str(provider), str(session_id)),
		).fetchone()
	except sqlite3.OperationalError:
		row = None
	finally:
		con.close()
	if not row:
		return None
	worktree, mission_id, title = row
	wt = str(worktree or "").replace("\\", "/").lower()
	mission = str(mission_id or "").lower()
	if any(marker in wt for marker in BENCH_CWD_MARKERS) or any(mission.startswith(p) for p in BENCH_MISSION_PREFIXES):
		return Policy("bench", "artifacts", None, title)
	return None


def set_policy(
	provider: str,
	session_id: str,
	*,
	kind: str = "dialog",
	ingest: Optional[str] = None,
	artifact: Optional[str] = None,
	title: Optional[str] = None,
	marked_by: Optional[str] = None,
	db_path: Optional[Path] = None,
) -> Policy:
	"""Marca (o revierte) la política de una sesión. Idempotente."""
	kind, ingest = _normalize(kind, ingest)
	artifact_path = str(Path(artifact).expanduser()) if artifact else None
	con = _connect(db_path, write=True)
	assert con is not None
	try:
		with con:
			con.execute(
				"""
				INSERT INTO session_policy (provider, session_id, session_kind, ingest, artifact, title, marked_by, marked_at)
				VALUES (?, ?, ?, ?, ?, ?, ?, ?)
				ON CONFLICT(provider, session_id) DO UPDATE SET
					session_kind = excluded.session_kind,
					ingest = excluded.ingest,
					artifact = excluded.artifact,
					title = excluded.title,
					marked_by = excluded.marked_by,
					marked_at = excluded.marked_at
				""",
				(str(provider), str(session_id), kind, ingest, artifact_path, title, marked_by, time.time()),
			)
	finally:
		con.close()
	return Policy(kind, ingest, artifact_path, title, marked_by, time.time(), str(provider), str(session_id))


def record_ghost(provider: str, session_id: str, fingerprint: str, *, db_path: Optional[Path] = None) -> None:
	"""Deja constancia de una sesión que se salta (no se ingiere su contenido).

	El fantasma no guarda texto: provider, sesión, hora y un hash del fingerprint
	(recuento + marca temporal de la fuente). Sirve para saber que existió y que
	se excluyó a propósito.
	"""
	digest = "sha256:" + hashlib.sha256(str(fingerprint).encode("utf-8")).hexdigest()
	con = _connect(db_path, write=True)
	assert con is not None
	try:
		with con:
			con.execute(
				"""
				INSERT INTO session_policy (provider, session_id, session_kind, ingest, marked_at, ghost_hash, ghost_at)
				VALUES (?, ?, 'dry-run', 'skip', ?, ?, ?)
				ON CONFLICT(provider, session_id) DO UPDATE SET
					session_kind = excluded.session_kind,
					ingest = excluded.ingest,
					ghost_hash = excluded.ghost_hash,
					ghost_at = excluded.ghost_at
				""",
				(str(provider), str(session_id), time.time(), digest, time.time()),
			)
	finally:
		con.close()


def decide(provider: str, session_id: str, fingerprint: str = "", *, db_path: Optional[Path] = None, ghost: bool = True) -> Policy:
	"""Política + efecto de fantasma si toca saltar."""
	pol = get_policy(provider, session_id, db_path=db_path)
	if pol.ingest == "skip" and ghost:
		record_ghost(provider, session_id, fingerprint or session_id, db_path=db_path)
	return pol


def _registry_context(provider: str, session_id: str, *, db_path: Optional[Path] = None) -> Dict[str, Any]:
	"""Procedencia de la corrida (cwd, rama, commit, misión) desde el registro."""
	con = _connect(db_path)
	if con is None:
		return {}
	try:
		row = con.execute(
			"SELECT worktree, branch, head_commit, mission_id, updated_at FROM session_registry WHERE provider = ? AND session_id = ? LIMIT 1",
			(str(provider), str(session_id)),
		).fetchone()
	except sqlite3.OperationalError:
		row = None
	finally:
		con.close()
	if not row:
		return {}
	return {"worktree": row[0], "branch": row[1], "head_commit": row[2], "mission_id": row[3], "updated_at": row[4]}


def artifact_messages(pol: Policy, *, provider: str, session_id: str) -> List[Dict[str, Any]]:
	"""Mensaje sintético de una sesión `artifacts`: el informe, no la conversación.

	El marco es explícito a propósito: dentro de tres meses esta nota no puede
	leerse como «el Operador pidió X» cuando X era un ítem de benchmark.
	"""
	lines = [
		"> **Artefacto de sesión.** Esto NO es una conversación: el Operador no pidió",
		"> nada de lo que sigue. Es el registro de una corrida (`ingest: artifacts`).",
		"",
		f"# Artefacto — {pol.title or session_id}",
		"",
		f"- kind: `{pol.kind}` · ingest: `artifacts`",
		f"- provider: `{provider}` · sesión: `{session_id}`",
	]
	if pol.marked_by:
		lines.append(f"- marcado por: `{pol.marked_by}`")
	ctx = _registry_context(provider, session_id)
	if ctx.get("worktree"):
		lines.append(f"- cwd: `{ctx['worktree']}`")
	if ctx.get("branch"):
		head = str(ctx.get("head_commit") or "")[:12]
		lines.append(f"- rama: `{ctx['branch']}`" + (f" · commit `{head}`" if head else ""))
	if ctx.get("mission_id"):
		lines.append(f"- misión: `{ctx['mission_id']}`")
	if pol.artifact:
		path = Path(pol.artifact)
		lines.append(f"- informe: `{path}`")
		try:
			if path.is_dir():
				# Una sesión de banco puede haber corrido varios benchmarks: la
				# nota los recoge todos (MEM-014 Q1) con tope por fichero.
				reports = sorted(path.glob("*/table.md"))[:5]
				if not reports:
					lines.append("- el directorio no contiene `*/table.md`")
				budget = ARTIFACT_MAX_CHARS
				for report in reports:
					text = report.read_text(encoding="utf-8", errors="replace")
					if len(text) > budget:
						text = text[:budget] + "\n\n… (recortado)"
					budget = max(0, budget - len(text))
					lines += ["", f"## {report.parent.name}", "", text.strip()]
					if budget <= 0:
						lines.append("\n… (límite de la nota alcanzado)")
						break
			else:
				text = path.read_text(encoding="utf-8", errors="replace")
				if len(text) > ARTIFACT_MAX_CHARS:
					text = text[:ARTIFACT_MAX_CHARS] + f"\n\n… (recortado; {len(text) - ARTIFACT_MAX_CHARS} chars más en el fichero)"
				lines += ["", "## Informe", "", text.strip()]
		except OSError as e:
			lines.append(f"- informe ILEGIBLE: {e}")
	else:
		lines.append("- sin informe adjunto (marca la sesión con `--artifact <ruta>` para incluirlo)")
	# El render exige un turno con fecha (`## <ts> — Usuario`); sin él, el mapa de
	# ciclos no ve la sesión. Se usa la última actividad del registro; si no hay
	# fila, ahora (es cuando nace la nota).
	return [{"role": "user", "content": "\n".join(lines), "timestamp": float(ctx.get("updated_at") or time.time())}]


def session_id_for(provider: str, key: str) -> str:
	"""Traduce una clave de Memento/registro a `session_id` de política.

	Las claves del registro Memento son las calificadas (`pi:<ruta>/<ts>_<uuid>`),
	mientras `session_registry` y `session_policy` usan el id del proveedor. Para
	pi es el UUID tras el último `_`; el resto coincide.
	"""
	raw = str(key)
	prefix = f"{provider}:"
	if raw.startswith(prefix):
		raw = raw[len(prefix):]
	if provider == "pi":
		if "/" in raw:
			raw = raw.rsplit("/", 1)[-1]
		raw = raw.rsplit("_", 1)[-1]
	return raw


def marker_for_session(source: str, session_id: str, *, db_path: Optional[Path] = None) -> Dict[str, Any]:
	"""Marcador de ingesta que viaja al payload del engrama (MEM-014 §5).

	Determinista y sin LLM: si la sesión tiene política NO-default, el engrama
	nace con `session_kind`/`ingest` —y `evidence_type` si es un artefacto— para
	que el recall lo etiquete y se pueda filtrar/purgar por tipo. Una sesión
	`dialog/full` no añade nada: el silencio sigue siendo el default y el payload
	de las sesiones normales no engorda.

	`source` es el provider de la nota (`pi`, `opencode`, …) y `session_id` puede
	venir calificado (`pi:<ruta>/<ts>_<uuid>`); se traduce con `session_id_for`.
	El env `RED_PILL_SESSION_KIND` se ignora a propósito: aquí no nace una sesión.
	"""
	if not source or not session_id:
		return {}
	try:
		pol = get_policy(source, session_id_for(source, session_id), db_path=db_path, allow_env=False)
	except Exception as exc:  # nunca romper una ascensión por la política
		logger.warning("[MEM-014] sin marcador para %s:%s: %s", source, session_id, exc)
		return {}
	if pol.is_default:
		return {}
	marker: Dict[str, Any] = {"session_kind": pol.kind, "ingest": pol.ingest}
	if pol.ingest == "artifacts":
		marker["evidence_type"] = "test" if pol.kind == "bench" else "artifact"
	return marker


def recall_label(payload: Dict[str, Any]) -> str:
	"""Etiqueta corta de procedencia para el recall: `[BENCH · ARTEFACTO] `.

	Vacía para `dialog`/sin marca: el recall de una conversación normal no
	cambia. El marcador DISTINGUE (evidencia de una prueba, nota de operación),
	no esconde: el engrama se recupera igual.
	"""
	payload = payload or {}
	kind = str(payload.get("session_kind") or "").strip().lower()
	if kind in ("", "dialog"):
		return ""
	ingest = str(payload.get("ingest") or "").strip().lower()
	parts = [kind.upper()]
	if ingest == "artifacts":
		parts.append("ARTEFACTO")
	return "[" + " · ".join(parts) + "] "


def resolve_target(target: str, provider: Optional[str] = None, *, db_path: Optional[Path] = None) -> Tuple[str, str]:
	"""Resuelve `--id` (last | uuid | provider:uuid) a (provider, session_id)."""
	raw = str(target or "last").strip()
	con = _connect(db_path)
	try:
		if raw == "last":
			if con is None:
				raise ValueError("no hay session.db; pasa --id provider:session_id")
			row = con.execute("SELECT provider, session_id FROM session_registry ORDER BY updated_at DESC LIMIT 1").fetchone()
			if not row:
				raise ValueError("el registro está vacío; pasa --id provider:session_id")
			return str(row[0]), str(row[1])
		if ":" in raw:
			prov, sid = raw.split(":", 1)
			return prov, sid
		if provider:
			return str(provider), raw
		if con is None:
			raise ValueError("sin session.db no se puede resolver el provider; pasa --provider")
		rows = con.execute("SELECT DISTINCT provider FROM session_registry WHERE session_id = ? LIMIT 3", (raw,)).fetchall()
		providers = {str(r[0]) for r in rows}
		if len(providers) == 1:
			return next(iter(providers)), raw
		if len(providers) > 1:
			raise ValueError(f"id ambiguo ({', '.join(sorted(providers))}); pasa --provider")
		raise ValueError(f"sesión {raw!r} no registrada; pasa --provider")
	finally:
		if con is not None:
			con.close()


def list_policies(*, db_path: Optional[Path] = None) -> List[Policy]:
	con = _connect(db_path)
	if con is None:
		return []
	try:
		rows = con.execute(
			"SELECT provider, session_id, session_kind, ingest, artifact, title, marked_by, marked_at, ghost_at FROM session_policy ORDER BY marked_at DESC"
		).fetchall()
	except sqlite3.OperationalError:
		rows = []
	finally:
		con.close()
	out: List[Policy] = []
	for provider, sid, kind, ingest, artifact, title, marked_by, marked_at, ghost_at in rows:
		pol = Policy(kind, ingest, artifact, title, marked_by, marked_at, str(provider), str(sid))
		out.append(pol)
	return out
