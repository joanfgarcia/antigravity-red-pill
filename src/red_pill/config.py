"""
Red Pill Foundation — Configuration Layer (v6.2.0)

Cascade Order (lowest → highest priority):
	1. Foundation field defaults (baked into RedPillConfig)
	2. User .env file  (loaded via pydantic-settings)
	3. Enterprise read-only overrides (injected once at boot via set_enterprise_overrides)

Usage:
	import red_pill.config as cfg
	cfg.QDRANT_HOST          # module-level aliases (backward-compat)
	cfg.get_config()         # typed RedPillConfig instance
	cfg.set_enterprise_overrides({"CERBERUS_TOKEN": "..."})  # Enterprise boot
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import warnings
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Dict, List, Literal, Optional

import yaml
from pydantic import AliasChoices, BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from red_pill.core.paths import _assert_not_production_runtime, get_config_dir, get_db_dir, get_models_dir, get_state_dir, migrate_legacy_xdg_config

migrate_legacy_xdg_config()


# Resolve paths early for execution isolation (Agentic Self-Assembly)
_APP_ROOT = os.getenv("APP_ROOT", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
_WORKSPACE_ROOT = os.path.expanduser(os.getenv("WORKSPACE_ROOT", os.path.dirname(_APP_ROOT)))

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}

# Helper: detect container engine


def _detect_container_engine() -> str:
	if shutil.which("podman"):
		return "podman"
	if shutil.which("docker"):
		return "docker"
	return "podman"  # Bünker v6 default


# Helper: load affect multipliers from YAML


def _load_affect_multipliers(model_name: str) -> dict:
	try:
		current_dir = os.path.dirname(os.path.abspath(__file__))
		yml_path = os.path.join(current_dir, "data", "affect_models.yaml")
		with open(yml_path, "r", encoding="utf-8") as f:
			data = yaml.safe_load(f)
		return dict(data.get(model_name, data.get("PIONEER")).get("multipliers", {}))
	except Exception as e:
		warnings.warn(f"Failed to load affect_models.yaml: {e}. Falling back to default PIONEER profile.")
		return {
			"orange": 1.5,
			"yellow": 0.5,
			"purple": 2.0,
			"cyan": 0.8,
			"blue": 1.0,
			"gray": 1.0,
			"emerald": 0.7,
		}


# BridgeTarget — one step in an execution-bridge fallback cascade


class BridgeTarget(BaseModel):
	"""One step in an execution-bridge fallback cascade (Telegram/inbox worker).

	The cascade is tried in order; the first target whose prompt() succeeds wins.
	`model`/`effort` are per-target (e.g. claude/opus/high → agy/pro/medium →
	local/samantha). `effort` speaks the portable STANDARD_EFFORTS scale; each
	bridge maps it to its own control (claude → --effort, agy → model "(Mode)",
	local → ignored).
	"""

	backend: Literal["agy", "claude", "opencode", "local", "pi"]
	model: Optional[str] = None
	effort: Optional[Literal["low", "medium", "high"]] = None
	server_url: Optional[str] = None  # opencode only: http://localhost:PORT for --server (None → direct/cold)
	timeout: Optional[int] = None  # per-target bridge timeout (s). None → use the method's timeout argument (D3/D14)


# RedPillConfig — the sovereign configuration model


class RedPillConfig(BaseSettings):
	"""
	Foundation configuration. All fields are injectable and Pydantic-validated.
	Enterprise/Community extend this by calling set_enterprise_overrides() at boot.
	"""

	model_config = SettingsConfigDict(
		env_file=os.path.join(get_config_dir(), ".env"),
		env_file_encoding="utf-8",
		extra="ignore",
		populate_by_name=True,
	)

	# -----------------------------------------------------------------------
	# PATHS & PROFILES (Agentic Self-Assembly)
	# -----------------------------------------------------------------------
	WORKSPACE_ROOT: str = _WORKSPACE_ROOT
	APP_ROOT: str = _APP_ROOT
	RED_PILL_PROFILE: str = "user"
	# Branch model for project repos (docs/CORE/WORKFLOWS.md §0):
	# solo → main + living `next` (worktrees squash into next; one release PR to main)
	# canonical → one short-lived branch per change → PR → main (no next)
	GIT_WORKFLOW: Literal["solo", "canonical"] = "solo"
	AGENT_CORE_DIR: str = os.path.join(_WORKSPACE_ROOT, "Agent_Core")
	# USER_ATLAS_DIR removed: the atlas is per-project now (workspaces.yaml / discovered via .agent).
	# AGENT_CORE_DIR's effective source for anchors is workspaces.yaml:agent_core
	# (see scripts/_config_common.agent_core_vars). Default here is relative for back-compat.

	@field_validator("WORKSPACE_ROOT", mode="before")
	@classmethod
	def _expand_workspace_root(cls, v: str) -> str:
		return os.path.expanduser(v)

	@field_validator("AGENT_CORE_DIR", mode="before")
	@classmethod
	def _expand_agent_core_dir(cls, v: str) -> str:
		return os.path.expanduser(v)

	@property
	def RUNTIME_DIR(self) -> str:
		"""OS-safe runtime directory for volatile state (LEDs, interaction timestamps).

		Under tests, never the operator's real /run/user/<uid> (the guard raises):
		that is where bunker_state.json and the live GPU reservations are."""
		xdg = os.getenv("XDG_RUNTIME_DIR")
		uid_dir = f"/run/user/{os.getuid()}" if os.name == "posix" else ""
		if xdg and os.path.exists(xdg):
			runtime = xdg
		elif uid_dir and os.path.exists(uid_dir):
			runtime = uid_dir  # Fallback 1: Linux user runtime dir
		else:
			runtime = tempfile.gettempdir()  # Fallback 2: System temp
		_assert_not_production_runtime(Path(runtime), "RUNTIME_DIR")
		return runtime

	# -----------------------------------------------------------------------
	# LLM INFERENCE
	# -----------------------------------------------------------------------
	LOCAL_ROUTER_URL: str = "http://127.0.0.1:8780"  # Router local S-06/S-04: árbitro del lease de GPU y swap de modelos
	LLM_GENERATE_TIMEOUT: int = 600  # Cota por llamada generate() al LLM local — un proxy mudo no puede congelar el sueño

	# -----------------------------------------------------------------------
	# CENTRALIZED JOB MANAGER (ScriptJobDriver — RFC 2026-07-27)
	# -----------------------------------------------------------------------
	# Step timeout is a HANG DETECTOR, never an SLA: a false positive (killing a
	# live step) is severe, a false negative (detecting a hang late) is cheap.
	# Hence generous bounds, an adaptive bound from the job's own history, and
	# a doubling per attempt so a run legitimately degraded to CPU survives.
	# 2 h for a job that declared nothing. Deliberately NOT sized for the heaviest
	# known workload: measured Bit epochs run 3h23m-3h49m on GPU and ~11 h after a
	# CUDA OOM falls back to CPU, and a blind default that covered those would let
	# every hung job idle the card for half a day. Long jobs declare their real
	# bound in the recipe (`control.max_step_minutes`); for the rest, the ×2
	# escalation per attempt discovers the truth at the cost of one partial step.
	JOB_STEP_TIMEOUT_DEFAULT: int = 7200
	JOB_STEP_TIMEOUT_FACTOR: int = 4  # bound = FACTOR × EMA(step_seconds)
	JOB_STEP_TIMEOUT_FLOOR: int = 1800  # 30 min — never bound tighter than this
	JOB_STEP_EMA_ALPHA: float = 0.3  # Smoothing of the observed step duration
	JOB_STALL_LIMIT: int = 3  # Consecutive steps with no progress before failing
	JOB_CHECKPOINT_CADENCE_TARGET: int = 600  # 10 min — advisory: steps longer than this hurt preemption

	# -----------------------------------------------------------------------
	# COGNITIVE DYNAMICS
	# -----------------------------------------------------------------------
	# Palabras que SIEMPRE son marcadores (canónicas del motor, no de instancia).
	# Lo demás (nombres del agente/Operador, jerga del puesto) es DINÁMICO:
	# `ABSOLUTE_KEYWORDS_EXTRA` (csv en el .env de la instancia) + los nombres de
	# `AGENT_NAME`/`OPERATOR_DISPLAY_NAME`. Ver `absolute_keywords`.
	ABSOLUTE_KEYWORDS: List[str] = ["Bünker", "770", "skin"]
	ABSOLUTE_KEYWORDS_EXTRA: str = ""  # csv del puesto; cambia sin tocar el repo
	CONTEXT_HYDRATION_DEPTH: str = "HIGH"
	EMERGENCY_CLOUD_OVERRIDE: bool = False

	# -----------------------------------------------------------------------
	# IDENTITY DEPTH (per-channel)
	# Values: "full" | "medium" | "low"
	# -----------------------------------------------------------------------
	IDENTITY_DEPTH_IDE: str = "full"
	IDENTITY_DEPTH_NEON_LINK: str = "medium"
	IDENTITY_DEPTH_HEADLESS: str = "low"

	@field_validator("CONTEXT_HYDRATION_DEPTH", mode="before")
	@classmethod
	def _normalize_hydration_depth(cls, v: Any) -> str:
		if isinstance(v, str):
			return v.strip().upper()
		return "HIGH"

	@field_validator("IDENTITY_DEPTH_IDE", "IDENTITY_DEPTH_NEON_LINK", "IDENTITY_DEPTH_HEADLESS", mode="before")
	@classmethod
	def _normalize_identity_depth(cls, v: Any) -> str:
		_valid = {"full", "medium", "low"}
		if isinstance(v, str):
			normalized = v.strip().lower()
			if normalized in _valid:
				return normalized
		return "medium"

	# -----------------------------------------------------------------------
	# QDRANT (always local in Foundation)
	# -----------------------------------------------------------------------
	QDRANT_HOST: str = "localhost"
	QDRANT_PORT: int = 6333
	QDRANT_API_KEY: Optional[str] = None
	QDRANT_SCHEME: Optional[str] = None  # Auto-derived in validator

	@model_validator(mode="after")
	def _derive_qdrant_scheme(self) -> "RedPillConfig":
		if self.QDRANT_SCHEME is None:
			self.QDRANT_SCHEME = "http" if self.QDRANT_HOST in _LOCAL_HOSTS else "https"
		# SEC-F04: warn on cleartext remote Qdrant
		if self.QDRANT_SCHEME == "http" and self.QDRANT_HOST not in _LOCAL_HOSTS:
			warnings.warn(
				f"[SEC-F04] Qdrant is configured with scheme='http' on a non-local host "
				f"('{self.QDRANT_HOST}'). Engram data and API keys will be transmitted in "
				f"cleartext. Set QDRANT_SCHEME=https or restrict to localhost.",
				stacklevel=2,
			)
		return self

	@property
	def QDRANT_URL(self) -> str:
		if self.QDRANT_HOST == ":memory:":
			return ":memory:"
		return f"{self.QDRANT_SCHEME}://{self.QDRANT_HOST}:{self.QDRANT_PORT}"

	# -----------------------------------------------------------------------
	# CONTAINER ENGINE
	# -----------------------------------------------------------------------
	CONTAINER_ENGINE: Optional[str] = None

	@model_validator(mode="after")
	def _detect_container(self) -> "RedPillConfig":
		if not self.CONTAINER_ENGINE:
			self.CONTAINER_ENGINE = _detect_container_engine()
		return self

	# -----------------------------------------------------------------------
	# MILVUS (Hive Mind)
	# -----------------------------------------------------------------------
	MILVUS_HOST: str = "localhost"
	MILVUS_PORT: int = 19530
	MILVUS_USER: str = ""
	MILVUS_PASSWORD: str = ""
	MILVUS_SECURE: Optional[bool] = None
	MILVUS_ENABLED: bool = False
	MILVUS_DB: str = "default"
	MILVUS_NLIST: int = 128
	MILVUS_LITE_ENABLED: bool = True
	MILVUS_LITE_PATH: str = str(get_db_dir() / "hive_lite.db")

	@model_validator(mode="after")
	def _derive_milvus_secure(self) -> "RedPillConfig":
		if self.MILVUS_SECURE is None:
			self.MILVUS_SECURE = self.MILVUS_HOST not in _LOCAL_HOSTS
		# SEC-F03: Force secure for remote
		if not self.MILVUS_SECURE and self.MILVUS_HOST not in _LOCAL_HOSTS:
			self.MILVUS_SECURE = True
		# SEC-002: warn on cleartext remote Milvus
		if self.MILVUS_ENABLED and not self.MILVUS_SECURE and self.MILVUS_HOST not in _LOCAL_HOSTS:
			warnings.warn(
				f"[SEC-002] HiveMind (Milvus) is configured with secure=False on a non-local host "
				f"('{self.MILVUS_HOST}'). Experience vectors will be transmitted in cleartext. "
				f"Set MILVUS_SECURE=True or restrict to localhost.",
				stacklevel=2,
			)
		return self

	# -----------------------------------------------------------------------
	# BRAIN & INFERENCE PROXY
	# -----------------------------------------------------------------------
	BRAIN_PATH: str = os.path.join(os.path.expanduser("~"), ".gemini/antigravity/brain")
	SIP_ENABLED: bool = True
	# Ruta del adaptador UDS de ENTRADA legacy (`utils/sip.py`), que ya proxya al
	# router; red-pill no abre este socket como cliente (RFC-INFER-001 R3).
	SIP_SOCKET_PATH: str = os.path.join(os.getenv("XDG_RUNTIME_DIR", "/tmp"), "red-pill", "red_pill.sock")
	# Mini harness bodies (Forge GPU over UDS; Loom FLM on loopback v0).
	MINI_FORGE_SOCKET: str = os.path.join(os.getenv("XDG_RUNTIME_DIR", "/tmp"), "red-pill", "forge", "forge.sock")
	MINI_FLM_URL: str = "http://127.0.0.1:52625"

	# -----------------------------------------------------------------------
	# MODELS & EMBEDDINGS
	# -----------------------------------------------------------------------
	# Multilingual (Spanish/English) 384-dim model. Same vector size as the old
	# all-MiniLM-L6-v2 (English-only) → no collection schema migration, but the
	# stored vectors must be recomputed (scripts/reembed_collections.py).
	EMBEDDING_MODEL: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
	VECTOR_SIZE: int = 384
	FASTEMBED_CACHE_PATH: str = str(get_models_dir())
	# Política ÚNICA de Hugging Face (core/hf_policy.py). True = el proceso
	# carga de la caché local y no habla con el Hub: ni HEAD de frescura ni
	# descargas sobre demanda. Las excepciones son el refresco programado del
	# Janitor y los instaladores, que corren en un subproceso con HF_OFFLINE=0.
	HF_OFFLINE: bool = True
	EXECUTION_PROVIDER: Optional[str] = None

	@model_validator(mode="after")
	def _setup_fastembed_cache(self) -> "RedPillConfig":
		os.makedirs(self.FASTEMBED_CACHE_PATH, exist_ok=True)
		os.environ["FASTEMBED_CACHE_PATH"] = self.FASTEMBED_CACHE_PATH
		return self

	# -----------------------------------------------------------------------
	# FLOW REGISTRY
	# -----------------------------------------------------------------------
	FLOW_REGISTRY_PATH: str = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "flow_registry.yaml")

	# -----------------------------------------------------------------------
	# B760 MEMORY DECAY
	# -----------------------------------------------------------------------
	DECAY_STRATEGY: str = "linear"
	EROSION_RATE: float = 0.01
	REINFORCEMENT_INCREMENT: float = 0.1
	# RAG soberano (F3): separar EXPOSICIÓN de USO. `RAG_EXPOSURE_WEIGHT` es una
	# fracción del incremento unitario, no un score absoluto: 0.1 × 0.1 = 0.01.
	# Apagado por defecto: con el flag en false el comportamiento es el actual.
	RAG_USED_SIGNAL_ENABLED: bool = False
	RAG_EXPOSURE_WEIGHT: float = 0.1
	# Guard de `mark_used` (RFC-RAG-001 §9, S-01). La POLÍTICA va fija (strict,
	# cita literal, alcance por sesión); los VALORES viven aquí porque dependen
	# del modelo, la cuantización y el hardware (GPU/CPU cambian la salida).
	RAG_USED_GUARD: Literal["strict", "advisory"] = "strict"
	RAG_USED_SCOPE: str = "session_ring"
	RAG_USED_SCOPE_TTL_MIN: int = 30
	RAG_USED_SCOPE_MAX_RECALLS: int = 20
	RAG_USED_CANDIDATE_LIMIT: int = 12
	RAG_USED_HANDLE_VISIBILITY: Literal["rejection", "always", "debug"] = "rejection"
	RAG_USED_EVIDENCE_WINDOW: Literal["last_turn", "last_message"] = "last_turn"
	PROPAGATION_FACTOR: float = 0.5
	IMMUNITY_THRESHOLD: float = 10.0
	PROPAGATION_DEPTH: int = 2
	PROPAGATION_DECAY: float = 0.5
	EMOTIONAL_SEED_FACTOR: float = 3.0
	MAX_PROPAGATION_POINTS: int = 20
	MAX_AXONS: int = 500
	# RhizoDB washout (ciclo de sueño). `gamma` se atenúa por el tiempo
	# transcurrido desde el último washout de la colección (cap: reference_days),
	# de modo que una doble corrida no poda dos veces la misma franja temporal.
	RHIZODB_WASHOUT_GAMMA: float = 0.85
	RHIZODB_WASHOUT_REFERENCE_DAYS: float = 1.0
	RHIZODB_S_MAX: float = 365.0
	RHIZODB_PRUNE_MIN_ACTIVATION: float = 0.1
	RHIZODB_PRUNE_MAX_STABILITY_DAYS: float = 5.0
	# AD-048: el washout genérico no toca curados (memento_engram/origin=memento/
	# hubbed): su olvido va por la escalera (RFC-OLV-001); este skip ya no cambia nada
	# desde que el washout no borra (D-22). OFF = comportamiento previo.
	RHIZODB_WASHOUT_SKIP_CURATED: bool = True  # DEPRECATED (RFC-OLV-001): el washout ya no borra; la clave se conserva por compatibilidad
	# Tope del esquema para metadata de tipo str (CreateEngramRequest). Fuente
	# única: todo writer/merger que componga metadata deriva de aquí con margen
	# (p. ej. situation_semaphore usa MAX_METADATA_STR - _META_MARGIN).
	MAX_METADATA_STR: int = 1024

	@field_validator("DECAY_STRATEGY")
	@classmethod
	def _validate_decay_strategy(cls, v: str) -> str:
		if v not in ("linear", "exponential"):
			raise ValueError(f"Invalid DECAY_STRATEGY: {v}. Must be 'linear' or 'exponential'.")
		return v

	@field_validator("EROSION_RATE")
	@classmethod
	def _validate_erosion_rate(cls, v: float) -> float:
		if not (0 <= v <= 1.0):
			raise ValueError(f"EROSION_RATE must be between 0 and 1: {v}")
		return v

	@field_validator("PROPAGATION_FACTOR")
	@classmethod
	def _validate_propagation_factor(cls, v: float) -> float:
		if not (0 <= v <= 1.0):
			raise ValueError(f"PROPAGATION_FACTOR must be between 0 and 1: {v}")
		return v

	@field_validator("RHIZODB_WASHOUT_GAMMA")
	@classmethod
	def _validate_rhizodb_washout_gamma(cls, v: float) -> float:
		if not (0 < v <= 1.0):
			raise ValueError(f"RHIZODB_WASHOUT_GAMMA must be in (0, 1]: {v}")
		return v

	@field_validator("RHIZODB_WASHOUT_REFERENCE_DAYS", "RHIZODB_S_MAX", "RHIZODB_PRUNE_MAX_STABILITY_DAYS")
	@classmethod
	def _validate_rhizodb_positive_days(cls, v: float) -> float:
		if v <= 0:
			raise ValueError(f"RhizoDB day-scales must be > 0: {v}")
		return v

	@field_validator("RHIZODB_PRUNE_MIN_ACTIVATION")
	@classmethod
	def _validate_rhizodb_prune_min_activation(cls, v: float) -> float:
		if not (0 <= v <= 1.0):
			raise ValueError(f"RHIZODB_PRUNE_MIN_ACTIVATION must be in [0, 1]: {v}")
		return v

	# -----------------------------------------------------------------------
	# LOGGING & AGENT IDENTITY
	# -----------------------------------------------------------------------
	LOG_LEVEL: str = "INFO"
	AGENT_NAME: str = "Agente"
	OPERATOR_DISPLAY_NAME: str = os.getenv("USER_NAME", os.getenv("USER", "Operador"))

	@property
	def absolute_keywords(self) -> List[str]:
		"""Marcadores absolutos = canónicas + extras del puesto (csv) + nombres.

		Los nombres de instancia son dinámicos (Operador→AGENT_NAME→nombrado), así
		que nunca se fijan en el repo.
		"""
		out = list(self.ABSOLUTE_KEYWORDS)
		extras = [w.strip() for w in (self.ABSOLUTE_KEYWORDS_EXTRA or "").split(",") if w.strip()]
		for word in (*extras, self.AGENT_NAME, self.OPERATOR_DISPLAY_NAME):
			if word and word not in out:
				out.append(word)
		return out

	@model_validator(mode="after")
	def _fill_instance_identity(self) -> "RedPillConfig":
		"""Rellena etiquetas Memento desde la identidad del puesto (no del repo)."""
		if not self.MEMENTO_OPERATOR_LABEL:
			self.MEMENTO_OPERATOR_LABEL = self.OPERATOR_DISPLAY_NAME or "Operador"
		if not self.MEMENTO_AGENT_LABEL:
			self.MEMENTO_AGENT_LABEL = self.AGENT_NAME or "Agente"
		return self

	# -----------------------------------------------------------------------
	# SWARM CONFIG
	# -----------------------------------------------------------------------
	SWARM_TELEMETRY_DEFAULT: str = "NONE"  # NONE, MINIMUM, FULL
	# ICE Mode enforces local zero-trust encryption via pure-mls for the MinionInbox.
	# When False, the system defaults to WATER mode (O(1) raw SQLite speed).
	ICE_MODE_ENABLED: bool = False
	NEON_LINK_ENABLED: bool = True
	NEON_LINK_URL: str = "http://localhost:8770"
	# neon-link releases up to 0.5.1 ship the FastAPI app (GET /health, /inbox/summary)
	# but never serve it (no uvicorn caller in the daemon), so probing NEON_LINK_URL yields
	# permanent false positives (neon_hung severity 10 + heal restarts, doctor RED).
	# Flip to True only when the deployed neon-link actually binds the HTTP API.
	NEON_LINK_HTTP_API: bool = False
	# Defense-in-depth for P2P sync: only apply incoming sync payloads whose inbox originator
	# is a known peer (peers.json). Sync flows into cognitive_tasks and can be executed
	# autonomously, so fail closed by default — an unknown/absent originator is rejected.
	P2P_SYNC_REQUIRE_KNOWN_PEER: bool = True

	# -----------------------------------------------------------------------
	# ANTIGRAVITY IDE BRIDGE
	# -----------------------------------------------------------------------
	IDE_BACKEND: str = "auto"  # "agy" | "grpc" | "claude" | "local" | "pi" | "auto"
	# Gate autonomous Flash-consuming operations (cognitive queue, minion
	# auto-inject, entropy executor). Telegram inbox processing is NOT
	# affected — only background/autonomous agy prompts are suppressed.
	AUTONOMOUS_AGY_ENABLED: bool = False
	# Ordered fallback cascade for inbox/Telegram execution. Empty (default) →
	# single bridge via IDE_BACKEND (back-compat, no behaviour change). When set,
	# the worker tries each target in order and uses the first with quota; if all
	# fail, the pertinent error is surfaced to the user. JSON-encoded in .env, e.g.
	# TELEGRAM_BRIDGE_CASCADE='[{"backend":"claude","model":"opus","effort":"high"}]'
	TELEGRAM_BRIDGE_CASCADE: List[BridgeTarget] = []
	AWAKENING_BRIDGE_CASCADE: List[BridgeTarget] = []
	DEFAULT_MINION_BRIDGE_CASCADE: List[BridgeTarget] = []
	# AWAKENING_PLANNER_ACCESS: qué puede tocar el agente en el desk durante un
	# despertar autónomo. Política "personal" del puesto — la decide el operador
	# de cada instalación. Lista separada por comas de zonas del desk (nombres
	# cortos; el worker las resuelve a planner/<zona> vía _PLANNER_ZONES):
	# "ideas", "research", "design", "pending",
	# "in_progress", "awakening" (logs). "planner" = todas las zonas de
	# planificación; "none" = solo leer el panel, sin tocar nada. La directiva
	# del despertar incluye esta lista; el agente solo contribuye a lo declarado.
	AWAKENING_PLANNER_ACCESS: str = "planner"
	# AWAKENING_TIMEOUT (s): techo TOTAL del despertar autónomo (A-5, AWAKEN-002;
	# AWAKEN-003). No es por intento: se reparte entre los targets del cascade y
	# los retries, que heredan el mismo deadline. Default 900 s — medido el
	# 2026-12-02 sobre 70 despertares de 30 días: media 336 s, mediana 300 s,
	# p95 781 s, máx 875 s (600 s de flash agotado + ~275 s de pro). 600 s
	# perdía 4 de esos 70 rescates. El agente auto-empaqueta lo largo en dag_job.
	# Parametrizable: si la distribución se mueve, se cambia aquí y en el .env.
	AWAKENING_TIMEOUT: int = int(os.getenv("AWAKENING_TIMEOUT", "900"))

	@field_validator("AWAKENING_TIMEOUT")
	@classmethod
	def _awakening_timeout_valid(cls, v: int) -> int:
		if int(v) < 1:
			raise ValueError("AWAKENING_TIMEOUT debe ser >= 1 segundo")
		return int(v)

	# AWAKENING_MIN_REMAINING_RATIO: regla del 50 % (AWAKEN-003). Antes de
	# arrancar otro target/retry: si (deadline_at - now) < ratio × T, el
	# despertar se da por fallido; no se quema otro modelo con las sobras.
	AWAKENING_MIN_REMAINING_RATIO: float = float(os.getenv("AWAKENING_MIN_REMAINING_RATIO", "0.5"))

	@field_validator("AWAKENING_MIN_REMAINING_RATIO")
	@classmethod
	def _awakening_min_remaining_ratio_valid(cls, v: float) -> float:
		# 0 = siempre permite otro intento; 1 = solo con el techo intacto.
		# Fuera de [0, 1] la regla deja de tener sentido geométrico.
		if not 0.0 <= float(v) <= 1.0:
			raise ValueError("AWAKENING_MIN_REMAINING_RATIO debe estar en [0, 1]")
		return float(v)

	# MEDIA_COMPOSITION_POLICY: política ante composición/capability NO soportada por el modelo del elenco media
	# (docs/CORE/MEDIA_MODELS.md, RFC-HARNESS-004 §composición):
	#   compatible (def) → avisa (warning) y renderiza ignorando ese valor (fail-soft);
	#   strict           → error limpio (aborta). Un valor desconocido cae a `compatible` con aviso (fail-soft
	#   del propio ajuste); nunca tumba la carga del config.
	MEDIA_COMPOSITION_POLICY: str = os.getenv("MEDIA_COMPOSITION_POLICY", "compatible")

	@field_validator("MEDIA_COMPOSITION_POLICY", mode="before")
	@classmethod
	def _media_composition_policy_valid(cls, v: Any) -> str:
		if isinstance(v, str) and v.strip().lower() in ("compatible", "strict"):
			return v.strip().lower()
		if v not in (None, ""):
			logging.getLogger(__name__).warning("MEDIA_COMPOSITION_POLICY=%r desconocido → compatible", v)
		return "compatible"

	# AWAKENING_SILENCE_COUNTS: si False (default), un despertar que ejerce el
	# Derecho al Silencio NO consume el tope diario (`MAX_AWAKENINGS_PER_DAY`);
	# solo cuentan los despertares productivos (con trabajo real) y los errores.
	# El tope existe para proteger la cuota del LLM frente a runs de 110+ pasos;
	# un silencio es barato. Como el silencio solo se conoce *después* de que el
	# agente responde, el turno se ejecuta siempre y se marca `counted=0` en el
	# ledger al clasificarlo (AWAKEN-002). Ponlo a True para el cómputo antiguo
	# (todo despertar, silencioso o no, consume tope).
	AWAKENING_SILENCE_COUNTS: bool = False
	# AUDITOR_RUN_TESTS: si True, el Sentinel Auditor horario corre también la
	# suite de pytest del checkout vivo. OFF por defecto: los tests son de CI,
	# no de un timer de producción con 120 s de tope (siempre moría por timeout
	# a media suite, y una suite no hermética descargaba el modelo y pedía
	# inferencia real cada hora). Lint (ruff) y tipos (mypy) siguen auditándose.
	AUDITOR_RUN_TESTS: bool = False
	# SESSION_ACTIVE_MIN: umbral del latido de sesión (RFC-DESPERTAR-001 P4).
	# Un `.start` más nuevo que su `.end` y dentro de esta ventana = "alguien
	# está tocando" (turno en vuelo). El `.end` reciente = "alguien ha tocado".
	SESSION_ACTIVE_MIN: int = 10
	# SESSION_LIVENESS_TTL_H: retención de los ficheros de latido para limpieza
	# por mtime (distinta del umbral de "activo ahora"). Janitor `session_liveness`.
	SESSION_LIVENESS_TTL_H: int = 48
	# SESSION_SYNC_MODE (RFC_CONSCIENCIA Fase 2 / D16): digest global de la sala
	# de guerra que inyecta el interceptor 12 al abrir turno. `silent` (default,
	# cero coste, cero I/O), `minimal` (una línea: otras vivas + turno global) y
	# `header` (bloque compacto por misión con origen/rol/in_flight y avisos).
	SESSION_SYNC_MODE: str = "silent"
	# SESSION_SYNC_TTL_S: TTL de la caché del digest (segundos). Presupuesto p99
	# < 20 ms por turno (medido en B2): la caché amortiza las lecturas baratas
	# (latidos + registro); nunca se consulta nada por turno dentro del TTL.
	SESSION_SYNC_TTL_S: float = 8.0
	# MULTISESSION_PURGE_AFTER_SECS (D14): antigüedad mínima de un leg expirado
	# antes de borrarlo de `session_registry` (24h). `mission_events` no se toca:
	# su TTL es la vida de la misión, no la presencia.
	MULTISESSION_PURGE_AFTER_SECS: int = 86400
	# SESSION_MIRROR_RETENTION_DAYS: retención del espejo canónico (Fase 1). Solo
	# se purgan almas SIN leg activo; un alma viva nunca pierde turnos (conservador
	# hasta tener métricas del janitor). Ver CONVENTIONS §10.10.
	SESSION_MIRROR_RETENTION_DAYS: int = 30
	# SESSION_PENDING_TTL_MIN: un turno `pending` sin cierre se marca `aborted`
	# (reason=ttl) tras este tiempo; no se borra. B-01s.
	SESSION_PENDING_TTL_MIN: int = 30
	# SESSION_COMPACTOR_* (B-02): compactación de contexto. `ENABLED` apagado por
	# defecto; el resto son parámetros con defaults.
	SESSION_COMPACTOR_ENABLED: bool = False
	SESSION_COMPACTOR_ENGINE: str = "samantha"
	SESSION_COMPACTOR_PROTECT_LAST_N: int = 4
	SESSION_COMPACTOR_BACKGROUND_TOKENS: int = 8000
	SESSION_COMPACTOR_RESERVE_TOKENS: int = 2000
	SESSION_COMPACTOR_MAX_INPUT_CHARS: int = 120000
	SESSION_COMPACTOR_JOB_PRIORITY: int = 4
	# Alcance del compactor en background: `autonomous` (default) solo compacta
	# continuidades de misión/job, Telegram, awakenings y locales; las sesiones
	# interactivas opencode quedan fuera salvo `all` (opt-in explícito) u `off`.
	COMPACTOR_SCOPE: str = "autonomous"
	COMPACTOR_SCOPE_PREFIXES: str = "job:,telegram:,local:,mini:,forge:,loom:,d23-review:,awakening:"
	# Safety net de baja frecuencia: solo continuidades activas (leg activo y
	# último latido dentro de esta ventana); nunca barrido histórico.
	COMPACTOR_SWEEP_ACTIVE_MIN: int = 15
	# Umbrales de AVISO (señales de dolor, no purgas) para el crecimiento del espejo.
	SESSION_MIRROR_GROWTH_ROWS: int = 200000
	SESSION_MIRROR_GROWTH_BYTES: int = 536870912
	# SESSION_MIRROR_REPLAY_MAX_CHARS: tope del historial que se inyecta al
	# reencarnar (switch/rehydrate). El espejo NO se inyecta al despertar; esto
	# solo aplica al replay explícito. 60k ≈ 15k tokens.
	SESSION_MIRROR_REPLAY_MAX_CHARS: int = 60000
	# Presupuesto DURO del espejo (db + wal). 100 MB. El janitor avisa al 80 % y
	# aplica degradación de emergencia al 95 % (stub de tools → purga de almas
	# muertas → recorte de turnos viejos de almas vivas, conservando los últimos
	# SESSION_MIRROR_MIN_TURNS_PER_SOUL).
	SESSION_MIRROR_MAX_BYTES: int = 104857600
	SESSION_MIRROR_WARN_PCT: float = 80.0
	SESSION_MIRROR_EMERGENCY_PCT: float = 95.0
	# Retención de RESULTADOS de tools (el 89 % del peso): se stubbean los más
	# viejos que `TOOL_RETENTION_DAYS` y que queden fuera de los últimos
	# `KEEP_TOOL_RESULTS` por alma. Las parejas call/resultado se conservan.
	SESSION_MIRROR_TOOL_RETENTION_DAYS: int = 7
	SESSION_MIRROR_KEEP_TOOL_RESULTS: int = 200
	# Turnos mínimos que NUNCA se recortan en un alma activa (emergencia).
	SESSION_MIRROR_MIN_TURNS_PER_SOUL: int = 200
	# Tope por turno (contenido y argumentos de tools) para que una sola fila no
	# rompa el presupuesto. Se recorta con marcador, conservando JSON válido.
	SESSION_MIRROR_MAX_TURN_BYTES: int = 262144
	# TTL de inactividad materializado en el registro (RFC §3.4). Un leg sin
	# latido entra en `expired`; el handshake lo reactiva si vuelve.
	MULTISESSION_IDLE_TTL_MIN: int = 30
	# MULTISESSION_DIVERGENT_ALLOW_ALL: flag EXPLÍCITO de operador para que
	# `fetch_divergent_turns` cruce misiones sin intersección de afinidad (D15).
	MULTISESSION_DIVERGENT_ALLOW_ALL: bool = False
	# WAKE_POLICY (D-07): a quién puede DESPERTAR (push) un emisor, como dato:
	# reglas `from:relation` en CSV, primera que casa permite. Relaciones: self,
	# chain, same_mission, same_campaign, any. Vacío = default de fábrica
	# (`session/wake_policy.DEFAULT_POLICY`: el alma, el orquestador a su cadena
	# y los pares de la misma misión). Mal formada o con relación desconocida ⇒
	# no se despierta a nadie (fail-closed). El campo existe para poder ampliar
	# el círculo sin tocar código — con `extra="ignore"`, una clave no declarada
	# aquí se descartaría en silencio.
	WAKE_POLICY: str = ""
	# D23-SCORE v0.1 — auto-revisor de objeciones (DECISION_LOG AD-084 / D23).
	# off: solo Operador; review: sugiere sin mutar; semi: actúa solo con
	# confianza alta (si no, escala); auto: decide low/medium (high/retract
	# siguen siendo del Operador).
	D23_REVIEW_MODE: str = "off"
	# Alma dedicada del revisor. Vacío = UUID estable derivado de
	# "red-pill:d23-reviewer" (independiente del autor/objetor).
	D23_REVIEWER_CONTINUITY_ID: str = ""
	# Receta del job revisor (cascade de modelos; por defecto OpenRouter).
	D23_REVIEW_RECIPE: str = "configs/jobs/d23-review.yaml"
	# Fast-path inline timeout for Telegram conversational messages (D3). Used as
	# the timeout argument the worker passes to CascadeBridge.prompt(); a
	# per-target `timeout` in the cascade .env overrides it above (D14). Default
	# 120s is the *method* default — the pro target is set to 300s via its own
	# `timeout` in .env to avoid the aggressive-kill regression (guard §2C).
	TELEGRAM_INLINE_TIMEOUT: int = 120
	# Mapeo Telegram→alma (B-02/B-03): leg estable + espejo. OFF por defecto
	# hasta validar la paridad del compactor; no cambia el carril actual.
	TELEGRAM_SOUL_MAPPING_ENABLED: bool = False
	# Presupuesto del compactor para el carril Telegram (chars; el adaptador
	# traduce a tokens con chars/3.2). 4000/800/400/8 = tabla B-02.
	TELEGRAM_COMPACTOR_CONTEXT_CHARS: int = 4000
	TELEGRAM_COMPACTOR_BACKGROUND_CHARS: int = 800
	TELEGRAM_COMPACTOR_RESERVE_CHARS: int = 400
	TELEGRAM_COMPACTOR_PROTECT_LAST_N: int = 8
	# Heartbeat lease (s) for the D21 decoupled heartbeat thread. The thread beats
	# every ~20s while the process lives, but only while the last activity *touch*
	# is newer than this lease. A dead main loop stops touching → lease expires →
	# the thread stops beating → neon-link's 60s threshold detects real offline.
	# Default 900s > worst-case single operation block (~610s). Touch points:
	# start of run_once() and before each bridge call.
	HEARTBEAT_LEASE: int = 900
	# SAMANTHA_DRAIN_TIMEOUT (s): espera máxima al drenaje del carril Samantha al
	# final del pulse. El pulse es un oneshot de systemd: al volver, los hilos
	# daemon mueren con el proceso y una tarea en vuelo (p. ej. compactación de
	# sesión Telegram) quedaría huérfana en PROCESSING. Esta espera acotada le da
	# tiempo al LLM local a terminar. Default 240s ≥ 3× _REQUEST_TIMEOUT_S (60s):
	# un LLM colgado agota sus 3 intentos (disyuntor → FRUSTRATED) dentro del
	# propio pulse. Solo se paga cuando hay trabajo Samantha pendiente.
	SAMANTHA_DRAIN_TIMEOUT: int = int(os.getenv("SAMANTHA_DRAIN_TIMEOUT", "240"))
	# D5 (Fase 1 guard): when False (default), targets with backend='local' are
	# filtered out of the Telegram execution cascade — a local model (e.g.
	# Granite-4.1-8B) is NOT capable of heavy/ambitious tasks. In Fase 3 this is
	# superseded by capability gating in the catalog (D13/D15). Retro-compatible.
	LOCAL_ALLOWED_FOR_HEAVY: bool = False

	@field_validator("TELEGRAM_BRIDGE_CASCADE", "AWAKENING_BRIDGE_CASCADE", "DEFAULT_MINION_BRIDGE_CASCADE", mode="before")
	@classmethod
	def _parse_bridge_cascades(cls, v: Any) -> Any:
		if isinstance(v, str):
			import json

			try:
				return json.loads(v)
			except Exception as e:
				raise ValueError(f"Failed to parse JSON for bridge cascade: {e}")
		return v

	@field_validator("IDE_BACKEND")
	@classmethod
	def _validate_ide_backend(cls, v: str) -> str:
		v = v.strip().lower()
		if v not in ("agy", "grpc", "claude", "local", "pi", "auto"):
			raise ValueError(f"IDE_BACKEND must be 'agy', 'grpc', 'claude', 'local', 'pi', or 'auto': {v}")
		return v

	# -----------------------------------------------------------------------
	# NOTIFICATIONS
	# -----------------------------------------------------------------------
	NOTIFICATIONS_ENABLED: bool = True
	NOTIFICATION_SOUND: bool = False

	# -----------------------------------------------------------------------
	# REACTIVE DEBOUNCE (Telegram sliding window prompt accumulation)
	# -----------------------------------------------------------------------
	REACTIVE_DEBOUNCE_ENABLED: bool = False
	REACTIVE_DEBOUNCE_SECONDS: int = 5

	# -----------------------------------------------------------------------
	# DEEP RECALL TRIGGERS
	# -----------------------------------------------------------------------
	DEEP_RECALL_TRIGGERS: Any = []

	@field_validator("DEEP_RECALL_TRIGGERS", mode="before")
	@classmethod
	def _parse_deep_recall_triggers(cls, v: Any) -> Any:
		if isinstance(v, str):
			return [t.strip() for t in v.split(",") if t.strip()]
		return v

	@model_validator(mode="after")
	def _build_deep_recall_triggers(self) -> "RedPillConfig":
		base = ["despierta", "despierta neo", "wake up"]
		if self.DEEP_RECALL_TRIGGERS:
			extras = [t.strip().lower() for t in self.DEEP_RECALL_TRIGGERS if t.strip()]
		else:
			_default = "don't you remember,¿no te acuerdas?,deep recall,do you really not remember?,esfuerzate en recordar,try hard!"
			_env_raw = os.getenv("DEEP_RECALL_TRIGGERS", _default)
			extras = [t.strip().lower() for t in _env_raw.split(",") if t.strip()]
		self.DEEP_RECALL_TRIGGERS = base + extras
		return self

	# -----------------------------------------------------------------------
	# METABOLISM
	# -----------------------------------------------------------------------
	METABOLISM_ENABLED: bool = True
	METABOLISM_COOLDOWN: int = 3600
	METABOLISM_AUTO_COLLECTIONS: Any = ["work_memories", "social_memories", "story_memories"]
	# Fuentes del ARCHIVO diario Memento (memento_migrate → árbol Memento).
	# La ingesta legacy cruda a Qdrant se retiró (v8.0.0).
	# "pi" entra por defecto: si Pi no está instalado, su discover() devuelve [].
	CHRONICLE_ARCHIVE_SOURCES: List[str] = ["antigravity", "claude_code", "opencode", "pi", "telegram"]

	# -----------------------------------------------------------------------
	# MEMENTO CHRONICLE (RFC-002 §4.8)
	# -----------------------------------------------------------------------
	MEMENTO_ROOT: str = ""  # vacío = get_data_dir()/memento (Q2); el operador puede apuntarlo donde quiera
	MEMENTO_SOURCES: List[str] = []  # vacío = sigue a CHRONICLE_ARCHIVE_SOURCES (no divergen en silencio)
	# Fuentes solo-Memento (MUST 10): capturan al árbol sin tocar el archivo Qdrant (MUST 8).
	# memory_queue = turnos MCP-only (MUST 10). antigravity_export es el snapshot
	# manual del 23-mar-2026 (47 MD, era temprana) — legado del operador, opt-in
	# vía .env (MEMENTO_EXTRA_SOURCES=memory_queue,antigravity_export) — no por
	# defecto, porque la ruta ~/.gemini/antigravity/conversations_export no existe
	# en instalaciones limpias y es snapshot, no store vivo.
	# `memory_queue` fuera (2026-11-02): 95 de sus 305 sesiones eran duplicados exactos
	# de sesiones de opencode. Lo que no tiene provider store ya está renderizado.
	MEMENTO_EXTRA_SOURCES: List[str] = []
	# Fase 3 (RFC-002 §4.4): TTL del buffer interaction_memories — DEBE superar
	# PRE_HEATING_LOOKBACK_HOURS (única ventana del pre-heating desde que el
	# hardcode del tier-2 se alineó a la config); el plugin se niega si no.
	INTERACTION_MEMORIES_TTL_HOURS: int = 72
	# §4.4.2: días de margen antes de purgar filas completed ya renderizadas en Memento
	MEMENTO_QUEUE_RETENTION_DAYS: int = 7
	# Fase 3.5 (§4.5-4.6): pase agéntico file-based + gate EN SOMBRA
	MEMENTO_REFINE_MIN_SIGNIFICANCE: float = 0.3  # bajo esto, refine no escribe fichero (selección permisiva)
	MEMENTO_GATE_MIN_SIGNIFICANCE: float = 0.5  # PROVISIONAL (Q4 abierta): umbral would-ingest (legacy)
	# D24: umbrales por categoría (work=Bayesiano y social=RhizoDB se comportan
	# distinto). `min_significance` explícito en el submit los anula (reseeds/tests).
	MEMENTO_GATE_MIN_SIGNIFICANCE_WORK: float = 0.6
	MEMENTO_GATE_MIN_SIGNIFICANCE_SOCIAL: float = 0.5
	# Topes del ciclo nocturno (distill+annotate). El coste tiene DOS sumandos: uno
	# fijo por sesión (una llamada de distill + una de annotate, ~2,6 min de
	# mediana) y uno variable por mensaje (~2 s/msg medidos en el ciclo de 126).
	# Se aplican los dos y gana el que se cruce primero.
	#
	# 2026-11-28 (Operador): SIN TOPE. El tope de 30 sesiones / 3.000 mensajes
	# acumuló 79 pendientes en dos meses: el orden stale-first ponía delante los
	# monstruos (16 sesiones ≥800 msgs = 68 % de los mensajes pendientes) y el
	# `break` del selector dejaba el resto de la noche sin usar (24-nov: 1 sesión;
	# 25-nov: 2). Medido ese día: una entrada normal son 5 sesiones / 76 mensajes
	# en 2 días (25 / 1.685 en 7), así que un tope de 12.000-15.000 (4-5×) dejaba
	# margen de sobra — pero el Operador prefiere no volver a acumular: se procesa
	# TODO lo pendiente, tarde lo que tarde. El runner es secuencial y el job es
	# reanudable, y el nightly es `--singleton` (no se apilan noches).
	# 0 = sin tope. Ya no es "solo rescates manuales": es la política.
	MEMENTO_AGENTIC_NIGHT_LIMIT: int = 0
	MEMENTO_AGENTIC_NIGHT_MSG_LIMIT: int = 0
	# Fase 4 (§3.2/§5.4): ascensos diferidos, refuerzo temporal y distill fragmentado.
	# Ajustados por el experimento de calibración 2026-09-14 (§6.9): GAIN=1.0 y
	# gate=5.0 saturaban (~95% ascenderían en el corpus real); GAIN=0.5+gate=7.0
	# asciende una minoría sostenida (~6%). El matching se endureció a ≥3 tokens.
	POLAROID_TAU: float = 90.0  # días de decaimiento de la estabilidad entre refuerzos
	POLAROID_GAIN: float = 0.5  # incremento de estabilidad por reaparición
	POLAROID_REVIVAL_GATE: float = 7.0  # umbral: S >= gate → ascenso por refuerzo
	MEMENTO_STATIC_ASCENSION_ENABLED: bool = False  # ascenso estático EN SOMBRA hasta calibrar
	# Single-writer de memoria — feature flags por componente (CONVENTIONS RULE 4).
	# Default OFF: nada cambia hasta encender cada pieza por separado.
	SW_AFFINITY_ENABLED: bool = False  # captura session_id+affinity (memory_queue → interaction_memories)
	SW_PURGE_GATE_ENABLED: bool = False  # interaction_ttl purga solo sesiones ya renderizadas en Memento
	INTERACTION_MAX_AGE_DAYS: int = 30  # tope duro en días activos: lo no renderizado más viejo se purga (con señal)
	# Aviso previo a la purga: nunca soltar turnos en silencio (2026-11-02); días activos.
	INTERACTION_WARN_BEFORE_DAYS: int = 7
	SW_DEDUP_ENABLED: bool = False  # dedup-at-ascension: un solo ganador por grupo (session_id, source_lines)
	SW_HUBS_ENABLED: bool = False  # hub synthesis sobre engramas existentes (agrupa por sesión)
	# MEM-011 (2026-11-17): partes por polaroid (la sesión se parte en hubs por sus
	# polaroids renderizadas, con techo = nº de polaroids). Default OFF: apagado, el
	# comportamiento es el de siempre (un hub por sesión).
	SW_HUB_POLAROID_ENABLED: bool = False
	# Enrutado por hoja (2026-11-17): busca en todo el espacio, agrega cada hoja a
	# su raíz y devuelve la RAÍZ con la mejor evidencia. Default OFF.
	SW_RECALL_LEAF_ROUTING_ENABLED: bool = False
	# ── MEM-012 · abstención (D-AB-01/D-AB-05) ──────────────────────────────
	# La señal es la SIMILITUD del hit (`hit.score`), nunca `reinforcement_score`
	# (utilidad). D-AB-05 (Operador, 2026-11-18): suelo 0,38 medido sobre la
	# ventana de inyección top-3 (banda válida 0,3453-0,4073; bloquea 12/12
	# negativos sin suprimir positivos). Las bandas de confianza salen de la
	# muestra de F0: p10 y p25 de los positivos. Cambiar un corte es
	# configuración, no lógica.
	SW_RECALL_ABSTENTION_FLOOR: float = 0.38
	SW_RECALL_CONFIDENCE_MEDIA: float = 0.4551  # p10 de los positivos (F0)
	SW_RECALL_CONFIDENCE_ALTA: float = 0.592  # p25 de los positivos (F0)
	# MEM-012 F3: registro de demanda. Guarda la TASA (contadores) y la lista de
	# lo que se preguntó y no estaba (solo consultas con no_recall, con secretos
	# redactados y recortadas). Apagarlo no cambia el recall.
	SW_RECALL_DEMAND_LOG_ENABLED: bool = True
	SW_RECALL_DEMAND_MAX_CHARS: int = 240
	# MEM-015 S-01: ledger deep_recall.log por sesión. Apagarlo no cambia el recall.
	SW_DEEP_RECALL_LEDGER_ENABLED: bool = True
	# ── Hub como índice recuperable (HUB-RECALL-001, D-13) ──
	# Flags independientes, default OFF: con ellos OFF el ranking de recall es
	# byte-idéntico al baseline. `hub_members`/`traverse` no cambian el ranking;
	# la migración del corpus se decide aparte (D-11: listar, no migrar).
	SW_HUB_KEYWORD_ENABLED: bool = False  # pata keyword de hubs (hub_title/hub_terms)
	SW_HUB_BOOST_ENABLED: bool = False  # reordena hubs ya presentes en el top semántico
	SW_HUB_MEMBERS_ENABLED: bool = False  # action MCP hub_members
	SW_TRAVERSE_MEMBER_LIMIT_ENABLED: bool = False  # traverse level=member con default acotado (20)
	SW_HUB_VERSION_INVALIDATION_ENABLED: bool = False  # re-sintetiza si cambia HUB_SYNTH_VERSION
	SW_HUB_SCRUB_ENABLED: bool = True  # D-12: redacta secretos del body antes del upsert
	MEMORY_HUB_KEYWORD_MAX_HUBS: int = 500  # hubs escaneados por la pata keyword
	# Techo de ids de hubs vivos que el recall materializa para excluir miembros
	# por `hub_id` existente (no por el flag `hubbed`, que miente). Por encima,
	# `_live_hub_ids` devuelve vacío y el recall cae al flag: una válvula de
	# seguridad, no una decisión de producto. Subirlo si el árbol legítimo crece
	# (MEM-011: 458 raíces medidas el 2026-11-18).
	MEMORY_LIVE_HUB_IDS_MAX: int = 2000
	MEMORY_HUB_KEYWORD_MAX_CHARS: int = 500  # presupuesto BLANDO de la lista de keywords (keywords enteras)
	MEMORY_HUB_KEYWORD_MIN_SCORE: float = 0.0  # corta la cola de términos poco relevantes
	MEMORY_HUB_MEMBERS_MAX_TITLES: int = 20  # títulos devueltos por hub_members
	MEMORY_HUB_MEMBERS_MAX_CHARS: int = 8000  # presupuesto total de hub_members mode=content
	MEMORY_TRAVERSE_MEMBER_DEFAULT: int = 20  # default de traverse level=member con el flag ON
	# Tope de sesiones sintetizadas por ciclo de sueño (0 = sin tope). Necesario
	# para acotar el backfill inicial (584+322 sesiones) sin reventar el step.
	SW_HUBS_MAX_SESSIONS_PER_CYCLE: int = 0
	SW_THREAD_ENABLED: bool = False  # micro-hilo de Ariadna (prev/next_member por sesión, orden de refine)
	SW_ABSENCE_GUARD_CONDITIONAL: bool = False  # DEPRECATED (RFC-OLV-001 D-08): el guard se retiró; la ausencia cuesta 0 en días activos
	SW_EROSION_DEMOTE_ENABLED: bool = (
		False  # DEPRECATED (RFC-OLV-001 D-03): el demote de curados se retiró; la clave se conserva por compatibilidad de .env
	)
	CURATED_MIN_LIFETIME_YEARS: float = 5.0  # DEPRECATED (RFC-OLV-001): sin lector tras retirar erode_curated
	CURATED_HUB_MIN_LIFETIME_YEARS: float = 10.0  # DEPRECATED (RFC-OLV-001): la rama sigue a sus hojas; no hay reloj de rama
	CURATED_LIFETIME_MULTIPLIER_WORK: float = 1.0  # factor por motor (work=Bayesiano)
	CURATED_LIFETIME_MULTIPLIER_SOCIAL: float = 1.0  # factor por motor (social=RhizoDB)
	SW_SITUATION_ENABLED: bool = False  # semáforo de situación por afinidad (situation_memories)
	SITUATION_SOLERA_RATIO: float = 0.2  # peso de lo previo en el merge solera (0.2 = 20/80)
	SITUATION_TTL_DAYS: int = 30  # evicción de semáforos inactivos
	SITUATION_MAX_AFFINITIES_PER_CYCLE: int = 10
	SW_INTERACTIVE_PHASE_ENABLED: bool = False  # refinado/marcado de engramas interactivos (proceso aparte)
	# RFC-004: etiquetado emocional/temático en captura vía sidecar UDS (Laya).
	# Default OFF (RULE 4). El registro NUNCA espera al tag: si falla, el engrama
	# lleva tag_status=failed y el interceptor lo comunica (no se reintenta).
	MEMENTO_REALTIME_TAG_ENABLED: bool = False
	# Timeout del cliente UDS. Medido en vivo (2026-09-28): 1500 chars ≈ 0,7 s,
	# 4000 chars ≈ 2,1 s (lineal). 3,0 s da ~4x margen sobre el cap de chars.
	MEMENTO_REALTIME_TAG_TIMEOUT_S: float = 3.0
	MEMENTO_REALTIME_TAG_MAX_CHARS: int = 1500  # recorte del turno (emoción/tema no necesitan más)
	# Presupuesto total de etiquetado por drenaje: acota el coste agregado
	# (N turnos × timeout) para no retener el worker oneshot. Agotado → los
	# turnos siguientes quedan sin tag (ausencia de dato, señalizada en log).
	MEMENTO_REALTIME_TAG_BUDGET_S: float = 20.0
	# model_id del clasificador en el router (D-08/D-09): red-pill lo elige y
	# habla `POST /v1/classify`; no conoce ni arranca el socket del adaptador.
	MEMENTO_REALTIME_TAG_MODEL: str = "laya-multilingual"
	MEMENTO_FRAGMENT_OVERLAP_MESSAGES: int = 2  # solape de turnos entre fragmentos del distill
	# Presupuesto de contexto por fragmento de distill. 2026-09-15: se destila con
	# granite (n_ctx 10240), no con aya (32K) — 12000 chars apretaba; 8000 chars
	# (≈ 2000-3200 tokens a ratio 2-2.5) cabe holgado con system + salida. El
	# destilado por fases solapadas trocea lo que exceda (overlap = continuidad).
	MEMENTO_FRAGMENT_MAX_CHARS: int = 8000
	# Reuso incremental por unidad en distill (NB-001 F2a, RULE 4 default OFF):
	# con ON, `distill/_meta.json` persiste por `unit_key` (rango de mensajes) el
	# `content_hash` del cuerpo + prompt_version/engine/fragmentación y reusa las
	# secciones intactas entre noches en vez de borrar y rehacer (D-NB-03/08/09/11).
	# OFF → comportamiento actual exacto (regeneración completa, jamás parcheo).
	MEMENTO_DISTILL_REUSE_ENABLED: bool = False
	# Reuso incremental por unidad en annotate (NB-001 F2b, RULE 4 default OFF):
	# con ON, `annotate/_meta.json` persiste por `unit_key` (rango de mensajes) el
	# `content_hash` del cuerpo + annotate_prompt_version/engine + la lista de notas
	# por unidad, y reusa las unidades intactas entre noches sin llamar al modelo.
	# El `_partial.json` sigue siendo el checkpoint INTRA-run (MEM-009), intacto.
	# OFF → comportamiento actual exacto (se extrae todo, sin `units` en el meta).
	MEMENTO_ANNOTATE_REUSE_ENABLED: bool = False
	# Fusión work+social en UNA llamada en annotate (NB-001 F4/P7, RULE 4 default
	# OFF): con ON, la extracción emite una sola llamada combinada (prompt con
	# `scope` por idea) en vez de dos (work + social). Medido en el banco de
	# annotate (docs/BENCHMARKS/ANNOTATE_BENCH.md): paridad de notas/fragmento y
	# de rutas, 0 JSON inválido y la mitad de llamadas de extracción. El `scope`
	# declarado se persiste en idea, parcial y frontmatter. OFF → dos llamadas por
	# split (comportamiento actual exacto).
	MEMENTO_ANNOTATE_SINGLE_CALL_ENABLED: bool = False
	# Techo de pared por compuesto en dag_job (NB-001 F3, RULE 4 default OFF):
	# con ON, `control.deadline_minutes` (o `deadline_minutes` declarado por
	# compuesto en el manifest) acota el FAN-OUT de cada compuesto: agotado, las
	# instancias pendientes se difieren con JobDeferred("budget_exhausted") y el
	# contador `deferred_by_budget` se publica en el checkpoint (D-NB-02/07/12/13).
	# El techo SOLO corta fan-out: la cola del sueño (thread, finalize,
	# memento-reinforce) nunca se difiere. OFF → comportamiento actual exacto.
	JOB_COMPOUND_DEADLINE_ENABLED: bool = False
	# F3.2 (NB-001, D-NB-16, RULE 4 default OFF): lo que el techo dejó fuera vuelve
	# PRIMERO en el ciclo siguiente. El contador vive FUERA del job
	# (`state/nightly_deferred.json`, clave `source:session`): cada noche es un job
	# nuevo y el checkpoint no cruza. Orden: noches desc · coste asc · stale-first
	# — sin el desempate por coste, «primero» sería «el monstruo otra vez», porque
	# la selección corta en el primer desbordamiento. OFF → el driver no escribe el
	# libro y la selección no lo lee (orden byte-idéntico al de siempre).
	NIGHTLY_DEFERRED_FIRST_ENABLED: bool = False
	# Presupuesto por coste real por etapa en la selección nocturna (NB-001 F5/P8,
	# RULE 4 default OFF): con ON, la selección presupuesta en la DIVISA de cada
	# fase en vez de en mensajes (el tope por mensajes es un proxy, no el coste):
	#   - distill es O(chars)        → presupuesto en chars de work-unit.
	#   - annotate es O(unidades)×2 + O(notas) → presupuesto en unidades (splits) y
	#     notas esperadas (predicción, para compararla con la duración real).
	# Ambas conservan el tope de sesiones (NIGHT_LIMIT) y el anti-hambruna (la
	# primera entra siempre). OFF → comportamiento actual exacto (msg_limit).
	MEMENTO_NIGHT_COST_MODEL_ENABLED: bool = False
	# Presupuesto de chars para la fase distill de una noche (suma de chars de los
	# work units). Medido 2026-11-09: el monstruo de 140 secciones / 65 splits /
	# 1.983 msgs costó 41,5 min de distill; el resto de las sesiones, 1,0-6,1 min.
	# 200.000 chars ≈ el monstruo entero NO cabe (se difiere); las nominales sí.
	MEMENTO_NIGHT_DISTILL_CHAR_LIMIT: int = 200_000
	# Presupuesto de unidades (splits) para la fase annotate de una noche. El
	# monstruo medido fueron 65 splits (74,1 min de annotate); una noche nominal
	# anda por pocas unidades. No se tocan los umbrales del gate (D-NB-06).
	MEMENTO_NIGHT_ANNOTATE_UNIT_LIMIT: int = 100
	# Presupuesto de notas esperadas para la fase annotate de una noche (acota la
	# cola de notas, no decide qué ideas entran). 800 ≈ 100 unidades × 8 notas/un.
	MEMENTO_NIGHT_ANNOTATE_NOTE_LIMIT: int = 800
	# Heurística de predicción de notas por unidad (calibrada con la evidencia:
	# 519 notas / 65 splits ≈ 8 con el pipeline de refine). 2026-11-28: el
	# annotate desde RAW produce notas por IDEA, no un resumen por split; medido
	# en la sesión f7df55b2: 504 notas / 28 unidades de 13,5k chars = **18**. Con
	# 8 el predictor subestimaba el coste 2,25×. Alimenta la predicción (P8.4).
	MEMENTO_NIGHT_ANNOTATE_NOTES_PER_UNIT: int = 18
	# Los engramas ascendidos (origin=memento) erodan MUCHO más lento que el ruido:
	# importance = significance × factor → el motor bayesiano (α=max(1,importance))
	# les da una utility inicial alta que tarda años en erodar, frente a ~19 días
	# de un engrama normal (decisión Fase 4, 2026-09-14: no olvidar lo curado).
	MEMENTO_CURATED_IMPORTANCE_FACTOR: float = 5.0
	# Clasificación work/social por LLM (curador): category_score 0-1 (1=work).
	# score >= umbral → work_memories; si no → social_memories. La heurística por
	# tokens fue una receta del desastre (los resúmenes técnicos caían a social).
	MEMENTO_CATEGORY_WORK_THRESHOLD: float = 0.5
	# Etapa annotate (MEM-006, RULE 4): extrae anotaciones del RAW (una sola
	# compresión) con Bio de identidad, dedup P1-A y gate de calidad; routing por
	# ejes work/social con zona muerta. OFF → refine legacy (desde summaries).
	MEMENTO_ANNOTATE_FROM_RAW: bool = False
	# T-01 (1-dic-2026): el pase de notas adopta ciclos/partes. OFF = pase whole
	# idéntico al histórico. ON = cada sesión se anota por hojas (mapa D-15).
	MEMENTO_CYCLES_ENABLED: bool = False
	# S-06 (2-dic-2026): reintento acotado de las hojas heridas. Una parte
	# `degraded` sin cuarentena vuelve a la cola del nocturno hasta agotar estos
	# intentos (el `tries` que sella el pase por hoja); después deja de gastar
	# GPU y `close-parts` dice «intentos N» para que la decisión —cuarentena
	# declarada o subir techo/n_ctx— la tome el Operador. 0 = sin tope.
	MEMENTO_PART_MAX_TRIES: int = 3
	# Gating previo de rebuilds (MEM-010 F2, RULE 4 default OFF): con ON, el
	# `--list` del rebuild evalúa por sesión (manifest estructurado + predicados),
	# sella la decisión en `_session.json` (`stages.gate`) y emite solo lo que
	# toca ({dir, action}); OFF → frescura binaria legacy por prompt_version.
	MEMENTO_ANNOTATE_GATE: bool = False
	# Umbral efectivo de dedup P1-A (MEM-010 F2, fuente única): lo usa el dedup
	# de anotaciones y la métrica `near_dups` del gating. 0,60 se queda (AD-152,
	# 2026-11-28, 983 notas reales): el ruido de 0,60 NO venía del umbral sino de
	# la contención sobre notas cortas; con masa mínima de 12 tokens compartidos
	# (annotation_quality._NEAR_DUP_MIN_SHARED) colapsa 1 nota y es un duplicado
	# REAL (el mismo hecho contado dos veces). Sin esa masa: 5 colapsos falsos.
	MEMENTO_ANNOTATE_DEDUP_THRESHOLD: float = 0.6
	# Zona muerta del routing dual (annotate): margen mínimo sobre el gate para
	# enrutar; por debajo → `unstable` (no asciende, queda en el árbol).
	MEMENTO_ANNOTATE_DEAD_ZONE: float = 0.05
	# Paso de re-escritura de voz (annotate, MEM-006): re-escribe en 1ª persona las
	# notas que no lo están (la Bio sola no basta con granite). Default OFF.
	MEMENTO_ANNOTATE_VOICE_REWRITE: bool = False
	# Recall de Memento (feedback 2026-09-25, RULE 4: un flag por pieza, default OFF).
	# Texto a embeber de los engramas curados: `tema · reliquias · cuerpo sin
	# muletilla` (el `content` guardado no cambia). MEDIDO 2026-09-25 y REFUTADO:
	# en el banco de 13 consultas empeora el recall semántico (8/13 vs 9/13 hit@3)
	# y no suma sobre el híbrido. Se conserva apagado; encenderlo exige re-embeber
	# work/social con `scripts/qdrant_reembed.py` (sigue el flag).
	MEMENTO_EMBED_ENRICHED: bool = False
	# Recall híbrido: semántico (Qdrant) + palabras clave sobre el árbol Memento,
	# fusionados por RRF (+ MMR, MEMORY_RECALL_MMR_ENABLED). Decisión 2026-10-04:
	# el hot path (RAG del handshake por turno, vía la action MCP `recall`) SÍ lo pide;
	# antes se restringía a llamantes explícitos (oracle/CLI/traverse). RFC-002 §4.7.1.
	MEMORY_HYBRID_RECALL_ENABLED: bool = False
	# Diversidad del top-k por MMR (evita que tres paráfrasis del mismo hecho
	# ocupen los tres huecos). λ = peso de la relevancia frente a la novedad.
	MEMORY_RECALL_MMR_ENABLED: bool = False
	MEMORY_RECALL_MMR_LAMBDA: float = 0.85  # banco 2026-09-25: 0,85 > 0,7 (12/13 vs 11/13 hit@3 con híbrido)
	MEMORY_RECALL_CANDIDATES_FACTOR: int = 4  # candidatos = limit × factor antes de MMR/fusión
	# Dedup de notas DESPUÉS de la re-escritura de voz (annotate): exacta + tokens
	# (P1-A) + casi-duplicados por embedding dentro de la sesión (coseno ≥ umbral).
	MEMENTO_ANNOTATE_POST_REWRITE_DEDUP: bool = False
	# Voz v2 de annotate: el sujeto es quien actuó, sin muletilla "el Operador me…" y
	# nombrando la entidad; la re-escritura solo toca notas con bandera `voice`.
	# Cambia el fingerprint de annotate → las sesiones anotadas quedan stale para el
	# rebuild (NO para el nocturno). Encender tras validar el piloto.
	MEMENTO_ANNOTATE_VOICE_V2: bool = False
	# Alcance WORK/SOCIAL del curador (voz v2.1). Qué es "trabajo" depende del oficio
	# del operador: para un ingeniero de software, lo legal/laboral propio (contratos,
	# RRHH, anexos) es vida personal → SOCIAL; un jurista lo pondría en WORK.
	# Vista del fragmento que ve annotate: raw (tal cual) | actors (actor en cada
	# turno) | pairs (solo operador + respuesta final del agente). No toca el árbol.
	MEMENTO_ANNOTATE_FRAGMENT_VIEW: str = "raw"
	# Techo del presupuesto de salida de annotate (2026-11-27). El tope ya no es
	# fijo: crece con el tamaño del split (p50 12,2k chars, p99 24,1k) y se recorta
	# al hueco real del contexto del modelo juez. Este es el máximo duro.
	MEMENTO_ANNOTATE_MAX_TOKENS_CEILING: int = 4096
	# Suelo del presupuesto de salida de annotate (2026-11-28). El tope crecía
	# solo por encima de 8.000 chars, y el troceo nuevo (AD-146) deja cada trozo
	# en ≤8.000: el presupuesto se quedaba bloqueado en el `max_tokens` del perfil
	# (2.048 con K2) y el único margen era el reintento ×1,5 (3.072). Medido la
	# noche del 28: 2/2 sesiones truncadas a 3.072. El suelo de 3.072 es el que
	# AD-147 midió estable para K2; ahora se aplica siempre, no solo con la fusión
	# work+social. Medido el 28 por la mañana: un trozo de 8.000 chars produce
	# ~52 notas (≈3.500 tokens de salida), así que el corte es VOLUMEN, no bucle;
	# `extract_resilient` lo parte por la mitad cuando aun así no cabe.
	MEMENTO_ANNOTATE_MAX_TOKENS_FLOOR: int = 3072
	# Troceo de annotate (2026-11-27). Sus unidades son los splits de `memento/`
	# (p50 12,2k chars, p90 14,3k, p99 24,1k): con 8000 el modelo cabe holgado y
	# la fórmula deja de depender del contexto del titular. Los trozos son de
	# tamaño SIMILAR (ceil(chars/8000)), no 8000 + residual. 0 = desactivado
	# (split entero; solo válido con n_ctx ≥ 12.800 y calidad medida).
	MEMENTO_ANNOTATE_CHUNK_CHARS: int = 8000
	# Tamaño de la PARTE del mapa (D-02, 1-dic): la parte se dimensiona por lo
	# que ve el modelo, no por el soft de 60k. Una unidad nunca se parte; si una
	# unidad supera este tope, va sola en su parte (`indivisible`). El `hard` del
	# ciclo (90k) sigue siendo el techo que abre ciclo nuevo.
	MEMENTO_CYCLES_PART_CHARS: int = 8000
	# Reutilizar la sección destilada aunque el motor haya cambiado (1-dic). El
	# contenido manda; re-sintetizar una sesión entera por un cambio de motor es
	# el fallo que destapó la sonda: 6 polaroids y 49 notas rehechas en un append.
	# La sección NUEVA sí se destila con el motor vigente.
	MEMENTO_DISTILL_REUSE_ON_ENGINE_CHANGE: bool = True
	# ¿Una parte anotada con OTRO motor cuenta como hecha? Por defecto sí (el
	# motor es procedencia, no frescura): un delta no puede re-anotar la sesión
	# entera porque el pase use otro motor (medido 1-dic: 45 notas rehechas). La
	# diferencia se registra como aviso. `true` = contrato estricto para
	# migraciones deliberadas (la guarda de MECH-001).
	# Penalización de repetición para annotate (2026-11-27, AD-147). En contenido
	# denso K2 entra en bucle repitiendo la misma idea hasta agotar el presupuesto
	# (`finish_reason=length`). Con 1.1 casi todo se cierra, pero un trozo de 6,6k
	# volvió a engancharse también a 4.096; con 1.15 completa (726/2.439 tokens).
	# Se envía por request (el daemon no aplica `sampling` del perfil a las
	# peticiones con task). 0 desactiva.
	MEMENTO_ANNOTATE_REPEAT_PENALTY: float = 1.15
	MEMENTO_ANNOTATE_REPEAT_LAST_N: int = 256
	# Temperatura del reintento tras un corte en annotate (2026-11-27). Los bucles
	# de K2 no siempre se rompen subiendo el presupuesto; con 0.3 (en vez de 0.1)
	# el muestreo escapa del bucle. Solo afecta al reintento, no al primer intento.
	MEMENTO_ANNOTATE_RETRY_TEMPERATURE: float = 0.3
	# Pase de títulos (AD-148): notas por llamada al modelo pequeño. 12 medido
	# con Bonsai 2-9B (5,8 s/batch, 24/24 títulos válidos).
	MEMENTO_TITLES_BATCH: int = 12
	# Longitud máxima del título (2026-11-27, AD-148). Era 80 en el prompt; el
	# Operador abre a 120: Bonsai devuelve 80-100 y recortar perdía información.
	# No se trunca: si pasa de 120 se rechaza y se reintenta.
	MEMENTO_TITLES_MAX_CHARS: int = 120
	# Batches de títulos en vuelo (AD-149). Con el modelo en 4 slots, 4 batches
	# concurrentes dan 2,6x sobre secuencial; más no mejora (ancho de banda).
	MEMENTO_TITLES_CONCURRENCY: int = 4
	# Etiquetas que usan los prompts de anotación Memento. Vacías → se rellenan
	# desde `OPERATOR_DISPLAY_NAME`/`AGENT_NAME` (ver `_fill_instance_identity`).
	# NO hardcodear nombres de instancia aquí.
	MEMENTO_OPERATOR_LABEL: str = ""
	MEMENTO_AGENT_LABEL: str = ""
	# Idioma de los textos generados por el pase Memento (PROMPT-001 F3):
	# `auto` = idioma de la fuente (deja interpretar al modelo); `es`/`en`/`ca`...
	# fuerzan uno. Entra en la firma de los prompts → cambiarlo marca stale.
	MEMENTO_PROMPT_LANGUAGE: str = "auto"
	MEMENTO_WORK_SCOPE: str = (
		"the operator's technical craft — code, systems, configuration, tests, architecture, "
		"infrastructure, tooling, engineering and product decisions"
	)
	MEMENTO_SOCIAL_SCOPE: str = (
		"the operator's personal life — bond, emotions, identity, biography, relationships, family, health, "
		"and his own personal affairs even when formal or serious: legal, labour/HR, employment contracts, "
		"housing, personal finances, bureaucracy"
	)
	MEMENTO_ANNOTATE_EMBED_DEDUP_THRESHOLD: float = 0.90  # medido 2026-09-25: 0,90-0,93 = mismo hecho
	# Watchdog del pase agéntico (2026-09-15): timeout por llamada al LLM local.
	# Una generación que lo excede es un cuelgue → 3 consecutivos → deferral.
	MEMENTO_LLM_TIMEOUT: int = 180
	NIGHTLY_ENABLED: bool = True  # ciclo nocturno chronicle → sleep (nightly.yaml)
	# raw/ = copia de respaldo provider-nativa y punto único de backup (operador,
	# 2026-08-26): con él el árbol se regenera desde cero (--from-raw). Sin scrub → jamás en git.
	MEMENTO_RAW_ENABLED: bool = True
	# Umbrales de split (Q8 RESUELTA 2026-08-26): el trozo es la unidad de trabajo
	# del distill local. OJO: 12k es de ESTE hardware (suelo n_ctx=6144 en
	# llama_cli_runner; EdgeEngine 8192) — al configurar otro despliegue hay que
	# recalcular: ≈ (n_ctx − ~800 prompt − ~600 salida) × 3 chars/token, y
	# re-trocear con `memento_migrate --all` (ver ENV_REFERENCE). Msgs = backstop.
	MEMENTO_SPLIT_MAX_MESSAGES: int = 200
	MEMENTO_SPLIT_MAX_CHARS: int = 12000

	@field_validator("CHRONICLE_ARCHIVE_SOURCES", "MEMENTO_SOURCES", "MEMENTO_EXTRA_SOURCES", mode="before")
	@classmethod
	def _parse_chronicle_plugins(cls, v: Any) -> Any:
		if isinstance(v, str):
			import json

			try:
				return json.loads(v)
			except Exception:
				return [p.strip() for p in v.split(",") if p.strip()]
		return v

	METABOLISM_STATE_FILE: str = str(get_state_dir() / "metabolism_state.json")
	ABSENCE_THRESHOLD: int = 3 * 24 * 3600
	ABSENCE_GUARD_SCROLL_LIMIT: int = 500
	METABOLISM_STRATEGY: str = "LAZY"
	# RFC-OLV-001 · la escalera del olvido. Una sola política de borrado, en
	# días ACTIVOS (nunca calendario). off | dry_run (informe) | enforce.
	SW_FORGETTING_LADDER_MODE: str = "off"
	# AD-201: etiqueta de reloj para la memoria curada (sueño, Memento,
	# engramas, olvido). operator por defecto: una ausencia del Operador no
	# cobra edad y la memoria se acumula antes de purgarse.
	# Valores: operator | agent | system | natural (o vacío/None).
	MEMORY_CLOCK: str = "operator"
	# AD-202: reloj de los buffers de interacción (`interaction_memories` y
	# `memory_queue`). Sus datos los genera la interacción del agente (por su
	# cuenta o con el Operador), así que por defecto envejecen con `agent`:
	# solo cuentan días en que el agente trabajó. Parametrizable igual.
	BUFFER_CLOCK: str = "agent"

	# AD-203: el espejo canónico guarda turnos generados por la interacción del
	# agente (por su cuenta o con el Operador) → `agent`. Parametrizable.
	SESSION_MIRROR_CLOCK: str = "agent"
	# AD-203: los semáforos de situación los deriva el metabolismo del sistema
	# sin intervención del agente/operador → `system`. Parametrizable.
	SITUATION_CLOCK: str = "system"
	# AD-204: artefactos operativos generados por el sistema (logs, events.db,
	# latidos de sesión) → `system`; generados por el agente (scratch, estado de
	# turnos/resultados, logs de despertar) → `agent`. Override `clock` por plugin.
	SYSTEM_OPS_CLOCK: str = "system"
	AGENT_OPS_CLOCK: str = "agent"

	@field_validator(
		"MEMORY_CLOCK",
		"BUFFER_CLOCK",
		"SESSION_MIRROR_CLOCK",
		"SITUATION_CLOCK",
		"SYSTEM_OPS_CLOCK",
		"AGENT_OPS_CLOCK",
		mode="before",
	)
	@classmethod
	def _validate_activity_clock(cls, v: Any) -> str:
		from red_pill.core.activity_clocks import normalize_clock

		return normalize_clock(v, strict=True)

	# El reaper de ramas tiene su propio interruptor: decide sobre 86 ramas sin
	# hojas (24 work + 62 social) y no debe ir atado al de las hojas.
	SW_BRANCH_REAPER_MODE: str = "dry_run"
	# Rampa del olvido: cuántos engramas puede purgar la escalera por pasada
	# (0 = sin tope). Sin esto, el día que la gracia D-16 se agota caen 7.657 de
	# golpe (92 % del corpus): una escalera se sube, no se salta (R4-02).
	SW_FORGETTING_MAX_PURGES_PER_CYCLE: int = 50

	@field_validator("SW_BRANCH_REAPER_MODE", mode="before")
	@classmethod
	def _validate_reaper_mode(cls, v: Any) -> str:
		norm = str(v or "dry_run").strip().lower().replace("-", "_")
		norm = {"true": "enforce", "false": "off", "": "dry_run"}.get(norm, norm)
		if norm not in ("off", "dry_run", "enforce"):
			raise ValueError(f"SW_BRANCH_REAPER_MODE inválido: {v!r} (usa off | dry_run | enforce)")
		return norm

	@field_validator("SW_FORGETTING_LADDER_MODE", mode="before")
	@classmethod
	def _validate_ladder_mode(cls, v: Any) -> str:
		"""Normaliza y rechaza modos inventados.

		Sin esto, `dry-run`, `true` o `ENFORCE` degradaban a `off` en silencio en
		unos consumidores y a `enforce` en otros: la peor combinación posible en
		una política que borra.
		"""
		norm = str(v or "off").strip().lower().replace("-", "_")
		aliases = {"true": "enforce", "1": "enforce", "on": "enforce", "false": "off", "0": "off", "": "off", "dryrun": "dry_run"}
		norm = aliases.get(norm, norm)
		if norm not in ("off", "dry_run", "enforce"):
			raise ValueError(f"SW_FORGETTING_LADDER_MODE inválido: {v!r} (usa off | dry_run | enforce)")
		return norm

	MAX_SINK_TIME: int = 30 * 24 * 3600  # DEPRECATED (RFC-OLV-001 D-07): el sumidero es el escalón 0 de la escalera

	@field_validator("METABOLISM_AUTO_COLLECTIONS", mode="before")
	@classmethod
	def _parse_collections(cls, v: Any) -> Any:
		if isinstance(v, str):
			return [c.strip() for c in v.split(",") if c.strip()]
		return v

	# -----------------------------------------------------------------------
	# AFFECT / EMOTIONAL
	# -----------------------------------------------------------------------
	DEFAULT_COLOR: str = "gray"
	DEFAULT_EMOTION: str = "neutral"
	AFFECT_DECAY_MODEL: str = "PIONEER"
	AFFECT_MODEL: str = "PIONEER"
	AFFECT_CUSTOM_OVERRIDES: str = "{}"
	DYNAMIC_EMOTION_SYNC: bool = True
	MULTI_EMOTION_INFERENCE: bool = True
	# AFFECT_FROM_QUEUE (2026-11-03): el afecto se lee de los turnos VIVOS
	# (`memory_queue.prompt`, lo que escribe el Operador), no de los engramas
	# ascendidos (`work/social_memories`, que son de la noche anterior o más
	# viejos si la ingesta se para). Paleta y léxico en `data/affect_lexicon.yaml`.
	AFFECT_FROM_QUEUE: bool = True
	AFFECT_TTL_MIN: int = 15  # edad del estado antes de recalcular
	AFFECT_WINDOW_MIN: int = 180  # ventana de turnos que se miran
	AFFECT_TURNS: int = 8  # máximo de prompts por pasada
	# Ánimo declarado por el Operador (RFC-AFE-001 F1): el que él cuenta, no el que
	# se infiere del texto. Sombra por defecto; se enciende en el `.env` del puesto.
	# `DECLARED_MOOD_ENABLED` es el knob; `AFFECT_FONDO_ENABLED`
	# es su nombre viejo y solo puede sumar (un `.env` sin actualizar no apaga la
	# pieza en silencio). Retirar la clave vieja al migrar.
	DECLARED_MOOD_ENABLED: bool = False
	AFFECT_FONDO_ENABLED: bool = False
	OVERNIGHT_THERAPY_THRESHOLD_HOURS: int = 4

	# -----------------------------------------------------------------------
	# NEURO-AGENTIC TUNING
	# -----------------------------------------------------------------------
	SEMANTIC_INTENT_THRESHOLD_STR: str = Field(
		default="Low",
		validation_alias=AliasChoices("SEMANTIC_INTENT_THRESHOLD_STR", "SEMANTIC_INTENT_THRESHOLD"),
	)

	@property
	def SEMANTIC_INTENT_THRESHOLD(self) -> float:
		return 0.75 if self.SEMANTIC_INTENT_THRESHOLD_STR.upper() == "HIGH" else 0.5

	# -----------------------------------------------------------------------
	# MCP INTERCEPTOR
	# -----------------------------------------------------------------------
	INTERCEPTOR_ENABLED: bool = False
	INTERCEPTOR_RAG_ENABLED: bool = True
	INTERCEPTOR_CIRCUIT_BREAKER_ENABLED: bool = False
	COMPACTION_THRESHOLD: int = 10

	# -----------------------------------------------------------------------
	# WORKSPACE MEMORY COMPACTION
	# -----------------------------------------------------------------------
	WORKSPACE_MEMORY_COMPACT_BACKEND: str = "auto"
	WORKSPACE_MEMORY_COMPACT_MODEL: str = "flash"
	WORKSPACE_MEMORY_COMPACT_PROMPT: str = "seeds/memory/optimizer_prompt.txt"

	# -----------------------------------------------------------------------
	# FERRARI PROTOCOL — Emotional Intelligence Plugins
	# -----------------------------------------------------------------------
	COGNITIVE_ROUTER_ENABLED: bool = True  # Plugin 05: task routing by operator color
	TONE_ADAPTER_ENABLED: bool = True  # Plugin 06: verbal tone adaptation
	MOOD_ANALYTICS_ENABLED: bool = True  # Plugin 07: longitudinal mood trend analysis
	EMOTIVE_RECALL_ENABLED: bool = True  # Plugin 08: RAG recall by emotional resonance
	PROACTIVE_SIGNAL_ENABLED: bool = True  # Plugin 09: sustained critical state alerts
	PROACTIVE_SIGNAL_RED_THRESHOLD: int = 5  # Consecutive RED memories before pain signal
	PREDICTIVE_PRELOAD_ENABLED: bool = True  # Plugin 10: predictive context preloading

	# Casual Override: keywords that signal the operator wants free-form conversation.
	# When detected in the prompt, Plugins 05+06 relax their directives regardless of color.
	# Comma-separated in .env: CASUAL_OVERRIDE_KEYWORDS="charlemos,relax,chill"
	# NoDecode: pydantic-settings would otherwise demand JSON for List fields and
	# crash on the documented comma-separated format.
	CASUAL_OVERRIDE_KEYWORDS: Annotated[List[str], NoDecode] = []

	# Work Mode: keywords that lock the engine-brake latch into work mode.
	# Operator-customizable vocabulary (language, trade, personal jargon) — the
	# code ships no hardcoded list. Comma-separated in .env:
	# WORK_MODE_KEYWORDS="arregla,fix,deploy,maqueta,renderiza"
	WORK_MODE_KEYWORDS: Annotated[List[str], NoDecode] = []

	@field_validator("CASUAL_OVERRIDE_KEYWORDS", "WORK_MODE_KEYWORDS", mode="before")
	@classmethod
	def _split_keyword_csv(cls, v: Any) -> Any:
		if isinstance(v, str):
			return [t.strip().lower() for t in v.split(",") if t.strip()]
		return v

	@model_validator(mode="after")
	def _fill_keyword_defaults(self) -> "RedPillConfig":
		if not self.CASUAL_OVERRIDE_KEYWORDS:
			self.CASUAL_OVERRIDE_KEYWORDS = [
				t.strip()
				for t in ("charlemos,charlar,charla,relax,relajado,hablemos,conversemos,off-topic,chill,quemar tokens,de guardia,no hay prisa").split(
					","
				)
			]
		if not self.WORK_MODE_KEYWORDS:
			self.WORK_MODE_KEYWORDS = [
				t.strip()
				for t in (
					"arregla,fix,implementa,implement,modo trabajo,work mode,trabaja,ejecuta,execute,"
					"despliega,deploy,haz un,crea un,create a,build the,commit,push,refactor,refactoriza,"
					"debug,depura,compila,compile,testea"
				).split(",")
			]
		return self

	# -----------------------------------------------------------------------
	# SOVEREIGN PULSE
	# -----------------------------------------------------------------------
	PULSE_ENABLED: bool = True
	PULSE_INTERVAL: int = 3600

	# -----------------------------------------------------------------------
	# INTERACTION CADENCE
	# -----------------------------------------------------------------------
	CADENCE_BURST_THRESHOLD: float = 30.0
	CADENCE_ABSENCE_THRESHOLD: int = 86400 * 2

	# LAZARUS SYNC & HEALER
	# -----------------------------------------------------------------------
	LAZARUS_SYNC_ENABLED: bool = True
	# Auto-Healer autónomo del wake: OFF = solo reporte (no edita código ni
	# restaura desde git). Los heals manuales (`heal_tissue`/`run_local_healer`)
	# siguen disponibles para el Operador.
	AUTO_HEAL_ENABLED: bool = False
	LAZARUS_SYNC_INTERVAL: int = 300
	LAZARUS_STATE_FILE: str = str(get_state_dir() / "lazarus_state.json")
	# Prevents autonomous git pushes from consuming machine resources or interrupting the operator's active IDE sessions during office hours (09:00 - 18:00).
	LAZARUS_OFFICE_HOURS_PROTECTION: bool = True

	# -----------------------------------------------------------------------
	# SEMANTIC RESONANCE & GRAPHRAG
	# -----------------------------------------------------------------------
	RESONANCE_ENABLED: bool = True
	RESONANCE_THRESHOLD: float = 0.4
	RESONANCE_INTERVAL: int = 600
	GRAPHIFY_RAG_ENABLED: bool = True
	CURIOSITY_ENGINE_ENABLED: bool = True
	CURIOSITY_PROFILE: str = "balanced"

	# -----------------------------------------------------------------------
	# INGESTION PLUGIN
	# -----------------------------------------------------------------------
	INGESTION_DIRECTORIES: List[str] = []

	@model_validator(mode="after")
	def _build_ingestion_directories(self) -> "RedPillConfig":
		from red_pill.core.paths import get_ingestion_dir

		_default = str(get_ingestion_dir())
		_env_raw = os.getenv("INGESTION_DIRECTORIES", _default)
		self.INGESTION_DIRECTORIES = [os.path.expanduser(p.strip()) for p in _env_raw.split(",") if p.strip()]
		return self

	# -----------------------------------------------------------------------
	# SYNAPTIC FRAGMENTATION
	# -----------------------------------------------------------------------
	CHUNK_THRESHOLD: int = 800
	CHUNK_SIZE: int = 500
	CHUNK_OVERLAP: int = 100

	# -----------------------------------------------------------------------
	# SLEEP CYCLE
	# -----------------------------------------------------------------------
	SLEEP_CHUNK_SIZE: int = 500
	# Hub synthesis: presupuesto por llamada (NO es el n_ctx del modelo). Si el
	# input lo supera, `synthesize_hub_v2` lo trocea y reduce jerárquicamente en
	# vez de truncar. 8000 chars ≈ 2-3k tokens: deja sitio al system prompt y a
	# la salida (max_tokens del perfil). Subirlo acelera el map-reduce; el
	# presupuesto real de cada lote se mide sobre el prompt renderizado.
	SLEEP_MAX_HUB_INPUT_CHARS: int = 8000
	SLEEP_HUB_MAP_REDUCE_ENABLED: bool = True  # deprecated: el over-budget SIEMPRE map-reduce (no truncar)
	# Tope blando de fragmentos por lote (0 = sin tope; manda el presupuesto de
	# chars). Evita lotes de cientos de fragmentos diminutos poco coherentes.
	SLEEP_HUB_MAX_CHUNKS_PER_BATCH: int = 48
	# CONTRATO DE SALIDA del hub (AD-116, revisado 2026-11-09): un hub es un
	# ÍNDICE de tamaño acotado, no un archivo. La reducción es SIEMPRE por
	# síntesis (reescritura); si el modelo no obedece, el texto se conserva
	# ENTERO y se marca `*_over_budget`. Nunca se corta. Si un campo de metadata
	# supera `MAX_METADATA_STR`, se parte en `texture_parts` sin perder contenido.
	# Objetivo de longitud que se le PIDE al modelo (el tope duro que se valida
	# es 1000). Medido 2026-11-19 (canario MEM-011): Granite-4.1-8B se pasa
	# 16-22 % del objetivo; con 900 escribió 1048/1097 y chocó con el tope.
	# 800 deja 200 chars de margen incluso en el peor desvío observado.
	# Ver observaciones en model_profiles.yaml (granite_8b).
	# La RAÍZ (llamada maestra) se pasa un 29 % del objetivo con más facilidad
	# que las partes: medido 2026-11-20, con 800 escribió 1035 y chocó con el
	# tope duro 1000. 700 deja margen (700 × 1.29 ≈ 903 < 1000).
	SLEEP_HUB_ROOT_TARGET_CHARS: int = 700
	SLEEP_HUB_SUMMARY_TARGET_CHARS: int = 800
	# Presupuesto del REDUCE/MASTER (ideas), separado del MAP (detalle, 8k).
	# 6k permite agrupar 3-4 parciales y que el árbol REDUZCA; con 3k cada
	# grupo tenía un solo parcial, el número de nodos no bajaba y se agotaban
	# los 8 niveles (fallback). El maestro sigue siendo una idea, no una historia.
	SLEEP_HUB_MASTER_INPUT_CHARS: int = 6000
	# Tope DURO del summary que se escribe en Qdrant. Por encima: no se escribe
	# el hub (se reintenta); nunca se inyecta un resumen de 3k en el contexto.
	SLEEP_HUB_SUMMARY_HARD_LIMIT: int = 1000
	# 2026-12-03: el tope fijo de 1.000 era 100 chars/idea para 10 ideas; el
	# maestro real mide ~172 chars/idea (p95 236; 10 ideas = 2.839). Relativo al
	# número de ideas, con floor y cap para no romper el contrato de contexto.
	SLEEP_HUB_SUMMARY_CHARS_PER_IDEA: int = 400
	SLEEP_HUB_SUMMARY_HARD_LIMIT_MAX: int = 3000
	SLEEP_HUB_SUMMARY_TARGET_CHARS_PER_IDEA: int = 200
	SLEEP_HUB_SUMMARY_TARGET_CHARS_MAX: int = 2400
	SLEEP_HUB_SUMMARY_COMPACT_ATTEMPTS: int = 2
	# Rechazos con el MISMO input antes de dejar la sesión en espera. Un rechazo
	# ya pagó la síntesis LLM; repetirla cada ciclo de sueño con el mismo input
	# (summary sobre el tope duro, idioma, compuerta de escritura) paga el mismo
	# coste para el mismo veredicto. 0 = sin compuerta (reintento infinito).
	SW_HUB_SYNTH_MAX_REJECTIONS: int = 2
	# ESPERA (no "deferido": en este kernel `deferred` ya nombra la cola de
	# entrega de mensajes y el fan-out cortado por presupuesto). Una entrada en
	# ESPERA no lo está para siempre: pasados estos días merece UN intento más (el
	# fallo re-arma la ventana, así que el coste queda acotado a una síntesis por
	# ventana y sesión). Sin caducidad, una sesión cuya entrada no vuelve a
	# cambiar (hash congelado) no se escribe nunca. 0 = espera indefinida.
	# RULE 4: esto NO es un flag de rollout, es un latch DENTRO de
	# `SW_HUBS_ENABLED` (default OFF) y su OFF (`0`) es la conducta defectuosa que
	# la caducidad vino a cerrar — por eso sale ON. Se lee en un solo punto:
	# `metabolism.hub_synthesis.wait_window_days()` (AD-120).
	SW_HUB_SYNTH_WAIT_RETRY_DAYS: float = 7.0
	SLEEP_HUB_TEXTURE_MAX_CHARS: int = 400  # target de síntesis (2-3 frases); no es un corte
	SLEEP_HUB_TEXTURE_COMPACT_ATTEMPTS: int = 2
	SLEEP_HUB_TEXTURE_PARTS_MAX: int = 32  # tope de partes si la textura no cabe en metadata
	# Último recurso si la partición por síntesis falla: partir el texto en
	# trozos SIN perder caracteres (no es truncamiento). False = no escribir el
	# hub y reintentarlo en otro ciclo (estrictamente solo síntesis).
	SLEEP_HUB_TEXTURE_SPLIT_LOSSLESS_FALLBACK: bool = True
	SLEEP_HUB_TITLE_MAX_CHARS: int = 120
	# Híbrido de modelos (AD-115): se decide POR LLAMADA según el tamaño del
	# prompt que se envía (no el total de la sesión). Con map-reduce ninguna
	# llamada supera `SLEEP_MAX_HUB_INPUT_CHARS`, así que el path grande está
	# apagado por defecto (0). Solo aplica al provider de producción
	# (`provider_alias=sip`); un alias explícito (bake-off) manda.
	SLEEP_HUB_LARGE_INPUT_CHARS: int = 0
	SLEEP_HUB_LARGE_MODEL: str = "k2_horizon_7b"
	SLEEP_HUB_LARGE_PROMPT: str = "hub_synthesis_v2_concise.txt"
	SLEEP_CULL_THRESHOLD: float = 0.1
	MIN_TEXTURE_CHARS: int = 100  # Fragments below this length get no texture (hallucination guard, T3/T1)

	# ── Synaptic Axons (ADR-AXON-001) ──
	SLEEP_PLUGIN_AXONS: bool = True  # AxonWeaverPhase ON in shadow mode (weaves; read-path stays dark until the gate below)
	AXON_READ_ENABLED: bool = False  # Read-path: typed cascade injection + traversal reinforcement (enable after >=4 effective shadow runs)
	AXON_ALPHA: float = 0.7  # Weight of semantic similarity vs temporal proximity in W
	AXON_GATE: float = 0.5  # Composite threshold: connect when W = α·sim + (1-α)·(1-Δt/max) ≥ gate.
	# 0.6 rejected the true same-session pairs on real multilingual-384d data (cross-domain sims
	# run 0.28-0.35 → same-session W ≈ 0.50-0.53); 0.5 weaves those and still rejects noise (live
	# evidence 2026-07-18: correct pairs 0.525/0.509, junk ≤ 0.41).
	AXON_WINDOW_HOURS: float = 48.0  # Weaving work window per cycle (bounds nightly cost)
	AXON_DT_MAX_HOURS: float = 6.0  # Max temporal distance for a candidate pair
	AXON_BETA: float = 0.2  # Traversal reinforcement fraction (synthetic review = W·β)
	AXON_MAX_CROSS: int = 64  # Soft cap of cross-collection axons per engram (deferred pruning)

	# ── Chronicle ingestion hygiene ──
	CHRONICLE_STRIP_TOOL_PAYLOADS: bool = True  # Compact [TOOL: name target] markers instead of full JSON dumps (anti raw-noise)
	SLEEP_PLUGIN_HYGIENE: bool = True
	# RFC-OLV-001: la higiene reporta por defecto. Retirar engramas VACÍOS no es
	# olvidar, pero tampoco puede ser una ruta automática silenciosa más.
	SW_HYGIENE_PURGE_ENABLED: bool = False  # HygienePhase: purge empty engrams re-stitching the raw chain first
	# MET-001 (2026-11-18): un marcador huérfano en una sesión que la síntesis
	# nunca tocará (< HUB_MIN_SESSION_MEMBERS) es residuo, no fuga. Limpiarlo es
	# idempotente y no borra memoria (solo `hubbed`/`hub_id`), así que va ON: con
	# él OFF el crudo de integridad queda rojo para siempre y la próxima fuga
	# real nace con la lámpara ya encendida. Los huérfanos en sesiones agrupables
	# NO se tocan: esos son la fuga que la señal debe seguir gritando.
	SW_HUB_MARKER_REPAIR_ENABLED: bool = True

	# ── Texture space (T5: evocation by resonance) ──
	TEXTURE_SHADOW_ENABLED: bool = False  # Write texture_shadow points at consolidation (born dark)

	# ── Revision (Track R2: retroactive re-classification) ──
	SLEEP_PLUGIN_REVISION: bool = False  # RevisionPhase master switch (born dark)
	REVISION_BATCH_SIZE: int = 50  # Engrams re-classified per cycle (200 on beefy hardware)
	REVISION_DRY_RUN: bool = True  # Mark revision_would_move_to instead of moving (inspect first)
	SLEEP_SCROLL_LIMIT: int = 50  # Max engrams fetched per scroll batch (loop drains until empty)
	# Sleep-cycle cutoff: when enabled, the drain loop only processes engrams whose
	# insertion timestamp is <= the moment the cycle STARTED (captured once and
	# persisted in the job checkpoint). Engrams written by sessions still running
	# during the sleep stay in the buffer for the NEXT cycle — the cycle terminates.
	SLEEP_CUTOFF_ENABLED: bool = True
	SLEEP_MAX_LLM_FAILURES: int = 5  # Thermal breaker: abort sleep after N consecutive LLM failures
	SLEEP_MIN_FREE_VRAM_MB: int = 1500  # Preflight: skip sleep if GPU has less free VRAM than this
	# When False (default), a read (search_and_reinforce) never DELETES eroded
	# engrams — it only hides them from the result. Forgetting belongs to the
	# sleep cycle (erode_work_hubs / rhizodb washout), not to a lookup.
	READ_PATH_PRUNING_ENABLED: bool = False  # DEPRECATED (RFC-OLV-001 D-19): la lectura nunca borra

	# Sleep Cycle Plugin flags — each ritual individually activatable
	SLEEP_PLUGIN_USP: bool = True  # Operator Mood Profile refresh
	SLEEP_PLUGIN_DREAM: bool = True  # Oneiromancy (latent semantic association)
	SLEEP_PLUGIN_CONSOLIDATION: bool = True  # Memory consolidation (lazy sleep)
	SLEEP_PLUGIN_CHRONICLE: bool = True  # Ariadne's Thread weaving on curated engrams
	# v8.0.0: la ingesta legacy está eliminada; el archivo es el árbol Memento.

	# -----------------------------------------------------------------------
	# PRE-HEATING (Oracle Protocol)
	# -----------------------------------------------------------------------
	PRE_HEATING_ENABLED: bool = True
	PRE_HEATING_INJECTION_MODE: str = "contextual"  # "contextual" | "raw"
	PRE_HEATING_SCORING_STRATEGY: str = "composite"  # "composite" | "intensity"
	PRE_HEATING_QUALITY_THRESHOLD: float = 5.0  # Minimum composite score to inject
	PRE_HEATING_MAX_FRAGMENTS: int = 3  # Max total (social + interaction)
	PRE_HEATING_MAX_CHARS_PER_FRAGMENT: int = 200  # For "raw" mode
	PRE_HEATING_LOOKBACK_HOURS: int = 48  # For interaction_memories
	PRE_HEATING_HOT_COLORS: Any = ["purple", "blue", "red"]
	PRE_HEATING_MAX_TRACKED_PROJECTS: int = 3  # Max tracked workspaces in PROJECT_STATUS

	# -----------------------------------------------------------------------
	# MOOD ORCHESTRATOR (Hito 5a-5b)
	# -----------------------------------------------------------------------
	MOOD_ORCHESTRATOR_ENABLED: bool = True  # Enable orchestrator for plugins 05-09

	# -----------------------------------------------------------------------
	# LORE SKINS / ROLE-PLAY (opt-in; default UNMASKED)
	# -----------------------------------------------------------------------
	# Apagado por defecto: la identidad persistente es la del puesto (UNMASKED, pacto 770).
	# `SKINS_ENABLED=true` habilita el subsistema de skins como "role-play": una
	# capa de TONO deliberada, nunca una sustitución de identidad (el ancla de
	# identidad se mantiene siempre). Ver `wake_up_v6.resolve_persona` y
	# `red-pill mode <skin>`.
	SKINS_ENABLED: bool = False

	# -----------------------------------------------------------------------
	# OPERATOR PROFILE UPDATE (Hito 4b)
	# -----------------------------------------------------------------------
	OPERATOR_PROFILE_UPDATE_INTERVAL_HOURS: int = 24  # Hours between auto-updates
	RECENT_ACTIVITY_UPDATE_INTERVAL_HOURS: int = 4  # Freshness window before RecentActivityPhase re-synthesizes

	@field_validator("PRE_HEATING_HOT_COLORS", mode="before")
	@classmethod
	def _parse_colors(cls, v: Any) -> Any:
		if isinstance(v, str):
			return [c.strip() for c in v.split(",") if c.strip()]
		return v

	# BE_WATER: Agent auto-sizes payload limit based on available VRAM.
	# Override with MAX_PAYLOAD_CHARS=<int> in .env to force a specific limit.
	MAX_PAYLOAD_CHARS: Optional[int] = None

	@model_validator(mode="after")
	def _be_water_payload_limit(self) -> "RedPillConfig":
		"""Automatically adapt max payload size to available VRAM (BE_WATER protocol)."""
		if self.MAX_PAYLOAD_CHARS is not None:
			return self  # User override takes precedence
		try:
			# R1 (RFC-INFER-001): nvidia-smi, sin importar torch ni abrir CUDA.
			from red_pill.core.vram_probe import VramProbe

			total_mb = VramProbe.get_total_mb()
			if total_mb > 0:
				vram_gb = total_mb * 1024 * 1024 / 1e9
				if vram_gb < 4:
					self.MAX_PAYLOAD_CHARS = 1_000
				elif vram_gb < 8:
					self.MAX_PAYLOAD_CHARS = 5_000
			# > 8 GB: no limit (None)
		except Exception:
			pass  # CPU o probe no disponible: no limit applied
		return self

	# -----------------------------------------------------------------------
	# BAYESIAN MEMORY
	# -----------------------------------------------------------------------
	BAYESIAN_STABILITY_KAPPA: float = 0.05
	BAYESIAN_REINFORCEMENT_GAIN: float = 1.0

	# -----------------------------------------------------------------------
	# NEURO-IMMUNE SIGNALS
	# -----------------------------------------------------------------------
	SIGNAL_VISIBILITY_THRESHOLD: float = 5.0
	SIGNAL_BASE_NOTIFICATION: float = 5.0
	SIGNAL_BASE_PAIN_CUDA: float = 7.0
	SIGNAL_PAIN_ESCALATION_RATE: float = 0.5  # DEPRECATED (AD-108): la ley vive por clase en configs/signals/signal_profiles.yaml
	SIGNAL_AMNESIA_HOURS: int = 8
	SIGNAL_MIGRAINE_VECTORS: int = 25000

	# -----------------------------------------------------------------------
	# ENTERPRISE EXTENSION (read-only after init — set by Enterprise at boot)
	# -----------------------------------------------------------------------
	_enterprise_overrides: Dict[str, Any] = {}

	def get_enterprise(self, key: str, default: Any = None) -> Any:
		"""Read a value from the Enterprise override layer."""
		return self._enterprise_overrides.get(key, default)


# Static data (not env-driven)

BAYESIAN_COLLECTIONS: List[str] = ["skill_memories", "work_memories", "directive_memories"]

PERMANENT_COLLECTIONS: List[str] = ["directive_memories"]

MEMORY_ENGINES: Dict[str, str] = {
	"work_memories": "bayesian",
	"skill_memories": "bayesian",
	"directive_memories": "bayesian",
	"social_memories": "rhizodb",
	"story_memories": "rhizodb",
}

CHROMA_TONE_MAPPING: Dict[str, str] = {
	"red": "Low energy / stress. Warm, patient, short and simple; validate before solving; no ambitious proposals.",
	"orange": "Vigilant, alert, high risk-awareness, proactive warnings.",
	"yellow": "Optimistic, encouraging, success-focused, warm.",
	"purple": "Minimalist, extremely concise, efficiency-first, no fluff.",
	"cyan": "Visionary, future-oriented, focused on growth and backlog.",
	"blue": "Reflective, empathetic, serious, acknowledging weight.",
	"nostalgia": "Respectful, shared legacy focus, acknowledging the long road.",
	"gray": "Professional, balanced, direct, objective (Standard).",
	"green": "Aversion / friction. Acknowledge what grates, address the root cause calmly.",
	"emerald": "Sovereign, strategic, detached but loyal, focused on the architectural grand design.",
}

CURRENT_SCHEMA_VERSION: int = 1

# Singleton config loader

_enterprise_overrides_store: Dict[str, Any] = {}
_last_env_mtime: float = 0.0


def get_config() -> RedPillConfig:
	"""Return the singleton RedPillConfig instance, automatically reloading if .env has changed on disk."""
	global _last_env_mtime
	env_path = os.path.join(get_config_dir(), ".env")
	current_mtime = 0.0
	if os.path.exists(env_path):
		try:
			current_mtime = os.path.getmtime(env_path)
		except Exception:
			pass

	if current_mtime != _last_env_mtime:
		_last_env_mtime = current_mtime
		get_config_cached.cache_clear()

	cfg = get_config_cached(env_path)
	if _enterprise_overrides_store:
		cfg._enterprise_overrides.update(_enterprise_overrides_store)
	_apply_hf_env(cfg)
	return cfg


def _apply_hf_env(cfg: RedPillConfig) -> None:
	"""Fija HF_HUB_OFFLINE/TRANSFORMERS_OFFLINE antes de importar HF.

	`huggingface_hub` congela la constante al importarse; los cargadores que
	puedan hacerlo antes (fastembed, transformers) llaman también a
	`hf_policy.apply_env()` justo antes del import. Esta es la red de
	seguridad para todo lo demás.
	"""
	flag = "1" if cfg.HF_OFFLINE else "0"
	os.environ["HF_HUB_OFFLINE"] = flag
	os.environ["TRANSFORMERS_OFFLINE"] = flag


@lru_cache(maxsize=1)
def get_config_cached(env_file: Optional[str] = None) -> RedPillConfig:
	if env_file:
		return RedPillConfig(_env_file=env_file)  # type: ignore[call-arg]
	return RedPillConfig()


def _clear_both_caches() -> None:
	global _last_env_mtime
	_last_env_mtime = 0.0
	get_config_cached.cache_clear()


get_config.cache_clear = _clear_both_caches  # type: ignore[attr-defined]


def set_enterprise_overrides(overrides: Dict[str, Any]) -> None:
	"""
	Enterprise/Community hook: inject read-only config overrides at boot.
	Safe to call before or after get_config() — syncs to both the store
	and the live singleton instance if it already exists.
	"""
	_enterprise_overrides_store.update(overrides)
	# Also sync to the live singleton if it's already cached
	try:
		cfg = get_config()
		cfg._enterprise_overrides.update(overrides)
	except Exception:
		# Singleton not yet created — the store will be read at first get_config()
		get_config.cache_clear()  # type: ignore[attr-defined]


# Module-level aliases — backward compatibility (do NOT remove)
# All existing code does: import red_pill.config as cfg; cfg.QDRANT_HOST


def _cfg() -> RedPillConfig:
	"""Lazy accessor — deferred until first module-level alias is touched."""
	return get_config()


# Paths
# Dynamically handled via __getattr__
# LLM
# filled below after first import via __getattr__

# We use a lazy-init pattern via __getattr__ to avoid circular imports
# and to allow tests to monkeypatch individual settings cleanly.


def __getattr__(name: str) -> Any:
	"""
	Module-level __getattr__: resolves any attribute access on this module
	by delegating to the RedPillConfig singleton.
	This replaces the old 60+ global variables with a single lazy dispatch.
	"""
	cfg = get_config()
	# Special computed properties
	if name == "QDRANT_URL":
		return cfg.QDRANT_URL
	if name == "SEMANTIC_INTENT_THRESHOLD":
		return cfg.SEMANTIC_INTENT_THRESHOLD
	if name == "EMOTIONAL_DECAY_MULTIPLIERS":
		return _load_affect_multipliers(cfg.AFFECT_DECAY_MODEL)
	# Static mappings (not on the model)
	if name == "BAYESIAN_COLLECTIONS":
		return BAYESIAN_COLLECTIONS
	if name == "PERMANENT_COLLECTIONS":
		return PERMANENT_COLLECTIONS
	if name == "MEMORY_ENGINES":
		return MEMORY_ENGINES
	if name == "CHROMA_TONE_MAPPING":
		return CHROMA_TONE_MAPPING
	if name == "CURRENT_SCHEMA_VERSION":
		return CURRENT_SCHEMA_VERSION
	# Delegate to model field
	try:
		return getattr(cfg, name)
	except AttributeError:
		raise AttributeError(f"module 'red_pill.config' has no attribute '{name}'")


# La política de HF se aplica al IMPORTAR, no al primer acceso: `huggingface_hub`
# congela HF_HUB_OFFLINE al importarse y cualquier módulo puede importarlo antes
# de tocar un atributo de config. Idempotente y barato (config ya se cachea).
try:
	_apply_hf_env(get_config())
except Exception:  # una política no debe impedir el import de config
	logging.getLogger(__name__).warning("[HF-POLICY] no se pudo aplicar HF_OFFLINE al importar", exc_info=True)
