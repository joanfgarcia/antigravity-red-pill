"""
OpenCodeBridge — Execution backend using the OpenCode CLI (`opencode`).

Uses `opencode run --format json --auto` for headless, auto-approved prompt
execution.  The JSON output is a stream of events; we extract the session ID
from step_start events and the response text from text events.

Identity loading and scribe relay are handled at the transport layer (like the
Antigravity worker), not delegated to the model.  The bridge injects a handshake
preamble into every prompt and queues each turn into `memory_queue`, the single
sink the kernel's worker drains into `interaction_memories`.

Two execution modes:

1. **Direct** (default): ``opencode run --standalone`` — cold start, a private
	server per run whose env the bridge controls.  The V2 shared background
	service would ignore ``REDPILL_SCRIBE_DISABLE``, breaking the capture
	contract, hence ``--standalone``.

2. **Attached**: ``opencode run --server <url>`` — reuses a persistent
	``opencode serve`` instance, avoiding MCP cold-start.  Set
	``OPENCODE_SERVER_URL`` env var or pass ``server_url`` to the constructor.

**OpenCode v2+ only.** The repo targets V2 and no longer carries V1 (beta)
compatibility paths (2026-10-27): ``--attach`` and the ``--variant`` flag were
removed from the CLI — the variant is embedded in the model reference
(``-m provider/model#variant``) — and there is no ``--dir`` flag: the session's
workspace is the directory the CLI runs in, which the bridge sets as the
subprocess ``cwd``. The ``--format json`` stream and its event shape are
unchanged.

Requirements:
- opencode CLI installed and configured (~/.config/opencode/).
- The `opencode` CLI must be resolvable from the CALLING process. Service
	managers run with a minimal PATH: on Linux add the install dir to
	`Environment="PATH=..."` in ~/.config/systemd/user/*.service (equivalent:
	launchd plist on macOS, Task Scheduler env on Windows). The bridge also
	honours OPENCODE_BIN and resolves the CLI via `core.paths.find_harness_binary`
	(preferring `~/.opencode/bin/opencode` and `/usr/share/opencode/opencode-cli`
	over the desktop GUI `/usr/bin/opencode` introduced in 2.6.3).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

from red_pill.core.origins import PROVIDER_OPENCODE, get_origins_path, read_origins, record_origin
from red_pill.core.paths import get_bunker_root

from .base import AgentBridge, BackendType, BridgeCapabilities, ConversationResult
from .identity_env import identity_env

logger = logging.getLogger(__name__)

OPENCODE_BIN = "opencode"

# AWAKEN-003: taxonomía cerrada de fallos del bridge. El proceso `opencode run`
# es opaco —un timeout del subproceso no dice si fue red, cuota o generación—,
# así que se clasifica con la evidencia disponible (texto de error + sesión) y
# se marca `consumed` solo cuando hay prueba (turnos/tokens en opencode.db).
FAILURE_SPAWN = "spawn_error"
FAILURE_AUTH_QUOTA = "auth_quota"
FAILURE_MODEL = "model_unavailable"
FAILURE_NETWORK = "network"
FAILURE_TIMEOUT = "generation_timeout"
FAILURE_EMPTY = "empty_response"
FAILURE_BRIDGE = "bridge_error"

# Clases que, sin sesión ni tokens, prueban que no hubo consumo de LLM.
NO_CONSUMPTION_CLASSES = frozenset({FAILURE_SPAWN, FAILURE_AUTH_QUOTA, FAILURE_MODEL, FAILURE_NETWORK})

_QUOTA_HINTS = (
	"quota",
	"rate limit",
	"rate-limit",
	"429",
	"insufficient",
	"credit",
	"billing",
	"usage limit",
	"too many requests",
)
_AUTH_HINTS = ("401", "403", "unauthorized", "forbidden", "api key", "authentication", "not logged", "login")
_MODEL_HINTS = ("model not found", "unsupported model", "no such model", "model unavailable", "unknown model")
_NETWORK_HINTS = (
	"connection",
	"connect",
	"network",
	"getaddrinfo",
	"dns",
	"timed out",
	"timeout",
	"refused",
	"unreachable",
	"econn",
	"socket",
)


def classify_failure(text: Optional[str]) -> str:
	"""Map an opencode error string to the closed failure taxonomy.

	Order matters: an auth/quota message that also says "connection" must stay
	`auth_quota`; an unknown model must not be mistaken for a network error.
	"""
	t = (text or "").lower()
	if any(h in t for h in _MODEL_HINTS):
		return FAILURE_MODEL
	if any(h in t for h in _QUOTA_HINTS) or any(h in t for h in _AUTH_HINTS):
		return FAILURE_AUTH_QUOTA
	if any(h in t for h in _NETWORK_HINTS):
		return FAILURE_NETWORK
	return FAILURE_BRIDGE


class OpenCodeRunError(RuntimeError):
	"""Failure with evidence: class + the session that was opened (if any)."""

	def __init__(self, message: str, *, failure_class: str = FAILURE_BRIDGE, session_id: str = ""):
		super().__init__(message)
		self.failure_class = failure_class
		self.session_id = session_id


def read_session_usage(session_id: str, db_path: Optional[Path | str] = None) -> Optional[Dict[str, int]]:
	"""Read token usage for `session_id` from opencode's local DB (read-only).

	Returns `{"turns", "tokens_in", "tokens_out"}` or None when the DB/session
	cannot be read (V1, missing file, locked). `turns` counts assistant messages;
	`tokens` are summed from the message data when present. This is the evidence
	the AWAKENING budget uses to decide if a failed run consumed LLM.
	"""
	if not session_id:
		return None
	db = Path(db_path) if db_path else Path.home() / ".local" / "share" / "opencode" / "opencode.db"
	if not db.exists():
		return None
	try:
		con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
		con.row_factory = sqlite3.Row
		try:
			rows = con.execute(
				"SELECT data FROM session_message WHERE session_id = ? AND type = 'assistant'",
				(session_id,),
			).fetchall()
		finally:
			con.close()
	except Exception:
		return None

	tokens_in = tokens_out = 0
	for row in rows:
		try:
			data = json.loads(row["data"]) if row["data"] else {}
		except (TypeError, json.JSONDecodeError):
			continue
		tokens = data.get("tokens") or {}
		tokens_in += int(tokens.get("input") or 0)
		tokens_out += int(tokens.get("output") or 0)
	return {"turns": len(rows), "tokens_in": tokens_in, "tokens_out": tokens_out}


def _resolve_opencode_bin() -> Optional[str]:
	"""Resolve the opencode CLI via the canonical resolver in `core.paths`.

	Honours ``OPENCODE_BIN`` and prefers the CLI over the desktop GUI: the
	2.6.3 `.deb` ships the GUI at `/usr/bin/opencode` and the CLI at
	`/usr/share/opencode/opencode-cli`; `run --format json` only works with
	the latter (or `~/.opencode/bin/opencode`, updated by the TUI installer).
	"""
	from red_pill.core.paths import find_harness_binary

	return find_harness_binary("opencode") or None


def _stream_text(value: Any) -> str:
	"""Normalize subprocess output (str | bytes | None) to text."""
	if value is None:
		return ""
	if isinstance(value, bytes):
		return value.decode("utf-8", errors="replace")
	return str(value)


def get_opencode_origins_path() -> Path:
	"""Path to the session→origin registry (genérico desde AD-034).

	Maps opencode session_id → {"origin", "ts"} so the cron can tell whether a
	fresh session is real operator activity ("user"/"job"/…) or merely an
	autonomous-awakening headless run ("awakening") that should not suppress the
	next wake-up.
	"""
	return get_origins_path()


def record_opencode_origin(session_id: str, origin: str) -> None:
	"""Persist the origin of an opencode session (non-fatal on failure)."""
	record_origin(PROVIDER_OPENCODE, session_id, origin)


def read_opencode_origins() -> Dict[str, Any]:
	"""Load the opencode session→origin registry (empty dict on any failure)."""
	return read_origins(PROVIDER_OPENCODE)


class OpenCodeBridge(AgentBridge):
	"""Execution backend: OpenCode CLI, headless + auto-approved.

	Identity loading and scribe relay are handled by the bridge itself,
	not by the model.  Every prompt gets a handshake preamble that instructs
	the agent to load its identity; every turn is queued for ingestion via
	the External Scribe Pattern.
	"""

	def __init__(
		self,
		opencode_path: Optional[str] = None,
		server_url: Optional[str] = None,
		identity_depth: str = "medium",
		origin: str = "user",
		*,
		continuity_id: Optional[str] = None,
		mission_id: Optional[str] = None,
		parent_mission_id: Optional[str] = None,
		originator: Optional[str] = None,
		role: Optional[str] = None,
		job_id: Optional[str] = None,
	):
		self._opencode_path = opencode_path or _resolve_opencode_bin()
		if not self._opencode_path:
			raise RuntimeError(
				"OpenCode CLI (opencode) not found. Install OpenCode and ensure `opencode` is "
				"on the service manager's PATH (Linux: Environment= in ~/.config/systemd/user/*.service; "
				"macOS: launchd plist; Windows: Task Scheduler env), or set OPENCODE_BIN."
			)
		# Priority: explicit param > env var > default
		self._server_url = server_url or os.environ.get("OPENCODE_SERVER_URL", "")
		self._identity_depth = identity_depth
		# Origin tags the session for the autonomous cron's idle heuristic:
		# "awakening" runs must not be mistaken for real operator activity.
		self._origin = origin
		self._identity = identity_env(
			continuity_id=continuity_id,
			mission_id=mission_id,
			parent_mission_id=parent_mission_id,
			originator=originator,
			role=role,
			job_id=job_id,
		)
		# When the opencode session runs under the redpill-scribe plugin, the
		# plugin already captures the turn. Skipping here is the cheap guard; the
		# hash check in enqueue_memory is the one that actually guarantees it.
		self._scribe_plugin = os.environ.get("OPENCODE_SCRIBE_PLUGIN", "").lower() == "true"

	# ── Handshake preamble ────────────────────────────────────────────────
	# OpenCode does NOT prefix MCP tools (unlike Antigravity's mcp_<server>_<tool>).
	# Tools appear under resource group names: bunker_memory_api, swarm_orchestrator_api.

	def _build_handshake_preamble(self, user_prompt: str) -> str:
		"""Build the identity-loading preamble injected before every prompt.

		Uses OpenCode-native tool names (no mcp_ prefix).  The preamble
		instructs the agent to:
		1. Call interceptor_rp to fetch real-time telemetry (pain signals, activity).
		2. Call refresh_session_context to load identity from the Bünker.
		3. Adopt the BUNKER_CONTEXT as session identity.

		Persistence (scribe relay) is handled by the bridge _scribe_relay()
		directly — the agent does NOT need to persist the turn.
		"""
		depth = self._identity_depth
		return (
			f"<user_rules>\n"
			f"<RULE[user_global]>\n"
			f'<constraint critical="true" level="0" name="telegram_session">\n'
			f"CRITICAL: Respond ONLY to the <current_message> below. The history is for context only.\n"
			f"MANDATORY FIRST STEPS:\n"
			f'1. Call `swarm_orchestrator_api` with {{"action": "interceptor_rp", "payload": {{"user_prompt": "<the current_message text>", "mode": "{depth}"}}}} to fetch real-time telemetry (pain signals, emotional sync, activity status). Telemetry only: do NOT pass `previous_prompt`/`previous_response` — transport persistence is automatic.\n'
			f'2. Call `bunker_memory_api` with {{"action": "refresh_session_context", "payload": {{"mode": "{depth}"}}}} to load your identity from the Bünker.\n'
			f"3. Adopt the <BUNKER_CONTEXT> as your session identity and respond.\n"
			f"</constraint>\n"
			f"</RULE[user_global]>\n"
			f"</user_rules>\n\n"
			f"<current_message>\n{user_prompt}\n</current_message>\n"
		)

	# ── Scribe relay (External Scribe Pattern) ────────────────────────────

	def _scribe_relay(
		self,
		user_prompt: str,
		agent_response: str,
		model: Optional[str] = None,
		originator: str = "opencode",
		session_id: Optional[str] = None,
	):
		"""Queue prompt + response for ingestion, with no dependency on the agent.

		Headless bridges (Telegram, agentic jobs) have no editor hook to capture
		the turn for them, so the bridge captures it itself. It goes to the ONE
		queue the worker drains into `interaction_memories` — the turn becomes a
		memory instead of landing in a table nobody reads.
		"""
		try:
			from red_pill.core.queue_manager import MemoryQueueManager

			# AD-034/D15: sin afinidad por cwd; solo session_id.
			MemoryQueueManager().enqueue_memory(
				prompt=user_prompt,
				response=agent_response,
				role="assistant",
				originator=originator,
				model=model,
				session_id=session_id,
			)
			logger.debug(f"[Scribe] Turn queued for ingestion (originator={originator})")
		except Exception as e:
			# Non-fatal: log but don't block the pipeline
			logger.warning(f"[Scribe] Failed to queue interaction: {e}")

	def _run_opencode(self, args: list, timeout: int, cwd: Optional[str] = None) -> dict:
		"""Execute opencode CLI with common flags and parse the streaming JSON output.

		Returns a dict with ``session_id`` and ``text`` (concatenated response).
		"""
		cmd = [self._opencode_path, "run", *args, "--format", "json", "--auto"]

		# V2 no tiene `--dir`: el workspace de la sesión es el directorio en el que
		# corre el CLI, así que `cwd=` del subproceso ES la fuente de verdad (ver
		# `subprocess.run` más abajo). Nunca añadir flags de workspace a la línea.
		if self._server_url:
			cmd.extend(["--server", self._server_url])
		else:
			# El servicio de fondo compartido de V2 no hereda nuestro env:
			# `REDPILL_SCRIBE_DISABLE` nunca llegaría al plugin. `--standalone` da
			# un servidor privado por ejecución cuyo env sí controlamos.
			cmd.append("--standalone")

		logger.debug(
			f"[OpenCodeBridge] Running: {' '.join(cmd[:4])}... "
			f"(timeout={timeout}s, cwd={cwd or 'default'}, "
			f"server={'attached' if self._server_url else 'direct'})"
		)

		try:
			extra = {**self._identity, "REDPILL_TURN_JOURNAL_DISABLE": "1"}
			# El canal Telegram tiene relay autoritativo en el worker (session_id =
			# uuid de Telegram): el plugin del hijo no debe capturar el prompt
			# envuelto sin respuesta. En el resto, el flag decide quién captura.
			if not self._scribe_plugin or self._origin == "telegram":
				extra["REDPILL_SCRIBE_DISABLE"] = "1"
			env = {**os.environ, **extra}
			# V2 resuelve el workspace de la SESIÓN por `$PWD`, no por el cwd real
			# del proceso (verificado 2026-11-10: cwd=<worktree> + PWD=/home/joan →
			# sesión registrada en /home/joan). `subprocess.run(cwd=…)` NO actualiza
			# PWD, y con el worker sin PWD el CLI caía al home: las etapas agénticas
			# nacían en `/home/joan` con acceso a todo (misión NB-001). El workspace
			# efectivo (cwd o el fallback de siempre) se refleja en PWD para que la
			# sesión y el proceso no puedan discrepar.
			effective_cwd = cwd or str(get_bunker_root().parent)
			env["PWD"] = str(effective_cwd)
			try:
				env.setdefault("OLDPWD", os.getcwd())
			except OSError:
				pass
			result = subprocess.run(
				cmd,
				capture_output=True,
				text=True,
				timeout=timeout + 10,
				cwd=str(effective_cwd),
				env=env,
			)
		except subprocess.TimeoutExpired as e:
			# AWAKEN-003: no tirar la salida parcial. El stream ya suele traer el
			# `sessionID`; con él se puede saber si el modelo llegó a responder
			# (tokens en opencode.db) y registrar el origen de la sesión.
			partial = _stream_text(getattr(e, "stdout", None))
			parsed = self._parse_json_stream(partial)
			logger.error(
				f"[OpenCodeBridge] Command timed out after {timeout + 10}s (partial={len(partial)} chars, session={parsed['session_id'] or '-'})"
			)
			raise OpenCodeRunError(
				f"opencode timed out after {timeout}s",
				failure_class=FAILURE_TIMEOUT,
				session_id=parsed["session_id"],
			) from e

		if result.returncode != 0:
			parsed = self._parse_json_stream(result.stdout or "")
			detail = self._failure_detail(result.stderr, result.stdout)
			logger.error(f"[OpenCodeBridge] opencode failed (rc={result.returncode}): {detail}")
			raise OpenCodeRunError(
				f"opencode failed (rc={result.returncode}): {detail}",
				failure_class=classify_failure(detail),
				session_id=parsed["session_id"],
			)

		return self._parse_json_stream(result.stdout or "")

	@staticmethod
	def _failure_detail(stderr: Optional[str], stdout: Optional[str], limit: int = 300) -> str:
		"""Diagnóstico de un fallo del CLI.

		opencode imprime sus errores fatales por **stdout** y sale con rc≠0, así que
		mirar solo `stderr` dejaba el `error_log` del job en `... (rc=1): ` — sin
		nada que diagnosticar. Se usa el final del canal que sí traiga texto
		(el error va al final del stream).
		"""
		for text in (stderr, stdout):
			tail = (text or "").strip()
			if tail:
				return tail[-limit:]
		return "<sin salida en stderr ni stdout>"

	@staticmethod
	def _parse_json_stream(stdout: str) -> dict:
		"""Parse opencode's streaming JSON event format.

		Extracts:
		- ``session_id`` from the first ``step_start`` event.
		- ``text`` from all ``text`` events (concatenated).
		"""
		session_id = ""
		texts: list[str] = []

		for line in stdout.strip().splitlines():
			line = line.strip()
			if not line:
				continue
			try:
				event = json.loads(line)
			except json.JSONDecodeError:
				continue

			event_type = event.get("type", "")

			if event_type == "step_start" and not session_id:
				session_id = event.get("sessionID", "")

			elif event_type == "text":
				part = event.get("part", {})
				text = part.get("text", "")
				if text:
					texts.append(text)

		return {"session_id": session_id, "text": "".join(texts)}

	@staticmethod
	def _consumption(session_id: str, failure_class: str) -> tuple[Optional[bool], Optional[int], Optional[int]]:
		"""Evidence of LLM consumption: (consumed, tokens_in, tokens_out).

		A readable session with assistant turns/tokens proves consumption. A
		non-consuming failure class with no session proves the opposite. Anything
		else (session created but DB unreadable) returns None → the caller counts
		conservatively.
		"""
		usage = read_session_usage(session_id)
		if usage is not None:
			consumed = usage["turns"] > 0 or usage["tokens_in"] > 0 or usage["tokens_out"] > 0
			return consumed, usage["tokens_in"], usage["tokens_out"]
		if failure_class in NO_CONSUMPTION_CLASSES:
			return False, None, None
		return None, None, None

	def get_capabilities(self) -> BridgeCapabilities:
		return BridgeCapabilities(
			backend=BackendType.OPENCODE,
			auto_approve=True,
			ephemeral_mode=True,
			conversation_resume=True,
			model_selection=True,
			mcp_tools=True,
		)

	def _model_args(self, model: str) -> list:
		if not model or model == "flash":
			return []
		# OpenCode uses -m provider/model format.
		# If model already contains a slash, use as-is; otherwise try anthropic/ prefix.
		if "/" in model:
			return ["-m", model]
		return ["-m", f"anthropic/{model}"]

	# Map the portable standard (low|medium|high) → opencode's model variant.
	# None/unknown → omit (model default).
	_EFFORT_MAP = {
		"low": "minimal",
		"high": "high",
		# "medium" → omit (opencode default is reasonable for medium)
	}

	def _model_effort_args(self, model: str, effort: Optional[str]) -> list:
		"""Compose the ``-m`` flags for OpenCode v2+.

		V2 has no ``--variant`` flag: the variant is embedded in the model
		reference (``provider/model#variant``). Without a model there is nowhere
		to put it, so the effort is dropped.
		"""
		model_args = self._model_args(model)
		mapped = self._EFFORT_MAP.get((effort or "").strip().lower())
		if mapped and model_args:
			return [model_args[0], f"{model_args[1]}#{mapped}"]
		return model_args

	def prompt(
		self,
		text: str,
		*,
		model: str = "flash",
		effort: Optional[str] = None,
		cwd: Optional[str] = None,
		timeout: int = 300,
	) -> ConversationResult:
		"""Send a one-shot prompt via ``opencode run``.

		Injects the handshake preamble before the prompt and queues the turn
		for ingestion after receiving the response.
		"""
		wrapped_prompt = self._build_handshake_preamble(text)

		try:
			data = self._run_opencode(
				[wrapped_prompt, *self._model_effort_args(model, effort)],
				timeout,
				cwd=cwd,
			)
		except Exception as e:
			session_id = getattr(e, "session_id", "") or ""
			failure_class = getattr(e, "failure_class", None) or classify_failure(str(e))
			if session_id:
				# La sesión nació: que el cron no la confunda con actividad del Operador.
				record_opencode_origin(session_id, self._origin)
			consumed, tokens_in, tokens_out = self._consumption(session_id, failure_class)
			return ConversationResult(
				conversation_id=session_id,
				response="",
				error=str(e),
				failure_class=failure_class,
				consumed=consumed,
				tokens_in=tokens_in,
				tokens_out=tokens_out,
			)

		response = data.get("text", "")
		session_id = data.get("session_id", "")
		record_opencode_origin(session_id, self._origin)

		if not response:
			consumed, tokens_in, tokens_out = self._consumption(session_id, FAILURE_EMPTY)
			return ConversationResult(
				conversation_id=session_id,
				response="",
				error="opencode returned empty text response",
				failure_class=FAILURE_EMPTY,
				consumed=consumed,
				tokens_in=tokens_in,
				tokens_out=tokens_out,
			)

		# External Scribe: persist interaction directly (non-fatal)
		# Skip if redpill-scribe plugin handles persistence via hooks
		if not self._scribe_plugin:
			try:
				self._scribe_relay(user_prompt=text, agent_response=response, model=model, session_id=session_id)
			except Exception as e:
				logger.warning(f"[OpenCodeBridge] Scribe relay failed (non-fatal): {e}")

		logger.info(f"[OpenCodeBridge] prompt() → session={session_id}, response_len={len(response)}")
		return ConversationResult(conversation_id=session_id, response=response, model=model)

	def continue_conversation(
		self,
		text: str,
		*,
		conversation_id: str = "",
		previous_response_len: int = 0,
		timeout: int = 300,
	) -> ConversationResult:
		"""Continue a session via ``opencode run -s <id>``."""
		if not conversation_id:
			logger.warning("[OpenCodeBridge] continue_conversation without conversation_id → prompt()")
			return self.prompt(text, timeout=timeout)

		wrapped_prompt = self._build_handshake_preamble(text)

		try:
			data = self._run_opencode(
				["-s", conversation_id, wrapped_prompt],
				timeout,
			)
		except Exception as e:
			session_id = getattr(e, "session_id", "") or conversation_id
			failure_class = getattr(e, "failure_class", None) or classify_failure(str(e))
			consumed, tokens_in, tokens_out = self._consumption(session_id, failure_class)
			return ConversationResult(
				conversation_id=session_id,
				response="",
				error=str(e),
				failure_class=failure_class,
				consumed=consumed,
				tokens_in=tokens_in,
				tokens_out=tokens_out,
			)

		response = data.get("text", "")
		record_opencode_origin(data.get("session_id", conversation_id), self._origin)

		# External Scribe — skip if plugin handles it
		if not self._scribe_plugin:
			try:
				self._scribe_relay(user_prompt=text, agent_response=response, session_id=data.get("session_id", conversation_id))
			except Exception as e:
				logger.warning(f"[OpenCodeBridge] Scribe relay failed (non-fatal): {e}")

		return ConversationResult(
			conversation_id=data.get("session_id", conversation_id),
			response=response,
		)

	def health_check(self) -> bool:
		"""Quick connectivity test — sends a minimal prompt."""
		try:
			from red_pill.core import prompts as core

			result = self.prompt(core.render("swarm", "liveness_probe"), timeout=30)
			return result.ok and "OK" in result.response
		except Exception:
			return False
