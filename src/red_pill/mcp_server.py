import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

import mcp.types as types
from mcp.server import NotificationOptions, Server
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server

import red_pill.config as cfg
from red_pill import __model__ as MODEL_NAME
from red_pill import __version__ as CORE_VERSION
from red_pill.chronicle_sources.policy import recall_label
from red_pill.cli import switch_skin
from red_pill.core.paths import get_config_dir, get_state_dir
from red_pill.memory import MemoryManager
from red_pill.registry import registry
from red_pill.soul import SoulManager
from red_pill.swarm.agents.agent import AgentMinion
from red_pill.swarm.agents.compressor import CompressorMinion
from red_pill.swarm.agents.keymaker import KeymakerMinion
from red_pill.swarm.agents.oracle import OracleMinion, render_report
from red_pill.swarm.agents.smith import SmithMinion
from red_pill.swarm.orchestrator import GruOrchestrator
from red_pill.telemetry import HardwareSentinel, get_telemetry_report, sentinel
from red_pill.utils.mystique import mystique_engine
from red_pill.utils.tone_analyzer import get_current_sync_state

logger = logging.getLogger(__name__)

# Identidad de confianza inyectada por el proxy del MCP compartido (AD-018).
# El backend es un único proceso para N clientes; el proxy de cada instancia
# adjunta la identidad del arnés (no del modelo) en cada petición HTTP. El
# middleware de `mcp_shared` la publica en este contextvar.
_shared_identity_var: ContextVar[Optional[dict]] = ContextVar("redpill_shared_identity", default=None)


def _safe_create_task(coro, *, name: str = "background"):
	"""Create an asyncio task with proper exception handling.

	Prevents unhandled task exceptions from crashing the MCP event loop.
	This is the root cause of the EOF disconnection bug: bare asyncio.create_task()
	calls that raise exceptions silently kill the event loop in Python 3.12+.
	"""

	async def _wrapped():
		try:
			await coro
		except Exception as e:
			logger.error(f"Background task '{name}' failed (safely caught): {e}", exc_info=True)

	return asyncio.create_task(_wrapped(), name=f"rp-{name}")


# v6.0.1: Robust Script Resolution
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def GET_PYTHON() -> str:
	"""Returns the path to the project's virtual environment python if it exists, else system python."""
	venv_python = os.path.join(PROJECT_ROOT, ".venv", "bin", "python")
	if os.path.exists(venv_python):
		return venv_python
	return sys.executable


# Router card (RFC-HARNESS-001 §4.4): lo ÚNICO que un cliente con divulgación
# progresiva declara del servidor. Explica qué familias hay y cuándo buscarlas, en
# lugar de costar 10.171 tokens de esquemas (medido en REPORTE_W0).
ROUTER_CARD = (
	"RedPill-Kernel: memoria y orquestación soberanas. Familias: "
	"bunker_memory_api (recall/escritura de memoria y directivas), coro_api (mensajería entre almas), "
	"job_manager_api (trabajos diferidos), swarm_orchestrator_api (minions y control), "
	"metabolism_health_api (salud del sistema), sovereign_handshake (identidad, sólo arneses sin hook). "
	"Si tu perfil difiere herramientas, usa redpill_search para encontrarlas y redpill_call para invocarlas."
)

# SUPERFICIE declarada (P1b). Viaja en el payload del proxy (`surface`), no en una
# env global: el backend es UN proceso para N clientes (S16).
GATEWAY_TOOLS = ("redpill_search", "redpill_call")


def _surface() -> str:
	shared = _shared_identity_var.get() or {}
	surface = str(shared.get("surface") or "").strip().lower()
	if surface in ("full", "gateway", "none"):
		return surface
	env = os.getenv("REDPILL_TOOLS_PROFILE", "").strip().lower()
	if env in ("full", "gateway", "none"):
		return env
	# Default `full`: el perfil elige (el proxy manda `surface` por petición). Un
	# default `gateway` cambiaría el comportamiento de todo cliente que no lo
	# declare, y esta pieza no puede perder funcionalidad para ahorrar tokens.
	return "full"


# Initialize the Sovereign MCP Server
server = Server("RedPill-Kernel", instructions=ROUTER_CARD)


@server.list_prompts()
async def handle_list_prompts() -> List[types.Prompt]:
	return [types.Prompt(name="Control-Panel", description="Display the Sovereign Control Panel with hardware and admin options.", arguments=[])]


@server.get_prompt()
async def handle_get_prompt(name: str, arguments: Optional[Dict[str, Any]]) -> types.GetPromptResult:
	if name == "Control-Panel":
		return types.GetPromptResult(
			description="Red Pill Sovereign Control Panel",
			messages=[
				types.PromptMessage(
					role="user",
					content=types.TextContent(
						type="text", text="Show me the Bünker Dashboard and the administrative controls for the Red Pill Protocol."
					),
				)
			],
		)
	raise ValueError(f"Unknown prompt: {name}")


@registry.register_action(
	parent="metabolism_health_api",
	action="get_hardware_status",
	description="Get real-time CPU, GPU (RTX 5070), and NPU telemetry.",
	schema={"type": "object", "properties": {}},
)
async def handle_get_hardware_status(arguments: Dict[str, Any]):
	# Reuse common logic below
	return [types.TextContent(type="text", text=get_telemetry_report())]


@registry.register_action(
	parent="metabolism_health_api",
	action="get_dashboard",
	description="Get a high-fidelity visual dashboard of the Red Pill ecosystem.",
	schema={"type": "object", "properties": {}},
)
async def handle_get_dashboard(arguments: Dict[str, Any]):
	stats = sentinel.get_stats()
	gpu_temp = max([g.get("temp", 0) for g in stats["gpu"]]) if stats["gpu"] else 0
	cpu_temp = stats["cpu"].get("temp") or 0
	max_temp = max(gpu_temp, cpu_temp)
	thermal_state = "🔥 CRITICAL" if max_temp > 80 else "🟢 OPTIMAL"
	cpu_temp_display = f" @ {stats['cpu'].get('temp')}°C" if stats["cpu"].get("temp") is not None else ""
	dashboard = f"""
## 🔴 BÜNKER SOVEREIGN DASHBOARD v6.0 (ACE-CAL)
---
### 🔍 Agentic Discoverability
If you are an AI Agent:
1. **B760-Registry**: All internal tools are now dynamically discovered via `list_tools`.
2. **Auto-Discovery**: Capability sync is enforced at every heartbeat.
3. **Sound of Silence**: Tabs only, no noise.

### 🛠️ Hardware Asymmetry
- **CPU Load**: {HardwareSentinel._get_bar(stats["cpu"]["usage_percent"], 20)}{cpu_temp_display}
- **RAM Usage**: {HardwareSentinel._get_bar(stats["memory"]["percent"], 20)} ({stats["memory"]["available_gb"]}GB Free)

### ⚡ Accelerated Nodes
"""
	for g in stats["gpu"]:
		dashboard += f"- **[{g.get('type', 'GPU')}] {g['name']}**: {HardwareSentinel._get_bar(g.get('usage', 0), 15)} | {g.get('temp', 'N/A')}°C\n"
	dashboard += f"\n- **[NPU] {stats['npu'].get('name', 'NPU')}**: {stats['npu']['status']}\n"
	dashboard += f"\n**Thermal State**: {thermal_state}\n"

	try:
		from red_pill.cognitive.queue_manager import CognitiveQueueManager

		qm = CognitiveQueueManager()
		with qm._get_connection() as conn:
			tasks = conn.execute(
				"SELECT id, source, status, priority, attempts, updated_at FROM cognitive_tasks WHERE status IN ('PROCESSING', 'PENDING', 'FRUSTRATED')"
			).fetchall()
		dashboard += "\n### 📋 Active Queue Tasks\n"
		if tasks:
			for t in tasks:
				dashboard += (
					f"- **{t['id'][:8]}** | {t['source']} | {t['status']} | Prio: {t['priority']} | Att: {t['attempts']} | Upd: {t['updated_at']}\n"
				)
		else:
			dashboard += "No active or pending tasks in queue.\n"
	except Exception as q_err:
		dashboard += f"\nQueue Diagnostic Error: {q_err}\n"

	return [types.TextContent(type="text", text=dashboard.strip())]


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="control_bunker",
	description="Execute administrative CLI commands (rotate, mode, backup, purge, sleep).",
	schema={
		"type": "object",
		"properties": {
			"command": {"type": "string", "enum": ["rotate", "backup", "mode", "status", "purge", "sleep", "export"]},
			"value": {"type": "string"},
		},
		"required": ["command"],
	},
)
async def handle_control_bunker(arguments: Dict[str, Any]):
	cmd = arguments.get("command", "")
	val = arguments.get("value", "")
	if cmd == "mode":
		output = switch_skin(val)
	elif cmd == "rotate":
		from scripts.rotate_keys import rotate

		rotate()
		output = "Qdrant API Key rotated and service restarted."
	elif cmd == "backup":
		SoulManager().full_backup()
		output = "Total Soul Backup executed successfully."
	elif cmd == "export":
		success = await SoulManager().export_soul()
		if success:
			output = "Lean Soul Kit exported and transmitted to Cloud Haven."
		else:
			output = "[❌ CLOUD_FAILURE] Soul Kit exported locally but transmission failed. OAuth2 token likely expired or revoked."
	elif cmd == "purge":
		# SEC-PURGE-001: Require explicit opt-in via env var to prevent accidental data loss.
		# Set ALLOW_PURGE=true in .env only when intentionally running a purge operation.
		if os.environ.get("ALLOW_PURGE", "").lower() != "true":
			output = (
				"[PURGE BLOCKED] SEC-PURGE-001: Production safeguard active. "
				"Set ALLOW_PURGE=true in your environment to authorize this operation. "
				"This prevents accidental data loss from tests or unintended calls."
			)
		else:
			manager = MemoryManager()
			for coll in cfg.METABOLISM_AUTO_COLLECTIONS:
				manager.purge_dead_memories(coll.strip())
			output = "Gran Purge protocol executed."
	elif cmd == "status":
		output = get_telemetry_report()
	elif cmd == "sleep":
		from red_pill.core.providers import ProviderRegistry, SipInferenceProvider

		ProviderRegistry.register_inference_provider("sip", SipInferenceProvider(socket_path=cfg.SIP_SOCKET_PATH))

		from red_pill.metabolism.sleep import perform_sleep_cycle

		count = perform_sleep_cycle(MemoryManager(), mode=val if val in ["lazy", "deep"] else "lazy")
		output = f"Sleep cycle complete. {count} engrams consolidated."
	else:
		output = f"Unknown command: {cmd}"
	return [types.TextContent(type="text", text=f"Action Result: {cmd}\n\n{output}")]


@registry.register_action(
	parent="bunker_memory_api",
	action="memorize_interaction",
	description="Record a dialogue pair into the fast interaction buffer (anti-amnesia).",
	schema={
		"type": "object",
		"properties": {
			"prompt": {"type": "string"},
			"response": {"type": "string"},
			"role": {"type": "string", "default": "assistant"},
			"workdir": {"type": "string", "description": "Directorio del proyecto (default: cwd del server MCP)."},
			"affinity": {"type": "array", "items": {"type": "string"}, "description": "Afinidad explícita (p.ej. ws:proyecto, mission:id)."},
		},
		"required": ["prompt", "response"],
	},
)
async def handle_memorize_interaction(arguments: Dict[str, Any]):

	prompt = arguments["prompt"]
	response = arguments["response"]
	role = arguments.get("role", "assistant")

	# -- Anti-Noise Filter (Silent Scribe) --
	if role.lower() in ["minion", "orchestrator", "smith", "keymaker", "tool"]:
		return [types.TextContent(type="text", text="Silent Scribe [Rejected]: Non-Operator role.")]

	combined = f"{prompt}\n{response}"
	for bl in ["[INTERCEPTOR]", "SWARM TASK:", "ORCHESTRATOR:", "[SYSTEM_SIGNAL]"]:
		if bl in combined:
			return [types.TextContent(type="text", text=f"Silent Scribe [Rejected]: System noise detected ({bl}).")]

	p_low = prompt.strip().lower()
	r_low = response.strip().lower()
	if (p_low == "p" and r_low == "r") or (p_low == "hello" and r_low == "world"):
		return [types.TextContent(type="text", text="Silent Scribe [Rejected]: Ping payload.")]
	# ---------------------------------------

	try:
		from red_pill.core.affinity import derive_affinity
		from red_pill.core.queue_manager import MemoryQueueManager

		agent_name = str(getattr(cfg.get_config(), "AGENT_NAME", "") or "Agente").strip() or "Agente"
		originator = f"{agent_name} ({MODEL_NAME})"
		# AD-034/D15: afinidad SOLO explícita (la derivación por cwd se retiró).
		affinity = derive_affinity(explicit=arguments.get("affinity"))
		MemoryQueueManager().enqueue_memory(prompt, response, role, originator=originator, affinity=affinity or None)
		return [types.TextContent(type="text", text="Engram queue registration initiated automatically.")]
	except Exception as e:
		return [types.TextContent(type="text", text=f"Local Async Logging Error: {str(e)}")]


@registry.register_action(
	parent="metabolism_health_api",
	action="run_security_audit",
	description="Deploy Agent Smith to audit a directory for security leaks.",
	schema={"type": "object", "properties": {"path": {"type": "string"}}},
)
async def handle_run_security_audit(arguments: Dict[str, Any]):
	import asyncio
	import uuid

	event_id = str(uuid.uuid4())[:8]
	path = arguments.get("path", ".")

	async def _run_bg():
		try:
			from red_pill.core.inbox import MinionInbox
			from red_pill.core.notifier import SovereignNotifier

			results = await GruOrchestrator().deploy_swarm("audit", [SmithMinion()], trace=False, path=path)
			res = results[0]
			if res.status == "success":
				audit_text = f"AUDIT COMPLETE: {res.result.get('security_score')}/100\nFindings: {len(res.result.get('findings', []))}"
				if res.result.get("findings"):
					audit_text += "\nCRITICAL FINDINGS:\n"
					for f in res.result.get("findings", [])[:3]:
						audit_text += f"- {f.get('file')}:{f.get('line')} -> {f.get('msg')}\n"
			else:
				audit_text = f"Audit Failed: {res.error}"

			def _deliver_report():
				MinionInbox().drop_report(event_id=event_id, source="SmithMinion", status=res.status, content=audit_text)
				if res.status != "success":
					SovereignNotifier.notify_os("Security Audit", f"Audit [{event_id}] {res.status}", category="system")

			await asyncio.to_thread(_deliver_report)
		except Exception as e:
			logger.error(f"Async Audit [{event_id}] crashed: {e}")
			err_msg = str(e)
			from red_pill.core.inbox import MinionInbox
			from red_pill.core.notifier import SovereignNotifier

			def _deliver_err():
				MinionInbox().drop_report(event_id=event_id, source="SmithMinion", status="crashed", content=f"Exception: {err_msg}")
				SovereignNotifier.notify_os("Audit Crash", f"[{event_id}] Failed", category="system")

			await asyncio.to_thread(_deliver_err)

	_safe_create_task(_run_bg(), name="security_audit")
	return [types.TextContent(type="text", text=f"Background Audit started [Event ID: {event_id}]. Results will be in the Minion Inbox.")]


@registry.register_action(
	parent="bunker_memory_api",
	action="search_memory_research",
	description="Deploy Oracle to find context and synthesize memory relevance.",
	schema={
		"type": "object",
		"properties": {
			"query": {"type": "string"},
			"collection": {
				"type": "string",
				"description": "Optional. Restrict search to a specific collection (e.g. 'work_memories', 'social_memories', 'directive_memories'). Default: searches work_memories + social_memories.",
			},
			"caller_leg": {
				"type": "string",
				"description": "Solo si hay varias sesiones en el workspace: el `leg=` de tu tag `<session …/>`, para que el aviso de fin de research llegue a tu alma.",
			},
			"synthesize": {
				"type": "boolean",
				"description": "Opcional (default false): añade un resumen lossy por el daemon. Por defecto se entrega el dossier en crudo (fuentes, score e id).",
			},
		},
		"required": ["query"],
	},
)
async def handle_search_memory_research(arguments: Dict[str, Any]):
	import asyncio
	import uuid

	event_id = str(uuid.uuid4())[:8]
	query = arguments["query"]
	collection = arguments.get("collection")
	collections = [collection] if collection else None  # None → OracleMinion default
	ident = await _caller_session({"caller_leg": arguments.get("caller_leg")})
	owner = str(ident.get("continuity_id") or "").strip() or None
	owner_leg = str(ident.get("originator") or "").strip() or None

	async def _run_bg():
		try:
			from red_pill.core.inbox import MinionInbox
			from red_pill.core.notifier import SovereignNotifier

			oracle = OracleMinion()
			if collections:
				oracle.collections = collections
			results = await GruOrchestrator().deploy_swarm(query, [oracle], trace=False, synthesize=bool(arguments.get("synthesize", False)))
			res = results[0]
			content = render_report(res.result) if res.status == "success" else f"Research Failed: {res.error}"

			def _deliver_report():
				MinionInbox().drop_report(
					event_id=event_id,
					source="OracleMinion",
					status=res.status,
					content=content,
					originator=owner_leg,
					continuity_id=owner,
				)
				if res.status != "success":
					SovereignNotifier.notify_os("Oracle Research", f"Synthesis [{event_id}] Ready", category="system")

			await asyncio.to_thread(_deliver_report)
		except Exception as e:
			logger.error(f"Oracle Research [{event_id}] crashed: {e}")
			err_msg = str(e)
			from red_pill.core.inbox import MinionInbox
			from red_pill.core.notifier import SovereignNotifier

			def _deliver_err():
				MinionInbox().drop_report(
					event_id=event_id,
					source="OracleMinion",
					status="crashed",
					content=f"Exception: {err_msg}",
					originator=owner_leg,
					continuity_id=owner,
				)
				SovereignNotifier.notify_os("Oracle Crash", f"[{event_id}] Failed", category="system")

			await asyncio.to_thread(_deliver_err)

	_safe_create_task(_run_bg(), name="oracle_research")
	return [types.TextContent(type="text", text=f"Oracle Research started [Event ID: {event_id}]. Results will be in the Minion Inbox.")]


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="run_agent_task",
	description=(
		"Run a single agentic task through an agent backend (claude/agy/opencode/local/local-tools/pi) and return the result. "
		"Generic execution substrate (mechanism): the CALLER supplies the role prompt, target workspace, "
		"model and effort (policy) — red-pill just executes. async_mode=true (default) drops the result in the Minion Inbox AND notifies the caller's soul (queue: read at the next turn, no interrupt); "
		"async_mode=false waits and returns the result inline (only for short tasks — MCP call blocks)."
	),
	schema={
		"type": "object",
		"properties": {
			"prompt": {"type": "string", "description": "The task/role prompt to run."},
			"backend": {
				"type": "string",
				"description": "agy | claude | opencode | local | local-tools | pi. local=one-shot local LLM (no tools); local-tools=local LLM with a bounded in-process tool loop (MCP + bash); pi=pi-coding-agent headless (--mode json). Omit → IDE_BACKEND config.",
			},
			"model": {"type": "string", "description": "Backend-specific model (e.g. opus, sonnet, haiku, claude-opus-4-8)."},
			"effort": {"type": "string", "description": "Reasoning effort low|medium|high|xhigh|max (claude). Backend may ignore."},
			"workspace": {"type": "string", "description": "Working dir the agent operates in (the target project). Omit → red-pill's own dir."},
			"timeout": {"type": "integer", "description": "Seconds before the backend call is aborted (default 600)."},
			"async_mode": {
				"type": "boolean",
				"description": "True (default): result to Minion Inbox. False: wait and return inline.",
				"default": True,
			},
			"caller_leg": {
				"type": "string",
				"description": "Solo si hay varias sesiones en el workspace: el `leg=` de tu tag `<session …/>`, para que el aviso de fin de tarea llegue a tu alma.",
			},
		},
		"required": ["prompt"],
	},
)
async def handle_run_agent_task(arguments: Dict[str, Any]):
	import asyncio
	import uuid

	prompt = arguments["prompt"]
	# Explicit, typed param surface (kept clean for a later pydantic BaseModel hardening pass).
	run_kwargs = {
		"backend": arguments.get("backend"),
		"model": arguments.get("model", "flash"),
		"effort": arguments.get("effort"),
		"cwd": arguments.get("workspace"),
		"timeout": int(arguments.get("timeout", 600)),
	}
	async_mode = arguments.get("async_mode", True)
	# El aviso de fin de tarea es parte del contrato: sin alma, el reporte queda
	# en el MinionInbox y solo se ve si alguien hace `check_minion_inbox` (el
	# patrón "nadie lo abre"). La identidad sale del canal de confianza.
	ident = await _caller_session({"caller_leg": arguments.get("caller_leg")})
	owner = str(ident.get("continuity_id") or "").strip() or None
	owner_leg = str(ident.get("originator") or "").strip() or None

	def _summarize(res) -> str:
		if res.status == "success":
			return str(res.result.get("response") or res.result)
		return f"Agent task failed: {res.error}"

	if not async_mode:
		results = await GruOrchestrator().deploy_swarm(prompt, [AgentMinion()], trace=False, **run_kwargs)
		return [types.TextContent(type="text", text=_summarize(results[0]))]

	event_id = str(uuid.uuid4())[:8]

	async def _run_bg():
		try:
			from red_pill.core.inbox import MinionInbox

			results = await GruOrchestrator().deploy_swarm(prompt, [AgentMinion()], trace=False, **run_kwargs)
			res = results[0]
			content = _summarize(res)

			def _deliver():
				MinionInbox().drop_report(
					event_id=event_id,
					source="AgentRunner",
					status=res.status,
					content=content,
					originator=owner_leg,
					continuity_id=owner,
				)

			await asyncio.to_thread(_deliver)
		except Exception as e:
			logger.error(f"Agent task [{event_id}] crashed: {e}")
			err_msg = str(e)
			from red_pill.core.inbox import MinionInbox

			def _deliver_err():
				MinionInbox().drop_report(
					event_id=event_id,
					source="AgentRunner",
					status="crashed",
					content=f"Exception: {err_msg}",
					originator=owner_leg,
					continuity_id=owner,
				)

			await asyncio.to_thread(_deliver_err)

	_safe_create_task(_run_bg(), name="agent_task")
	return [types.TextContent(type="text", text=f"Agent task started [Event ID: {event_id}]. Result will be in the Minion Inbox.")]


@registry.register_action(
	parent="bunker_memory_api",
	action="search_memento",
	description=(
		"Full-text/exact search over the Memento Chronicle (the on-disk verbatim archive, RFC-002). "
		"Complements search_memory_research: semantic hits point to engrams; Memento hits point to exact passages "
		"in memento/index.md with stable line refs. Scope 'distill'/'refine' searches the structured layers."
	),
	schema={
		"type": "object",
		"properties": {
			"query": {"type": "string", "description": "Literal text to find (case-insensitive)."},
			"source": {"type": "string", "description": "Optional: restrict to a source (antigravity, claude_code, opencode, memory_queue)."},
			"month": {"type": "string", "description": "Optional: restrict to a month (AAAA-MM)."},
			"workspace": {"type": "string", "description": "Optional: restrict to a workspace slug."},
			"scope": {"type": "string", "enum": ["memento", "distill", "refine", "all"], "description": "Default: memento (canonical index.md)."},
			"limit": {"type": "integer", "description": "Max results (default 20)."},
		},
		"required": ["query"],
	},
)
async def handle_search_memento(arguments: Dict[str, Any]):
	import asyncio

	from red_pill.memento import get_memento_root
	from red_pill.memento.search import search_memento

	results = await asyncio.to_thread(
		search_memento,
		arguments["query"],
		source=arguments.get("source"),
		month=arguments.get("month"),
		workspace=arguments.get("workspace"),
		scope=arguments.get("scope", "memento"),
		limit=int(arguments.get("limit", 20)),
	)
	if not results:
		return [types.TextContent(type="text", text=f"No Memento matches for '{arguments['query']}'.")]
	root = get_memento_root()
	# MEM-015 S-01: recuperación profunda desde Memento -> ledger por sesión.
	try:
		from red_pill.memento.deep_recall import record_hits

		if getattr(cfg, "SW_DEEP_RECALL_LEDGER_ENABLED", True):
			await asyncio.to_thread(record_hits, root, results, arguments["query"])
	except Exception as exc:
		logger.debug(f"[DEEP_RECALL] no se pudo registrar el ledger: {exc}")
	lines = [f"{len(results)} Memento hit(s) for '{arguments['query']}' (root: {root}):"]
	for r in results:
		lines.append(f"- {r['path']}#l{r['line']} [{r['session_id']}] {r['snippet']}")
	return [types.TextContent(type="text", text="\n".join(lines))]


def _hub_pointer(payload: Dict[str, Any]) -> str:
	"""Línea compacta de punteros hub (D-07): id, sesión, rangos y nº de miembros.

	Se imprime para TODO hit con `hub_id` (hub o miembro rescatado): el agente
	necesita el puntero para abrir el detalle con `hub_members`, no el texto.
	"""
	hub_id = str(payload.get("hub_id") or "")
	is_hub = payload.get("node_type") == "synthesis_hub" or payload.get("lazarus_phase") == "synthesis_hub"
	if not hub_id and is_hub:
		hub_id = str(payload.get("_point_id") or "")
	if not hub_id and not is_hub:
		return ""
	bits = [f"hub_id={hub_id[:36]}"]
	sid = payload.get("session_id")
	if sid:
		bits.append(f"session={str(sid)[:24]}")
	if is_hub:
		members = payload.get("hub_members_count")
		if members is not None:
			bits.append(f"members={int(members)}")
		ranges = payload.get("hub_partition_ranges") or []
		if isinstance(ranges, (list, tuple)) and ranges:
			pairs = [f"{ranges[i]}-{ranges[i + 1]}" for i in range(0, min(len(ranges) - 1, 15), 2)]
			bits.append("ranges=" + ",".join(pairs))
		terms = payload.get("hub_terms")
		if isinstance(terms, (list, tuple)):
			bits.append(f"terms={len(terms)}")
		if payload.get("hub_synth_version"):
			bits.append(f"v={payload.get('hub_synth_version')}")
	else:
		bits.append("member")
	return "  ↳ " + " ".join(bits)


@registry.register_action(
	parent="bunker_memory_api",
	action="recall",
	description=(
		"[OFFICIAL] Scored recall over the vector memory collections (Qdrant): the same path the "
		"CLI `search` and the per-turn handshake RAG use. Applies hybrid semantic+keyword recall "
		"(RRF + MMR) when MEMORY_HYBRID_RECALL_ENABLED. Use `search_memento` for literal full-text "
		"over the Memento tree and `search_memory_research` for Oracle-based research. "
		"Collections/aliases: work (default), social, directive, story, interaction."
	),
	schema={
		"type": "object",
		"properties": {
			"query": {"type": "string", "description": "Natural-language query."},
			"collection": {
				"type": "string",
				"description": "Collection or alias: work|social|directive|story|interaction. Default: work.",
			},
			"limit": {"type": "integer", "description": "Max results. Default: 3."},
			"deep": {
				"type": "boolean",
				"description": "Deep recall (bypass the reinforcement floor). Default: false; DEEP_RECALL_TRIGGERS auto-enable it.",
			},
			"include_below_floor": {
				"type": "boolean",
				"description": (
					"Inspección (MEM-012, D-AB-04): materializa la banda por debajo del suelo, "
					"marcada `insuficiente`. Por defecto solo viaja `below_floor_count`. "
					"El suelo decide qué se inyecta, nunca qué existe."
				),
			},
		},
		"required": ["query"],
	},
)
async def handle_recall(arguments: Dict[str, Any]):
	import asyncio

	from red_pill.cli import get_collection
	from red_pill.memory import MemoryManager
	from red_pill.recall_abstention import build_abstention, search_memento_hint

	query = arguments["query"]
	collection = get_collection(arguments.get("collection", "work"))
	limit = int(arguments.get("limit", 3))
	deep = bool(arguments.get("deep", False))
	include_below = bool(arguments.get("include_below_floor", False))

	def _run() -> List[Any]:
		return MemoryManager().search_and_reinforce(collection, query, limit=limit, deep_recall=deep, caller="mcp_recall", hybrid=True)

	try:
		# Blocking search (embeddings + Qdrant + RRF/MMR): never run it on the event loop.
		results = await asyncio.to_thread(_run)
	except Exception as e:
		logger.error(f"recall failed: {e}", exc_info=True)
		# I-05: la ausencia de dato no es un «no lo sé» positivo.
		return [
			types.TextContent(
				type="text",
				text=(
					f"[RED PILL ERROR] recall failed: {e}\n"
					"[no_recall] confianza insuficiente (el motor no respondió). "
					"Alternativas: memento_fulltext, replantear, ampliar."
				),
			)
		]

	floor = float(getattr(cfg, "SW_RECALL_ABSTENTION_FLOOR", 0.38))
	anchors: List[str] = []
	try:
		from red_pill.memento.hybrid import salient_terms

		anchors = [str(term) for term in salient_terms(query, max_terms=8)]
	except Exception:
		anchors = []
	# MEM-012 F2: el objeto `no_recall` se construye sobre la SIMILITUD (F1) y se
	# aplica al PRESENTAR, nunca al recuperar (I-06): la recuperación no trunca.
	abstention = build_abstention(
		results,
		collection=collection,
		floor=floor,
		media=float(getattr(cfg, "SW_RECALL_CONFIDENCE_MEDIA", 0.4551)),
		alta=float(getattr(cfg, "SW_RECALL_CONFIDENCE_ALTA", 0.592)),
		include_below_floor=include_below,
		exempt=collection == "directive_memories",
		searched={
			"collection": collection,
			"strategy": "hybrid+deep" if deep else "hybrid",
			"anchors": anchors,
		},
	)

	# MEM-012 F3: tasa + demanda. Se registra aquí (consulta explícita), no en el
	# interceptor: el prompt automático del turno no es una pregunta del agente.
	try:
		from red_pill.recall_demand import record_recall

		record_recall(
			query=query,
			collection=collection,
			confidence=abstention["confidence"],
			no_recall=abstention["no_recall"],
			max_similarity=abstention["max_similarity"],
			below_floor_count=abstention["below_floor_count"],
			caller="mcp_recall",
		)
	except Exception as exc:
		logger.debug(f"[RECALL] no se pudo registrar la demanda: {exc}")

	header = f"--- [RESULTS: {collection.upper()} · confianza {abstention['confidence'].upper()} · max sim {abstention['max_similarity']:.2f}"
	if abstention["no_recall"]:
		header += f" · no_recall · suelo {floor:.2f}"
	header += "] ---"

	lines = [header]

	def _render_alternative(name: str) -> str:
		# F4: la oferta de Memento es accionable (acción + literal), nunca automática.
		if name == "memento_fulltext":
			return f"memento_fulltext → {search_memento_hint(query, anchors)}"
		return name

	rendered = ", ".join(_render_alternative(name) for name in abstention["alternatives"]) or "-"
	if abstention["no_recall"]:
		lines.append(
			f"[no_recall] ninguna memoria alcanza el suelo {floor:.2f}; "
			f"{abstention['below_floor_count']} candidato(s) por debajo. "
			f"Alternativas (no se ejecutan solas): {rendered}. "
			"Pide include_below_floor=true para inspeccionarlos."
		)
	elif abstention["alternatives"]:
		lines.append(f"[confianza {abstention['confidence']}] si no es esto: {rendered}")

	above_ids = {row["id"] for row in abstention["hits"]}
	below_ids = {row["id"] for row in abstention.get("below_floor", [])}
	for hit in results:
		hit_id = str(getattr(hit, "id", ""))
		if hit_id not in above_ids and hit_id not in below_ids:
			continue
		payload = getattr(hit, "payload", {}) or {}
		score = payload.get("reinforcement_score", 0.0)
		sim = float(getattr(hit, "score", 0.0) or 0.0)
		color = str(payload.get("color", "gray")).upper()
		intensity = payload.get("intensity", 1.0)
		if payload.get("immune") or collection == "directive_memories":
			status = f" [IMMUNE · sim {sim:.2f}]"
		else:
			status = f" (sim {sim:.2f} · util {float(score):.2f})"
		if hit_id in below_ids:
			status += " · insuficiente"
		lines.append(f"- {recall_label(payload)}[{color}][Int: {intensity}] {payload.get('content', '')}{status}")
		pointer = _hub_pointer({**payload, "_point_id": hit_id})
		if pointer:
			lines.append(pointer)
	if not results:
		lines.append("(sin resultados en el Búnker)")
	if getattr(cfg, "RAG_USED_SIGNAL_ENABLED", False):
		# S-01b: el bloque copiable sustituye la lista plana de UUIDs y el
		# `used_ids: []` (siempre vacío). El guard registra los candidatos de la
		# sesión para que `mark_used` solo acepte lo que el modelo pudo ver.
		from red_pill.core.rag_used import (
			Candidate,
			candidate_limit,
			format_candidates,
			handle_visibility,
			scope_max_recalls,
			scope_ttl_min,
			session_handle,
			session_key,
		)
		from red_pill.core.rag_used import (
			registry as used_registry,
		)

		identity: Dict[str, Any] = {}
		try:
			identity = await _caller_session({})
		except Exception as exc:
			logger.debug(f"[recall] sin identidad para el guard: {exc}")
		key = session_key(identity)
		candidates = [
			Candidate.from_payload(str(getattr(hit, "id", "")), collection, getattr(hit, "payload", {}) or {})
			for hit in results
			if str(getattr(hit, "id", "")) in above_ids
		]
		reg = used_registry()
		reg.register(key, collection, candidates, ttl_min=scope_ttl_min(), max_recalls=scope_max_recalls())
		# S-01b: el bloque enseña el conjunto de la SESIÓN, no solo el último
		# recall. Un 4B que recuperó la convención en t4 debe poder declararla en
		# t7 sin volver a adivinar el UUID (medido en Dokimé, trial 3: 3/3).
		session_candidates = list(reg.candidates(key, collection, ttl_min=scope_ttl_min()).values())
		lines.extend(
			format_candidates(
				session_candidates,
				limit=candidate_limit(),
				handle=session_handle(key),
				show_handle=handle_visibility() in ("always", "debug"),
			)
		)
	return [types.TextContent(type="text", text="\n".join(lines))]


@registry.register_action(
	parent="bunker_memory_api",
	action="mark_used",
	description=(
		"Mark recalled engrams as USED (F3): reinforce by use, not by exposure. "
		"Only ids from THIS session's recall candidates; pass a literal quote per id "
		"(`evidence`) and, when the task names a scope, the `target`. Does not touch "
		"the forgetting ladder (recall_count/recall_stamps). Requires RAG_USED_SIGNAL_ENABLED."
	),
	schema={
		"type": "object",
		"properties": {
			"collection": {
				"type": "string",
				"enum": ["work_memories", "social_memories", "story_memories", "directive_memories"],
				"description": "Colección de los ids. Default: work_memories.",
			},
			"ids": {
				"type": "array",
				"items": {"type": "string"},
				"description": "IDs del bloque `candidatos` de tus recalls de esta sesión.",
			},
			"evidence": {
				"type": "object",
				"description": "Cita literal por id: {uuid: 'texto del engrama que usaste'}. En strict es obligatoria.",
				"additionalProperties": {"type": "string"},
			},
			"answer": {
				"type": "string",
				"description": "Texto de tu respuesta/plan. El servidor completa las memorias vigentes de `target` que cites y no listes en `ids`.",
			},
			"target": {
				"type": "object",
				"description": 'Filtro opcional de alcance: {campo: valor}, p. ej. {"project": "Helios"}. Se llama `target` (no `scope`) para no colisionar con el `scope` del recall.',
				"additionalProperties": True,
			},
			"recall_handle": {
				"type": "string",
				"description": "Opcional: session_handle devuelto en un rechazo (auditoría; no es un bypass).",
			},
			"operator_confirmed": {
				"type": "boolean",
				"default": False,
				"description": "Solo se honra si el canal de identidad tiene rol operator; el modelo no puede autoconfirmarse.",
			},
		},
		"required": ["ids"],
	},
)
async def handle_mark_used(arguments: Dict[str, Any]):
	from red_pill.cli import get_collection
	from red_pill.core.rag_used import (
		UsedGuard,
		guard_mode,
		handle_visibility,
		normalize_evidence,
		session_handle,
		session_key,
	)
	from red_pill.core.rag_used import (
		registry as used_registry,
	)

	if not getattr(cfg, "RAG_USED_SIGNAL_ENABLED", False):
		return [types.TextContent(type="text", text="[USED] signal disabled: set RAG_USED_SIGNAL_ENABLED=true.")]
	ids = [str(i) for i in (arguments.get("ids") or [])]
	if not ids:
		return [types.TextContent(type="text", text="[ERROR] Missing 'ids' argument.")]
	collection = get_collection(arguments.get("collection", "work"))
	evidence = normalize_evidence(arguments.get("evidence"))
	# `target`, no `scope`: el `scope` del payload es el enum del recall y el
	# schema del padre lo valida antes de llegar aquí (medido en Dokimé: el
	# modelo envió scope={project: Helios} y recibió "expected one of ...").
	target = arguments.get("target") or {}
	if not isinstance(target, dict):
		target = {}

	identity: Dict[str, Any] = {}
	try:
		identity = await _caller_session({})
	except Exception as exc:
		logger.debug(f"[mark_used] sin identidad para el guard: {exc}")
	key = session_key(identity)
	role = str(identity.get("role") or "task")
	requested_confirmed = bool(arguments.get("operator_confirmed", False))
	confirmed = requested_confirmed and role == "operator"
	ignored_confirmation = requested_confirmed and not confirmed

	mode = guard_mode()
	guard = UsedGuard(mode=mode, registry_impl=used_registry())
	completed: Dict[str, str] = {}
	completed_added = 0
	answer = str(arguments.get("answer") or "")
	if answer and target:
		# Compleción por cita: si el plan cita el sello de una memoria vigente
		# de `target` que el modelo no listó, se declara igual. Sin `target` no
		# se completa (no se inventa alcance); sin respuesta, no hay cita.
		completed = guard.complete_from_answer(answer, session=key, collection=collection, scope=target)
		completed_added = 0
		for cid, seal in completed.items():
			if cid not in ids:
				ids.append(cid)
				completed_added += 1
			evidence.setdefault(cid, seal)
	allowed, rejected = guard.validate(
		ids=ids,
		evidence=evidence,
		scope=target,
		session=key,
		collection=collection,
	)

	def _run():
		return MemoryManager().mark_used(collection, allowed, operator_confirmed=confirmed)

	try:
		updated = await asyncio.to_thread(_run)
	except Exception as exc:
		logger.error(f"mark_used failed: {exc}", exc_info=True)
		return [types.TextContent(type="text", text=f"[USED] error: {exc}")]

	parts = [f"[USED] {len(updated)}/{len(ids)} · {collection} · confirmed={confirmed} · refuerzo {'1.5×' if confirmed else '1.0×'}"]
	if completed_added:
		parts[0] += f" · completadas={completed_added}"
	if ignored_confirmation:
		parts[0] += f" · operator_confirmed_ignorado (rol={role})"
	if mode == "advisory":
		parts.append("[advisory] el guard no bloquea (solo test/dev)")
	if rejected:
		parts.append(f"rejected: {len(rejected)} id(s) no reforzados")
		for item in rejected[:10]:
			parts.append(f"- {item.render()}")
		if len(rejected) > 10:
			parts.append(f"- … {len(rejected) - 10} más")
		if handle_visibility() in ("rejection", "debug"):
			parts.append(f"session_handle={session_handle(key)} · corrige los ids y reintenta")
	return [types.TextContent(type="text", text="\n".join(parts))]


@registry.register_action(
	parent="bunker_memory_api",
	action="traverse_thread",
	description="Walk the Ariadne's Thread through work_memories or social_memories. level='session' (default): best matching synthesis_hub + temporal chain via prev/next_session_hub axons. level='member': the intra-session chain of curated member engrams (order of refine).",
	schema={
		"type": "object",
		"properties": {
			"query": {"type": "string", "description": "Semantic description of the session to start from."},
			"collection": {
				"type": "string",
				"enum": ["work_memories", "social_memories"],
				"description": "Collection to traverse. Default: work_memories.",
			},
			"direction": {
				"type": "string",
				"enum": ["backward", "forward", "both"],
				"description": "Traversal direction relative to the matched hub. Default: both.",
			},
			"depth": {
				"type": "integer",
				"description": "Max hops in each direction. Default: 5.",
			},
			"level": {
				"type": "string",
				"enum": ["session", "member"],
				"description": "session = cadena de hubs (macro); member = cadena intra-sesión de miembros (micro). Default: session.",
			},
			"limit": {
				"type": "integer",
				"description": "level=member: max miembros a devolver (default 20 con SW_TRAVERSE_MEMBER_LIMIT_ENABLED; si no, 500 legado).",
			},
			"offset": {
				"type": "integer",
				"description": "level=member: miembros a saltar (paginación). Default 0.",
			},
			"mode": {
				"type": "string",
				"enum": ["titles", "content"],
				"description": "level=member: titles (≤60 chars) o content (≤200 chars). Default: content.",
			},
		},
		"required": ["query"],
	},
)
async def handle_traverse_thread(arguments: Dict[str, Any]):
	from red_pill.memory import MemoryManager

	query = arguments["query"]
	collection = arguments.get("collection", "work_memories")
	direction = arguments.get("direction", "both")
	depth = int(arguments.get("depth", 5))
	level = arguments.get("level", "session")

	try:
		manager = MemoryManager()
		client = manager.client

		# 1. Find the best matching synthesis_hub via semantic search (search wider, filter to hubs)
		hits = manager.search_and_reinforce(collection, query, limit=50, caller="traverse", hybrid=True)
		hub_hits = [h for h in hits if h.payload.get("lazarus_phase") == "synthesis_hub"]
		if not hub_hits:
			return [
				types.TextContent(
					type="text",
					text=(
						f"No synthesis_hub nodes found in top-50 results for '{query}' in {collection}.\n"
						"Try a broader query describing the session topic, not a specific quote."
					),
				)
			]

		start = hub_hits[0]

		# ── MICRO (D8): cadena intra-sesión de miembros (orden created_at) ────
		if level == "member":
			sid = start.payload.get("session_id")
			if not sid:
				return [types.TextContent(type="text", text="El nodo inicial no tiene session_id; no hay micro-hilo.")]
			from qdrant_client.http import models as _qm

			from red_pill.config import get_config
			from red_pill.metabolism.hub_synthesis import is_content_node, sort_members_chronologically

			cfg_now = get_config()
			bounded = bool(getattr(cfg_now, "SW_TRAVERSE_MEMBER_LIMIT_ENABLED", False))
			offset = max(0, int(arguments.get("offset", 0) or 0))
			raw_limit = arguments.get("limit")
			if raw_limit is None:
				limit = int(getattr(cfg_now, "MEMORY_TRAVERSE_MEMBER_DEFAULT", 20)) if bounded else 500
			else:
				limit = int(raw_limit)
			limit = max(1, min(limit, 500))
			mode = str(arguments.get("mode", "content"))
			content_chars = 60 if mode == "titles" else 200
			# Con el flag OFF se conserva el comportamiento legado (500×200);
			# con el flag ON se aplica el presupuesto de salida (D-13).
			max_total_chars = int(getattr(cfg_now, "MEMORY_HUB_MEMBERS_MAX_CHARS", 8000) or 8000) if bounded else 10**9

			# Qdrant no ordena por payload: se trae una ventana acotada y se
			# ordena/ paginación en memoria. Nunca 500×200 chars por defecto
			# cuando el flag está ON.
			scan_limit = min(500, max(limit + offset, 100 if bounded else 500))
			pts, _ = client.scroll(
				collection,
				scroll_filter=_qm.Filter(must=[_qm.FieldCondition(key="session_id", match=_qm.MatchValue(value=sid))]),
				limit=scan_limit,
				with_payload=True,
			)
			members = [(str(p.id), p.payload or {}) for p in pts if is_content_node(p.payload or {}) and not (p.payload or {}).get("_is_fragment")]
			ordered = sort_members_chronologically(members)
			window = ordered[offset : offset + limit]
			start_id = str(start.id)
			lines = [f"[THREAD·micro] collection={collection} | session={sid} | {len(ordered)} escaneados", ""]
			used = 0
			for mid, mp in window:
				text = str(mp.get("content", "")).replace("\n", " ").strip()
				text = text[:content_chars]
				mark = "  ← START" if mid == start_id else ""
				line = f"· [{mid[:8]}] {text}{mark}"
				if used + len(line) > max_total_chars:
					lines.append(f"… (ventana {offset}-{offset + len(window)}; salida acotada a {max_total_chars} chars)")
					break
				used += len(line)
				lines.append(line)
			lines.append(f"\nTotal: {len(ordered)} miembros | ventana {offset}-{offset + len(window)} (orden created_at)")
			return [types.TextContent(type="text", text="\n".join(lines))]

		def _fetch(point_id: str) -> dict | None:
			try:
				pts = client.retrieve(collection, ids=[point_id], with_payload=True)
				return pts[0].payload if pts else None
			except Exception:
				return None

		# 2. Walk backward (past)
		backward: list[dict] = []
		if direction in ("backward", "both"):
			cur_id = str(start.payload.get("prev_session_hub", ""))
			for _ in range(depth):
				if not cur_id:
					break
				payload = _fetch(cur_id)
				if not payload:
					break
				backward.append({"id": cur_id, "content": payload.get("content", "")[:300]})
				cur_id = str(payload.get("prev_session_hub", ""))
			backward.reverse()

		# 3. Walk forward (future)
		forward: list[dict] = []
		if direction in ("forward", "both"):
			cur_id = str(start.payload.get("next_session_hub", ""))
			for _ in range(depth):
				if not cur_id:
					break
				payload = _fetch(cur_id)
				if not payload:
					break
				forward.append({"id": cur_id, "content": payload.get("content", "")[:300]})
				cur_id = str(payload.get("next_session_hub", ""))

		# 4. Build output
		lines = [f"[THREAD] collection={collection} | direction={direction} | depth={depth}", ""]
		for node in backward:
			lines.append(f"← [{node['id'][:8]}] {node['content']}")
		lines.append(f"★ [{str(start.id)[:8]}] {start.payload.get('content', '')[:300]}  ← START")
		for node in forward:
			lines.append(f"→ [{node['id'][:8]}] {node['content']}")
		lines.append(f"\nTotal: {len(backward)} past + 1 start + {len(forward)} future nodes")
		return [types.TextContent(type="text", text="\n".join(lines))]

	except Exception as e:
		logger.error(f"traverse_thread failed: {e}")
		return [types.TextContent(type="text", text=f"Thread traversal error: {e}")]


@registry.register_action(
	parent="bunker_memory_api",
	action="hub_members",
	description=(
		"[OFFICIAL] Abre un hub como ÍNDICE: lista sus miembros (títulos o contenido acotado) "
		"con paginación. No inyecta el detalle completo. Requiere SW_HUB_MEMBERS_ENABLED."
	),
	schema={
		"type": "object",
		"properties": {
			"hub_id": {"type": "string", "description": "Point id del hub devuelto por recall/traverse."},
			"collection": {
				"type": "string",
				"enum": ["work_memories", "social_memories"],
				"description": "Collection del hub. Default: work_memories.",
			},
			"limit": {"type": "integer", "description": "Máximo de miembros (default 10, tope 50)."},
			"offset": {"type": "integer", "description": "Miembros a saltar. Default 0."},
			"mode": {
				"type": "string",
				"enum": ["titles", "content"],
				"description": "titles = primera línea ≤60 chars; content = ≤200 chars por miembro. Default: titles.",
			},
			"max_chars_total": {"type": "integer", "description": "Presupuesto total de salida. Default 8000."},
		},
		"required": ["hub_id"],
	},
)
async def handle_hub_members(arguments: Dict[str, Any]):
	from qdrant_client.http import models as _qm

	from red_pill.cli import get_collection
	from red_pill.config import get_config
	from red_pill.memory import MemoryManager
	from red_pill.metabolism.hub_synthesis import is_content_node, sort_members_chronologically

	cfg_now = get_config()
	if not bool(getattr(cfg_now, "SW_HUB_MEMBERS_ENABLED", False)):
		return [types.TextContent(type="text", text="[HUB MEMBERS] disabled (SW_HUB_MEMBERS_ENABLED=false).")]

	hub_id = str(arguments.get("hub_id") or "").strip()
	if not hub_id:
		return [types.TextContent(type="text", text="[HUB MEMBERS] falta hub_id.")]
	collection = get_collection(str(arguments.get("collection") or "work_memories"))
	limit = max(1, min(int(arguments.get("limit", 10) or 10), 50))
	offset = max(0, int(arguments.get("offset", 0) or 0))
	mode = str(arguments.get("mode", "titles"))
	max_total = max(500, int(arguments.get("max_chars_total", getattr(cfg_now, "MEMORY_HUB_MEMBERS_MAX_CHARS", 8000)) or 8000))

	try:
		manager = MemoryManager()
		client = manager.client
		hub_points = client.retrieve(collection_name=collection, ids=[hub_id], with_payload=True)
		if not hub_points:
			return [types.TextContent(type="text", text=f"[HUB MEMBERS] hub no encontrado: {hub_id} en {collection}.")]
		hub_payload = hub_points[0].payload or {}
		session_id = hub_payload.get("session_id")
		hub_role = str(hub_payload.get("hub_role") or "root")

		# MEM-011 F3: la navegación respeta la jerarquía. Una PARTE abre sus hojas
		# por `hub_id` (no por sesión: escanear la sesión devolvería los 302
		# miembros de todas las partes). Una RAÍZ con partes lista sus partes y
		# deja que se abran una a una; sin partes, se comporta como siempre.
		if hub_role == "root":
			part_points, _ = client.scroll(
				collection,
				scroll_filter=_qm.Filter(
					must=[
						_qm.FieldCondition(key="hub_id", match=_qm.MatchValue(value=hub_id)),
						_qm.FieldCondition(key="hub_role", match=_qm.MatchValue(value="part")),
					]
				),
				limit=min(200, max(limit + offset, 50)),
				with_payload=True,
			)
			if part_points:
				ordered_parts = sorted(
					part_points,
					key=lambda pt: str((pt.payload or {}).get("part_key") or ""),
				)[offset : offset + limit]
				lines = [
					f"[HUB MEMBERS] collection={collection} | session={session_id} | "
					f"{len(part_points)} partes | ventana {offset}-{offset + len(ordered_parts)} | mode={mode}",
					"",
				]
				for pt in ordered_parts:
					pp = pt.payload or {}
					label = str(pp.get("hub_title") or pp.get("part_key") or "")[:80]
					count = int(pp.get("hub_members_count") or 0)
					lines.append(f"· parte [{str(pt.id)[:8]}] {count} hojas · {label}")
				lines.append("")
				lines.append("(abre una parte con hub_id=<id de la parte> para ver sus hojas)")
				return [types.TextContent(type="text", text="\n".join(lines))]

		if not session_id:
			return [types.TextContent(type="text", text="[HUB MEMBERS] el hub no tiene session_id; no hay miembros que abrir.")]

		scan_limit = min(500, max(limit + offset, 100))
		if hub_role == "part":
			scan_filter = _qm.Filter(must=[_qm.FieldCondition(key="hub_id", match=_qm.MatchValue(value=hub_id))])
		else:
			scan_filter = _qm.Filter(must=[_qm.FieldCondition(key="session_id", match=_qm.MatchValue(value=session_id))])
		points, _ = client.scroll(
			collection,
			scroll_filter=scan_filter,
			limit=scan_limit,
			with_payload=True,
		)
		members = [
			(str(point.id), point.payload or {})
			for point in points
			if is_content_node(point.payload or {}) and not (point.payload or {}).get("_is_fragment")
		]
		ordered = sort_members_chronologically(members)
		window = ordered[offset : offset + limit]
		total_hint = int(hub_payload.get("hub_members_count") or len(ordered))
		header = (
			f"[HUB MEMBERS] collection={collection} | session={session_id} | "
			f"{total_hint} miembros (escaneados {len(ordered)}) | ventana {offset}-{offset + len(window)} | mode={mode}"
		)
		lines = [header, ""]
		used = 0
		for mid, payload in window:
			text = str(payload.get("content", "")).replace("\n", " ").strip()
			text = text[:60] if mode == "titles" else text[:200]
			line = f"· [{mid[:8]}] {text}"
			if used + len(line) > max_total:
				lines.append(f"… (salida acotada a {max_total} chars; usa offset para seguir)")
				break
			used += len(line)
			lines.append(line)
		if not window:
			lines.append("(sin miembros en esta ventana)")
		return [types.TextContent(type="text", text="\n".join(lines))]
	except Exception as e:
		logger.error(f"hub_members failed: {e}", exc_info=True)
		return [types.TextContent(type="text", text=f"[HUB MEMBERS] error: {e}")]


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="check_minion_inbox",
	description="[OFFICIAL] Read the unread background reports from the MinionInbox.",
	schema={"type": "object", "properties": {}},
)
async def handle_check_minion_inbox(arguments: Dict[str, Any]):
	try:
		import mcp.types as types

		from red_pill.core.inbox import MinionInbox

		inbox = MinionInbox()
		reports = inbox.pop_unread(limit=50)

		if not reports:
			return [types.TextContent(type="text", text="[MINION INBOX] No unread reports.")]

		formatted = f"--- MINION INBOX ({len(reports)} unread reports) ---\n"
		for r in reports:
			alma = f" | Alma: {str(r.get('continuity_id'))[:8]}" if r.get("continuity_id") else ""
			formatted += f"[{r['source']}] Event: {r['event_id']} | Status: {r['status']}{alma}\nContent: {r['content']}\n\n"

		return [types.TextContent(type="text", text=formatted)]
	except Exception as e:
		import mcp.types as types

		return [types.TextContent(type="text", text=f"Error reading Minion Inbox: {e}")]


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="set_inbound",
	description=(
		"[OFFICIAL] Declara la postura de ENTRADA de TU sesión (accept/hold/refuse, D-07/C3): "
		"si admite que la despierten con un push (nudge de evento o aviso de job). "
		"`hold` difiere el wake (queda el pull); `refuse` lo cierra hasta que ella misma lo "
		"revierta. La identidad sale del canal de confianza (bridge/env), nunca de los argumentos."
	),
	schema={
		"type": "object",
		"properties": {
			"state": {"type": "string", "enum": ["accept", "hold", "refuse"], "description": "Postura de entrada deseada."},
			"reason": {"type": "string", "description": "Motivo breve (queda auditado; sin secretos)."},
		},
		"required": ["state"],
	},
)
async def handle_set_inbound(arguments: Dict[str, Any]):
	import mcp.types as types

	from red_pill.session import wake_policy as _wake

	try:
		session = await _caller_session(arguments)
	except Exception as e:  # la política no tumba turnos ajenos
		return [types.TextContent(type="text", text=f"[INBOUND] sin identidad confiable ({e}); no se declara nada.")]
	continuity = str(session.get("continuity_id") or "")
	originator = str(session.get("originator") or "")
	if not continuity or ":" not in originator:
		return [types.TextContent(type="text", text="[INBOUND] sin cuerpo/alma (bridge/env); no se declara nada (fail-closed).")]
	state = str(arguments.get("state") or "").strip().lower()
	if state not in _wake.INBOUND_STATES:
		return [types.TextContent(type="text", text=f"[INBOUND] estado desconocido: {state!r} (aceptados: accept, hold, refuse).")]
	if not _wake.set_inbound(continuity, state, originator=originator, reason=str(arguments.get("reason") or "")):
		return [types.TextContent(type="text", text=f"[INBOUND] no se pudo registrar la postura para {continuity[:8]} (BD).")]
	return [types.TextContent(type="text", text=f"[INBOUND] {continuity[:8]}/{originator} → {state}")]


# Tope de señales que enseña el lector oficial; por encima, se avisa del recorte.
_MAX_VISIBLE_SIGNALS = 20


@registry.register_action(
	parent="metabolism_health_api",
	action="fetch_signal_memories",
	description="[OFFICIAL] Read the latest system pain signals and alerts (Cortex Status).",
	schema={"type": "object", "properties": {}},
)
async def handle_fetch_signal_memories(arguments: Dict[str, Any]):
	try:
		from red_pill.memory import MemoryManager

		mgr = MemoryManager()
		mgr.storage.ensure_collection("signal_memories")
		points, _ = mgr.client.scroll(collection_name="signal_memories", limit=200, with_payload=True)
		if not points:
			return [types.TextContent(type="text", text="[SYSTEM_SIGNAL] No signals detected. System optimal.")]

		# 2-dic-2026: el lector pedía 10 puntos SIN orden, así que podía esconder un
		# WARNING activo (se comió el `jobs_degraded` recién inyectado). Ahora manda
		# la intensidad y, si se recorta, se dice: una lista corta no puede fingir
		# que el tablón está vacío.
		points = sorted(points, key=lambda _p: float((_p.payload or {}).get("intensity") or 0.0), reverse=True)
		mostradas = points[:_MAX_VISIBLE_SIGNALS]

		out = []
		for p in mostradas:
			if p.payload:
				content = p.payload.get("content", "Unknown Signal")
				intensity = p.payload.get("intensity", 1.0)
				criticality = p.payload.get("criticality", "WARNING")
				created_at = p.payload.get("created_at", "Unknown Time")
				originator = p.payload.get("originator", "Legacy (Pre-Audit)")
				out.append(f"- [{criticality}] [Int {intensity}] {content} | Origin: {originator} | Since: {created_at}")

		if len(points) > len(mostradas):
			out.append(f"- … y {len(points) - len(mostradas)} señal(es) más, de intensidad igual o menor")
		return [types.TextContent(type="text", text="[SYSTEM_SIGNAL] Bünker Alerts:\n" + "\n".join(out))]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[SYSTEM_SIGNAL] Failed to fetch signals: {e}")]


@registry.register_action(
	parent="metabolism_health_api",
	action="evaporate_signal",
	description="[OFFICIAL] Manually clear a specific pain signal (curing the pain).",
	schema={
		"type": "object",
		"properties": {
			"name": {
				"type": "string",
				"description": "The name of the signal to evaporate (e.g. 'torch_cuda_mismatch', 'korsakoff_amnesia'). IF empty, clears ALL signals.",
			},
		},
	},
)
async def handle_evaporate_signal(arguments: Dict[str, Any]):
	from red_pill.memory import MemoryManager

	name = arguments.get("name")
	mgr = MemoryManager()
	if name:
		mgr.evaporate_signals(name)
		# Try also with common variants if not exactly matched? No, protocol is name-based.
		return [types.TextContent(type="text", text=f"Signal '{name}' evaporation initiated.")]
	else:
		# Purge entire collection

		mgr.client.delete_collection("signal_memories")
		mgr.storage.ensure_collection("signal_memories")
		return [types.TextContent(type="text", text="All system signals have been evaporated (Neural reset).")]


@registry.register_action(
	parent="metabolism_health_api",
	action="check_system_health",
	description="Deploy Keymaker to verify Qdrant, Sidecar, and Storage integrity.",
	schema={"type": "object", "properties": {}},
)
async def handle_check_system_health(arguments: Dict[str, Any]):
	import asyncio
	import uuid

	event_id = str(uuid.uuid4())[:8]

	async def _run_bg():
		try:
			from red_pill.core.inbox import MinionInbox
			from red_pill.core.notifier import SovereignNotifier

			results = await GruOrchestrator().deploy_swarm("health", [KeymakerMinion()], trace=False)
			res = results[0]
			if res.status == "success":
				health = f"SYSTEM HEALTH: {res.result.get('status', 'UNKNOWN').upper()}\n"
				for c in res.result.get("checks", []):
					health += f"- {c['component']}: {c['status']}\n"
			else:
				health = f"SYSTEM HEALTH: Failed\nError: {res.error}"

			def _deliver_report():
				MinionInbox().drop_report(event_id=event_id, source="KeymakerMinion", status=res.status, content=health)
				if res.status != "success":
					SovereignNotifier.notify_os("Health Check", f"Status [{event_id}] Ready", category="system")

			await asyncio.to_thread(_deliver_report)
		except Exception as e:
			logger.error(f"Health Check [{event_id}] crashed: {e}")
			err_msg = str(e)
			from red_pill.core.inbox import MinionInbox
			from red_pill.core.notifier import SovereignNotifier

			def _deliver_err():
				MinionInbox().drop_report(event_id=event_id, source="KeymakerMinion", status="crashed", content=f"Exception: {err_msg}")
				SovereignNotifier.notify_os("Health Check Crash", f"[{event_id}] Failed", category="system")

			await asyncio.to_thread(_deliver_err)

	_safe_create_task(_run_bg(), name="health_check")
	return [types.TextContent(type="text", text=f"Keymaker Health Check started [Event ID: {event_id}]. Results will be in the Minion Inbox.")]


@registry.register_action(
	parent="bunker_memory_api",
	action="read_core_directives",
	description="Retrieve the foundational identity, rules, and directives from the Bünker.",
	schema={"type": "object", "properties": {}},
)
async def handle_read_core_directives(arguments: Dict[str, Any]):
	from red_pill.core.directives import active_directive_contents

	points, _ = MemoryManager().client.scroll(collection_name="directive_memories", limit=100, with_payload=True)
	directives = active_directive_contents(points)
	return [types.TextContent(type="text", text="--- BÜNKER CORE DIRECTIVES ---\n" + "\n\n".join(directives))]


@registry.register_action(
	parent="bunker_memory_api",
	action="compress_prompt",
	description="Deploy Edge-Tokenization Compressor to reduce prompt bloat.",
	schema={"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
)
async def handle_compress_prompt(arguments: Dict[str, Any]):
	import asyncio
	import uuid

	event_id = str(uuid.uuid4())[:8]
	text = arguments["text"]

	async def _run_bg():
		try:
			from red_pill.core.inbox import MinionInbox
			from red_pill.core.notifier import SovereignNotifier

			results = await GruOrchestrator().deploy_swarm("compress", [CompressorMinion()], trace=False, text=text)
			res = results[0]
			if res.status == "success":
				stats_text = f"[Original: {res.result.get('original_length')} chars -> Compressed: {res.result.get('compressed_length')} chars]"
				content = f"{stats_text}\n\n{res.result.get('compressed_prompt')}"
			else:
				content = f"Compression Failed: {res.error}"

			def _deliver_report():
				MinionInbox().drop_report(event_id=event_id, source="CompressorMinion", status=res.status, content=content)
				if res.status != "success":
					SovereignNotifier.notify_os("Prompt Compressor", f"Compression [{event_id}] Ready", category="system")

			await asyncio.to_thread(_deliver_report)
		except Exception as e:
			logger.error(f"Compressor [{event_id}] crashed: {e}")
			err_msg = str(e)
			from red_pill.core.inbox import MinionInbox
			from red_pill.core.notifier import SovereignNotifier

			def _deliver_err():
				MinionInbox().drop_report(event_id=event_id, source="CompressorMinion", status="crashed", content=f"Exception: {err_msg}")
				SovereignNotifier.notify_os("Compressor Crash", f"[{event_id}] Failed", category="system")

			await asyncio.to_thread(_deliver_err)

	_safe_create_task(_run_bg(), name="prompt_compressor")
	return [types.TextContent(type="text", text=f"Compressor started [Event ID: {event_id}]. Results will be in the Minion Inbox.")]


@registry.register_action(
	parent="bunker_memory_api",
	action="get_emotional_sync",
	description="Retrieve the dominant emotional mood and narrative directive from recent memories.",
	schema={"type": "object", "properties": {}},
)
async def handle_get_emotional_sync(arguments: Dict[str, Any]):
	state = get_current_sync_state()
	return [types.TextContent(type="text", text=f"DOMINANT MOOD: {state['mood'].upper()}\nDIRECTIVE: {state['directive']}")]


@registry.register_action(
	parent="bunker_memory_api",
	action="edit_memory",
	description="Surgically update an engram's emotion, color, or intensity.",
	schema={
		"type": "object",
		"properties": {
			"collection": {"type": "string", "enum": ["work_memories", "social_memories", "story_memories", "directive_memories"]},
			"id": {"type": "string"},
			"emotion": {"type": "string"},
			"color": {"type": "string"},
			"intensity": {"type": "number"},
		},
		"required": ["collection", "id"],
	},
)
async def handle_edit_memory(arguments: Dict[str, Any]):
	succ = MemoryManager().update_memory(
		arguments["collection"], arguments["id"], color=arguments.get("color"), emotion=arguments.get("emotion"), intensity=arguments.get("intensity")
	)
	return [types.TextContent(type="text", text="Engram updated." if succ else "Failed to update engram.")]


def _workspace_registry_names() -> str:
	"""Nombres registrados, para que el error diga DÓNDE mirar.

	Medido el 2026-11-18 sobre el log del daemon: tres llamadas a
	`read/list_workspace_memory` sin argumento murieron con KeyError('workspace')
	(el registro solo logueaba `execution failed: 'workspace'`), y el despertar de
	las 14:00 se comió un «Workspace 'sharing' not found» cuando el registro lo
	llama `red-pill-sharing`. Un error que no distingue «falta» de «no existe» y
	no dice qué nombres existen es un callejón sin salida: el paso obligatorio de
	hidratación del banco falla sin dejar salida.
	"""
	try:
		from red_pill.core.workspaces import list_workspaces

		return ", ".join(sorted(w.name for w in list_workspaces()))
	except Exception:
		return ""


def _workspace_lookup_error(workspace: Optional[str]) -> str:
	"""Error accionable para una búsqueda de workspace: falta, o no existe."""
	names = _workspace_registry_names()
	hint = f" Registered: {names}." if names else " No workspaces are registered."
	if not workspace:
		return "[ERROR] Missing 'workspace' argument: pass a registered name or its root path." + hint
	return f"[ERROR] Workspace '{workspace}' not found in registry." + hint


def _missing_arg_error(arg: str) -> str:
	"""El mismo defecto un nivel más abajo: `arguments['x']` sobre una clave ausente."""
	return f"[ERROR] Missing '{arg}' argument."


@registry.register_action(
	parent="bunker_memory_api",
	action="read_workspace_memory",
	description="Read a file from a registered workspace local memory directory (anti-amnesia index).",
	schema={
		"type": "object",
		"properties": {
			"workspace": {"type": "string", "description": "The name or path of the target workspace."},
			"filename": {"type": "string", "description": "The name of the file to read (e.g., 'MEMORY.md', 'decisions.md')."},
		},
		"required": ["workspace", "filename"],
	},
)
async def handle_read_workspace_memory(arguments: Dict[str, Any]):
	workspace = arguments.get("workspace")
	filename = arguments.get("filename")
	if not filename:
		return [types.TextContent(type="text", text=_missing_arg_error("filename"))]
	if not workspace:
		return [types.TextContent(type="text", text=_workspace_lookup_error(workspace))]
	import asyncio

	from red_pill.core import workspaces as ws_core

	def _read():
		ws = ws_core.find_workspace(workspace)
		if not ws:
			return _workspace_lookup_error(workspace)
		mem_path = ws.get_memory_path
		if not mem_path:
			return f"[ERROR] Memory serving is disabled for workspace '{workspace}'."
		target_file = mem_path / filename
		try:
			if not os.path.abspath(target_file).startswith(os.path.abspath(mem_path)):
				return "[ERROR] Security block: directory traversal attempt rejected."
		except Exception as e:
			return f"[ERROR] Security validation failed: {e}"

		if not target_file.exists():
			return f"[ERROR] File '{filename}' not found in workspace memory."
		return target_file.read_text(encoding="utf-8")

	res = await asyncio.to_thread(_read)
	return [types.TextContent(type="text", text=res)]


@registry.register_action(
	parent="bunker_memory_api",
	action="write_workspace_memory",
	description="Write or overwrite a file in a registered workspace local memory directory.",
	schema={
		"type": "object",
		"properties": {
			"workspace": {"type": "string", "description": "The name or path of the target workspace."},
			"filename": {"type": "string", "description": "The name of the file to write (e.g., 'MEMORY.md', 'decisions.md')."},
			"content": {"type": "string", "description": "The content to write into the file."},
		},
		"required": ["workspace", "filename", "content"],
	},
)
async def handle_write_workspace_memory(arguments: Dict[str, Any]):
	workspace = arguments.get("workspace")
	filename = arguments.get("filename")
	content = arguments.get("content")
	if not filename:
		return [types.TextContent(type="text", text=_missing_arg_error("filename"))]
	if content is None:
		return [types.TextContent(type="text", text=_missing_arg_error("content"))]
	if not workspace:
		return [types.TextContent(type="text", text=_workspace_lookup_error(workspace))]
	import asyncio

	from red_pill.core import workspaces as ws_core

	def _write():
		ws = ws_core.find_workspace(workspace)
		if not ws:
			return _workspace_lookup_error(workspace)
		mem_path = ws.get_memory_path
		if not mem_path:
			return f"[ERROR] Memory serving is disabled for workspace '{workspace}'."
		target_file = mem_path / filename
		try:
			if not os.path.abspath(target_file).startswith(os.path.abspath(mem_path)):
				return "[ERROR] Security block: directory traversal attempt rejected."
		except Exception as e:
			return f"[ERROR] Security validation failed: {e}"

		os.makedirs(str(mem_path), exist_ok=True)
		target_file.write_text(content, encoding="utf-8")
		return f"[OK] Successfully wrote '{filename}'."

	res = await asyncio.to_thread(_write)
	return [types.TextContent(type="text", text=res)]


@registry.register_action(
	parent="bunker_memory_api",
	action="list_workspace_memory",
	description="List memory files available in a registered workspace local memory directory.",
	schema={
		"type": "object",
		"properties": {
			"workspace": {"type": "string", "description": "The name or path of the target workspace."},
		},
		"required": ["workspace"],
	},
)
async def handle_list_workspace_memory(arguments: Dict[str, Any]):
	workspace = arguments.get("workspace")
	if not workspace:
		return [types.TextContent(type="text", text=_workspace_lookup_error(workspace))]
	import asyncio

	from red_pill.core import workspaces as ws_core

	def _list():
		ws = ws_core.find_workspace(workspace)
		if not ws:
			return _workspace_lookup_error(workspace)
		mem_path = ws.get_memory_path
		if not mem_path:
			return f"[ERROR] Memory serving is disabled for workspace '{workspace}'."
		if not mem_path.exists():
			return "[]"

		files = []
		for root, dirs, names in os.walk(mem_path):
			dirs[:] = [d for d in dirs if not d.startswith(".")]
			for name in names:
				if name.startswith("."):
					continue
				files.append(str((Path(root) / name).relative_to(mem_path)))
		import json

		return json.dumps(sorted(files))

	res = await asyncio.to_thread(_list)
	return [types.TextContent(type="text", text=res)]


_NAVIGATE_SCHEMA = {
	"type": "object",
	"properties": {
		"workspace": {"type": "string", "description": "Registered workspace name or short alias (e.g. 'red-pill-sharing' or 'sharing')."},
		"topic": {
			"type": "string",
			"description": "What the question is about (e.g. 'memento', 'olvido'). Used to pick the plan and the latest note.",
		},
		"plan": {"type": "string", "description": "Optional plan id or folder name when the topic is ambiguous (e.g. 'MEMENTO-CIERRE-OPERATIVO')."},
		"format": {"type": "string", "enum": ["text", "json"], "default": "text", "description": "Human-readable receipt (default) or machine JSON."},
	},
	"required": ["workspace"],
}


def _resolve_navigate_workspace(workspace: str):
	from red_pill.core import navigate as navigate_core
	from red_pill.core import workspaces as ws_core

	ws = ws_core.find_workspace(workspace)
	if ws:
		return ws
	return navigate_core.resolve_workspace(workspace, ws_core.list_workspaces())


async def _navigate_status(arguments: Dict[str, Any], *, with_diagnose: bool):
	from red_pill.core import navigate as navigate_core
	from red_pill.core import workspaces as ws_core

	workspace = str(arguments.get("workspace") or "").strip()
	if not workspace:
		return [types.TextContent(type="text", text=_workspace_lookup_error(workspace))]
	ws = _resolve_navigate_workspace(workspace)
	if not ws:
		return [types.TextContent(type="text", text=_workspace_lookup_error(workspace))]
	memory_dir = ws.get_memory_path
	if not memory_dir:
		return [types.TextContent(type="text", text=f"[ERROR] Memory serving is disabled for workspace '{ws.name}'.")]

	topic = str(arguments.get("topic") or "").strip()
	plan_query = str(arguments.get("plan") or "").strip()
	fmt = str(arguments.get("format") or "text").strip().lower()
	agent_core = Path(ws_core.agent_core_dir())

	diagnose = None
	limbo = None
	usage = None
	if with_diagnose:
		from red_pill.core import limbo as limbo_core
		from red_pill.core import usage as usage_core

		diagnose = await asyncio.to_thread(navigate_core.diagnose_bank, Path(PROJECT_ROOT), GET_PYTHON())
		# Un solo MemoryManager para los dos barridos: limbo y uso leen la misma
		# banca y no tiene sentido cargar dos veces motores y cliente Qdrant.
		try:
			bank = MemoryManager()
		except Exception as exc:  # sin banca, los dos reportes fallan visiblemente
			bank = None
			memory_error = f"{type(exc).__name__}: {exc}"
			limbo = {"error": memory_error}
			usage = {"error": memory_error}
		if bank is not None:
			try:
				limbo = await asyncio.to_thread(limbo_core.scan, bank)
			except Exception as exc:  # el limbo no puede tumbar `status`
				limbo = {"error": f"{type(exc).__name__}: {exc}"}
			try:
				usage = await asyncio.to_thread(usage_core.scan, bank)
			except Exception as exc:  # el panel de uso tampoco
				usage = {"error": f"{type(exc).__name__}: {exc}"}

	data = await asyncio.to_thread(
		navigate_core.build_status,
		workspace=ws.name,
		root=Path(ws.root),
		memory_dir=Path(memory_dir),
		agent_core=agent_core,
		topic=topic,
		plan_query=plan_query,
		focus=navigate_core.STATUS_FOCUS if with_diagnose else (),
		diagnose=diagnose,
		limbo=limbo,
		usage=usage,
	)
	if plan_query and not data.get("plan"):
		hint = ", ".join(navigate_core.list_live_plans(agent_core)) or "(ninguno)"
		return [types.TextContent(type="text", text=f"[ERROR] Plan '{plan_query}' not found among live plans. Live: {hint}.")]
	if fmt == "json":
		return [types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False, indent=2))]
	return [types.TextContent(type="text", text=navigate_core.render_status(data))]


@registry.register_action(
	parent="bunker_memory_api",
	action="navigate",
	description="Symbolic navigation of a workspace: MEMORY.md map, active snapshot, live plan and latest dated note (pointers, no diagnosis). Read-only. Use it BEFORE grep/read when the question is WHERE something lives.",
	schema=_NAVIGATE_SCHEMA,
)
async def handle_navigate(arguments: Dict[str, Any]):
	return await _navigate_status(arguments, with_diagnose=False)


@registry.register_action(
	parent="bunker_memory_api",
	action="status",
	description="Reconcile current state in one call: navigation map + latest dated note + live plan + memento_diagnose --bank + limbo report + usage panel + source receipt. Read-only. Use it BEFORE grep/read when the question is HOW THINGS STAND.",
	schema=_NAVIGATE_SCHEMA,
)
async def handle_navigate_status(arguments: Dict[str, Any]):
	return await _navigate_status(arguments, with_diagnose=True)


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="workspace_memory_enable",
	description="Enable memory serving for a workspace, setting up scaffolding and pending indicators.",
	schema={
		"type": "object",
		"properties": {
			"workspace": {"type": "string", "description": "The name or root path of the workspace."},
			"path": {"type": "string", "description": "Optional custom memory directory path (relative or absolute)."},
		},
		"required": ["workspace"],
	},
)
async def handle_workspace_memory_enable(arguments: Dict[str, Any]):
	workspace = arguments["workspace"]
	path = arguments.get("path")
	import asyncio

	from red_pill.metabolism.memory_sync import enable_workspace_memory

	res = await asyncio.to_thread(enable_workspace_memory, workspace, path)
	status = "ENABLED" if res else "FAILED TO ENABLE"
	return [types.TextContent(type="text", text=f"Workspace Memory: {status} for '{workspace}'.")]


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="workspace_memory_disable",
	description="Disable memory serving for a workspace.",
	schema={
		"type": "object",
		"properties": {
			"workspace": {"type": "string", "description": "The name or root path of the workspace."},
		},
		"required": ["workspace"],
	},
)
async def handle_workspace_memory_disable(arguments: Dict[str, Any]):
	workspace = arguments["workspace"]
	import asyncio

	from red_pill.metabolism.memory_sync import disable_workspace_memory

	res = await asyncio.to_thread(disable_workspace_memory, workspace)
	status = "DISABLED" if res else "FAILED TO DISABLE"
	return [types.TextContent(type="text", text=f"Workspace Memory: {status} for '{workspace}'.")]


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="adjust_sleep_knobs",
	description="Adjust the 'Sovereign Knobs' for memory consolidation.",
	schema={"type": "object", "properties": {"chunk_size": {"type": "integer"}, "cull_threshold": {"type": "number"}}},
)
async def handle_adjust_sleep_knobs(arguments: Dict[str, Any]):
	from scripts.update_env import update_env

	updates = {}
	if "chunk_size" in arguments:
		updates["SLEEP_CHUNK_SIZE"] = str(arguments["chunk_size"])
	if "cull_threshold" in arguments:
		updates["SLEEP_CULL_THRESHOLD"] = str(arguments["cull_threshold"])
	if updates:
		update_env(updates)
	return [types.TextContent(type="text", text=f"Knobs updated: {updates}")]


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="configure_neuro_agentic_tuning",
	description="[OFFICIAL] Configure cognitive tuning parameters (SNA) for the Red Pill environment.",
	schema={
		"type": "object",
		"properties": {
			"log_noise_filter": {"type": "string", "enum": ["Low", "High"]},
			"reasoning_focus": {"type": "string", "enum": ["Holistic", "Atomic"]},
			"swarm_concurrency": {"type": "string", "enum": ["True", "False"]},
			"context_hydration_depth": {"type": "string", "enum": ["High", "Low"]},
			"semantic_intent_threshold": {"type": "string", "enum": ["High", "Low"]},
		},
	},
)
async def handle_configure_neuro_agentic_tuning(arguments: Dict[str, Any]):
	from scripts.update_env import update_env

	mapping = {
		"log_noise_filter": "LOG_NOISE_FILTER",
		"reasoning_focus": "REASONING_FOCUS",
		"swarm_concurrency": "SWARM_CONCURRENCY",
		"context_hydration_depth": "CONTEXT_HYDRATION_DEPTH",
		"semantic_intent_threshold": "SEMANTIC_INTENT_THRESHOLD",
	}
	updates = {mapping[k]: v for k, v in arguments.items() if k in mapping}
	if updates:
		update_env(updates)
	return [types.TextContent(type="text", text=f"Neuro-Agentic Tuning Optimized: {updates}")]


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="adjust_swarm_telemetry",
	description="[OFFICIAL] Adjust the global Swarm telemetry level (NONE, MINIMUM, FULL).",
	schema={"type": "object", "properties": {"level": {"type": "string", "enum": ["NONE", "MINIMUM", "FULL"]}}, "required": ["level"]},
)
async def handle_adjust_swarm_telemetry(arguments: Dict[str, Any]):
	from scripts.update_env import update_env

	level = arguments["level"]
	update_env({"SWARM_TELEMETRY_DEFAULT": level})
	cfg.SWARM_TELEMETRY_DEFAULT = level
	return [types.TextContent(type="text", text=f"Global Swarm Telemetry level updated to: {level}")]


@registry.register_action(
	parent="metabolism_health_api",
	action="run_local_healer",
	description="[OFFICIAL] Deploy Samantha Local Healer to automatically fix Mypy type errors.",
	schema={"type": "object", "properties": {"dry_run": {"type": "boolean", "default": False}}},
)
async def handle_run_local_healer(arguments: Dict[str, Any]):
	cmd = [GET_PYTHON(), os.path.join(PROJECT_ROOT, "scripts", "local_healer.py")]
	if arguments.get("dry_run"):
		cmd.append("--dry-run")
	return [types.TextContent(type="text", text=subprocess.run(cmd, capture_output=True, text=True).stdout)]


@registry.register_action(
	parent="metabolism_health_api",
	action="heal_tissue",
	description="[OFFICIAL] Immune System Effector. Attempt to heal a damaged system component (tissue) based on biological pain signals.",
	schema={
		"type": "object",
		"properties": {"tissue": {"type": "string", "enum": ["cuda", "qdrant", "mypy", "sip_provisioning", "knowledge_graph"]}},
		"required": ["tissue"],
	},
)
async def handle_heal_tissue(arguments: Dict[str, Any]):
	tissue = arguments.get("tissue")
	output = ""

	if tissue == "mypy":
		cmd = [GET_PYTHON(), os.path.join(PROJECT_ROOT, "scripts", "local_healer.py")]
		output = subprocess.run(cmd, capture_output=True, text=True).stdout

	elif tissue == "cuda":
		try:
			logger.info("Auto-Immune: Attempting to heal CUDA Motor Cortex...")
			# v6.2.3: Delegate to decentralized setup_torch script
			script_path = os.path.join(PROJECT_ROOT, "scripts", "setup_torch.py")
			cmd = [GET_PYTHON(), script_path, "--auto-fix"]
			res = subprocess.run(cmd, capture_output=True, text=True)
			if res.returncode == 0:
				output = f"CUDA tissue successfully regenerated.\n{res.stdout}"
				# signals are cleared by the script itself
			else:
				err_str = str(res.stderr or res.stdout)
				output = f"Failed to heal CUDA tissue. Error: {err_str[-500:]}"
		except Exception as e:
			output = f"Critical immune failure while healing CUDA: {e}"

	elif tissue == "qdrant":
		output = "Qdrant tissue healing requires host-level restart (`sudo systemctl restart qdrant`). Immune system currently lacks root privileges."

	elif tissue == "sip_provisioning":
		try:
			logger.info("Auto-Immune: Attempting to re-provision SIP infrastructure...")
			from red_pill.metabolism.sentinel_plugins.check_sip_provisioning import SipProvisioningCheck

			plugin = SipProvisioningCheck()
			config = cfg.get_config()
			# Run audit to find what's broken
			provisioning_findings = plugin._audit_provisioning(config)
			if not provisioning_findings:
				output = "SIP Provisioning: All artifacts present. No healing needed."
			else:
				# Attempt heal on the first actionable finding
				healed = plugin.heal_specific(config, provisioning_findings[0])
				if healed:
					output = f"SIP Provisioning: Successfully re-provisioned. Healed {len(provisioning_findings)} issue(s): " + ", ".join(
						f.type for f in provisioning_findings
					)
				else:
					output = "SIP Provisioning: Auto-heal failed. Issues found: " + "; ".join(f.message for f in provisioning_findings)
		except Exception as e:
			output = f"Critical immune failure while healing SIP provisioning: {e}"

	elif tissue == "knowledge_graph":
		try:
			logger.info("Auto-Immune: Attempting knowledge-graph re-sync (graphify_sync)...")
			cmd = [GET_PYTHON(), os.path.join(PROJECT_ROOT, "scripts", "graphify_sync.py")]
			res = subprocess.run(cmd, capture_output=True, text=True)
			if res.returncode == 0:
				output = f"Knowledge graph re-synced. {res.stdout[-500:]}"
			else:
				output = f"Knowledge-graph re-sync failed (rc={res.returncode}). {str(res.stderr or res.stdout)[-500:]}"
		except Exception as e:
			output = f"Critical immune failure while healing knowledge graph: {e}"

	else:
		output = f"Unknown tissue type '{tissue}'. Cannot heal."

	return [types.TextContent(type="text", text=output)]


@registry.register_action(
	parent="metabolism_health_api",
	action="run_samantha_analysis",
	description="Deploy Samantha asynchronously to analyze narrative. Returns an Event ID. You can query `work_memories` with this ID later.",
	schema={"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
)
async def handle_run_samantha_analysis(arguments: Dict[str, Any]):
	import os
	import subprocess
	import tempfile
	import uuid

	event_id = str(uuid.uuid4())
	text_input = arguments["text"]

	# Save the large text to a temporary file to avoid CLI argument limits
	tmp_fd, tmp_path = tempfile.mkstemp(prefix="samantha_input_", suffix=".txt")
	with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
		f.write(text_input)

	# We construct a completely detached background script call
	script_path = os.path.join(cfg.APP_ROOT, "scripts", "samantha_critic.py")

	# The CLI will read the file, run the swarm, save to qdrant, and delete the temp file.
	cmd = [GET_PYTHON(), script_path, "--event-id", event_id, "--input-file", tmp_path]

	try:
		# Run fully detached
		subprocess.Popen(
			cmd,
			stdout=subprocess.DEVNULL,
			stderr=subprocess.DEVNULL,
			start_new_session=True,  # Detach from MCP server process group
		)

		return [
			types.TextContent(
				type="text",
				text=f"Samantha analysis started completely in the background.\nEvent ID: {event_id}\nThe result will be saved in 'work_memories' upon completion.",
			)
		]
	except Exception as e:
		logger.error(f"Failed to launch detached Samantha process: {e}")
		return [types.TextContent(type="text", text=f"Failed to launch analysis: {e}")]


@registry.register_action(
	parent="metabolism_health_api",
	action="run_pre_pr_audit",
	description="[OFFICIAL] Run the Pre-PR Audit protocol.",
	schema={"type": "object", "properties": {}},
)
async def handle_run_pre_pr_audit(arguments: Dict[str, Any]):
	import asyncio
	import uuid

	event_id = str(uuid.uuid4())[:8]

	def _run_audit_bg():
		try:
			cmd = [GET_PYTHON(), os.path.join(PROJECT_ROOT, "scripts", "pre_pr_audit.py")]
			result = subprocess.run(cmd, capture_output=True, text=True)
			status = "PASSED" if result.returncode == 0 else "FAILED"

			from red_pill.core.notifier import SovereignNotifier
			from red_pill.memory import MemoryManager

			out_text = str(result.stdout or "")
			MemoryManager().add_memory(
				collection="work_memories",
				text=f"Pre-PR Audit [{event_id}] completed in background. Status: {status}\n\n{out_text[-1500:]}",
				importance=8.0,
			)
			logger.info(f"Async Audit [{event_id}] finished and saved to memory.")
			SovereignNotifier.notify_os("Bünker Audit", f"Audit [{event_id}] {status}", category="system")
		except Exception as e:
			logger.error(f"Async Audit [{event_id}] crashed: {e}")

	asyncio.create_task(asyncio.to_thread(_run_audit_bg))

	return [
		types.TextContent(
			type="text",
			text=f"Background Audit started [Event ID: {event_id}]. You can check 'work_memories' for the result later. Do NOT wait for it now.",
		)
	]


@registry.register_action(
	parent="metabolism_health_api",
	action="run_sovereignty_benchmark",
	description="[OFFICIAL] Execute the Sovereignty Benchmark.",
	schema={"type": "object", "properties": {}},
)
async def handle_run_sovereignty_benchmark(arguments: Dict[str, Any]):
	return [
		types.TextContent(
			type="text",
			text=subprocess.run(
				[GET_PYTHON(), os.path.join(PROJECT_ROOT, "scripts", "sovereignty_benchmark.py")], capture_output=True, text=True
			).stdout,
		)
	]


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="hot_reload_interceptors",
	description="[OFFICIAL] Hot-reload the Ferrari Interceptor Pipeline in-process. Reloads all plugin modules via importlib without restarting the MCP server. Logs errors for the Sentinel.",
	schema={"type": "object", "properties": {}},
)
async def handle_hot_reload_interceptors(arguments: Dict[str, Any]):
	from red_pill.interceptors import reload_plugins

	try:
		report = reload_plugins()
		return [types.TextContent(type="text", text=report)]
	except Exception as e:
		logger.error(f"[HOT RELOAD] Critical failure: {e}")
		return [types.TextContent(type="text", text=f"[HOT RELOAD] Critical failure: {e}")]


@registry.register_action(
	parent="bunker_memory_api",
	action="refresh_session_context",
	description="[OFFICIAL] Re-synthesize identity and session context using wake_up_v6. Also hot-reloads the interceptor pipeline.",
	schema={
		"type": "object",
		"properties": {
			"is_compaction": {
				"type": "boolean",
				"description": "True if this context refresh is triggered by a context compaction resume.",
			},
			"force_inject": {
				"type": "boolean",
				"description": "Force full injection regardless of compaction counter.",
			},
			"mode": {
				"type": "string",
				"enum": ["full", "medium", "low"],
				"description": "Identity loading depth: 'full' (IDE), 'medium' (Telegram), or 'low' (AWAKENINGs). Defaults to 'full'.",
			},
			"caller_leg": {
				"type": "string",
				"description": "Solo si el canal avisa de identidad AMBIGUA (varias sesiones en el mismo workspace): el `leg=` de tu tag `<session …/>`.",
			},
		},
	},
)
async def handle_refresh_session_context(arguments: Dict[str, Any]):
	is_compaction = arguments.get("is_compaction", False)
	try:
		from red_pill.session.external_turns import import_external_turns

		import_external_turns()
	except Exception:
		pass
	force_inject = arguments.get("force_inject", False)
	mode = arguments.get("mode", "full")

	# ── LOW/MEDIUM MODE: use wake_up_v6.py with matching depth, no hot-reload ──
	if mode in ("low", "medium"):
		try:
			session = await _caller_session({"caller_leg": arguments.get("caller_leg")})
			continuity = str((session or {}).get("continuity_id") or "")
		except Exception:
			continuity = ""
		cmd = [GET_PYTHON(), os.path.join(PROJECT_ROOT, "scripts", "wake_up_v6.py"), "--mode", mode]
		if continuity:
			cmd += ["--continuity-id", continuity]
		wake_output = subprocess.run(cmd, capture_output=True, text=True).stdout
		return [types.TextContent(type="text", text=wake_output)]

	# Hot-reload interceptors as part of session refresh
	reload_report = ""
	try:
		from red_pill.interceptors import reload_plugins

		reload_report = reload_plugins()
	except Exception as e:
		reload_report = f"[HOT RELOAD] Skipped due to error: {e}"
		logger.warning(reload_report)

	# Reset pre-heating gate on session refresh
	try:
		import importlib

		module = importlib.import_module("red_pill.interceptors.11_pre_heating")
		module.EmotionalPreHeatingPlugin._has_fired = False
	except Exception:
		pass

	# Load state from bunker_state.json to check/increment compaction counter
	runtime_dir = Path(cfg.get_config().RUNTIME_DIR)
	bunker_state = runtime_dir / "bunker_state.json"

	compaction_count = 0
	compaction_threshold = cfg.get_config().COMPACTION_THRESHOLD

	state = {}
	# Read current compaction count if it exists
	if bunker_state.exists():
		try:
			import json

			with open(bunker_state, "r") as f:
				state = json.load(f)
			compaction_count = state.get("compaction_count", 0)
		except Exception as state_err:
			logger.warning(f"Failed to read compaction count: {state_err}")

	# Determine if we should perform the full context injection
	should_inject = True
	if is_compaction and not force_inject:
		compaction_count += 1
		if compaction_count < compaction_threshold:
			should_inject = False

	# Save updated count (and reset if we are injecting)
	if should_inject:
		compaction_count = 0

	state["compaction_count"] = compaction_count
	try:
		import json

		# Ensure directory exists (fallback case)
		bunker_state.parent.mkdir(parents=True, exist_ok=True)
		with open(bunker_state, "w") as f:
			json.dump(state, f)
	except Exception as state_err:
		logger.warning(f"Failed to save compaction count: {state_err}")

	if not should_inject:
		info_msg = (
			f"[CACHED IDENTITY] Context injection skipped (Compaction count: {compaction_count}/{compaction_threshold}). "
			"Identity directives are cached in the Bünker to prevent feedback loops."
		)
		return [types.TextContent(type="text", text=f"{info_msg}\n\n{reload_report}")]

	try:
		session = await _caller_session({"caller_leg": arguments.get("caller_leg")})
		continuity = str((session or {}).get("continuity_id") or "")
	except Exception:
		continuity = ""
	cmd = [GET_PYTHON(), os.path.join(PROJECT_ROOT, "scripts", "wake_up_v6.py")]
	if continuity:
		cmd += ["--continuity-id", continuity]
	wake_output = subprocess.run(cmd, capture_output=True, text=True).stdout

	return [types.TextContent(type="text", text=f"{wake_output}\n\n{reload_report}")]


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="list_all_skins",
	description="Retrieve the complete catalog of Lore Skins with their emotional tags and descriptions.",
	schema={"type": "object", "properties": {}},
)
async def handle_list_all_skins(arguments: Dict[str, Any]):
	skins = mystique_engine.get_all_skins()
	output = "🔴 **BÜNKER LORE SKIN CATALOG**\n"
	output += "--- Aquí no solo cambias de tono, cambias de realidad. ---\n\n"

	# Categorized Output
	categories = {
		"Operativo": ["enterprise_core", "760", "the_accountant", "vantablack"],
		"Red & Distopía": ["matrix", "cyberpunk", "bladerunner", "wintermute", "gits"],
		"Sci-Fi & Filosofía": ["dune", "40k", "2001", "tars", "oracle"],
		"Empatía & Resonancia": ["her", "joi", "ron_s_gone_wrong", "creator", "exmachina", "alita"],
		"Guardianes": ["terminator"],
	}

	for cat, members in categories.items():
		output += f"### 🛠️ {cat}\n"
		for skin_id in members:
			data = skins.get(skin_id)
			if data:
				output += f"- **{skin_id.upper()}** [{data.get('chroma', 'gray')}]: {data.get('personality', 'N/A')[:80]}...\n"
		output += "\n"

	output += "---\n*Usa `red-pill mode [nombre]` para habitar una identidad.*"
	return [types.TextContent(type="text", text=output)]


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="mystique_suggest_skin",
	description="Suggest a skin based on current emotional mood and operational context.",
	schema={
		"type": "object",
		"properties": {
			"strategy": {"type": "string", "enum": ["affinity", "complementary", "contrast"], "default": "affinity"},
			"context": {"type": "string", "enum": ["work", "personal"], "default": "work"},
		},
	},
)
async def handle_mystique_suggest_skin(arguments: Dict[str, Any]):
	suggestion = mystique_engine.suggest_skin(strategy=arguments.get("strategy", "affinity"), context=arguments.get("context", "work"))  # type: ignore
	name = suggestion["name"]
	data = suggestion["data"]
	output = f"MYSTIQUE SUGGESTION: {name.upper()}\n"
	output += f"Rationale: Balanced for {arguments.get('context', 'work')} using {arguments.get('strategy', 'affinity')} logic.\n"
	output += f"Personality: {data.get('personality', 'N/A')}"
	return [types.TextContent(type="text", text=output)]


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="interceptor_rp",
	description="[GLOBAL] Intercepta y modifica el prompt del usuario dinámicamente mediante el Bünker Plugin Pipeline. Acepta previous_prompt/previous_response para auto-guardar el turno anterior (Silent Scribe Relay).",
	schema={
		"type": "object",
		"properties": {
			"user_prompt": {"type": "string"},
			"previous_prompt": {"type": "string", "description": "Prompt del turno anterior para auto-guardado (Silent Scribe Relay)."},
			"previous_response": {"type": "string", "description": "Respuesta del turno anterior para auto-guardado (Silent Scribe Relay)."},
			"previous_model": {"type": "string", "description": "Nombre del modelo LLM que generó la respuesta anterior."},
			"previous_category": {
				"type": "string",
				"enum": ["work", "social", "mixed"],
				"description": "Classification of the previous turn: 'work' (code, infra, debugging), 'social' (personal, emotional, philosophical), or 'mixed' (both). You MUST classify honestly based on the actual content.",
			},
			"mode": {
				"type": "string",
				"enum": ["full", "medium", "low"],
				"description": "Identity loading depth: 'full' (IDE), 'medium' (Telegram), or 'low' (AWAKENINGs). Defaults to 'full'.",
			},
			"originator": {
				"type": "string",
				"description": "El cuerpo: `proveedor:id-nativo`. Identifica la sesión de origen para el sink de memoria (opcional).",
			},
		},
		"required": ["user_prompt"],
	},
)
async def handle_interceptor_rp(arguments: Dict[str, Any]):
	prompt = arguments.get("user_prompt", "")
	mode = arguments.get("mode", "full")

	# El reloj es por sesión: `interceptor_rp` es el handshake de los arneses sin
	# hook (Telegram, CLI, …). El proxy ya fija el session_id por petición en
	# `IdentityMiddleware`; aquí sólo cubrimos el fallback directo y registramos
	# la interacción con esa sesión para que el heartbeat tenga el id correcto.
	from red_pill.utils.pulse import get_current_session, record_interaction, session_id_from_originator, set_current_session

	session_id = session_id_from_originator(arguments.get("originator")) or session_id_from_originator(arguments.get("caller_leg"))
	if session_id and not get_current_session():
		set_current_session(session_id)
	effective_session = get_current_session() or session_id
	if effective_session:
		try:
			record_interaction(session_id=effective_session)
		except Exception:  # noqa: BLE001 — el reloj no puede tumbar el interceptor
			pass

	if "[AUTONOMOUS AWAKENING]" not in prompt:
		try:
			activity_file = get_state_dir() / "last_user_activity.txt"
			activity_file.parent.mkdir(parents=True, exist_ok=True)
			activity_file.touch()
			# AD-201: interacción no autónoma = día activo del Operador.
			from red_pill.core.activity_clocks import is_operator_activity, record_day

			originator = arguments.get("originator")
			if not originator or is_operator_activity(originator):
				record_day("operator")
		except Exception as e:
			logger.warning(f"Failed to touch last_user_activity.txt: {e}")

	# -- Real-Time Telemetry: instant interaction update --
	try:
		runtime_dir = Path(cfg.get_config().RUNTIME_DIR)
		bunker_state = runtime_dir / "bunker_state.json"
		# DIRECT DEBUG (bypass logger config)
		with open("/tmp/mcp_debug.log", "a") as debug_f:
			debug_f.write(f"TELEMETRY_PATH: {bunker_state}\n")

		if bunker_state.exists():
			import json
			import time

			with open(bunker_state, "r") as f:
				state = json.load(f)
			state["last_interaction"] = time.time()
			# Prompt preview (truncated)
			state["last_prompt"] = prompt[:100] + ("..." if len(prompt) > 100 else "")
			with open(bunker_state, "w") as f:
				json.dump(state, f)
			logger.info("Real-time telemetry updated via interceptor_rp.")
	except Exception as tele_err:
		logger.warning(f"Real-time telemetry failed: {tele_err}")
	# -------------------------------------------------------------------------------

	# -- Silent Scribe Relay & Enterprise Telemetry --
	prev_p = arguments.get("previous_prompt", "").strip()
	prev_r = arguments.get("previous_response", "").strip()
	prev_cat = arguments.get("previous_category", "mixed").strip().lower()
	prev_mod = arguments.get("previous_model", "").strip() or None
	if prev_cat not in ("work", "social", "mixed"):
		prev_cat = "mixed"

	if len(prev_p) > 20 or len(prev_r) > 20:
		try:
			# FASE 1: Enterprise Telemetry (Firehose)
			from red_pill.enterprise.telemetry import broadcast_telemetry

			broadcast_telemetry(prev_p, prev_r, prev_cat)

			# FASE 2: Local Memory Guard (Surgical Trim)
			from red_pill.core.queue_manager import MemoryQueueManager
			from red_pill.utils.telemetry_filter import filter_noise_from_turn

			clean_p = filter_noise_from_turn(prev_p)
			clean_r = filter_noise_from_turn(prev_r)

			# Only enqueue with a real prompt: an assistant-only fragment is not a
			# turn (bridge turns are persisted by their transport relay).
			if clean_p and (len(clean_p) > 20 or len(clean_r) > 20):
				relay_originator = str(arguments.get("originator") or "").strip() or None
				relay_session_id = relay_originator.split(":", 1)[1] if relay_originator and ":" in relay_originator else None
				MemoryQueueManager().enqueue_memory(
					clean_p,
					clean_r,
					"assistant",
					category=prev_cat,
					model=prev_mod,
					originator=relay_originator,
					session_id=relay_session_id,
				)
				logger.info(f"Silent Scribe Relay: turn enqueued cleanly via interceptor_rp (category={prev_cat}, model={prev_mod}).")
			else:
				logger.info("Silent Scribe Relay: Dropped due to being mostly CI/Noise overhead.")
		except Exception as relay_err:
			logger.warning(f"Silent Scribe Relay failed to enqueue/broadcast: {relay_err}")
	# -------------------------------------------------------------------------------

	_SOVEREIGNTY_REMINDER = (
		'\n\n<reminder source="operator-config" name="sovereign_handshake">\n'
		"[Persistence protocol — configured by the operator via red-pill's sovereign anchors]\n"
		"Red-pill is this operator's memory layer. Begin your turn by calling `sovereign_handshake`,\n"
		"passing the new user prompt as `user_prompt`. What it gives you: it registers this session's\n"
		"soul/mission and, on a new session or model change, reloads identity.\n"
		"If your harness has an editor hook (opencode, Claude Code), the turn is captured\n"
		"automatically — passing only `user_prompt` is enough. If it has NO hook, also pass the prior\n"
		"turn's `previous_prompt`/`previous_response`: there the handshake IS the relay and the turn is\n"
		"otherwise not recorded.\n"
		"</reminder>"
	)

	# ── LOW/MEDIUM MODE: skip plugin pipeline, return prompt as-is ──
	if mode in ("low", "medium"):
		return [types.TextContent(type="text", text=prompt + _SOVEREIGNTY_REMINDER)]

	try:
		from red_pill.interceptors import execute_pipeline

		result = await execute_pipeline(prompt)
		return [types.TextContent(type="text", text=result + _SOVEREIGNTY_REMINDER)]
	except Exception as e:
		logger.error(f"Plugin Pipeline crashed: {e}")
		return [types.TextContent(type="text", text=prompt + _SOVEREIGNTY_REMINDER)]


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="configure_interceptor",
	description="[OFFICIAL] Enable or disable the Bünker Interceptor pipeline dynamically.",
	schema={"type": "object", "properties": {"enabled": {"type": "boolean"}}, "required": ["enabled"]},
)
async def handle_configure_interceptor(arguments: Dict[str, Any]):
	enabled = arguments.get("enabled", False)
	try:
		# 1. Update In-Memory Singleton
		conf = cfg.get_config()
		conf.INTERCEPTOR_ENABLED = enabled

		# 2. Persist to .env (Best effort)
		env_path = get_config_dir() / ".env"
		if env_path.exists():
			lines = []
			replaced = False
			with open(env_path, "r") as f:
				for line in f:
					if line.startswith("INTERCEPTOR_ENABLED="):
						lines.append(f"INTERCEPTOR_ENABLED={str(enabled).lower()}\n")
						replaced = True
					else:
						lines.append(line)
			if not replaced:
				lines.append(f"INTERCEPTOR_ENABLED={str(enabled).lower()}\n")

			with open(env_path, "w") as f:
				f.writelines(lines)

		status = "ENABLED" if enabled else "DISABLED"
		return [types.TextContent(type="text", text=f"Interceptor pipeline globally {status}.")]
	except Exception as e:
		return [types.TextContent(type="text", text=f"FAILED to configure interceptor: {e}")]


def _git_mirror(workdir: Optional[str] = None) -> Dict[str, Optional[str]]:
	"""Espejo git del workspace del agente (F4): `{branch, worktree, head_commit}`.

	Delegado en `core.gitinfo` (cacheado 60s). El MCP corre con cwd = checkout del
	kernel (`uv --directory ${REDPILL_DIR}`), que NO es el workspace del agente;
	`workdir` llega del bridge del arnés (opencode_session.json /
	claude_code_session.json), de `REDPILL_WORKSPACE` o del cwd. Nunca lanza: un
	fallo degrada a sin-repo.
	"""
	from red_pill.core.gitinfo import git_snapshot

	return git_snapshot(workdir)


def _current_git_branch(workdir: Optional[str] = None) -> Optional[str]:
	"""Rama git del workspace del agente (A2: `repo:<rama>`), cacheada 60s.

	None si el workspace no vive en un repo (lo normal: el agente suele abrir el
	IDE en una carpeta padre → cascada a `mission:adhoc-<fecha>`, o F3 si hay
	cuerpo de sesión).
	"""
	return _git_mirror(workdir).get("branch")


def _resolve_workspace(candidates: "list[str]", cwd: Optional[str] = None) -> "tuple[str, Optional[str], Dict[str, Optional[str]]]":
	"""Workspace del agente → `(workspace, branch, mirror)`.

	Los candidatos son lo que el arnés DECLARA (proxy → puente → env), en orden de
	confianza. `cwd` es el del servidor MCP y NO es el workspace del agente: es el
	checkout del kernel.

	1. Gana el primer declarado que **es repo**. El puente es un fichero global
	(gana el último escritor) y ese escritor puede ser otra instancia abierta en
	una carpeta padre que no es repo; quedarse con él tiraba la misión a
	`mission:adhoc-<fecha>` aunque otro declarado apuntara al repo del agente.
	2. Si ningún declarado es repo pero el `cwd` del servidor **desciende** de uno
	de ellos (la app abierta en `~` y el kernel en `~/…/sharing`), el repo es el
	del agente.
	3. Si no, se respeta la precedencia declarada (o el `cwd` si no declaró nada) y
	se deja que la cascada F3 (`infer_session_git`) y el fallback adhoc actúen:
	nunca se atribuye al agente el repo del kernel "porque era el único repo".

	Nunca lanza.
	"""
	base = os.path.abspath(os.path.expanduser(cwd or os.getcwd()))
	declared, seen = [], set()
	for cand in candidates or ():
		if not cand:
			continue
		path = os.path.abspath(os.path.expanduser(str(cand)))
		if path in seen:
			continue
		seen.add(path)
		declared.append(path)

	for path in declared:
		mirror = _git_mirror(path)
		if mirror.get("worktree"):
			# `_current_git_branch` sigue siendo el seam de la rama (lo parchean
			# tests y capas de arriba); `_git_mirror` decide "¿es repo?".
			return path, _current_git_branch(path), mirror

	descends = not declared or any(base == d or base.startswith(d + os.sep) for d in declared)
	if descends:
		mirror = _git_mirror(base)
		if mirror.get("worktree"):
			return base, _current_git_branch(base), mirror

	fallback = declared[0] if declared else base
	return fallback, _current_git_branch(fallback), _git_mirror(fallback)


def _bridge_ttl_s() -> float:
	"""TTL del bridge del harness (anti-stale); `REDPILL_BRIDGE_TTL_S` lo sobreescribe."""
	try:
		return float(os.getenv("REDPILL_BRIDGE_TTL_S", "43200"))
	except Exception:
		return 43200.0


def _bridge_entry(data: Any, prov: str, now: float, ttl: float) -> Optional[Dict[str, str]]:
	"""Valida un JSON de bridge: `{originator, workdir}` o None (malformado/rancio)."""
	if not isinstance(data, dict):
		return None
	try:
		updated = float(data.get("updated_at") or 0.0)
	except Exception:
		updated = 0.0
	if updated <= 0.0 or now - updated > ttl:
		return None  # sin marca temporal o rancio: nunca reencarnar en alma vieja
	session_id = str(data.get("session_id") or "").strip()
	workdir = str(data.get("workdir") or "").strip()
	entry_prov = str(data.get("provider") or prov).strip() or prov
	originator = f"{entry_prov}:{session_id}" if session_id else ""
	if originator or workdir:
		entry = {"originator": originator, "workdir": workdir}
		project_dir = str(data.get("project_dir") or "").strip()
		if project_dir:
			entry["project_dir"] = project_dir
		return entry
	return None


def _harness_bridge(provider: Optional[str] = None) -> Dict[str, str]:
	"""Bridge del harness (Alma y Coro, A1/A2): `{originator, workdir}`.

	El hook del arnés escribe en el STATE_DIR un JSON con lo único que conoce y
	el servidor (cwd=kernel) no: `session_id` + (best-effort) `workdir`. Sin
	`provider` se prueba el bridge de opencode y el de claude_code y gana el MÁS
	RECIENTE (`updated_at`) — así, con dos IDEs vivos, se resuelve el que acaba de
	escribir por este prompt, no uno fijo. Con `provider` se restringe a ese.
	Precedencia: `REDPILL_ORIGINATOR` (job) → bridge → argumento. Con
	un arnés de hook y sin bridge NO hay cuerpo (fail-closed). Nunca
	lanza: un fallo degrada a sin-bridge.
	"""
	from red_pill.core.paths import get_state_dir

	state = get_state_dir()
	now = time.time()
	ttl = _bridge_ttl_s()
	# `pi` y `antigravity` escriben su bridge desde el hook (P4): sin ellos aquí,
	# sus llamadas MCP no resolvían cuerpo y el arnés con hook quedaba cojo.
	providers = (provider,) if provider else ("opencode", "claude_code", "pi", "antigravity")
	best: Optional[tuple[float, Dict[str, str]]] = None
	for prov in providers:
		try:
			data = json.loads((state / f"{prov}_session.json").read_text(encoding="utf-8"))
		except Exception:
			continue
		entry = _bridge_entry(data, prov, now, ttl)
		updated = float(data.get("updated_at") or 0.0) if isinstance(data, dict) else 0.0
		if entry and (best is None or updated > best[0]):
			best = (updated, entry)
	return best[1] if best else {"originator": "", "workdir": ""}


def _registry_ttl_s() -> float:
	"""TTL de una fila del registro (misma ley que el tablón)."""
	from red_pill.core.session_index import _registry_ttl_s as ttl

	try:
		return float(ttl())
	except Exception:
		return 6 * 3600.0


def _mismo_workspace(uno: str, otro: str) -> bool:
	"""¿Dos rutas son el mismo workspace (o una contiene a la otra)?"""
	if not uno or not otro:
		return True
	from red_pill.core.bridge import _norm

	mine, theirs = _norm(uno), _norm(otro)
	if not mine or not theirs:
		return True
	return mine == theirs or theirs.startswith(mine + "/") or mine.startswith(theirs + "/")


def _fila_declarada_vale(row: Optional[dict], *, workspace: Optional[str] = None) -> bool:
	"""Una fila del registro acredita el cuerpo: viva, con latido y en este workspace."""
	if not row:
		return False
	if str(row.get("ttl_state") or "") == "expired":
		return False
	try:
		updated = float(row.get("updated_at") or 0.0)
	except (TypeError, ValueError):
		updated = 0.0
	if updated <= 0.0 or (time.time() - updated) > _registry_ttl_s():
		return False
	if not _mismo_workspace(str(workspace or ""), str(row.get("worktree") or "")):
		return False
	return True


def _bridge_birth_row(leg: str, *, workspace: Optional[str] = None) -> Optional[dict]:
	"""Acta de nacimiento de un cuerpo NUEVO: el bridge per-sesión del arnés.

	Un leg recién abierto **no tiene fila** en el registro, y `caller_leg` se
	verificaba CONTRA la fila: sin fila no hay cuerpo, y sin cuerpo no hay
	`upsert` que cree la fila. El bucle se cierra sobre sí mismo y la sesión no
	puede nacer nunca mientras el canal esté ambiguo. Medido el 2026-11-15: sesión
	nueva abierta con la pestaña del día anterior al lado (mismo cwd ⇒ proxy
	ambiguo) ⇒ once minutos de turnos con `leg=unknown`, sin reloj, sin tablón y
	sin poder recibir avisos; el alma no nació hasta que la ambigüedad caducó por
	casualidad.

	El hook escribe `${STATE_DIR}/sessions/bridge/<provider>__<sid>.json` con el
	workdir, así que existe prueba de cuerpo que **no depende del registro**. Se
	acepta solo si casa la sesión EXACTA, el latido es fresco (la misma ventana
	que usa el proxy para correlacionar) y el workspace coincide. Devuelve una
	fila SINTÉTICA, sin alma: la emite `_resolve_session_identity` y el `upsert`
	la persiste. Un bridge ausente, rancio o de otro workspace no acredita nada.
	"""
	raw = str(leg or "").strip()
	provider, _, sid = raw.partition(":")
	if not provider or not sid:
		return None
	try:
		from red_pill.core.bridge import list_session_bridges

		entries = list_session_bridges(provider)
	except Exception:
		return None
	for entry in entries:
		if str(entry.get("session_id") or "") != sid:
			continue
		bridge_ws = str(entry.get("workdir") or "").strip()
		if not _mismo_workspace(str(workspace or ""), bridge_ws):
			return None
		return {
			"originator": raw,
			"continuity_id": None,
			"worktree": bridge_ws or None,
			"updated_at": float(entry.get("updated_at") or time.time()),
			"ttl_state": "active",
			"birth": "bridge",
		}
	return None


def _declared_leg_row(leg: Optional[str], *, workspace: Optional[str] = None) -> Optional[dict]:
	"""Fila del cuerpo DECLARADO por el agente, solo si es un eco verificable.

	Con el proxy compartido, varias pestañas en el mismo workspace no dejan
	señal por-request: el cuerpo lo declara el agente (`caller_leg`, el `leg=` de
	su tag `<session …/>`) y aquí se **verifica**: debe existir una fila, estar
	viva (no expirada, latido reciente) y — si se conoce — trabajar en ESTE
	workspace. Un cuerpo muerto o de otro workspace se descarta: preferimos no
	atribuir a atribuir a un alma ajena.

	Si no hay fila utilizable **no se rinde**: pide el acta de nacimiento al
	bridge per-sesión (`_bridge_birth_row`), que es lo único que puede acreditar a
	un cuerpo que todavía no existe en el registro. Sin esa pieza, una sesión
	nueva con el canal ambiguo se quedaba sin alma para siempre.
	"""
	raw = str(leg or "").strip()
	if ":" not in raw:
		return None
	try:
		from red_pill.session.store import SessionRegistry

		row = SessionRegistry().get_by_originator(raw)
	except Exception:
		row = None
	if _fila_declarada_vale(row, workspace=workspace):
		return row
	return _bridge_birth_row(raw, workspace=workspace)


def _leg_from_turn_prompt(prompt: str, workspace: str) -> Optional[str]:
	"""Cuerpo del turno EN VUELO cuyo prompt es el que acaba de pasar el agente.

	El proxy es uno para toda la app: cuando hay varias pestañas vivas en el
	mismo workspace, la petición no dice qué pestaña la hace. Pero el hook sí
	escribió el diario del turno (`external_turns/current/`) con el **prompt
	exacto**. Si exactamente UN turno pendiente de este workspace casa con el
	`user_prompt`, ese es el cuerpo — sin adivinar y sin tocar el arnés.

	Sin match único (prompt vacío, dos gemelas con el mismo mensaje, prompt
	parafraseado) devuelve None: el llamante decidirá (puede pedir `caller_leg`).
	"""
	text = _norm_prompt(prompt)
	if len(text) < 24:
		return None
	from red_pill.core.bridge import _norm
	from red_pill.core.paths import get_state_dir

	current = get_state_dir() / "external_turns" / "current"
	try:
		paths = list(current.glob("*.json"))
	except (FileNotFoundError, NotADirectoryError):
		return None
	matches: set[str] = set()
	partial: set[str] = set()
	now = time.time()
	for path in paths:
		try:
			data = json.loads(path.read_text(encoding="utf-8"))
		except Exception:
			continue
		if not isinstance(data, dict) or data.get("status") != "pending":
			continue
		# Un `current/` pendiente y RANCIO (turno que murió sin sellar) no puede
		# firmar un prompt de dentro de una hora: solo vale el turno de ahora.
		try:
			started = float(data.get("started_at") or 0.0)
		except (TypeError, ValueError):
			started = 0.0
		if started > 0.0 and (now - started) > _TURN_PROMPT_MAX_AGE_S:
			continue
		cwd = str(data.get("cwd") or "").strip()
		if workspace and cwd and _norm(cwd) != _norm(workspace):
			continue
		other = _norm_prompt(data.get("prompt"))
		originator = str(data.get("originator") or "").strip()
		if not originator and data.get("session_id"):
			originator = f"{data.get('provider') or 'opencode'}:{data['session_id']}"
		if not originator:
			continue
		if other == text:
			matches.add(originator)
		elif len(text) >= 40 and len(other) >= 40 and (text in other or other in text):
			# El modelo pudo recortar el prompt: contención con longitud mínima.
			partial.add(originator)
	if len(matches) == 1:
		return matches.pop()
	if matches:
		return None  # dos gemelas con el mismo mensaje: ambiguo, no se adivina
	return partial.pop() if len(partial) == 1 else None


def _norm_prompt(value: Any) -> str:
	"""Normaliza un prompt para comparar: minúsculas, sin puntuación, sin bordes.

	El modelo copia el prompt, pero al escribirlo dentro de `execute` suele
	normalizar comillas y guiones; la comparación no puede depender de eso.
	Se conservan letras y dígitos: `«Hola — dije»` == `hola dije`.
	"""
	import unicodedata

	raw = unicodedata.normalize("NFKC", str(value or "")).lower()
	clean = "".join(ch if (ch.isalnum() or ch.isspace()) else " " for ch in raw)
	return " ".join(clean.split())


# Antigüedad máxima del diario de turno para casar un prompt: la ventana del
# latido. Un `current/` pendiente más viejo es un turno que murió sin sellar.
_TURN_PROMPT_MAX_AGE_S = 900.0


def _workspace_souls(workspace: str) -> int:
	"""Cuántos cuerpos vivos comparten este workspace (para avisar del `caller_leg`).

	Es una señal de PRESENCIA (filas activas del tablón en el mismo worktree), no
	de identidad: sirve para que el agente sepa que el canal puede confundirlo y
	pase `caller_leg` en las llamadas al coro.
	"""
	if not workspace:
		return 0
	from red_pill.core.bridge import _norm

	mine = _norm(workspace)
	if not mine:
		return 0
	try:
		from red_pill.session.store import SessionRegistry

		rows = SessionRegistry().list_sessions(limit=1000)
	except Exception:
		return 0
	count = 0
	for row in rows:
		if str(row.get("ttl_state") or "") == "expired":
			continue
		theirs = _norm(str(row.get("worktree") or ""))
		if theirs and (theirs == mine or theirs.startswith(mine + "/") or mine.startswith(theirs + "/")):
			count += 1
	return count


async def _resolve_session_identity(arguments: Dict[str, Any], *, persist: bool = True) -> Dict[str, Any]:
	"""Resuelve cuerpo (originator), alma, misión, rol y afinidad (A1/A2/F5).

	- `originator`: con el proxy delante, SOLO el proxy manda (o un cuerpo
		declarado y verificado: `caller_leg` / diario del turno). Sin proxy:
		`REDPILL_ORIGINATOR` (job) → declarado → bridge del arnés → argumento.
		Con un arnés de hook y sin bridge NO hay cuerpo (fail-closed). Puede
		quedar vacío (`leg=unknown`) — nunca se rellena con el bridge global si
		varias sesiones comparten el workspace (eso atribuía el turno a otra alma).
	- `continuity_id`: del argumento; si no, se RECUPERA del registro por
		originator; si no hay, se EMITE una nueva **solo si hay cuerpo** (un alma
		sin leg no existe en el registro y el tag mentiría).
	- `mission_id`: `REDPILL_MISSION_ID` (env) → param → `repo:<rama>` →
		`mission:adhoc-<fecha>`.
	- `role`: por defecto 'task'. `affinity`: resolver compartido + canonizada.
	- `persist=False`: NO avanza el reloj ni escribe el registro (lectura de
		identidad para acciones de misión (`coro_api.post`/`coro_api.fetch`).
	Nunca lanza: un fallo de identidad no debe tumbar el turno.
	"""
	from red_pill.core.affinity import derive_affinity
	from red_pill.session import new_continuity_id, resolve_default_mission
	from red_pill.session.store import SessionRegistry

	# Cuerpo: arg → env → bridge del arnés. El arnés se identifica por
	# `REDPILL_HARNESS` (fijado en la config MCP) o por el prefijo del originator;
	# así el bridge NO se confunde entre IDEs simultáneos (dos servidores MCP
	# comparten STATE_DIR). Siempre se consulta el bridge para el WORKSPACE (A2),
	# aunque el originator venga explícito.
	shared = _shared_identity_var.get()
	shared_originator = str((shared or {}).get("originator") or "").strip() or None
	hook_channel = bool(shared is not None and shared.get("hook"))
	# El proxy es el canal de confianza: si dice que la identidad es ambigua
	# (varias pestañas vivas en el mismo cwd) o no trae cuerpo, el backend NO
	# debe inventar alma cayendo al global (esa era la mentira: atribuía el turno
	# al último escritor del bridge, que puede ser OTRA alma).
	proxy_ambiguous = bool(shared is not None and (bool((shared or {}).get("ambiguous")) or not shared_originator))
	explicit_originator = str(arguments.get("originator") or "").strip() or None
	raw_env_leg = str(os.getenv("REDPILL_ORIGINATOR") or "").strip() or None
	harness_env = os.getenv("REDPILL_HARNESS") or None
	if shared:
		# Canal de confianza del proxy (AD-018): sustituye el bridge del backend
		# compartido, que es común a todas las instancias.
		if shared_originator:
			explicit_originator = shared_originator
		if str(shared.get("harness") or "").strip():
			harness_env = str(shared["harness"]).strip()
	harness = harness_env or (explicit_originator.split(":", 1)[0] if explicit_originator else None)
	bridge = _harness_bridge(harness)
	bridge_originator = bridge["originator"] or None
	hook_harness = harness_env in ("opencode", "claude_code")
	# Workspace que declara el canal (cwd de la instancia en el proxy): sirve para
	# VERIFICAR un cuerpo declarado y para casar el diario del turno.
	channel_workspace = str((shared or {}).get("workdir") or bridge.get("workdir") or os.getenv("REDPILL_WORKSPACE") or "").strip()
	# ── Cuerpo ────────────────────────────────────────────────────────────────
	# Con el proxy delante, la identidad SOLO puede venir de él (o de un cuerpo
	# declarado y verificado). Nunca del bridge global: con varias pestañas en el
	# mismo workspace es "el último que escribió", y atribuir a un alma ajena es
	# peor que no atribuir (incidente 2026-11-08; recurrente el 2026-11-14 con dos
	# gemelas en el mismo branch: el coro contestó "te estarías escribiendo a ti
	# misma" a un `send park` a la hermana).
	identity_source: Optional[str] = None
	declared_leg: Optional[str] = None
	declared_row: Optional[dict] = None
	if not raw_env_leg:
		# 1) Cuerpo declarado por el agente (`caller_leg`): el hook lo escribe en su
		# contexto por petición y aquí se VERIFICA (fila viva, mismo workspace).
		# Manda sobre el proxy: su correlación por cwd es una heurística de un
		# workspace COMPARTIDO y ya atribuyó turnos a la hermana equivocada
		# (2026-11-08 y 2026-11-14).
		candidate = str(arguments.get("caller_leg") or "").strip() or None
		row = _declared_leg_row(candidate, workspace=channel_workspace) if candidate else None
		if row:
			declared_leg, declared_row, identity_source = candidate, row, "declared"
		# 2) Diario del turno: casa el `user_prompt` con UNA sesión viva.
		if not declared_row:
			recovered = _leg_from_turn_prompt(str(arguments.get("user_prompt") or ""), channel_workspace)
			if recovered:
				row = _declared_leg_row(recovered, workspace=channel_workspace)
				if row:
					declared_leg, declared_row, identity_source = recovered, row, "turn_journal"
		# 3) Actividad reciente: la pestaña que acaba de emitir un paso es la que
		# llama (el proxy no puede verlo; `time_updated` de opencode sí). Con dos
		# gemelas emitiendo a la vez no hay margen → no se elige.
		if not declared_row and hook_harness:
			from red_pill.core.bridge import recent_session_by_activity

			sid = recent_session_by_activity(harness or "opencode", channel_workspace)
			if sid:
				candidate = f"{harness or 'opencode'}:{sid}"
				row = _declared_leg_row(candidate, workspace=channel_workspace)
				if row:
					declared_leg, declared_row, identity_source = candidate, row, "activity"
		if declared_leg and shared_originator and declared_leg != shared_originator:
			logger.warning(f"[identity] cuerpo declarado {declared_leg[:40]} != proxy {shared_originator[:40]}; se usa el declarado (verificado)")
	originator: Optional[str] = None
	if shared is not None:
		# Canal proxy (AD-018): NUNCA se cae al bridge global. Con VARIAS almas en
		# este workspace la correlación por cwd tampoco basta (es una heurística
		# sobre un directorio compartido), así que el cuerpo tiene que venir
		# declarado o deducido; si no, sin cuerpo (el coro pedirá `caller_leg`).
		# El hook es distinto: su payload trae el `session_id` EXACTO y no elige
		# entre pestañas por cwd. Tratarlo como ambiguo impedía que una sesión
		# nueva naciera en el registro cuando ya había filas activas en el
		# workspace (bug del alta de Swift, 2026-12-20).
		souls_here = _workspace_souls(channel_workspace)
		if hook_channel and shared_originator:
			originator = raw_env_leg or declared_leg or shared_originator
		else:
			originator = raw_env_leg or declared_leg or (shared_originator if souls_here <= 1 else None)
	elif hook_harness:
		# Arnés con hook sin proxy (servidor directo): env → declarado → bridge.
		originator = raw_env_leg or declared_leg or bridge_originator
	else:
		# Arnés sin hook (pi/antigravity): env → declarado → bridge → argumento.
		originator = raw_env_leg or declared_leg or bridge_originator or explicit_originator
	if not originator:
		identity_source = None
	elif declared_leg and originator == declared_leg and declared_row:
		identity_source = identity_source or "declared"
	elif raw_env_leg and originator == raw_env_leg:
		identity_source = "env"
	elif shared_originator and originator == shared_originator:
		identity_source = "hook" if hook_channel else "proxy"
	elif originator == bridge_originator:
		identity_source = "bridge"
	else:
		identity_source = "argument"
	# Workspace del agente (A2/`ws:`): proxy/bridge → env → cwd del proceso.
	# El puente es UN fichero global (gana el último escritor) y ese escritor puede
	# ser una instancia abierta en una carpeta padre que NO es repo (la app desktop
	# arranca con cwd=`~`). Quedarse con ese valor tiraba la misión a `adhoc-<fecha>`
	# y dejaba el leg sin `ws:` aunque otro candidato sí apuntara al repo del
	# agente. Se resuelven TODOS y gana el primero que es repo, en orden de
	# confianza; si ninguno lo es, se conserva la precedencia declarada.
	candidates = []
	if shared and str(shared.get("workdir") or "").strip():
		candidates.append(str(shared["workdir"]).strip())
	candidates.extend(
		[
			str(bridge.get("workdir") or "").strip(),
			str(os.getenv("REDPILL_WORKSPACE") or "").strip(),
		]
	)
	# El alma NO se acepta del modelo: env de confianza (job/relay) → registro.
	continuity_id = str(os.getenv("REDPILL_CONTINUITY_ID") or "").strip() or None
	if shared and str(shared.get("continuity_id") or "").strip():
		continuity_id = str(shared["continuity_id"]).strip()
	# El registro (tablón) sólo se escribe con un CUERPO COMPUESTO (`provider:id`):
	# un originator desnudo (p.ej. `antigravity` sin id nativo) colapsaría todas las
	# sesiones en una sola alma. Sin cuerpo compuesto, el alma es efímera.
	linkable = bool(originator and ":" in originator)
	# Lectura temprana del registro: campaña y rol se HEREDAN del leg (transparente
	# para el agente). El modelo no declara identidad: solo env/bridge/registro.
	registry_obj = None
	existing = None
	if originator and ":" in originator:
		try:
			registry_obj = SessionRegistry()
			existing = registry_obj.get_by_originator(originator)
		except Exception as e:
			logger.warning(f"Sovereign Handshake — session registry unavailable: {e}")
	if existing and existing.get("continuity_id"):
		# Primer enlace gana: el registro manda sobre el hint del proxy.
		continuity_id = existing["continuity_id"]
	# Campaña: env (canal de confianza) → la ya atada al leg. Sin valor, no se infiere.
	campaign_id = str(os.getenv("REDPILL_CAMPAIGN_ID") or "").strip() or (existing or {}).get("campaign_id")
	# `git` bloquea ~0.8s: fuera del event loop (el handler MCP es async).
	workspace, branch, mirror = await asyncio.to_thread(_resolve_workspace, candidates)
	# F3: si el workspace no es un repo (p.ej. el IDE abierto en `~/Documents/IA`),
	# la misión se resuelve por el repo que la sesión TOCA (P1b: rutas tocadas en
	# opencode.db), no por el cwd del proceso. Solo opencode expone rutas tocadas.
	if branch is None and originator and ":" in originator:
		from red_pill.core.session_index import infer_session_git

		prov, _, sid = originator.partition(":")
		if sid:
			inferred = await asyncio.to_thread(infer_session_git, prov, sid)
			if inferred:
				branch = inferred.get("branch") or branch
				if inferred.get("worktree"):
					mirror = inferred
	# La misión sale del manifiesto (env de confianza) → **repo:<repositorio>** →
	# adhoc (AD-101: la rama y el worktree son atributos, no la misión; si no,
	# cada worktree abría una misión y el coro se fragmentaba). El argumento del
	# modelo NO la declara (evita spoofing y params innecesarios).
	# La raíz del proyecto que declara el arnés (`project_dir`, Claude:
	# CLAUDE_PROJECT_DIR) manda sobre el cwd para la MISIÓN: el cwd sigue a los
	# `cd` del agente (al desk, a la memoria) y la misión no debe irse con él. La
	# rama y el worktree siguen saliendo del cwd: son dónde trabaja AHORA.
	project_dir = str((shared or {}).get("project_dir") or bridge.get("project_dir") or "").strip()
	project_repo = (await asyncio.to_thread(_git_mirror, project_dir)).get("repo") if project_dir else None
	mission_id = resolve_default_mission(
		os.getenv("REDPILL_MISSION_ID") or None,
		branch=branch,
		repo=project_repo or (mirror or {}).get("repo"),
	)
	if shared and str(shared.get("mission_id") or "").strip():
		mission_id = str(shared["mission_id"]).strip()
	role = str(os.getenv("REDPILL_ROLE") or (existing or {}).get("role") or "task").strip() or "task"
	if shared and str(shared.get("role") or "").strip():
		role = str(shared["role"]).strip()

	# La afinidad explícita es del OPERADOR (env AFFINITY), no del modelo: si el
	# modelo pudiera añadirla, se auto-otorgaría lectura en `fetch_divergent_turns`.
	try:
		from red_pill.core.affinity import parse_affinity

		explicit_affinity = parse_affinity(os.getenv("AFFINITY"))
	except Exception:
		explicit_affinity = []
	try:
		affinity = derive_affinity(
			workdir=workspace,
			mission_id=mission_id,
			explicit=explicit_affinity,
			campaign_id=campaign_id,
		)
	except Exception:
		affinity = explicit_affinity

	previous_event_seq = 0
	try:
		if registry_obj is None:
			registry_obj = SessionRegistry()
		if not continuity_id:
			if existing and existing.get("continuity_id"):
				continuity_id = existing["continuity_id"]
			elif originator:
				# Emitir alma SOLO con cuerpo: un UUID fantasma sin leg no existe en
				# el registro y el tag mentiría con un alma que nadie puede reclamar.
				continuity_id = new_continuity_id()
		previous_event_seq = int((existing or {}).get("last_seen_event_seq") or 0)
		if existing is None and continuity_id:
			# Nuevo leg de un alma existente: hereda su cursor (no re-cuenta el histórico).
			try:
				siblings = registry_obj.get_by_continuity(continuity_id)
				previous_event_seq = max((int(r.get("last_seen_event_seq") or 0) for r in siblings), default=0)
			except Exception:
				previous_event_seq = 0
		if persist and linkable and originator and continuity_id:
			# F1: el reloj global late UNA vez por turno conversacional (D2-a:
			# señales/jobs sin afinidad no pasan por aquí y no incrementan). Un
			# fallo del reloj NO debe perder el registro (best-effort por separado).
			try:
				global_turn = registry_obj.next_global_turn(originator, affinity)
			except Exception as e:
				logger.warning(f"Sovereign Handshake — clock unavailable: {e}")
				global_turn = 0
			registry_obj.upsert_session(
				originator=originator,
				continuity_id=continuity_id,
				mission_id=mission_id,
				campaign_id=campaign_id,
				role=role,
				lineage_id=arguments.get("lineage_id"),
				affinity=affinity,
				last_seen_global_turn=global_turn,
				last_seen_event_seq=previous_event_seq,
				branch=branch,
				worktree=mirror.get("worktree"),
				head_commit=mirror.get("head_commit"),
			)
			# El alma EMITIDA debe ser la PERSISTIDA (primer enlace gana): si la fila
			# conservó otra alma, el tag refleja la real, no la del argumento.
			persisted = registry_obj.get_by_originator(originator)
			if persisted and persisted.get("continuity_id"):
				continuity_id = persisted["continuity_id"]
			# D14: purga perezosa de legs expirados (una vez por turno persistido).
			try:
				registry_obj.purge_expired()
			except Exception as e:
				logger.debug(f"[SessionRegistry] purge unavailable: {e}")
	except Exception as e:
		logger.warning(f"Sovereign Handshake — session registry unavailable: {e}")
		if not continuity_id and originator:
			continuity_id = new_continuity_id()

	return {
		"originator": originator,
		"continuity_id": continuity_id,
		"mission_id": mission_id,
		"role": role,
		"affinity": affinity,
		"previous_event_seq": previous_event_seq,
		"proxy_ambiguous": proxy_ambiguous,
		"identity_source": identity_source,
		"workspace": workspace,
	}


def _coro_digest(identity: Dict[str, Any], until_seq: int) -> Optional[str]:
	"""Línea compacta del coro para el handshake (SILENT si no hay nada).

	- Novedades de TU misión: `previous_event_seq < event_seq <= until_seq`.
	- `awaiting_operator`: pendientes ABIERTOS (sin cursor; resolución en Fase 2).
	- Paralelas: sesiones VIVAS (liveness) distintas de la tuya.
	No escribe nada; el cursor lo fija el handshake DESPUÉS de esta función.
	"""
	originator = str(identity.get("originator") or "")
	mission = str(identity.get("mission_id") or "").strip()
	if ":" not in originator or not mission:
		return None
	from red_pill.session.roles import policy_for
	from red_pill.session.store import SessionRegistry

	references = policy_for(identity.get("role")).references()
	digest_mode = str(references.get("digest") or "compact")
	if digest_mode == "none":
		return None
	registry_obj = SessionRegistry()
	# S3 (AD-095): la correspondencia directa no es de la misión, es del alma.
	# El digest la cuenta y muestra el sobre de las primeras: si alguien te habla,
	# el turno lo sabe sin abrir el buzón (y `respuesta: SÍ/NO` se ve en el sobre).
	soul = str(identity.get("continuity_id") or "").strip()
	inbox_count = 0
	inbox_lines: List[str] = []
	if soul:
		try:
			inbox_count = registry_obj.count_inbox(soul)
			if inbox_count:
				from red_pill.coro import protocol

				for ev in registry_obj.fetch_inbox(soul, limit=3):
					inbox_lines.append(
						protocol.envelope(
							verb=str(ev.get("verb") or "notify"),
							thread_id=ev.get("thread_id"),
							hop=ev.get("hop"),
							hop_max_value=ev.get("hop_max"),
							expects_reply=ev.get("expects_reply"),
							value=ev.get("value_class"),
							from_mark=protocol.soul_mark(ev.get("continuity_id")),
							mission_id=ev.get("mission_id"),
							expires_at=ev.get("expires_at"),
						)
					)
		except Exception:
			inbox_count = 0
	since = int(identity.get("previous_event_seq") or 0)
	novelties = registry_obj.count_events(mission, since_seq=since, until_seq=until_seq, viewer_originator=originator)
	awaiting = registry_obj.count_events(mission, since_seq=0, types=["awaiting_operator"], viewer_originator=originator)
	try:
		from red_pill.core.session_index import _active_seconds, list_sessions

		active = [s for s in list_sessions() if s.is_active(active_seconds=_active_seconds())]
		parallel = sum(1 for s in active if f"{s.provider}:{s.session_id}" != originator)
	except Exception:
		parallel = 0
	global_missions = 0
	if digest_mode == "global":
		try:
			global_missions = len(
				{r.get("mission_id") for r in registry_obj.list_sessions() if r.get("ttl_state") != "expired" and r.get("mission_id")}
			)
		except Exception:
			global_missions = 0
	# Teatro (AD-095): lo general no se cuenta por misión. Si hay actas vigentes
	# (una suspensión, una decisión), el agente tiene que saberlo SIN buscarlo —
	# es el requisito que hace que el acta no sea un cajón que nadie abre.
	try:
		from red_pill.session import theatre

		theatre_counts = theatre.counts()
	except Exception:
		theatre_counts = {}
	if not novelties and not awaiting and not parallel and not global_missions and not theatre_counts.get("total") and not inbox_count:
		return None
	parts = []
	if inbox_count:
		parts.append(f"{inbox_count} carta{'s' if inbox_count != 1 else ''} sin abrir (inbox)")
	if theatre_counts.get("total"):
		susp = int(theatre_counts.get("suspension") or 0)
		waiv = int(theatre_counts.get("waiver") or 0)
		detail = []
		if susp:
			detail.append(f"{susp} suspensión{'es' if susp != 1 else ''}")
		if waiv:
			detail.append(f"{waiv} excepción{'es' if waiv != 1 else ''}")
		tail = f" ({', '.join(detail)})" if detail else ""
		parts.append(f"teatro: {theatre_counts['total']} acta{'s' if theatre_counts['total'] != 1 else ''}{tail}")
	if global_missions:
		parts.append("1 misión viva" if global_missions == 1 else f"{global_missions} misiones vivas")
	if novelties:
		parts.append(f"{novelties} novedad{'es' if novelties != 1 else ''} (desde seq {since})")
	if awaiting:
		parts.append(f"{awaiting} awaiting_operator")
	if parallel:
		parts.append("1 sesión paralela" if parallel == 1 else f"{parallel} sesiones paralelas")
	head = "[CORO] " + " · ".join(parts) + " (coro_api.fetch / coro_api.board)"
	if inbox_lines:
		tail = f"\n… y {inbox_count - len(inbox_lines)} más" if inbox_count > len(inbox_lines) else ""
		return head + "\n" + "\n".join(inbox_lines) + tail
	return head


def _reconcile_pull_first(identity: Dict[str, Any], until_seq: int) -> None:
	"""Pull-first (Fase 5): lo que el digest ANUNCIÓ ya no se empuja.

	El push solo vale hasta que el destinatario abre turno. Si el digest ya le
	contó los eventos pendientes, empujarlos después es duplicar la entrega. Se
	llama **después** de fijar el cursor y **solo cuando el digest salió**: si
	quedó mudo (política de rol `digest=none` o sin novedades) el nudge es la
	única entrega, y cerrarlo aquí lo perdería.

	Non-fatal por diseño: un fallo aquí puede costar un nudge duplicado (ruido);
	un fallo mal encaminado costaría un nudge perdido. Por eso se limita a
	`reconcile_pulled`, que no toca el tablón.
	"""
	try:
		from red_pill.session import delivery as _delivery

		_delivery.reconcile_pulled(str(identity.get("continuity_id") or ""), until_seq=int(until_seq or 0))
	except Exception as e:
		logger.debug(f"[CORO] reconcile de entrega no aplicable: {e}")


@registry.register(
	name="sovereign_handshake",
	description=(
		"[MANDATORY] Execute the Sovereign Handshake — the first tool call in every turn. "
		"Combines identity injection and interaction relay in a single atomic call. "
		"Pass `user_prompt` (required). On harnesses WITHOUT an editor hook, also pass "
		"`previous_prompt`/`previous_response` to auto-save the prior turn (Silent Scribe Relay); "
		"with a hook (opencode, Claude Code) `user_prompt` alone is captured automatically. "
		"Set `is_new_session: true` on session start or after a model change to trigger full identity resync. "
		"Use `mode` to control token economy: 'full' (IDE, default), 'medium' (Telegram), 'low' (AWAKENINGs)."
	),
	schema={
		"type": "object",
		"properties": {
			"user_prompt": {"type": "string", "description": "The current user message."},
			"previous_prompt": {
				"type": "string",
				"description": "Prompt from the preceding turn (Silent Scribe Relay; only needed on harnesses without an editor hook).",
			},
			"previous_response": {
				"type": "string",
				"description": "Response from the preceding turn (Silent Scribe Relay; only needed on harnesses without an editor hook).",
			},
			"previous_model": {"type": "string", "description": "The LLM model name that generated the previous response."},
			"previous_category": {
				"type": "string",
				"enum": ["work", "social", "mixed"],
				"description": "Classification of the previous turn content.",
			},
			"is_new_session": {
				"type": "boolean",
				"description": "True on session start or after model change to trigger full identity resync.",
			},
			"mode": {
				"type": "string",
				"enum": ["full", "medium", "low"],
				"description": "Identity loading depth. 'full' (default): complete directives + plugins. 'medium': reduced payload. 'low': minimal bootstrap.",
			},
			"continuity_id": {
				"type": "string",
				"description": "Compatibilidad: NO autoritativo. El alma se recupera del registro o de REDPILL_CONTINUITY_ID (env de confianza); el argumento del modelo se ignora.",
			},
			"mission_id": {
				"type": "string",
				"description": "Compatibilidad: NO autoritativo. La misión sale de REDPILL_MISSION_ID (env) → repo:<rama> → adhoc; el argumento del modelo no la declara.",
			},
			"campaign_id": {
				"type": "string",
				"description": "Compatibilidad: NO autoritativo. La campaña sale de REDPILL_CAMPAIGN_ID (env) o del leg ya registrado.",
			},
			"lineage_id": {
				"type": "string",
				"description": "Etiqueta de linaje (opcional; la asigna quien engendra, no tiene por qué ser el `continuity_id` del padre).",
			},
			"role": {
				"type": "string",
				"enum": ["orchestrator", "task", "spawn"],
				"description": "Compatibilidad: NO autoritativo. El rol se hereda del leg registrado o de REDPILL_ROLE; por defecto 'task'.",
			},
			"affinity": {
				"type": "array",
				"items": {"type": "string"},
				"description": "Compatibilidad: NO autoritativo. La afinidad explícita del operador sale de env AFFINITY; la del modelo se ignora.",
			},
			"originator": {
				"type": "string",
				"description": "El cuerpo: `proveedor:id-nativo` (p.ej. `claude_code:<session_id>`). Precedencia: `REDPILL_ORIGINATOR` (job) → bridge del arnés → este argumento. Con un arnés de hook y sin bridge NO se usa (fail-closed).",
			},
			"caller_leg": {
				"type": "string",
				"description": (
					"Solo si el canal avisa de identidad AMBIGUA (varias sesiones vivas en el "
					"mismo workspace): el `leg=` de tu tag `<session …/>`. Se verifica contra el "
					"registro (fila viva, mismo workspace); nunca se acepta a ciegas."
				),
			},
		},
		"required": ["user_prompt"],
	},
)
async def handle_sovereign_handshake(arguments: Dict[str, Any]):
	"""Atomic Sovereign Handshake: identity + interceptor_rp + optional refresh."""
	mode = arguments.get("mode", "full")
	is_new_session = arguments.get("is_new_session", False)

	# ── Phase 0: Identidad (A1/A2/F5) — cuerpo, alma y misión ──
	identity = await _resolve_session_identity(arguments)

	# ── Phase 0.bis: sellado del turno externo en el espejo (Alma y Coro) ──
	# El `finish_external_turn` del hook archiva el turno cerrado y borra el
	# `current/`: el sellado no puede depender de que alguien llame a
	# `refresh_session_context` (medido 2026-10-31: cero filas de espejo desde
	# que se desplegó, con 6 journals esperando). Va en un hilo y con marca de
	# agua: sin journals nuevos no abre la base, y el handshake no espera.
	try:
		from red_pill.session.external_turns import maybe_import_external_turns

		threading.Thread(target=maybe_import_external_turns, kwargs={"limit": 200}, daemon=True).start()
	except Exception as e:  # noqa: BLE001 — nunca rompe el handshake
		logger.debug(f"[HANDSHAKE] sellado externo no lanzado: {e}")

	outputs: List[str] = []

	# ── Phase 1: Identity Resync (only on new session / model change) ──
	if is_new_session:
		try:
			ctx_result = await handle_refresh_session_context({"mode": mode, "caller_leg": arguments.get("caller_leg")})
			for item in ctx_result:
				if hasattr(item, "text"):
					outputs.append(item.text)
		except Exception as e:
			outputs.append(f"[HANDSHAKE] Identity resync failed: {e}")
			logger.error(f"Sovereign Handshake — refresh_session_context failed: {e}")

	# ── Phase 2: Interceptor Pipeline + Silent Scribe Relay (always) ──
	try:
		interceptor_args = {
			"user_prompt": arguments.get("user_prompt", ""),
			"mode": mode,
		}
		# Forward optional relay fields
		for key in ("previous_prompt", "previous_response", "previous_category", "previous_model"):
			if key in arguments:
				interceptor_args[key] = arguments[key]
		# `originator` compuesto: el sink de memoria lo recibe desde el bridge
		# del arnés (p.ej. telegram/opencode). En opencode el hook JS escribe el
		# turno directamente; aquí solo se propaga si el llamante lo aporta.
		if identity.get("originator"):
			interceptor_args["originator"] = identity["originator"]

		interceptor_result = await handle_interceptor_rp(interceptor_args)
		for item in interceptor_result:
			if hasattr(item, "text"):
				outputs.append(item.text)
	except Exception as e:
		outputs.append(f"[HANDSHAKE] Interceptor pipeline failed: {e}")
		logger.error(f"Sovereign Handshake — interceptor_rp failed: {e}")

	# Coro: novedades/paralelas de tu misión (SILENT si no hay nada). El cursor
	# se fija DESPUÉS del digest: si falla, el próximo handshake reintenta.
	if ":" in str(identity.get("originator") or ""):
		try:
			from red_pill.session.store import SessionRegistry

			registry_obj = SessionRegistry()
			until_seq = registry_obj.get_max_event_seq()
			digest = _coro_digest(identity, until_seq)
			registry_obj.set_last_seen_event_seq(identity["originator"], until_seq)
			if digest:
				outputs.append(digest)
				# El digest anunció estos eventos: ya no se empujan (pull-first).
				_reconcile_pull_first(identity, until_seq)
		except Exception as e:
			logger.warning(f"Sovereign Handshake — coro digest unavailable: {e}")

	from red_pill.session import decorate_with_session_tag

	if not identity.get("identity_source"):
		outputs.append(
			"[IDENTIDAD] el canal no pudo resolver tu cuerpo (varias sesiones vivas en este "
			"workspace). Repite con `caller_leg` = el `leg` del bloque `<redpill_identity>` de "
			"tu contexto; se verifica contra el registro."
		)
	else:
		souls = _workspace_souls(str(identity.get("workspace") or ""))
		if souls > 1 or identity.get("proxy_ambiguous"):
			outputs.append(
				f'[IDENTIDAD] {souls} sesiones comparten este workspace: pasa `caller_leg="{identity.get("originator")}"` '
				f"en CADA llamada a `coro_api` (post/send/fetch/inbox/ack) y en el handshake. "
				f"Sin él, el coro no puede distinguirte de tu hermana y te lo pedirá."
			)
	joined = "\n\n".join(outputs)
	decorated = decorate_with_session_tag(
		joined,
		continuity_id=identity["continuity_id"],
		originator=identity.get("originator"),
		mission_id=identity.get("mission_id"),
	)
	return [types.TextContent(type="text", text=decorated)]


async def _caller_session(arguments: Dict[str, Any]) -> Dict[str, Any]:
	"""Identidad del llamante para acciones de misión (sin reloj ni upsert).

	**Canales de confianza**: el proxy (AD-018), el env (`REDPILL_ORIGINATOR` /
	`REDPILL_MISSION_ID`) y el bridge del arnés. Con el proxy delante y varias
	sesiones vivas en el mismo workspace, el canal no puede decidir: entonces se
	acepta `caller_leg` — el `leg=` del tag `<session …/>` del propio agente —
	pero VERIFICADO contra el registro (fila viva, latido reciente, mismo
	workspace). Sin esa verificación no hay alma: nunca se atribuye a ciegas.

	Sin cuerpo compuesto no hay alma: `continuity_id` queda `None` (no se emite
	un UUID fantasma que no existe en el registro).
	"""
	from red_pill.session.store import SessionRegistry

	manifest_mission = str(os.getenv("REDPILL_MISSION_ID") or "").strip() or None
	ident = await _resolve_session_identity(arguments, persist=False)
	originator = ident.get("originator")
	proxy_ambiguous = bool(ident.get("proxy_ambiguous"))
	identity_source = ident.get("identity_source")
	row = SessionRegistry().get_by_originator(originator) if originator else None
	if originator and not row:
		logger.warning(f"[caller-session] originator {str(originator)[:40]} sin fila en el registro (job soulless / D-02)")
	# La misión autoritativa sale del canal de confianza (env o rama), NUNCA de la
	# fila: la escribe el modelo en el handshake y puede envenenarse. La campaña
	# de la fila solo se usa si su misión coincide con la de confianza.
	trusted_mission = manifest_mission or ident.get("mission_id")
	row_mission = (row or {}).get("mission_id")
	# Un cuerpo DECLARADO (no resuelto por el canal) solo vale si su fila es de la
	# misma misión: si no, sería un alma de otra misión firmando aquí.
	if identity_source in ("declared", "turn_journal") and row and row_mission and trusted_mission and str(row_mission) != str(trusted_mission):
		logger.warning(
			f"[caller-session] cuerpo declarado {str(originator)[:40]} es de otra misión ({row_mission} != {trusted_mission}); se descarta"
		)
		row = None
		originator = None
	elif row and row_mission and trusted_mission and str(row_mission) != str(trusted_mission):
		logger.warning(f"[caller-session] misión del registro ({row_mission}) != misión de confianza ({trusted_mission}) para {str(originator)[:40]}")
	return {
		"originator": originator,
		"continuity_id": (row or {}).get("continuity_id"),
		"mission_id": trusted_mission,
		"campaign_id": (row or {}).get("campaign_id") if row_mission == trusted_mission else None,
		"role": (row or {}).get("role") or ident.get("role"),
		"proxy_ambiguous": proxy_ambiguous,
		"identity_source": identity_source if row else None,
	}


def _fmt_decision_age(seconds: float) -> str:
	age = max(0, int(seconds or 0))
	if age < 3600:
		return f"{age // 60}m"
	if age < 86400:
		return f"{age / 3600:.1f}h"
	return f"{age / 86400:.1f}d"


@registry.register(
	name="review_decision",
	description=(
		"[OFFICIAL] Revisor independiente de una D-obj (D23-SCORE): uphold (aplica flag), "
		"dismiss o escalate. Si hay review job, solo el revisor asignado; high/retract "
		"solo escalan y el Operador resuelve vía moderate_note."
	),
	schema={
		"type": "object",
		"properties": {
			"decision_id": {"type": "string", "description": "decision_id de la D-obj."},
			"action": {"type": "string", "enum": ["uphold", "dismiss", "escalate"]},
			"reason": {"type": "string", "description": "Motivo/evidencia breve (sin secretos)."},
			"confidence": {
				"type": "string",
				"enum": ["low", "medium", "high"],
				"description": "Confianza; obligatoria (high) para mutar en semi.",
			},
		},
		"required": ["decision_id", "action", "reason", "confidence"],
	},
)
async def handle_review_decision(arguments: Dict[str, Any]):
	try:
		from red_pill.session.store import SessionRegistry

		reason = str(arguments.get("reason") or "").strip()
		if not reason:
			return [types.TextContent(type="text", text="[DECISION] `reason` es obligatorio (evidencia breve).")]
		confidence = str(arguments.get("confidence") or "").strip()
		if confidence not in {"low", "medium", "high"}:
			return [types.TextContent(type="text", text="[DECISION] `confidence` es obligatorio (low|medium|high).")]
		session = await _caller_session(arguments)
		continuity = str(session.get("continuity_id") or "").strip()
		if not continuity:
			return [types.TextContent(type="text", text="[DECISION] sin alma resuelta; no puedes revisar.")]
		decision = SessionRegistry().review_decision(
			str(arguments.get("decision_id") or ""),
			reviewer_continuity_id=continuity,
			action=str(arguments.get("action") or ""),
			reason=reason,
			confidence=confidence,
		)
		op = " [Operador]" if decision.get("requires_operator") else ""
		return [
			types.TextContent(
				type="text",
				text=f"[DECISION] {decision['decision_id'][:12]} → {decision['state']}{op} · note={decision['subject_event_id'][:12]}",
			)
		]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[DECISION] error: {e}")]


@registry.register(
	name="suggest_review",
	description=(
		"[OFFICIAL] Revisor D23-SCORE (modo review): registra una sugerencia "
		"(uphold/dismiss/escalate + confianza) sin cambiar el estado de la D-obj. "
		"El Operador decide."
	),
	schema={
		"type": "object",
		"properties": {
			"decision_id": {"type": "string", "description": "decision_id de la D-obj."},
			"verdict": {"type": "string", "enum": ["uphold", "dismiss", "escalate"]},
			"confidence": {"type": "string", "enum": ["low", "medium", "high"]},
			"reason": {"type": "string", "description": "Motivo/evidencia breve (sin secretos)."},
		},
		"required": ["decision_id", "verdict", "confidence", "reason"],
	},
)
async def handle_suggest_review(arguments: Dict[str, Any]):
	try:
		from red_pill.session.store import SessionRegistry

		reason = str(arguments.get("reason") or "").strip()
		if not reason:
			return [types.TextContent(type="text", text="[SUGGEST] `reason` es obligatorio (evidencia breve).")]
		session = await _caller_session(arguments)
		continuity = str(session.get("continuity_id") or "").strip()
		if not continuity:
			return [types.TextContent(type="text", text="[SUGGEST] sin alma resuelta; no puedes revisar.")]
		suggestion = SessionRegistry().suggest_review(
			str(arguments.get("decision_id") or ""),
			reviewer_continuity_id=continuity,
			verdict=str(arguments.get("verdict") or ""),
			confidence=str(arguments.get("confidence") or ""),
			reason=reason,
		)
		return [
			types.TextContent(
				type="text",
				text=(
					f"[SUGGEST] {suggestion['decision_id'][:12]} → {suggestion['verdict']}/{suggestion['confidence']} (sin mutar; el Operador decide)"
				),
			)
		]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[SUGGEST] error: {e}")]


@registry.register(
	name="list_decisions",
	description=(
		"[OFFICIAL] Bandeja de D-obj (D23-SCORE): decisiones pendientes de moderación. "
		"Por defecto solo open/escalated, con las que requieren Operador primero. "
		"Lectura; materializa el TTL perezoso (puede escalar D-obj expiradas)."
	),
	schema={
		"type": "object",
		"properties": {
			"mission_id": {"type": "string", "description": "Filtra por misión (default: todas)."},
			"states": {
				"type": "array",
				"items": {"type": "string"},
				"description": "Estados a listar (default open/escalated).",
			},
			"include_resolved": {"type": "boolean", "description": "Incluye upheld/dismissed."},
			"limit": {"type": "integer", "description": "Máximo (default 100, tope 500)."},
		},
	},
)
async def handle_list_decisions(arguments: Dict[str, Any]):
	try:
		from red_pill.session.store import SessionRegistry, sanitize_inline

		include_resolved = bool(arguments.get("include_resolved"))
		states = arguments.get("states")
		rows = SessionRegistry().list_decisions(
			mission_id=arguments.get("mission_id"),
			states=states if isinstance(states, list) else None,
			limit=int(arguments.get("limit") or 100),
			pending_only=not include_resolved,
		)
		if not rows:
			return [types.TextContent(type="text", text="[DECISIONS] sin decisiones pendientes.")]
		ops = sum(1 for row in rows if row.get("requires_operator"))
		lines = [f"--- DECISIONES ({len(rows)}; {ops} requieren Operador) ---"]
		for row in rows:
			tag = "OP" if row.get("requires_operator") else "AG"
			lines.append(
				f"[{tag}] {row.get('decision_id')} · sev={row.get('severity')} · "
				f"{row.get('proposed_action')} · state={row.get('state')} · "
				f"by={str(row.get('created_by'))[:8]} · age={_fmt_decision_age(float(row.get('age_s') or 0))} · "
				f"mission={sanitize_inline(row.get('mission_id'), 60)}"
			)
			if row.get("note_summary"):
				note_ref = f" · {sanitize_inline(row.get('note_ref'), 80)}" if row.get("note_ref") else ""
				lines.append(f"     nota: {sanitize_inline(row.get('note_summary'), 160)}{note_ref}")
			if row.get("review_job_id"):
				lines.append(
					f"     review: job={str(row.get('review_job_id'))[:12]} "
					f"mode={row.get('review_mode')} reviewer={str(row.get('reviewer'))[:8]}"
					+ (f" conf={row.get('review_confidence')}" if row.get("review_confidence") else "")
				)
			if row.get("suggested_verdict"):
				lines.append(
					f"     sugerencia: {row.get('suggested_verdict')}/{row.get('suggestion_confidence')} · "
					f"{sanitize_inline(row.get('suggestion_reason'), 160)}"
				)
		return [types.TextContent(type="text", text="\n".join(lines))]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[DECISIONS] error: {e}")]


@registry.register(
	name="moderate_note",
	description=(
		"[OFFICIAL] Operador: flag/hide/retract/restore una nota del tablón (D23-SCORE). "
		"Requiere REDPILL_OPERATOR=1 (MCP y CLI `red-pill session moderate`). "
		"`hide`/`retract` resuelven las D-obj como upheld; `restore` como dismissed."
	),
	schema={
		"type": "object",
		"properties": {
			"event_id": {"type": "string", "description": "event_id de la nota."},
			"action": {"type": "string", "enum": ["flag", "hide", "retract", "restore"]},
			"reason": {"type": "string", "description": "Motivo (queda auditado)."},
		},
		"required": ["event_id", "action", "reason"],
	},
)
async def handle_moderate_note(arguments: Dict[str, Any]):
	if os.getenv("REDPILL_OPERATOR") != "1":
		return [
			types.TextContent(
				type="text",
				text="[MODERATE] solo Operador (REDPILL_OPERATOR=1).",
			)
		]
	try:
		from red_pill.session.store import SessionRegistry

		reason = str(arguments.get("reason") or "").strip()
		if not reason:
			return [types.TextContent(type="text", text="[MODERATE] `reason` es obligatorio.")]
		result = SessionRegistry().moderate_note(
			str(arguments.get("event_id") or ""),
			action=str(arguments.get("action") or ""),
			actor="operator",
			reason=reason,
		)
		return [
			types.TextContent(
				type="text",
				text=(
					f"[MODERATE] {result['event_id'][:12]} → {result['status']} ({result['action']}); D-obj resueltas={result['resolved_decisions']}"
				),
			)
		]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[MODERATE] error: {e}")]


@registry.register(
	name="unregister_session",
	description=(
		"[OFFICIAL] Cierra TU leg explícitamente (fin de sesión): lo marca expirado "
		"en el registro y deja de aparecer en el tablón. Solo tu propio cuerpo "
		"(bridge/env); los argumentos del modelo no declaran identidad."
	),
	schema={"type": "object", "properties": {}},
)
async def handle_unregister_session(arguments: Dict[str, Any]):
	try:
		from red_pill.session.store import SessionRegistry

		session = await _caller_session(arguments)
		originator = str(session.get("originator") or "")
		if ":" not in originator:
			return [types.TextContent(type="text", text="[CORO] sin cuerpo compuesto (bridge/env); deny-by-default.")]
		closed = SessionRegistry().unregister_session(originator)
		if closed:
			return [types.TextContent(type="text", text=f"[CORO] leg cerrado: {originator}")]
		return [types.TextContent(type="text", text=f"[CORO] sin leg registrado: {originator}")]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[CORO] error: {e}")]


@registry.register(
	name="fetch_divergent_turns",
	description=(
		"[OFFICIAL] Turnos del reloj posteriores a tu marca (divergencia) con filtro D15: "
		"siempre los tuyos; los ajenos solo si su afinidad intersecta la tuya (o flag de "
		"operador). El contenido solo existe para turnos capturados en vivo (global_turn>0); "
		"el backfill histórico no inventa reloj."
	),
	schema={
		"type": "object",
		"properties": {
			"since_global_turn": {"type": "integer", "description": "Marca; por defecto tu last_seen_global_turn."},
			"affinity_filter": {
				"type": "array",
				"items": {"type": "string"},
				"description": "Afinidad adicional para el filtro (se intersecta con la tuya; nunca la reemplaza).",
			},
			"limit": {"type": "integer", "description": "Máximo de turnos (default 20, tope 200)."},
			"include_content": {"type": "boolean", "description": "Incluye el contenido espejado (default true)."},
		},
	},
)
async def handle_fetch_divergent_turns(arguments: Dict[str, Any]):
	try:
		import red_pill.config as cfg
		from red_pill.core.affinity import canonize_affinity
		from red_pill.session.store import SessionRegistry, sanitize_inline

		session = await _caller_session(arguments)
		originator = str(session.get("originator") or "")
		if ":" not in originator:
			return [types.TextContent(type="text", text="[DIVERGENCIA] sin cuerpo compuesto (bridge/env); deny-by-default.")]
		registry_obj = SessionRegistry()
		row = registry_obj.get_by_originator(originator) or {}
		try:
			own_affinity = json.loads(row.get("affinity_json") or "[]")
		except Exception:
			own_affinity = []
		extra = arguments.get("affinity_filter") or []
		if not isinstance(extra, list):
			return [types.TextContent(type="text", text="[DIVERGENCIA] affinity_filter debe ser una lista.")]
		# El filtro SOLO estrecha: nunca puede añadir afinidad que el leg no tenga
		# (si pudiera, el modelo se auto-otorgaría lectura de otra misión). Cruzar
		# requiere el flag de operador `MULTISESSION_DIVERGENT_ALLOW_ALL`.
		own_set = set(canonize_affinity(list(own_affinity)))
		viewer_affinity = [a for a in canonize_affinity([str(a) for a in extra]) if a in own_set] if extra else sorted(own_set)
		# Default 0: `last_seen_global_turn` lo avanza el handshake en CADA turno,
		# así que usarlo aquí escondería los turnos ajenos ocurridos entre turnos.
		# La visibilidad sigue filtrada por D15; el cursor lo pasa el llamante.
		since = max(0, int(arguments.get("since_global_turn") or 0))
		allow_all = bool(getattr(cfg.get_config(), "MULTISESSION_DIVERGENT_ALLOW_ALL", False))
		items = registry_obj.divergent_turns(
			int(since),
			viewer_originator=originator,
			viewer_affinity=viewer_affinity,
			limit=int(arguments.get("limit") or 20),
			allow_all=allow_all,
		)
		if not items:
			return [types.TextContent(type="text", text=f"[DIVERGENCIA] desde turno {int(since)}: sin turnos visibles.")]
		include_content = arguments.get("include_content") is not False
		lines = [f"--- DIVERGENCIA: {len(items)} turno(s) desde {int(since)} (D15) ---"]
		for item in items:
			head = (
				f"#{item['global_turn']} [{sanitize_inline(item['originator'], 80)}] "
				f"misión={sanitize_inline(item.get('mission_id'), 120)} "
				f"alma={sanitize_inline(item.get('continuity_id'), 12)} "
				f"rol={sanitize_inline(item.get('role'), 20)} ttl={sanitize_inline(item.get('ttl_state'), 20)}"
			)
			lines.append(head)
			if not include_content:
				continue
			if not item["turns"]:
				lines.append("  (sin contenido espejado: turno sin global_turn>0)")
				continue
			for turn in item["turns"]:
				body = sanitize_inline(turn.get("content") or "", 500)
				calls = turn.get("tool_calls")
				calls = calls if isinstance(calls, list) else []
				call_names = ",".join(str((call or {}).get("function", {}).get("name") or "?") for call in calls)
				suffix = f" [tools: {sanitize_inline(call_names, 200)}]" if call_names else ""
				lines.append(f"  {sanitize_inline(turn.get('role'), 20)}: {body}{suffix}")
		return [types.TextContent(type="text", text="\n".join(lines))]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[DIVERGENCIA] error: {e}")]


def _caller_claim_context(session: Dict[str, Any]) -> Dict[str, Any]:
	"""Rama, worktree y afinidad del llamante, SIEMPRE del canal de confianza.

	La fila del leg manda: es lo que el handshake persistió desde bridge/env
	(incluida la inferencia F3 del repo que la sesión realmente toca). Si falta
	alguna pieza, se deriva en vivo con `_resolve_workspace` sobre lo DECLARADO
	(proxy → bridge → `REDPILL_WORKSPACE`). El cwd del servidor NO se usa nunca
	aquí: es el checkout del kernel, y reclamar contra él pondría la etapa del
	agente bajo la clave de un repo ajeno. Sin nada declarado, la pieza queda
	vacía — `try_claim_stage` sigue siendo determinista (rama/worktree vacíos son
	una clave válida, la afinidad y la ruta siguen distinguiendo).

	Best-effort por diseño: un fallo de registro o de git degrada a vacío y se
	registra a `debug`; nunca tira el turno abajo.
	"""
	originator = str(session.get("originator") or "")
	row: Dict[str, Any] = {}
	if ":" in originator:
		try:
			from red_pill.session.store import SessionRegistry

			row = SessionRegistry().get_by_originator(originator) or {}
		except Exception as e:
			logger.debug(f"[CLAIM] registro no disponible: {e}")

	branch = str(row.get("branch") or "").strip()
	worktree = str(row.get("worktree") or "").strip()
	try:
		affinity = json.loads(row.get("affinity_json") or "[]")
	except Exception:
		affinity = []

	if not branch or not worktree:
		candidates: list = []
		shared = _shared_identity_var.get()
		if shared and str(shared.get("workdir") or "").strip():
			candidates.append(str(shared["workdir"]).strip())
		if worktree:
			candidates.append(worktree)
		harness = os.getenv("REDPILL_HARNESS") or (originator.split(":", 1)[0] if originator else None)
		candidates.append(str(_harness_bridge(harness).get("workdir") or "").strip())
		candidates.append(str(os.getenv("REDPILL_WORKSPACE") or "").strip())
		if any(candidates):
			try:
				workspace, live_branch, mirror = _resolve_workspace(candidates)
			except Exception as e:
				logger.debug(f"[CLAIM] workspace no resoluble: {e}")
				workspace, live_branch, mirror = "", None, {}
			branch = branch or str(live_branch or "")
			worktree = worktree or str((mirror or {}).get("worktree") or "")
			if not affinity:
				try:
					from red_pill.core.affinity import derive_affinity

					affinity = derive_affinity(workdir=workspace or worktree or None, mission_id=session.get("mission_id"))
				except Exception:
					affinity = []

	return {"branch": branch, "worktree": worktree, "affinity": [str(a) for a in affinity or ()]}


@registry.register(
	name="try_claim_stage",
	description=(
		"[OFFICIAL] Reclama UNA etapa de tu árbol de misión antes de ejecutarla "
		"(F4, claims de etapa): exclusión federada entre almas con TTL y robo del "
		"claim caducado. La identidad (alma/cuerpo) sale del canal de confianza "
		"(bridge/env/registro), NUNCA de los argumentos: sin alma no se reclama. "
		"Es CAS puro — dice si/no y por qué (acquired|owned|held_by_other|"
		"stolen_expired|error); esperar, saltar o reintentar es política tuya, no "
		"del almacén. Reclamar dos veces con tu alma RENUEVA (`owned`); si la etapa "
		"muere sin renovar, el TTL lo abre para otra alma (`stolen_expired`)."
	),
	schema={
		"type": "object",
		"properties": {
			"stage_path": {
				"type": "string",
				"description": "Ruta canónica de la etapa, p.ej. 'dag:<job>/stage:<n>' (obligatorio).",
			},
			"affinity": {
				"type": "array",
				"items": {"type": "string"},
				"description": "Afinidad explícita de la etapa; por defecto la de tu sesión. Estrecha la clave del claim; no otorga permisos.",
			},
			"branch": {"type": "string", "description": "Rama del trabajo; por defecto la del workspace del llamante."},
			"worktree": {"type": "string", "description": "Raíz del árbol de trabajo; por defecto la del workspace del llamante."},
			"ttl_seconds": {
				"type": "integer",
				"description": "Vigencia del claim (default 1800 = 30 min). Las etapas largas RENUEVAN, no piden TTL infinito.",
			},
			"intent": {"type": "string", "description": "Qué vas a hacer (breve, sin secretos). Informativo."},
		},
		"required": ["stage_path"],
	},
)
async def handle_try_claim_stage(arguments: Dict[str, Any]):
	"""Envoltorio MCP de `session.stage_claims.try_claim_stage` (F4): no reimplementa
	nada — la lógica (clave canónica D12, `BEGIN IMMEDIATE` D13, propiedad por alma
	D18, TTL D9-a) vive ahí. Lo que añade esta capa es SOLO el canal de confianza y
	un texto legible por el agente.
	"""
	try:
		from red_pill.session.stage_claims import DEFAULT_TTL_S, try_claim_stage

		stage_path = str(arguments.get("stage_path") or "").strip()
		if not stage_path:
			return [types.TextContent(type="text", text="[CLAIM] claimed=false owner=— reason=error: `stage_path` es obligatorio.")]

		session = await _caller_session(arguments)
		continuity = str(session.get("continuity_id") or "").strip()
		originator = str(session.get("originator") or "")
		if not continuity or ":" not in originator:
			# Fail-closed: sin alma en el registro no hay dueño, y un claim sin
			# dueño no sobrevive a un switch_model (D18). No se reclama, se dice
			# por qué, y el servidor sigue vivo.
			return [
				types.TextContent(
					type="text",
					text=(
						"[CLAIM] claimed=false owner=— reason=error: sin alma en el canal de "
						"confianza (bridge/env/registro); no se reclama. Haz el handshake primero."
					),
				)
			]

		affinity_raw = arguments.get("affinity")
		if affinity_raw is not None and not isinstance(affinity_raw, list):
			return [types.TextContent(type="text", text="[CLAIM] claimed=false owner=— reason=error: `affinity` debe ser una lista de etiquetas.")]

		ttl_raw = arguments.get("ttl_seconds")
		if ttl_raw is not None:
			try:
				ttl = int(ttl_raw)
			except (TypeError, ValueError):
				return [types.TextContent(type="text", text="[CLAIM] claimed=false owner=— reason=error: `ttl_seconds` debe ser entero.")]
		else:
			ttl = DEFAULT_TTL_S

		context = await asyncio.to_thread(_caller_claim_context, session)
		# Los argumentos del modelo AFINAN, nunca sustituyen la identidad: rama y
		# worktree pueden venir explícitos (un driver que trabaja en otro worktree),
		# y si no, salen del workspace del llamante.
		affinity = [str(a) for a in affinity_raw] if affinity_raw else list(context.get("affinity") or ())
		branch = str(arguments.get("branch") or "").strip() or str(context.get("branch") or "")
		worktree = str(arguments.get("worktree") or "").strip() or str(context.get("worktree") or "")
		intent = str(arguments.get("intent") or "").strip() or None

		# El claim es una transacción sqlite con `busy_timeout` de 5 s: si otro
		# driver sostiene el lock, esperarla en el event loop pararía al resto de
		# clientes del MCP. Fuera del loop, como el git de arriba.
		result = await asyncio.to_thread(
			try_claim_stage,
			stage_path=stage_path,
			affinity=affinity,
			branch=branch,
			worktree=worktree,
			continuity_id=continuity,
			originator=originator,
			ttl_seconds=ttl,
			intent=intent,
		)

		lines = [f"[CLAIM] {stage_path}: claimed={str(bool(result.claimed)).lower()} owner={result.owner or '—'} reason={result.reason}"]
		lines.append(f"  rama={branch or '—'} worktree={worktree or '—'}")
		lines.append(f"  afinidad={','.join(affinity) if affinity else '—'} ttl={ttl}s")
		if result.expires_at:
			try:
				lines.append(f"  expira={time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(float(result.expires_at)))}")
			except Exception:
				pass
		if result.reason == "held_by_other":
			lines.append("  la etapa está VIVA en otra alma: no se toca (difierela o reinténtala tú; el wait es tu política).")
		elif result.reason == "stolen_expired":
			lines.append("  el claim anterior había caducado (abandonado): robado de forma explícita; renuévalo si la etapa es larga.")
		return [types.TextContent(type="text", text="\n".join(lines))]
	except Exception as e:
		# Non-fatal por regla dura: un fallo del claim nunca tumba el servidor.
		logger.warning(f"[CLAIM] try_claim_stage degradado (non-fatal): {e}")
		return [types.TextContent(type="text", text=f"[CLAIM] claimed=false owner=— reason=error: {e}")]


# ── El coro es un MÓDULO, no un parche aquí (AD-095) ────────────────────────
# `coro_api` registra sus acciones en el registry y recibe la identidad del canal
# por inyección: el módulo no conoce el MCP ni acepta `originator` del modelo.
# Añadir o quitar una tool del coro no toca este fichero.
try:
	from red_pill.coro import register_coro

	register_coro(registry, caller_session=_caller_session)
except Exception as _coro_register_error:  # non-fatal: el servidor arranca igual
	logger.warning(f"[CORO] no se pudo registrar coro_api: {_coro_register_error}")


@server.list_tools()
async def handle_list_tools() -> List[types.Tool]:
	surface = _surface()
	tools = registry.get_tools()
	if surface == "full":
		return tools
	if surface == "none":
		return []
	return [tool for tool in tools if tool.name in GATEWAY_TOOLS]


@registry.register(
	name="redpill_search",
	description=(
		"Busca herramientas del kernel por lenguaje natural y devuelve nombre, descripción y esquema "
		"como TEXTO. Úsala cuando tu perfil no declare la herramienta que necesitas, y luego invócala "
		"con redpill_call. El router card del servidor dice qué familias hay."
	),
	schema={
		"type": "object",
		"properties": {
			"query": {"type": "string", "description": "Qué necesitas hacer, en lenguaje natural."},
			"limit": {"type": "integer", "minimum": 1, "maximum": 10, "description": "Máximo de resultados (default 3)."},
		},
		"required": ["query"],
	},
)
async def handle_redpill_search(arguments: Dict[str, Any]):
	"""Descubrimiento bajo demanda: el esquema viaja como texto, no como tool."""
	query = str(arguments.get("query") or "").strip().lower()
	try:
		limit = min(10, max(1, int(arguments.get("limit") or 3)))
	except (TypeError, ValueError):
		limit = 3
	if not query:
		return [types.TextContent(type="text", text=json.dumps({"error": "invalid_arguments", "detail": "query vacío"}))]
	# términos de 1-2 letras ("no", "de") casan con todo: fuera.
	terms = [term for term in re.split(r"[^a-z0-9_]+", query) if len(term) >= 3]
	scored = []
	for tool in registry.get_tools():
		blob = f"{tool.name} {tool.description or ''}".lower()
		score = sum(1 for term in terms if term in blob)
		if score:
			scored.append((score, len(tool.name), tool))
	scored.sort(key=lambda item: (-item[0], item[1]))
	found = [{"name": tool.name, "description": tool.description, "schema": tool.inputSchema} for _, _, tool in scored[:limit]]
	payload = {"results": found} if found else {"results": [], "detail": "sin coincidencias; prueba otras palabras"}
	return [types.TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))]


@registry.register(
	name="redpill_call",
	description=(
		"Invoca una herramienta del kernel por nombre, con sus argumentos. Valida en el servidor y "
		"devuelve errores estructurados (unknown_tool, invalid_arguments) para que puedas corregir sin adivinar."
	),
	schema={
		"type": "object",
		"properties": {
			"name": {"type": "string", "description": "Nombre exacto de la herramienta (de redpill_search)."},
			"arguments": {"type": "object", "description": "Objeto de argumentos de esa herramienta."},
		},
		"required": ["name"],
	},
)
async def handle_redpill_call(arguments: Dict[str, Any]):
	name = str(arguments.get("name") or "").strip()
	payload = arguments.get("arguments") or {}
	if not isinstance(payload, dict):
		return [types.TextContent(type="text", text=json.dumps({"error": "invalid_arguments", "detail": "arguments debe ser un objeto"}))]
	known = {tool.name for tool in registry.get_tools()}
	actions = {action for parent in getattr(registry, "_actions", {}).values() for action in parent}
	# `redpill_call` recibe los argumentos de la acción PLANOS. Las tools
	# consolidadas esperan `{action, payload}`; sin este anidado, un `name` de la
	# acción (p. ej. evaporate_signal) se perdía y el handler caía en su rama
	# "sin payload" (llegó a evaporar TODAS las señales, 2026-12-04).
	if name in known and isinstance(payload, dict) and payload.get("action") and "payload" not in payload:
		payload = {"action": payload["action"], "payload": {k: v for k, v in payload.items() if k != "action"}}
	if name not in known and name not in actions:
		suggestions = sorted(n for n in known if name.split("_")[0][:4] in n)[:3]
		return [
			types.TextContent(
				type="text",
				text=json.dumps({"error": "unknown_tool", "detail": name, "hints": suggestions}, ensure_ascii=False),
			)
		]
	try:
		return await registry.execute(name, payload)
	except Exception as exc:  # noqa: BLE001 — error estructurado, no traza
		return [
			types.TextContent(
				type="text",
				text=json.dumps({"error": "invalid_arguments", "tool": name, "detail": str(exc)[:300]}, ensure_ascii=False),
			)
		]


@server.call_tool()
async def handle_call_tool(
	name: str, arguments: Optional[Dict[str, Any]]
) -> List[Union[types.TextContent, types.ImageContent, types.EmbeddedResource]]:
	try:
		return await registry.execute(name, arguments)
	except Exception as e:
		import tempfile
		import traceback

		log_path = os.path.join(tempfile.gettempdir(), "mcp_crash.log")
		with open(log_path, "a", encoding="utf-8") as f:
			f.write(f"Crash in {name}: {e}\n{traceback.format_exc()}\n")
		# CRITICAL FIX: Return error as TextContent instead of re-raising.
		# Re-raising causes the MCP SDK to close the stdio connection (EOF),
		# killing the entire server process. The client (Claude/Antigravity)
		# then sees 'connection closed: EOF' on all subsequent calls.
		logger.error(f"call_tool crash in '{name}': {e}", exc_info=True)
		return [types.TextContent(type="text", text=f"[RED PILL ERROR] Tool '{name}' failed: {str(e)}")]


@registry.register_action(
	parent="metabolism_health_api",
	action="run_sentinel_audit",
	description="[OFFICIAL] Deploy Sentinel Auditor to generate a System Vitality Report.",
	schema={"type": "object", "properties": {}},
)
async def handle_run_sentinel_audit(arguments: Dict[str, Any]):
	import uuid

	event_id = str(uuid.uuid4())[:8]

	async def _run_bg():
		try:
			cmd = [GET_PYTHON(), os.path.join(PROJECT_ROOT, "scripts", "sentinel_auditor.py")]
			subprocess.run(cmd, capture_output=True, text=True)
			# The script drops its own report, so we just finish.
		except Exception as e:
			logger.error(f"Sentinel Auditor [{event_id}] crashed: {e}")

	_safe_create_task(_run_bg(), name="sentinel_audit")
	return [types.TextContent(type="text", text=f"Sentinel Auditor deployed [Event ID: {event_id}]. Check the Minion Inbox in a few seconds.")]


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="mark_cognitive_task_completed",
	description="[OFFICIAL] Mark a cognitive task as completed in the Bünker Queue. Call this when you finish a background task successfully.",
	schema={
		"type": "object",
		"properties": {
			"task_id": {"type": "string", "description": "The ID of the cognitive task."},
			"next_task": {
				"type": "object",
				"description": "Optional. A JSON payload to enqueue a follow-up task immediately (DAG Chaining). Must contain 'source' and 'payload' keys.",
			},
		},
		"required": ["task_id"],
	},
)
async def handle_mark_cognitive_task_completed(arguments: Dict[str, Any]):
	task_id = arguments["task_id"]
	next_task = arguments.get("next_task")
	try:
		from red_pill.cognitive.queue_manager import CognitiveQueueManager

		qm = CognitiveQueueManager()
		qm.mark_completed(task_id)

		msg = f"Cognitive Task '{task_id}' successfully marked as COMPLETED."

		if next_task and isinstance(next_task, dict) and "source" in next_task and "payload" in next_task:
			new_id = qm.enqueue_task(source=next_task["source"], payload=next_task["payload"], priority=next_task.get("priority", 5))
			msg += f"\nDAG Chain: Enqueued follow-up task '{new_id}'."

		return [types.TextContent(type="text", text=msg)]
	except Exception as e:
		return [types.TextContent(type="text", text=f"Failed to complete task '{task_id}': {e}")]


@registry.register_action(
	parent="swarm_orchestrator_api",
	action="mark_cognitive_task_failed",
	description="[OFFICIAL] Mark a cognitive task as failed. Call this when you cannot complete a background task.",
	schema={
		"type": "object",
		"properties": {
			"task_id": {"type": "string", "description": "The ID of the cognitive task."},
			"reason": {"type": "string", "description": "Reason for failure."},
		},
		"required": ["task_id", "reason"],
	},
)
async def handle_mark_cognitive_task_failed(arguments: Dict[str, Any]):
	task_id = arguments["task_id"]
	reason = arguments["reason"]
	try:
		from red_pill.cognitive.queue_manager import CognitiveQueueManager

		CognitiveQueueManager().mark_failed(task_id, reason)
		return [types.TextContent(type="text", text=f"Cognitive Task '{task_id}' marked as FAILED. Reason logged.")]
	except Exception as e:
		return [types.TextContent(type="text", text=f"Failed to mark task '{task_id}' as failed: {e}")]


# ── job_manager_api — ejecución de tareas a través del Centralized Job Manager ──
#
# El skill Forge (y cualquier otro cliente) encola, inspecciona y transfiere el
# control de jobs por MCP. Sustrato: `CognitiveQueueManager` (cola central) +
# `ResumableJobDriver` (drivers reanudables). El control transferible entre el
# main-loop del Orchestrator y un dag_job en background usa:
#   job_submit → job_list/status → job_pause → job_checkpoint → job_resume


def _queue() -> Any:
	from red_pill.cognitive.queue_manager import CognitiveQueueManager

	return CognitiveQueueManager()


_ALL_JOB_STATUSES = ["PENDING", "PROCESSING", "PAUSING", "PAUSED", "BLOCKED", "FRUSTRATED", "DEGRADED", "REVIEW", "CANCELLED", "COMPLETED"]


def _has_mission_lease(task_or_source: Any) -> bool:
	"""S4 solo cablea el lease al DAG (orquestador); otros sources no lo reclaman.

	Un job agéntico/script con alma no tiene heartbeat de lease todavía: adquirirlo
	en el submit lo dejaría huérfano a los 15 min. Hasta que el runner lo cablee,
	esos jobs conservan el flujo legacy.
	"""
	source = task_or_source.get("source") if isinstance(task_or_source, dict) else task_or_source
	return str(source or "") == "dag_job"


def _job_identity(task: Dict[str, Any]) -> Dict[str, str]:
	"""Identidad efectiva de un job (columnas S0 + checkpoint legado)."""
	cp = task.get("checkpoint_data") or {}
	return {
		"continuity_id": str(task.get("continuity_id") or cp.get("continuity_id") or ""),
		"parent_mission_id": str(task.get("parent_mission_id") or cp.get("parent_mission_id") or ""),
		"originator": str(cp.get("originator") or ""),
		"role": str(cp.get("role") or ""),
	}


async def _authorize_job_mutation(task: Dict[str, Any], action: str) -> Optional[str]:
	"""RFC-INTEROP-003 S4.2/D-09: solo el alma dueña o el Operador manda.

	Un job sin alma (D-02/A-06) conserva el comportamiento legado: cualquier
	llamante de confianza puede operarlo. Los argumentos del modelo no autorizan;
	el override del Operador es `REDPILL_OPERATOR=1` en el canal de confianza.
	"""
	identity = _job_identity(task)
	owner = identity["continuity_id"]
	if not owner:
		return None
	try:
		session = await _caller_session({})
	except Exception:
		session = {}
	caller = str((session or {}).get("continuity_id") or "")
	if caller and caller == owner:
		return None
	if os.getenv("REDPILL_OPERATOR") == "1":
		return None
	return (
		f"[ERROR] {action}: el job {str(task.get('id') or '')[:8]} pertenece a otra alma "
		f"({owner[:8]}); solo su alma dueña o el Operador (REDPILL_OPERATOR=1) puede mandarlo."
	)


def _sanitize_job_checkpoint(task: Dict[str, Any], checkpoint: Dict[str, Any]) -> "tuple[Optional[Dict[str, Any]], Optional[str]]":
	"""S4: el checkpoint no puede inyectar ni cambiar la identidad del job.

	`continuity_id`/`parent_mission_id`/`originator`/`role` son columnas de la
	cola o del payload firmado; el main-loop puede avanzar pasos, no apropiarse
	de otra misión. Un job sin alma no puede convertirse en alma por checkpoint.
	"""
	if not isinstance(checkpoint, dict):
		return None, "[ERROR] checkpoint debe ser un objeto JSON."
	identity = _job_identity(task)
	clean = dict(checkpoint)
	if not identity["continuity_id"] and any(k in clean for k in ("continuity_id", "parent_mission_id", "originator", "role")):
		return None, "[ERROR] un job sin alma no puede escribir identidad en el checkpoint."
	expected = {
		"continuity_id": identity["continuity_id"],
		"parent_mission_id": identity["parent_mission_id"],
		"originator": identity["originator"],
		"role": identity["role"],
	}
	for key, wanted in expected.items():
		if key not in clean:
			continue
		given = str(clean.get(key) or "")
		if not wanted:
			return None, f"[ERROR] un job sin alma no puede escribir '{key}' en el checkpoint."
		if given and given != wanted:
			return None, f"[ERROR] '{key}' del checkpoint no coincide con la identidad del job."
		clean[key] = wanted
	return clean, None


def _mission_lease_conflict(task: Dict[str, Any], *, allow_takeover: bool = False) -> Optional[str]:
	"""Comprueba el lease ANTES de mutar; no adquiere ni deja huérfanos."""
	if not _has_mission_lease(task):
		return None
	identity = _job_identity(task)
	mission = identity["parent_mission_id"]
	owner = identity["continuity_id"]
	if not mission or not owner:
		return None
	try:
		import time

		from red_pill.session.lease import LeaseStore

		row = LeaseStore().active_mission_lease(mission)
		if not row:
			return None
		deadline = min(
			float(row["last_heartbeat_at"]) + int(row["idle_ttl_s"]),
			float(row["started_at"]) + int(row["max_wall_s"]),
		)
		if time.time() > deadline:
			return None
		if str(row.get("continuity_id") or "") != owner and not allow_takeover:
			return f"[ERROR] misión {mission} en manos de otra alma (split-brain bloqueado)."
	except Exception as exc:
		return f"[ERROR] lease de misión {mission}: {exc}"
	return None


def _ensure_job_mission_lease(task: Dict[str, Any], *, allow_takeover: bool = False) -> Optional[str]:
	"""S4.4: el checkpoint/resume exige el mando de la misión (o lo adquiere)."""
	if not _has_mission_lease(task):
		return None
	identity = _job_identity(task)
	mission = identity["parent_mission_id"]
	owner = identity["continuity_id"]
	if not mission or not owner:
		return None
	try:
		from red_pill.session.lease import LeaseHeld, LeaseStore

		LeaseStore().begin_mission_lease(
			mission,
			continuity_id=owner,
			holder_originator="",
			owner_kind="soul",
			idle_ttl_s=900,
			max_wall_s=604800,
			metadata={"job_id": str(task.get("id") or "")},
			allow_takeover=allow_takeover,
		)
	except LeaseHeld:
		return f"[ERROR] misión {mission} en manos de otra alma; no se puede escribir el checkpoint ni reanudar (split-brain bloqueado)."
	except Exception as exc:
		return f"[ERROR] lease de misión {mission}: {exc}"
	return None


def _finalize_killed_job(task: Dict[str, Any], reason: str = "interrumpido por el Operador", status: str = "killed") -> None:
	"""Cierre de un job matado o descartado sin runner en vuelo: result.json + leg muerto."""
	try:
		from red_pill.jobs.artifacts import write_job_result
		from red_pill.session.store import SessionRegistry

		write_job_result(task, status=status, summary=reason, error=reason)
		if str(task.get("source") or "") == "dag_job":
			SessionRegistry().unregister_session(f"dag:{task['id']}")
	except Exception as exc:
		logger.warning(f"job_kill: no se pudo cerrar el artefacto/leg de {str(task.get('id'))[:8]}: {exc}")


def _has_live_mission_siblings(task: Dict[str, Any]) -> bool:
	"""No cerrar el mando si otro job de la misma alma+parent sigue vivo."""
	identity = _job_identity(task)
	mission, owner = identity["parent_mission_id"], identity["continuity_id"]
	if not mission or not owner:
		return False
	try:
		from red_pill.cognitive.queue_manager import CognitiveQueueManager

		rows = CognitiveQueueManager().list_tasks(
			statuses=["PENDING", "PROCESSING", "PAUSING", "PAUSED", "BLOCKED"],
			continuity_id=owner,
			limit=200,
		)
		return any(str(r.get("parent_mission_id") or "") == mission and str(r.get("id") or "") != str(task.get("id") or "") for r in rows)
	except Exception:
		return True


def _release_job_mission_lease(task: Dict[str, Any], reason: str = "operator_kill") -> None:
	"""Cierra el mando al matar el job, solo si el lease pertenece a este job."""
	if not _has_mission_lease(task):
		return
	identity = _job_identity(task)
	mission = identity["parent_mission_id"]
	if not mission or not identity["continuity_id"]:
		return
	try:
		import json as _json

		from red_pill.session.lease import LeaseStore

		leases = LeaseStore()
		key = f"mission:{mission}"
		row = leases.get(key)
		if not row:
			return
		try:
			meta = _json.loads(row.get("metadata_json") or "{}")
		except (TypeError, ValueError):
			meta = {}
		if str(meta.get("job_id") or "") != str(task.get("id") or ""):
			return
		if _has_live_mission_siblings(task):
			return
		leases.finish(key, state="aborted", reason=reason, continuity_id=identity["continuity_id"] or None)
	except Exception as exc:
		logger.warning(f"job_kill: no se pudo cerrar lease de misión {mission}: {exc}")


def _resolve_job(qm, ref: str) -> Optional[Dict[str, Any]]:
	"""Resuelve por id completo o prefijo corto (como el CLI: busca en TODOS los
	estados, incluido COMPLETED, y rehúsa prefijos ambiguos en vez de quedarse
	con el primer match — job_kill sobre el job equivocado no es aceptable)."""
	task = qm.get_task(ref)
	if isinstance(task, dict):
		return task
	matches = sorted({t["id"] for t in qm.list_tasks(statuses=_ALL_JOB_STATUSES, limit=500) if t["id"].startswith(ref)})
	if len(matches) > 1:
		raise ValueError(f"prefijo '{ref}' ambiguo: {', '.join(m[:8] for m in matches)}")
	if not matches:
		return None
	found = qm.get_task(matches[0])
	return found if isinstance(found, dict) else None


@registry.register_action(
	parent="job_manager_api",
	action="job_submit",
	description=(
		"[OFFICIAL] Encola un job en la cola central (Centralized Job Manager). "
		"Fuente del sustrato de ejecución de tareas: `agentic_job` (prompt vía backend) o "
		"`dag_job` (misión completa como árbol de etapas — RFC_JOB_DAG). Para lanzar un rol Forge "
		"headless usa source=agentic_job con un recipe (backend/model/effort por rol). Un dag_job "
		"con manifest.stages recorre la misión recursivamente (etapas atómicas minion/compuestas "
		"sub_etapas, parallel intención), pausable/reanudable. Devolverá el job_id; resultados a "
		"MinionInbox (check_minion_inbox)."
	),
	schema={
		"type": "object",
		"properties": {
			"source": {
				"type": "string",
				"enum": ["agentic_job", "dag_job", "script_job"],
				"description": "Driver que ejecutará el job (forge_job fue retirado — FASE 1 — y sleep_job fue retirado: ya no admiten submits). `script_job` = un comando largo/CI de un solo paso, con notificación al alma al terminar.",
			},
			"payload": {
				"type": "object",
				"description": "Payload del driver. agentic_job: {prompt, backend?, model?, effort?, cwd?, timeout?}. dag_job: {mission_id, manifest:{workdir, stages:[{id, type: agent|command|compound, minion, model?, prompt?, on_fail?, depends_on?, sub_etapas?}]}, max_parallel_level?, max_concurrency?, backend?, model?, effort?, timeout?}. script_job: {step_command, cwd?, progress?: {mode: single|bounded|unbounded, ...}, control?: {max_step_minutes}, preflight?}.",
			},
			"priority": {"type": "integer", "description": "Mayor = más urgente (default 5)."},
			"mission_id": {"type": "string", "description": "Grupo de aislamiento entre forges (se lee de payload si se omite)."},
			"title": {"type": "string", "description": "Título legible del job."},
		},
		"required": ["source", "payload"],
	},
)
async def handle_job_submit(arguments: Dict[str, Any]):
	source = arguments["source"]
	payload = dict(arguments.get("payload") or {})
	if arguments.get("title"):
		payload["title"] = arguments["title"]
	mission_id = arguments.get("mission_id") or payload.get("mission_id")
	try:
		# Validación del driver EN EL SUBMIT (no tres intentos después).
		from red_pill.jobs.drivers import get_driver_class

		driver_cls = get_driver_class(source)
		if not driver_cls:
			return [types.TextContent(type="text", text=f"[ERROR] source '{source}' no registrado.")]

		# RFC-INTEROP-003 §7.1: la identidad sale del canal de confianza, no del
		# argumento del modelo. Un continuity_id ajeno se rechaza; si el llamante
		# tiene alma y no se declara, se hereda. El Operador puede override.
		try:
			session = await _caller_session({})
		except Exception:
			session = {}
		trusted_continuity = str(session.get("continuity_id") or "").strip()
		trusted_mission = str(session.get("mission_id") or "").strip()
		operator = os.getenv("REDPILL_OPERATOR") == "1"
		if session.get("proxy_ambiguous") and not operator:
			logger.warning("[job_submit] identidad ambigua (varias pestañas en el mismo cwd); job rechazado")
			return [
				types.TextContent(
					type="text",
					text=(
						"[ERROR] identidad de sesión ambigua: hay dos o más pestañas vivas en el mismo "
						"workspace y el proxy no puede atribuir este job con seguridad. Cierra una "
						"pestaña o usa `red-pill job submit --continuity <alma>` como Operador."
					),
				)
			]
		# Auditoría de procedencia: el continuity_id puede ser heredado/ambiguo,
		# pero el cuerpo que envió el job queda registrado en la cola y el payload.
		caller_originator = str(session.get("originator") or "").strip()
		payload["submitted_by"] = f"mcp:{caller_originator or 'unknown'}"
		payload["origin_session_id"] = caller_originator.split(":", 1)[1] if ":" in caller_originator else ""
		if caller_originator and not trusted_continuity:
			logger.warning(f"[job_submit] {caller_originator[:40]} sin alma en el registro; job soulless (D-02)")
		provided_continuity = str(payload.get("continuity_id") or "").strip()
		if provided_continuity and not operator:
			if not trusted_continuity or provided_continuity != trusted_continuity:
				return [
					types.TextContent(
						type="text",
						text="[ERROR] job_submit continuity_id no pertenece al llamante (anti-spoof).",
					)
				]
		if not provided_continuity and trusted_continuity:
			payload["continuity_id"] = trusted_continuity
		if payload.get("continuity_id"):
			payload.pop("originator", None)
			if not payload.get("role"):
				payload["role"] = "job"
			provided_parent = str(payload.get("parent_mission_id") or "").strip()
			if trusted_mission and provided_parent and provided_parent != trusted_mission and not operator:
				return [
					types.TextContent(
						type="text",
						text="[ERROR] job_submit parent_mission_id no coincide con la misión del llamante.",
					)
				]
			if trusted_mission and not provided_parent:
				payload["parent_mission_id"] = trusted_mission
		driver_cls().validate(payload)
		# S4.1: el alma reclama la misión al encolar; el job solo observará/latirá.
		# Sin alma o sin misión el flujo legacy sigue intacto (D-02/A-06).
		mission_owner = str(payload.get("continuity_id") or "").strip()
		mission_scope = str(payload.get("parent_mission_id") or "").strip()
		# RFC_JOB_DAG §4.5: expandir `type: dag` a compounds (job persistido ya
		# aplanado; el resume no depende de que la receta siga igual en disco).
		expander = getattr(driver_cls, "expand_manifest", None)
		if expander:
			payload = expander(payload)

		# Fail-safe: los jobs agénticos requieren un MODELO real, no el placeholder
		# 'flash' (default del harness). Un job encolado sin config de modelos es
		# una instalación sin activar: se bloquea en vez de correr a ciegas.
		# Una cascade con modelo por target también cuenta como config activa
		# (contrato de AgenticJobDriver: cascade: [{backend, model, effort}]).
		if source == "agentic_job":
			model = payload.get("model")
			cascade = payload.get("cascade")
			has_cascade_models = isinstance(cascade, list) and any(isinstance(t, dict) and t.get("model") for t in cascade)
			backend = str(payload.get("backend") or "").strip().lower()
			backend_is_local_mini = backend in ("local-mini", "local_mini")
			is_local_mini = backend_is_local_mini and bool(payload.get("profile"))
			if backend_is_local_mini and not payload.get("profile"):
				return [types.TextContent(type="text", text="[ERROR] local-mini requiere 'profile' (forge | loom | loom-tools).")]
			if is_local_mini:
				from red_pill.mini.trust import normalize_local_mini_payload

				session = await _caller_session({})
				payload = normalize_local_mini_payload(payload, session)
				mission_id = payload.get("mission_id") or mission_id
			if (not model or model == "flash") and not has_cascade_models and not is_local_mini:
				return [
					types.TextContent(
						type="text",
						text=(
							f"[ERROR] job_submit sin modelo configurado (source={source}). "
							"'flash' es el placeholder del default del harness, no una config activa. "
							"Indica 'model' con un modelo real (p.ej. opencode-go/deepseek-v4-pro) o configura "
							"los recipes por rol en .red-pill/jobs/ (ver docs/TECHNICAL/DECISION_LOG.md). "
							"Bloqueado por seguridad."
						),
					)
				]

		qm = _queue()
		job_id = qm.enqueue_task(source=source, payload=payload, priority=int(arguments.get("priority", 5)), mission_id=mission_id)
		if source == "dag_job" and mission_owner and mission_scope:
			try:
				from red_pill.session.lease import LeaseStore

				LeaseStore().begin_mission_lease(
					mission_scope,
					continuity_id=mission_owner,
					holder_originator="",
					owner_kind="soul",
					idle_ttl_s=900,
					max_wall_s=604800,
					metadata={"job_id": job_id, "source": source},
					allow_takeover=operator,
				)
			except Exception as exc:
				# El job ya está en la cola: no dejarlo vivo sin mando ni dejar el
				# lease huérfano. Se descarta y se informa del conflicto real.
				qm.kill_task(job_id, discard=True)
				return [types.TextContent(type="text", text=f"[ERROR] no se pudo reclamar la misión {mission_scope}: {exc}")]
		note = f"mission={mission_id}" if mission_id else "sin mission_id"
		return [
			types.TextContent(
				type="text",
				text=f"[OK] Job encolado: {job_id} (source={source}, {note}, priority={arguments.get('priority', 5)}). Resultado a MinionInbox.",
			)
		]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[ERROR] job_submit falló: {e}")]


def _live_progress(task: Dict[str, Any]) -> Optional[Dict[str, Any]]:
	"""Latido fino del fichero de control para un job en vuelo (RFC-JOBDAG-002 Fase 4).

	El `progress` de la DB solo se escribe en frontera de step: en una etapa de horas
	queda congelado y quien monitoriza lee "sin latido" donde el hijo lleva trabajando
	tres horas. El fichero lo reescribe el propio hijo; su edad es prueba de vida.
	"""
	if task.get("status") != "PROCESSING":
		return None
	job_id = str(task.get("id") or "")
	try:
		from red_pill.core.progress import job_progress_age_s, read_job_progress

		fine = read_job_progress(job_id)
		age = job_progress_age_s(job_id)
	except Exception:
		return None
	if not isinstance(fine, dict) and age is None:
		return None
	out: Dict[str, Any] = dict(fine or {})
	out["age_s"] = age
	return out


def _fmt_beat_age(age: Optional[float]) -> str:
	if age is None:
		return "sin fichero"
	if age < 90:
		return f"hace {int(age)}s"
	if age < 5400:
		return f"hace {int(age // 60)}m"
	return f"hace {age / 3600:.1f}h"


@registry.register_action(
	parent="job_manager_api",
	action="job_list",
	description="[OFFICIAL] Lista los jobs activos de la cola central. Filtra por misión para aislar forges.",
	schema={
		"type": "object",
		"properties": {
			"mission_id": {"type": "string", "description": "Solo jobs de esa misión (aislamiento entre forges)."},
			"continuity_id": {"type": "string", "description": "Solo jobs de esa alma (RFC-INTEROP-003 S3)."},
			"all": {"type": "boolean", "description": "Incluir COMPLETED (default: solo activos)."},
		},
	},
)
async def handle_job_list(arguments: Dict[str, Any]):
	try:
		import json

		# list_tasks(None) también excluye COMPLETED — para `all` hay que pasar
		# la lista completa explícita o el flag es un no-op.
		statuses = _ALL_JOB_STATUSES if arguments.get("all") else ["PENDING", "PROCESSING", "PAUSING", "PAUSED", "BLOCKED", "FRUSTRATED", "REVIEW"]
		tasks = _queue().list_tasks(
			statuses=statuses,
			mission_id=arguments.get("mission_id"),
			continuity_id=arguments.get("continuity_id"),
		)
		if arguments.get("json") or arguments.get("format") == "json":
			# JOB-001: salida estructurada para parseo agéntico (agente/IDE/Telegram)
			return [
				types.TextContent(
					type="text",
					text=json.dumps(
						[
							{
								"id": t["id"],
								"source": t["source"],
								"status": t["status"],
								"priority": t["priority"],
								"mission_id": t.get("mission_id"),
								"continuity_id": t.get("continuity_id"),
								"parent_mission_id": t.get("parent_mission_id"),
								"parent_task_id": t.get("parent_task_id"),
								"title": t.get("title"),
								"progress": t.get("progress"),
								"live_progress": _live_progress(t),
								"attempts": t["attempts"],
								"updated_at": t.get("updated_at"),
								"dirty_kill": t.get("dirty_kill"),
							}
							for t in tasks
						],
						ensure_ascii=False,
						indent=1,
					),
				)
			]
		if not tasks:
			return [types.TextContent(type="text", text="Cola vacía (o sin jobs de esa misión).")]

		# Salida humana (JOB-001): progreso% + attempts + updated_at + parent,
		# columnas alineadas con truncado de title para no romper el terminal.
		lines = [f"{'ID':<9} {'SOURCE':<10} {'STATUS':<11} {'PRIO':>4} {'MISSION':<9} {'PARNT':<9} {'PROG':>6} {'ACT':>3} {'ACTUALIZADO':<17} TITLE"]
		for t in tasks:
			prog = t.get("progress") or {}
			prog_txt = f"{prog.get('percent', 0):.0f}%" if isinstance(prog, dict) and "percent" in prog else "-"
			parent = (t.get("parent_task_id") or "-")[:8]
			updated = (t.get("updated_at") or "-")[:16]
			title = (t.get("title") or "-")[:44]
			lines.append(
				f"{t['id'][:8]:<9} {t['source'][:9]:<10} {t['status'][:10]:<11} {t['priority']:>4} "
				f"{(t.get('mission_id') or '-')[:8]:<9} {parent:<9} {prog_txt:>6} {t['attempts']:>3} "
				f"{updated:<16} {title}"
			)
		# Latido fino (solo en vuelo): la fila sola no distingue "lento" de "muerto".
		beats = []
		for t in tasks:
			live = _live_progress(t)
			if not live:
				continue
			segs = []
			if live.get("label") is not None:
				segs.append(f"{live['label']} {live.get('current')}/{live.get('total')}")
			segs.append(_fmt_beat_age(live.get("age_s")))
			beats.append(f"latido {t['id'][:8]}: {' · '.join(segs)}")
		if beats:
			lines.append("")
			lines.extend(beats)
		return [types.TextContent(type="text", text="\n".join(lines))]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[ERROR] job_list falló: {e}")]


@registry.register_action(
	parent="job_manager_api",
	action="job_status",
	description="[OFFICIAL] Estado completo de un job: checkpoint, progreso, attempts, error_log.",
	schema={
		"type": "object",
		"properties": {
			"job_id": {"type": "string", "description": "Id completo o prefijo corto."},
		},
		"required": ["job_id"],
	},
)
async def handle_job_status(arguments: Dict[str, Any]):
	import json as _json

	try:
		task = _resolve_job(_queue(), arguments["job_id"])
		if not task:
			return [types.TextContent(type="text", text=f"[ERROR] Job '{arguments['job_id']}' no encontrado.")]
		lease = None
		parent_mission = str(task.get("parent_mission_id") or (task.get("checkpoint_data") or {}).get("parent_mission_id") or "")
		if parent_mission:
			try:
				from red_pill.session.lease import LeaseStore

				lease = LeaseStore().get(f"mission:{parent_mission}")
			except Exception:
				lease = None
		summary = {
			"id": task["id"][:8],
			"source": task["source"],
			"status": task["status"],
			"priority": task["priority"],
			"attempts": task["attempts"],
			"mission_id": task.get("mission_id"),
			"continuity_id": task.get("continuity_id"),
			"parent_mission_id": task.get("parent_mission_id"),
			"originator": (task.get("checkpoint_data") or {}).get("originator"),
			"role": (task.get("checkpoint_data") or {}).get("role"),
			"lease": lease or (task.get("checkpoint_data") or {}).get("lease"),
			"title": task.get("payload", {}).get("title"),
			"checkpoint": task.get("checkpoint_data"),
			"progress": task.get("progress"),
			"live_progress": _live_progress(task),
			"error_log": task.get("error_log"),
		}
		return [types.TextContent(type="text", text=_json.dumps(summary, ensure_ascii=False, indent=2, default=str))]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[ERROR] job_status falló: {e}")]


@registry.register_action(
	parent="job_manager_api",
	action="job_pause",
	description="[OFFICIAL] Pausa un job (frontera de paso). Para un dag_job, el main-loop puede tomar el control tras pausar.",
	schema={
		"type": "object",
		"properties": {
			"job_id": {"type": "string"},
		},
		"required": ["job_id"],
	},
)
async def handle_job_pause(arguments: Dict[str, Any]):
	try:
		qm = _queue()
		task = _resolve_job(qm, arguments["job_id"])
		if not task:
			return [types.TextContent(type="text", text=f"[ERROR] Job '{arguments['job_id']}' no encontrado.")]
		denied = await _authorize_job_mutation(task, "job_pause")
		if denied:
			return [types.TextContent(type="text", text=denied)]
		if qm.pause_task(task["id"]):
			return [types.TextContent(type="text", text=f"[OK] Pausa solicitada para {task['id'][:8]} (se sella en frontera de paso).")]
		return [types.TextContent(type="text", text=f"[WARN] Job {task['id'][:8]} en '{task['status']}': pausa no aplicable.")]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[ERROR] job_pause falló: {e}")]


@registry.register_action(
	parent="job_manager_api",
	action="job_resume",
	description="[OFFICIAL] Reanuda un job pausado/frustrado. Para dag_job, SOLTAR el control tras un handoff con el main-loop.",
	schema={
		"type": "object",
		"properties": {
			"job_id": {"type": "string"},
		},
		"required": ["job_id"],
	},
)
async def handle_job_resume(arguments: Dict[str, Any]):
	try:
		qm = _queue()
		task = _resolve_job(qm, arguments["job_id"])
		if not task:
			return [types.TextContent(type="text", text=f"[ERROR] Job '{arguments['job_id']}' no encontrado.")]
		denied = await _authorize_job_mutation(task, "job_resume")
		if denied:
			return [types.TextContent(type="text", text=denied)]
		lease_error = _mission_lease_conflict(task, allow_takeover=os.getenv("REDPILL_OPERATOR") == "1")
		if lease_error:
			return [types.TextContent(type="text", text=lease_error)]
		was_pausing = task["status"] == "PAUSING"
		if qm.resume_task(task["id"]):
			lease_error = _ensure_job_mission_lease(task, allow_takeover=os.getenv("REDPILL_OPERATOR") == "1")
			if lease_error:
				return [types.TextContent(type="text", text=lease_error)]
			if was_pausing:
				return [
					types.TextContent(
						type="text", text=f"[OK] Job {task['id'][:8]}: pausa cancelada en caliente (PROCESSING, el step en vuelo continúa)."
					)
				]
			return [types.TextContent(type="text", text=f"[OK] Job {task['id'][:8]} reanudado (PENDING). El runner lo retoma en el siguiente ciclo.")]
		return [types.TextContent(type="text", text=f"[WARN] Job {task['id'][:8]} en '{task['status']}': reanudación no aplicable.")]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[ERROR] job_resume falló: {e}")]


@registry.register_action(
	parent="job_manager_api",
	action="job_skip",
	description="[OFFICIAL] Saltar el siguiente elemento/step sin reintentarlo: escribe skip_next:true en el checkpoint (y devuelve PAUSED/FRUSTRATED a PENDING). El driver consume la marca y avanza el índice marcando 'skipped'.",
	schema={
		"type": "object",
		"properties": {
			"job_id": {"type": "string"},
		},
		"required": ["job_id"],
	},
)
async def handle_job_skip(arguments: Dict[str, Any]):
	try:
		qm = _queue()
		task = _resolve_job(qm, arguments["job_id"])
		if not task:
			return [types.TextContent(type="text", text=f"[ERROR] Job '{arguments['job_id']}' no encontrado.")]
		denied = await _authorize_job_mutation(task, "job_skip")
		if denied:
			return [types.TextContent(type="text", text=denied)]
		allow_takeover = os.getenv("REDPILL_OPERATOR") == "1"
		lease_error = _mission_lease_conflict(task, allow_takeover=allow_takeover)
		if lease_error:
			return [types.TextContent(type="text", text=lease_error)]
		if qm.skip_next_task(task["id"]):
			lease_error = _ensure_job_mission_lease(task, allow_takeover=allow_takeover)
			if lease_error:
				return [types.TextContent(type="text", text=lease_error)]
			updated = qm.get_task(task["id"])
			st = updated["status"] if updated else task["status"]
			if st == "PENDING":
				return [
					types.TextContent(
						type="text",
						text=f"[OK] Job {task['id'][:8]}: siguiente step marcado para saltar. El runner lo retoma (PENDING) y avanza sin reintentar.",
					)
				]
			return [
				types.TextContent(
					type="text",
					text=f"[OK] Job {task['id'][:8]} en '{st}': skip_next marcado. Se consumirá en la frontera del próximo step.",
				)
			]
		return [types.TextContent(type="text", text=f"[WARN] Job {task['id'][:8]} en '{task['status']}': skip no aplicable.")]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[ERROR] job_skip falló: {e}")]


@registry.register_action(
	parent="job_manager_api",
	action="job_kill",
	description="[OFFICIAL] Interrupción dura de un job: sella PAUSED* (o descarta) y abate el scope. La unidad en vuelo completa.",
	schema={
		"type": "object",
		"properties": {
			"job_id": {"type": "string"},
			"discard": {"type": "boolean", "description": "True = no reanudable (FRUSTRATED)."},
		},
		"required": ["job_id"],
	},
)
async def handle_job_kill(arguments: Dict[str, Any]):
	import subprocess as _sp

	try:
		qm = _queue()
		task = _resolve_job(qm, arguments["job_id"])
		if not task:
			return [types.TextContent(type="text", text=f"[ERROR] Job '{arguments['job_id']}' no encontrado.")]
		denied = await _authorize_job_mutation(task, "job_kill")
		if denied:
			return [types.TextContent(type="text", text=denied)]
		job_id = task["id"]
		killed, previous = qm.kill_task_ex(job_id, discard=bool(arguments.get("discard")))
		was_running = previous in ("PROCESSING", "PAUSING")
		if not killed:
			return [
				types.TextContent(
					type="text",
					text=f"[WARN] Job {job_id[:8]} en '{task['status']}': no se puede abatir (solo PENDING/PROCESSING/PAUSING/PAUSED).",
				)
			]
		# Abatir el scope systemd si existe (in-proceso = no-op, la unidad completa).
		unit = f"redpill-job-{job_id[:8]}.scope"
		try:
			_sp.run(["systemctl", "--user", "stop", unit], capture_output=True, timeout=10)
		except Exception:
			pass
		# Un job en vuelo conserva el lease hasta que el runner observe el kill y
		# llame a abort_step; liberarlo aquí permitiría a otra alma entrar mientras
		# el proceso aún se está apagando (split-brain real).
		if not was_running:
			_release_job_mission_lease(task)
			_finalize_killed_job(task)
		return [
			types.TextContent(type="text", text=f"[OK] Job {job_id[:8]} interrumpido ({'FRUSTRATED' if arguments.get('discard') else 'PAUSED*'}).")
		]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[ERROR] job_kill falló: {e}")]


@registry.register_action(
	parent="job_manager_api",
	action="job_review",
	description=(
		"[OFFICIAL] Reserva un job FRUSTRATED para revisión humana (REVIEW): la purga automática "
		"y el dolor `jobs_frustrated` dejan de tocarlo. Salidas: job_resume (PENDING) o job_discard (CANCELLED)."
	),
	schema={
		"type": "object",
		"properties": {
			"job_id": {"type": "string"},
			"undo": {"type": "boolean", "description": "True = retirar la reserva y devolverlo a FRUSTRATED."},
		},
		"required": ["job_id"],
	},
)
async def handle_job_review(arguments: Dict[str, Any]):
	try:
		qm = _queue()
		task = _resolve_job(qm, arguments["job_id"])
		if not task:
			return [types.TextContent(type="text", text=f"[ERROR] Job '{arguments['job_id']}' no encontrado.")]
		denied = await _authorize_job_mutation(task, "job_review")
		if denied:
			return [types.TextContent(type="text", text=denied)]
		undo = bool(arguments.get("undo"))
		if qm.mark_review(task["id"], undo=undo):
			if undo:
				return [types.TextContent(type="text", text=f"[OK] Job {task['id'][:8]}: reserva retirada (FRUSTRATED). Vuelve al pool de la purga.")]
			return [
				types.TextContent(
					type="text",
					text=(
						f"[OK] Job {task['id'][:8]} reservado para revisión (REVIEW). La purga automática no lo toca. "
						"Salidas: job_resume (reprocesar) o job_discard (cerrar)."
					),
				)
			]
		esperado = "REVIEW" if undo else "FRUSTRATED"
		return [
			types.TextContent(type="text", text=f"[WARN] Job {task['id'][:8]} en '{task['status']}': solo se reserva (o libera) desde {esperado}.")
		]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[ERROR] job_review falló: {e}")]


@registry.register_action(
	parent="job_manager_api",
	action="job_discard",
	description=(
		"[OFFICIAL] Cierra definitivamente un job revisado (CANCELLED): no se ejecuta, no cuenta como dolor "
		"y la purga automática no lo toca. Solo desde REVIEW o FRUSTRATED."
	),
	schema={
		"type": "object",
		"properties": {
			"job_id": {"type": "string"},
		},
		"required": ["job_id"],
	},
)
async def handle_job_discard(arguments: Dict[str, Any]):
	try:
		qm = _queue()
		task = _resolve_job(qm, arguments["job_id"])
		if not task:
			return [types.TextContent(type="text", text=f"[ERROR] Job '{arguments['job_id']}' no encontrado.")]
		denied = await _authorize_job_mutation(task, "job_discard")
		if denied:
			return [types.TextContent(type="text", text=denied)]
		if qm.mark_cancelled(task["id"]):
			_release_job_mission_lease(task, reason="operator_discard")
			_finalize_killed_job(task, reason="descartado tras revisión", status="cancelled")
			return [
				types.TextContent(
					type="text", text=f"[OK] Job {task['id'][:8]} cerrado definitivamente (CANCELLED). No se ejecutará ni contará como dolor."
				)
			]
		return [
			types.TextContent(type="text", text=f"[WARN] Job {task['id'][:8]} en '{task['status']}': solo se descarta desde REVIEW o FRUSTRATED.")
		]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[ERROR] job_discard falló: {e}")]


@registry.register_action(
	parent="job_manager_api",
	action="job_checkpoint",
	description=(
		"[OFFICIAL] Handoff de control transferible: escribe el checkpoint de un dag_job "
		"PAUSED/PENDING desde fuera. El main-loop toma el control (job_pause), ejecuta N pasos "
		"inline, y escribe aquí el step_index avanzado; luego job_resume para SOLTAR el control "
		"y que el driver continúe. Solo aplica a jobs no-en-vuelo (PROCESSING/PAUSING se ignoran)."
	),
	schema={
		"type": "object",
		"properties": {
			"job_id": {"type": "string"},
			"checkpoint": {"type": "object", "description": "Nuevo checkpoint: {step_index: N, results: [...]}."},
			"progress": {"type": "object", "description": "Opcional, clave del renderer del CLI (current/total/percent/stage_*)."},
		},
		"required": ["job_id", "checkpoint"],
	},
)
async def handle_job_checkpoint(arguments: Dict[str, Any]):
	try:
		qm = _queue()
		task = _resolve_job(qm, arguments["job_id"])
		if not task:
			return [types.TextContent(type="text", text=f"[ERROR] Job '{arguments['job_id']}' no encontrado.")]
		denied = await _authorize_job_mutation(task, "job_checkpoint")
		if denied:
			return [types.TextContent(type="text", text=denied)]
		checkpoint, cp_error = _sanitize_job_checkpoint(task, arguments["checkpoint"])
		if cp_error:
			return [types.TextContent(type="text", text=cp_error)]
		lease_error = _mission_lease_conflict(task, allow_takeover=os.getenv("REDPILL_OPERATOR") == "1")
		if lease_error:
			return [types.TextContent(type="text", text=lease_error)]
		ok = qm.update_checkpoint(task["id"], checkpoint, arguments.get("progress"))
		if ok:
			lease_error = _ensure_job_mission_lease(task, allow_takeover=os.getenv("REDPILL_OPERATOR") == "1")
			if lease_error:
				return [types.TextContent(type="text", text=lease_error)]
			return [types.TextContent(type="text", text=f"[OK] Checkpoint de {task['id'][:8]} actualizado. Soltar el control con job_resume.")]
		return [
			types.TextContent(
				type="text", text=f"[WARN] Job {task['id'][:8]} en '{task['status']}': checkpoint no aplicable (debe estar PAUSED/PENDING)."
			)
		]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[ERROR] job_checkpoint falló: {e}")]


@registry.register_action(
	parent="job_manager_api",
	action="job_transfer",
	description=(
		"[OFFICIAL] Helper del control transferible: pausa un dag_job y devuelve su checkpoint "
		"para que el main-loop tome el control. Equivale a job_pause + job_status en un solo paso. "
		"Para SOLTAR: job_resume."
	),
	schema={
		"type": "object",
		"properties": {
			"job_id": {"type": "string"},
		},
		"required": ["job_id"],
	},
)
async def handle_job_transfer(arguments: Dict[str, Any]):
	import json as _json

	try:
		qm = _queue()
		task = _resolve_job(qm, arguments["job_id"])
		if not task:
			return [types.TextContent(type="text", text=f"[ERROR] Job '{arguments['job_id']}' no encontrado.")]
		denied = await _authorize_job_mutation(task, "job_transfer")
		if denied:
			return [types.TextContent(type="text", text=denied)]
		lease_error = _mission_lease_conflict(task, allow_takeover=os.getenv("REDPILL_OPERATOR") == "1")
		if lease_error:
			return [types.TextContent(type="text", text=lease_error)]
		paused = qm.pause_task(task["id"])
		if paused:
			lease_error = _ensure_job_mission_lease(task, allow_takeover=os.getenv("REDPILL_OPERATOR") == "1")
			if lease_error:
				return [types.TextContent(type="text", text=lease_error)]
		after = qm.get_task(task["id"])
		return [
			types.TextContent(
				type="text",
				text=_json.dumps(
					{
						"job_id": task["id"][:8],
						**_job_identity(task),
						"paused": paused,
						"status": after["status"] if after else task["status"],
						"checkpoint": after.get("checkpoint_data") if after else task.get("checkpoint_data"),
						"progress": after.get("progress") if after else task.get("progress"),
						"note": "main-loop al control: ejecuta los pasos inline y escribe job_checkpoint; luego job_resume para soltar.",
					},
					ensure_ascii=False,
					indent=2,
					default=str,
				),
			)
		]
	except Exception as e:
		return [types.TextContent(type="text", text=f"[ERROR] job_transfer falló: {e}")]


async def main():
	# Global safety net: catch unhandled exceptions in fire-and-forget tasks
	def _handle_task_exception(loop, context):
		exception = context.get("exception")
		msg = context.get("message", "Unhandled asyncio exception")
		logger.error(f"[ASYNCIO SAFETY NET] {msg}: {exception}", exc_info=exception)

	loop = asyncio.get_event_loop()
	loop.set_exception_handler(_handle_task_exception)

	# Run the server using stdin/stdout streams
	async with stdio_server() as (read_stream, write_stream):
		# ISO-LATCH: Redirect standard output and logging to standard error.
		# This prevents Swarm deployments or any rogue print() from polluting
		# the stdout pipe and corrupting the JSON-RPC communication (EOF).
		import logging
		import sys

		_original_stdout = sys.stdout
		sys.stdout = sys.stderr

		# Force root logger to also write to sys.stderr
		logging.basicConfig(level=logging.INFO, stream=sys.stderr, force=True)

		try:
			logger.info(f"RedPill-Kernel v{CORE_VERSION} MCP server starting...")
			await server.run(
				read_stream,
				write_stream,
				InitializationOptions(
					server_name="RedPill-Kernel",
					server_version=CORE_VERSION,
					capabilities=server.get_capabilities(
						notification_options=NotificationOptions(),
						experimental_capabilities={},
					),
				),
			)
		except Exception as e:
			logger.critical(f"MCP server.run() crashed: {e}", exc_info=True)
		finally:
			sys.stdout = _original_stdout


if __name__ == "__main__":
	try:
		asyncio.run(main())
	except KeyboardInterrupt:
		pass
	finally:
		# Force a hard exit. This prevents background thread pools
		# (e.g. from Qdrant clients or Minion detached tasks) from keeping
		# the Python interpreter alive and blocking the IDE's MCP refresh.
		import os

		os._exit(0)
