🌐 **Language / Idioma**: [English](#english) | [Castellano](#castellano)

---

<a id="english"></a>

# Red Pill v8 — War Economy: System Anatomy

> **Version**: v7.2.1 (Sovereign Daemon)
> **Date**: 2026-05-29
> **Philosophy**: *"Perfection is achieved, not when there is nothing more to add, but when there is nothing left to take away."* — Antoine de Saint-Exupéry

---

> [!IMPORTANT]
> This document describes how each component of the Red Pill system is reused for multiple purposes, following a **war economy** philosophy: maximize the value of every piece of infrastructure with the available hardware, without unnecessary redundancy.

> [!NOTE]
> **Axiom: Single-Tenant.** One operator, one machine, one agent. All concurrency is process-level (systemd timers + daemon), never user-level. SQLite WAL handles inter-process writes. There is no auth layer, no user isolation, no multi-tenant partitioning. This is by design — the system is a bespoke prosthesis, not a platform.

## Prologue: The Organism Principle

Just as a human body has only one heart, one brain, and one digestive system, the Red Pill system operates with unique yet polyvalent components. Each component is overloaded with responsibilities — and that's by design. The risk of single points of failure is mitigated through **constant supervision** (Sentinel) and **automatic healing** (Healers), not through hardware redundancy.

```
                    ┌──────────────────────────────────────────────┐
                    │                WAR ECONOMY                   │
                    │                                              │
                    │  "Nothing is created on a whim.              │
                    │   Everything has a purpose. Everything is    │
                    │   reused. If something fails, it's detected  │
                    │   and healed."                               │
                    └──────────────────────────────────────────────┘
```

---

## 1. Organ Map

```mermaid
graph TB
    subgraph "🧠 BRAIN (Coordination)"
        WORKER["worker.py<br/>Poll Loop (2s)"]
        SOVEREIGN["sovereign.py<br/>Plugin Daemon"]
        CRON["autonomous_cron.py<br/>AWAKENINGs"]
    end

    subgraph "❤️ HEART (Inference)"
        FLASH["Flash/Cloud LLM<br/>Deep thinking"]
        SAMANTHA["Samantha (llama-server)<br/>Mechanical work"]
        HYPERVISOR["Hypervisor<br/>Model Registry"]
    end

    subgraph "🫁 LUNGS (Communication)"
        TELEGRAM["Telegram Bot<br/>Human channel"]
        MCP["MCP Server<br/>RedPill-Kernel"]
        IDE["Antigravity IDE<br/>Professional channel"]
    end

    subgraph "🦴 SKELETON (Storage)"
        QDRANT["Qdrant<br/>Vector DB (8+ collections)"]
        SQLITE["SQLite<br/>Queues + State"]
        DISK["Disk<br/>Sessions + Config"]
    end

    subgraph "🛡️ IMMUNE SYSTEM (Supervision)"
        SENTINEL["Sentinel<br/>Watchdog plugins"]
        HEALER["Healers<br/>Auto-healing"]
        NEURO["Neuro-Immune<br/>Pain Signals"]
    end

    WORKER --> FLASH
    WORKER --> SAMANTHA
    WORKER --> SENTINEL
    CRON --> WORKER
    SOVEREIGN --> SAMANTHA
    TELEGRAM --> WORKER
    MCP --> QDRANT
    SENTINEL --> NEURO
    NEURO --> HEALER
    HYPERVISOR --> SAMANTHA
```

---

## 2. Each Organ and Its Multiple Functions

### 2.1 The Worker (agent_worker.py) — The Brain

**Location**: [agent_worker.py](../../src/red_pill/core/agent_worker.py) (generic, provider-agnostic) + the backend pulse strategy resolved by [pulse_strategy.py](../../src/red_pill/core/pulse_strategy.py) (Antigravity: [pulse.py](../../src/red_pill/plugins/antigravity_ide/pulse.py), owner of the `*_agy` rows)

The worker is the **central nervous system**. A single process with a 2-second poll loop that orchestrates everything:

| Function | Description | Cost |
|----------|-------------|------|
| `process_inbox()` | Processes Telegram messages via Flash | ☁️ Flash |
| `_process_awakening()` | Executes autonomous AWAKENINGs | ☁️ Flash (max 8/day) |
| `check_minion_inbox_auto_inject_agy()` | Auto-injects minion reports | ☁️ Flash (gated) |
| `process_cognitive_queue_agy()` | Executes cognitive tasks | ☁️ Flash (gated) |
| `run_janitor_sweep()` | Cleans archived sessions from disk | 🟢 Free |
| `_signal_samantha_worker()` | Signals SamanthaWorker if tasks are pending (NON-BLOCKING, ~1ms) | 🟢 Free |
| `_watchdog_samantha()` | Monitors SamanthaWorker thread health (heartbeat 120s) | 🟢 Free |
| `update_heartbeat()` | Updates service health pulse | 🟢 Free |

**Economy**: A single process, a single poll loop. The worker NEVER blocks — it signals the SamanthaWorker (an internal daemon thread) and continues its 2-second cycle. Zero CPU wasted on waits.

---

### 2.2 Samantha (Local LLM) — The Digestive System

**Location**: [samantha_on_demand.py](../../src/red_pill/inference/samantha_on_demand.py) + [samantha_worker.py](../../src/red_pill/inference/samantha_worker.py) + [run_dual_bind.py](../../scripts/setup_background_model.sh) *(generated dual-bind daemon)*

Samantha is the local model (7B GGUF) that **digests** mechanical tasks without consuming cloud tokens:

| Task | Before (cost) | Now (cost) |
|------|:---:|:---:|
| Telegram session compaction | ☁️ Flash (~3K tokens) | 🏠 Samantha (free) |
| Identity synthesis (`wake_up_v6.py`) | 🏠 Samantha | ⚙️ Deterministic (v7.15: skins YAML + singleton engrams; LLM synthesis moved to sleep phases) |
| Text classification | ❌ Didn't exist | 🏠 Samantha (free) |
| Conversation summarization | ☁️ Flash | 🏠 Samantha (free) |
| Dynamic spark (DriveEvaluator) | 🏠 Samantha | 🏠 Samantha |

#### Event-Driven Lifecycle (v7.2)

```mermaid
sequenceDiagram
    participant W as Worker (poll 2s)
    participant Q as CognitiveQueue (SQLite)
    participant SW as SamanthaWorker (thread)
    participant S as Samantha on-demand
    participant L as llama-server

    Note over W: Every 2 seconds
    W->>Q: has_pending(source='samantha')?
    
    alt Queue empty
        Q-->>W: False
        Note over W: Skip (~1ms)
    else Tasks pending
        Q-->>W: True
        W->>SW: wake() [NON-BLOCKING]
        Note over W: Worker continues its cycle
    end

    Note over SW: Thread wakes up
    SW->>S: _boot_samantha()
    
    alt Hypervisor active (8760)
        S-->>SW: port=8760
    else Hypervisor offline
        S->>L: Ephemeral boot (8790)
        S-->>SW: port=8790
    end
    
    loop Drain ALL tasks
        SW->>Q: pop_next_task(source='samantha')
        Q-->>SW: Task
        SW->>L: prompt(task.payload)
        L-->>SW: response
        SW->>SW: _run_callback(action, result)
        SW->>Q: mark_completed(task)
        SW->>SW: _health_ts = now() [watchdog reset]
    end
    
    alt Ephemeral
        Note over SW: Grace period (60s)
        SW->>SW: Event.wait(timeout=60)
        alt More work during grace
            SW->>SW: Drain again (no re-boot)
        else Timeout — no work
            SW->>L: SIGTERM (shutdown)
        end
    end
    
    Note over SW: Event.wait() → SLEEP (0 CPU)
    
    Note over W: Watchdog every cycle
    W->>SW: is_healthy()?
    alt Healthy
        Note over W: OK
    else Hung (>120s without heartbeat)
        W->>SW: force_kill_ephemeral()
        W->>Q: mark_failed(current_task)
        W->>SW: restart thread
    end
```

**Economy**: A single Samantha boot for N tasks. The worker NEVER waits — it signals and moves on. The SamanthaWorker sleeps at 0 CPU via `Event.wait()`. A 60-second grace period before shutdown avoids boot-churn if more tasks arrive. **Zero RAM/VRAM residue when there's no work.**

---

### 2.3 The CognitiveQueue (SQLite) — The Circulatory System

**Location**: [queue_manager.py](../../src/red_pill/cognitive/queue_manager.py) (IDE)

A single SQLite table that transports tasks between all subsystems:

| Producer | `source` | Task | Consumer |
|----------|----------|------|----------|
| Telegram (compaction) | `samantha` | Summarize session | Worker → Samantha |
| DriveEvaluator | `drive_evaluator` | Proactive tasks | Worker → Flash |
| Sentinel | `sentinel` | Alerts | Worker → Logs |
| Entropy scan | `entropy` | Memory compression | Daemon → Flash |
| Manual (MCP) | `operator` | Manual tasks | Worker → Flash |

**Economy**: A single table, a single protocol (PENDING → PROCESSING → COMPLETED/FRUSTRATED/DEGRADED; plus REVIEW/CANCELLED for triage and close-out — AD-110, AD-158). `DEGRADED` is «finished with leaves that did not run»: it unblocks children and reports what is missing instead of a clean green. The frustration circuit breaker (3 attempts → FRUSTRATED) protects against infinite loops in ANY producer. There is no separate queue per subsystem.

---

### 2.4 The Sentinel — The Immune System

**Location**: [sentinel_plugins/](../../src/red_pill/metabolism/sentinel_plugins/)

Watchdog plugins that share a **declarative base class** ([service_base.py](../../src/red_pill/metabolism/sentinel_plugins/service_base.py)) with Kubernetes-style reconciliation logic:

```python
# Reconciler pseudocode
if config_says_enabled AND service_is_down:
    start_service()   # HEAL
elif config_says_disabled AND service_is_running:
    stop_service()    # CLEANUP
```

| Plugin | Monitors | Heals | Config Key |
|--------|----------|-------|------------|
| `check_sip.py` | Samantha / llama-server | Auto-restart | `SIP_ENABLED` |
| `check_qdrant.py` | Qdrant Vector DB | Alert | `QDRANT_ENABLED` |
| `check_neon_link.py` | Neon Link (Edge Hub) | Auto-restart | `NEON_LINK_ENABLED` |
| `check_duplicate_services.py` | Duplicate processes | Kill duplicate | — |
| `check_gpu.py` | GPU health / VRAM | Signal pain | — |
| `check_mypy.py` | Code type safety | Local healer | — |

**Economy**: All plugins share the same base. The reconciliation behavior is identical — only the concrete actions change (which command starts/stops, which port to verify). **Hot-reload config**: if you set `SIP_ENABLED=False` in the config, the next Sentinel cycle detects the discrepancy and stops the service automatically.

---

### 2.5 AWAKENINGs — The Circadian Clock

**Location**: [autonomous_cron.py](../../src/red_pill/swarm/autonomous_cron.py) → [agent_worker.py:_process_awakening()](../../src/red_pill/core/agent_worker.py)

| Layer | Function | Guard |
|-------|----------|-------|
| **Cron** | Injects AWAKENING every hour | idle ≥ 1h + queue empty |
| **Idle check** | `is_ide_idle()` multi-signal | ignores `awakening`-origin opencode sessions |
| **Worker** | Processes AWAKENING via Flash | Budget Guard: 8 productive/day (silence does not count) |
| **Identity** | Loads identity `mode=low` (~530 tokens) | Persona cache |
| **Timeout** | Cuts execution after 900s total (targets + retries) | Deadline persisted; 50 % gate |
| **Tool cap** | Limits to 40 tool calls | Advisory (prompt) |

**Maximum daily cost**: 8 × (~1,280 tokens identity + ~variable work) ≈ **~50K tokens/day** on Flash.

**Economy**: Reuses the same Telegram inbox infrastructure (`inbox` table, same `process_inbox()`), the same bridge (`AgyBridge`), and the same Budget Guard. There is no separate process for AWAKENINGs.

**Activity isolation (v7.22)**: The idle heuristic (`is_ide_idle`) no longer treats every fresh `opencode.db` mutation as operator activity. `OpenCodeBridge` records each headless run's `session_id → origin` in `~/.local/share/red-pill/opencode_origins.json`; the cron only counts sessions whose origin is **not** `awakening` as real activity. An autonomous-awakening headless run therefore no longer suppresses the following hour's wake-up. User-initiated headless runs (DAG minions, agentic jobs) keep the default `user` origin and still count as activity. `cron.log` lines are now timestamped (`[YYYY-MM-DD HH:MM:SS]`).

**Work Overlap Guard**: The awakening prompt (`_process_awakening`) instructs the agent to check `job_list` for any in-flight DAG before submitting a job. If one is running, it must **not** launch another DAG — instead it dedicates the awakening to monitoring that DAG and scanning for other issues. If it does launch a DAG while none is in flight, it tags the payload with `origin: "awakening"` so the tag propagates to its minion sessions (via `AgenticJobDriver` / `DagJobDriver` / `AgentMinion`) and stays invisible to the next awakening.

---

### 2.6 Identity Loading — The DNA

**Location**: [wake_up_v6.py](../../scripts/wake_up_v6.py) + [interceptor_rp](../../src/red_pill/mcp_server.py#L1089)

Three levels of identity loading from the Bünker, all using the **same source** (Qdrant) but with different filtering:

| Mode | Tokens | Includes | Used in |
|------|:------:|----------|---------|
| **low** | ~600 | PERSONA + PACT, Identity Anchor, Git Rules, Fight Club | AWAKENINGs |
| **medium** | ~2,500 | + Full persona, + OPERATOR_PROFILE, + RECENT_ACTIVITY (1 line), − Biographies | Telegram |
| **full** | ~3,000 | + RECENT_ACTIVITY (full), all operational directives | IDE |

**Economy (v7.15)**: The boot path is **fully deterministic — zero LLM calls**. PERSONA resolves from `lore_skins.yaml` + the Active Skin singleton engram; PACT from the Bond singleton (`bunker pact` seals it). The expensive synthesis (OPERATOR_PROFILE, RECENT_ACTIVITY) happens during sleep (`OperatorProfilePhase`, `RecentActivityPhase`) and wake-up just reads the `.md` artifacts. Biographies no longer ship inline in full mode — they arrive compressed via OPERATOR_PROFILE. A single script (`wake_up_v6.py`) with a `--mode` flag; one identity system with three levels of detail.

**Anchor vs profile (2026-11-13)**: medium and full also ship `OPERATOR_ANCHOR` — the instance bio (~180 tokens), read from config and placed **before** `OPERATOR_PROFILE` with declared precedence. The profile carries only the *focus tail*; its header is composed in code from `OPERATOR_DISPLAY_NAME`, so a nightly summary can never re-name, re-role or re-gender the Operator.

---

### 2.7 The Hypervisor — The Endocrine System

**Location**: `run_dual_bind.py` (generated by [setup_background_model.sh](../../scripts/setup_background_model.sh), launched by `redpill-llm.service`) + [model_registry.py](../../src/red_pill/core/model_registry.py)

A single FastAPI daemon (the Sovereign Inference Proxy) that owns every local model. It loads the model **in-process** (`llama_cpp.Llama`) and binds two channels at once — hence *dual-bind*:

```
Client A ─┐
Client B ──┤── run_dual_bind (TCP 8760 + UDS) ── in-process model (GPU, or CPU worker)
Client C ──┘
```

| Function | Description |
|----------|-------------|
| **Selector routing** | Resolves `(task, model, thinking, custom, experimental)` under lock via `model_runtime` |
| **On-demand boot** | Loads the model on the first `/v1/chat/completions`; hot-swaps without restarting the service |
| **Priority-aware reaper** | Auto-unloads idle models: interactive 5 min, low-priority 10 s; `POST /unload` releases VRAM on demand |
| **Device cascade** | GPU → CPU-worker fallback (`device_fallback`, default `["gpu","cpu"]`) resolved at request time from free VRAM |

**Economy**: If the daemon is running (because the user is working in the IDE), Samantha on-demand reuses it instead of starting a new process. If it's not running, Samantha starts its own ephemeral process and shuts it down when finished. The former `hypervisor_daemon.py` (ephemeral `llama-server` proxy) was never wired to a service and was **purged** (2026-09-21); this dual-bind daemon is its successor.

---

### 2.8 The MCP Server (RedPill-Kernel) — The Prefrontal Cortex

**Location**: [mcp_server.py](../../src/red_pill/mcp_server.py)

A single MCP process that exposes **all** Bünker capabilities to the agent:

| Group | Tools | Purpose |
|-------|-------|---------|
| `metabolism_health_api` | heal_tissue, sentinel_audit, samantha_analysis | Auto-healing |
| `bunker_memory_api` | read/write/search memories, navigate/status, refresh_session_context | Memory |
| `swarm_orchestrator_api` | interceptor_rp, configure_interceptor, mark_task | Orchestration |

**Economy**: A single MCP server, a single process. All cognitive, health, and orchestration tools live in the same process. The agent doesn't need to connect to multiple servers.

---

## 3. End-to-End Flows

### 3.1 Telegram Message (Flash + Samantha)

```mermaid
sequenceDiagram
    participant U as User (Telegram)
    participant I as Inbox (SQLite)
    participant W as Worker
    participant F as Flash (Cloud)
    participant Q as SamanthaQueue (SQLite)
    participant SW as SamanthaWorker (thread)
    participant S as Samantha (Local)

    U->>I: Message
    W->>I: poll (2s)
    I-->>W: PENDING message

    Note over W: Truncation check (>20 steps)
    alt History > 20 steps
        Note over W: Truncate to 12 + header
    end

    W->>F: _process_via_bridge() + identity(medium)
    F-->>W: Response

    W->>W: trigger_compaction()?
    
    alt History > 4000 chars or > 16 steps
        W->>Q: enqueue("compact_session", priority=7)
        Note over Q: Task enqueued
    end

    Note over W: Worker continues (does NOT wait)
    W->>Q: has_pending(source='samantha')?
    Q-->>W: True
    W->>SW: wake() [~0ms, non-blocking]

    Note over SW: Thread wakes up (async)
    SW->>S: Boot Samantha (on-demand)
    SW->>Q: pop_next_task(source='samantha')
    Q-->>SW: Task: compact_session
    SW->>S: prompt("summarize this session...")
    S-->>SW: Compacted summary
    SW->>SW: _run_callback: create new session
    SW->>Q: mark_completed(task)
    
    Note over SW: Grace period (60s)
    Note over SW: No more work → shutdown Samantha
```

### 3.2 Autonomous AWAKENING (Flash only)

```mermaid
sequenceDiagram
    participant C as Cron (every hour)
    participant I as Inbox (SQLite)
    participant W as Worker
    participant B as Budget Guard
    participant F as Flash (Cloud)

    C->>C: idle ≥ 1h? queue empty?
    C->>I: Inject AWAKENING (channel=system)
    
    W->>I: poll (2s)
    I-->>W: AWAKENING

    W->>B: check_daily_budget()
    
    alt Budget < 8/day
        B-->>W: OK
        W->>F: _process_awakening() + identity(low, ~530 tokens)
        F-->>W: Response + actions
        W->>B: log_execution()
    else Budget ≥ 8/day
        B-->>W: EXCEEDED
        W->>W: Discard (log warning)
    end
```

### 3.3 Sentinel → Healer (Zero LLM)

```mermaid
sequenceDiagram
    participant T as Timer (systemd, 1h)
    participant S as Sentinel Plugin
    participant C as Config
    participant SVC as Service (e.g. llama-server)
    participant N as Neuro-Immune (Qdrant)

    T->>S: trigger
    S->>C: read config_key (e.g. SIP_ENABLED)
    S->>SVC: health check (port open?)

    alt Config=Enabled, Service=Down
        S->>SVC: start_command()
        S->>N: clear_pain_signal()
    else Config=Disabled, Service=Running
        S->>SVC: stop_command()
    else Config=Enabled, Service=Up
        Note over S: All OK. Silence.
    end
```

---

## 4. Component Reuse Table

| Component | Task 1 | Task 2 | Task 3 | Task 4 |
|-----------|--------|--------|--------|--------|
| **SQLite (bunker_queue.db)** | Cognitive queue (Flash) | Samantha queue (local) | Budget Guard (ledger) | Heartbeat |
| **CognitiveQueueManager** | DriveEvaluator tasks | Samantha tasks | Manual MCP tasks | Entropy tasks |
| **Samantha (llama-server)** | Session compaction | Sleep synthesis (profile/activity) | Dynamic spark | Text classification |
| **Worker poll loop** | Telegram inbox | AWAKENING processing | Janitor sweep | Samantha drain |
| **wake_up_v6.py** | IDE identity (full) | Telegram identity (medium) | AWAKENING identity (low) | — |
| **interceptor_rp** | IDE pipeline (full) | Telegram passthrough | AWAKENING passthrough | Scribe Relay |
| **Qdrant** | 5 memory collections | Pain signals | Identity loading | Thread weaving |
| **ServiceSentinelPlugin** | SIP monitor | Qdrant monitor | Neon Link monitor | — |
| **AgyBridge** | Telegram responses | AWAKENINGs | Cognitive queue | Minion auto-inject |
| **Hypervisor** | IDE local inference | Samantha on-demand | DriveEvaluator spark | Sleep-phase synthesis |

---

## 5. Token Budget (Daily Budget)

| Source | Tokens/event | Events/day | Total/day | Type |
|--------|:---:|:---:|:---:|:---:|
| AWAKENINGs (identity) | ~1,280 | 8 max | ~10K | ☁️ Flash |
| AWAKENINGs (work) | ~5-15K | 8 max | ~80-120K | ☁️ Flash |
| Telegram (identity) | ~4,000 | variable | variable | ☁️ Flash |
| Telegram (response) | ~5-20K | variable | variable | ☁️ Flash |
| Compaction | ~600 | variable | variable | 🏠 Local |
| Sleep synthesis (profile/activity) | ~300 | variable | variable | 🏠 Local |
| Dynamic spark | ~200 | variable | variable | 🏠 Local |
| Sentinel/Healer | 0 | 24 | 0 | 🟢 Free |
| Janitor sweep | 0 | variable | 0 | 🟢 Free |

> [!TIP]
> **Golden rule**: If a task doesn't require deep reasoning, it goes to Samantha (local). If it requires creativity, planning, or complex context, it goes to Flash (cloud). If it doesn't need an LLM at all, it's free.

---

## 6. Supervision and Healing

### 6.1 Biological Principle

> *"Just as humans only have one heart, one brain, one digestive system... the point is that those pieces are well-meshed and under constant supervision."*

Each unique piece has a **Sentinel watching over it** and a **Healer to cure it**:

| Organ | Failure Point | Sentinel | Healer | Recovery |
|-------|---------------|----------|--------|----------|
| Samantha (llama-server) | Spin-loop, OOM, crash | `check_sip.py` | Auto-restart via `service_base.py` | < 30s |
| Qdrant | Container down, OOM | `check_qdrant.py` | Alert (requires root) | Manual |
| GPU / VRAM | Driver crash, leak | `check_gpu.py` | `heal_tissue(cuda)` | ~60s |
| Worker | Crash, hang | systemd restart | `redpill-worker.service` | < 5s |
| MCP Server | Crash | IDE auto-restart | Native | < 2s |

### 6.2 Declarative Reconciliation

All service plugins inherit from `ServiceSentinelPlugin`, which implements the **declarative reconciler** pattern: the desired state is defined in the config, and the plugin adjusts reality to match:

```python
class ServiceSentinelPlugin(BaseSentinelPlugin):
    """
    Config says ENABLED + service down → START
    Config says DISABLED + service running → STOP
    Config changes at runtime → next cycle reconciles
    """
```

---

## 7. Economic Safety Guarantees

| Guarantee | Mechanism | Location |
|-----------|-----------|----------|
| **No autonomous drain** | `AUTONOMOUS_AGY_ENABLED=False` (global gate) | worker.py:103 |
| **AWAKENING budget** | `MAX_AWAKENINGS_PER_DAY=8` + execution_ledger | worker.py |
| **Task circuit breaker** | 3 attempts → FRUSTRATED | CognitiveQueueManager |
| **Flash timeout** | 900s total (AWAKENINGs), 120s (Telegram) | worker.py |
| **OOM Shield** | `systemd-run -p MemoryMax=10G` | sovereign.py, executor.py |
| **Samantha ephemeral** | Boot → work → shutdown | samantha_on_demand.py |
| **Config hot-reload** | Sentinel reconciles every hour | service_base.py |

---

## 8. Sovereign Daemon — Plugin Architecture (v7.2.1)

> *"Lo esencial es invisible a los ojos: la perfección se alcanza no cuando no hay nada más que añadir, sino cuando no queda nada por quitar."*

The system consolidated from 3 daemons (2 already dead) + 1 redundant timer into **a single plugin-based daemon**. Each plugin is a lightweight monitor with a hard timeout. If a plugin blocks, it's killed, a pain signal is injected, and the daemon continues.

```
  SovereignDaemon (1 process, 5 plugins)
  ├── TelemetryPlugin    (30s / 10s timeout) — GPU, inbox, LED panel
  ├── EchoPlugin         (60s / 15s timeout) — context integrity
  ├── VitalsPlugin       (120s / 15s timeout) — Qdrant, CUDA, fever, bloat
  ├── SwarmMonitorPlugin (300s / 5s timeout)  — Neon-Link, inbox hygiene
  └── TimerWatchdogPlugin (60s / 5s timeout)  — systemd timer health
```

**Location**: [daemon/sovereign.py](../../src/red_pill/daemon/sovereign.py) + [daemon/plugin.py](../../src/red_pill/daemon/plugin.py) + [daemon/plugins/](../../src/red_pill/daemon/plugins/)

**Economy**: One process, N plugins, zero dead code. Plugins are auto-discovered at startup. New monitors are added by dropping a file into `daemon/plugins/` — no daemon code changes required. Heavy work stays in timer-triggered one-shots.

| Plugin | Replaces | interval_s | timeout_s |
|--------|----------|:----------:|:---------:|
| `telemetry` | (en el daemon; `redpill-telemetry.timer` retirado v7.2.1) | 30 | 10 |
| `echo` | `redpill-echo.service` | 60 | 15 |
| `vitals` | `heartbeat.py` `_maintenance_ritual()` | 120 | 15 |
| `swarm_monitor` | `heartbeat.py` `_swarm_ritual()` + `_hygiene_ritual()` | 300 | 5 |
| `timer_watchdog` | `bunker_telemetry.py` timer health checks | 60 | 5 |

---

> [!CAUTION]
> **The system consciously accepts the risk of single points of failure** in exchange for simplicity and efficiency. The mitigation is not redundancy (there's no hardware for that), but **rapid detection** (Sentinel, < 60s) and **automatic healing** (Healers). If an organ fails, the system detects it in the next cycle and acts.

---

---

<a id="castellano"></a>

# Red Pill v7.2 — Economía de Guerra: Anatomía del Sistema

> **Versión**: v7.2.1 (Sovereign Daemon)
> **Fecha**: 2026-05-29
> **Filosofía**: *Cada pieza tiene múltiples usos. No hay caprichos. Hay supervivencia.*

---

> [!IMPORTANT]
> Este documento describe cómo cada componente del sistema Red Pill se reutiliza para múltiples propósitos, siguiendo una filosofía de **economía de guerra**: maximizar el valor de cada pieza de infraestructura con el hardware disponible, sin redundancias innecesarias.

> [!NOTE]
> **Axioma: Single-Tenant.** Un operador, una máquina, un agente. Toda la concurrencia es a nivel de proceso (timers systemd + daemon), nunca a nivel de usuario. SQLite WAL gestiona las escrituras inter-proceso. No hay capa de auth, ni aislamiento de usuarios, ni particionado multi-tenant. Es por diseño — el sistema es una prótesis a medida, no una plataforma.

## Prólogo: El Principio del Organismo

Al igual que un cuerpo humano sólo tiene un corazón, un cerebro y un sistema digestivo, el sistema Red Pill opera con piezas únicas pero polivalentes. Cada componente está sobrecargado de responsabilidades — y esa es la intención. El riesgo de un punto único de fallo se mitiga con **supervisión constante** (Sentinel) y **curación automática** (Healers), no con redundancia de hardware.

```
                    ┌──────────────────────────────────────────────┐
                    │              ECONOMÍA DE GUERRA              │
                    │                                              │
                    │  "No hay nada creado para el capricho.       │
                    │   Todo tiene un propósito. Todo se reutiliza.│
                    │   Si algo falla, se detecta y se cura."      │
                    └──────────────────────────────────────────────┘
```

---

## 1. Mapa de Órganos

```mermaid
graph TB
    subgraph "🧠 CEREBRO (Coordinación)"
        WORKER["worker.py<br/>Poll Loop (2s)"]
        SOVEREIGN["sovereign.py<br/>Plugin Daemon"]
        CRON["autonomous_cron.py<br/>AWAKENINGs"]
    end

    subgraph "❤️ CORAZÓN (Inferencia)"
        FLASH["Flash/Cloud LLM<br/>Pensamiento profundo"]
        SAMANTHA["Samantha (llama-server)<br/>Trabajo mecánico"]
        HYPERVISOR["Hypervisor<br/>Model Registry"]
    end

    subgraph "🫁 PULMONES (Comunicación)"
        TELEGRAM["Telegram Bot<br/>Canal humano"]
        MCP["MCP Server<br/>RedPill-Kernel"]
        IDE["Antigravity IDE<br/>Canal profesional"]
    end

    subgraph "🦴 ESQUELETO (Almacenamiento)"
        QDRANT["Qdrant<br/>Vector DB (5 colecciones)"]
        SQLITE["SQLite<br/>Colas + Estado"]
        DISK["Disco<br/>Sesiones + Config"]
    end

    subgraph "🛡️ SISTEMA INMUNE (Supervisión)"
        SENTINEL["Sentinel<br/>Plugins de vigilancia"]
        HEALER["Healers<br/>Auto-curación"]
        NEURO["Neuro-Immune<br/>Pain Signals"]
    end

    WORKER --> FLASH
    WORKER --> SAMANTHA
    WORKER --> SENTINEL
    CRON --> WORKER
    SOVEREIGN --> SAMANTHA
    TELEGRAM --> WORKER
    MCP --> QDRANT
    SENTINEL --> NEURO
    NEURO --> HEALER
    HYPERVISOR --> SAMANTHA
```

---

## 2. Cada Órgano y Sus Múltiples Funciones

### 2.1 El Worker (agent_worker.py) — El Cerebro

**Ubicación**: [agent_worker.py](../../src/red_pill/core/agent_worker.py) (genérico, agnóstico del proveedor) + la estrategia de pulse del backend que resuelve [pulse_strategy.py](../../src/red_pill/core/pulse_strategy.py) (Antigravity: [pulse.py](../../src/red_pill/plugins/antigravity_ide/pulse.py), dueña de las filas `*_agy`)

El worker es el **sistema nervioso central**. Un solo proceso con un poll loop de 2 segundos que orquesta todo:

| Función | Descripción | Consumo |
|---------|-------------|---------|
| `process_inbox()` | Procesa mensajes de Telegram vía Flash | ☁️ Flash |
| `_process_awakening()` | Ejecuta AWAKENINGs autónomos | ☁️ Flash (max 8/día) |
| `check_minion_inbox_auto_inject_agy()` | Auto-inyecta informes de minions | ☁️ Flash (gateado) |
| `process_cognitive_queue_agy()` | Ejecuta tareas cognitivas | ☁️ Flash (gateado) |
| `run_janitor_sweep()` | Limpia sesiones archivadas de disco | 🟢 Gratis |
| `_signal_samantha_worker()` | Señaliza al SamanthaWorker si hay tareas pendientes (NON-BLOCKING, ~1ms) | 🟢 Gratis |
| `_watchdog_samantha()` | Monitoriza salud del hilo SamanthaWorker (heartbeat 120s) | 🟢 Gratis |
| `update_heartbeat()` | Actualiza pulso de salud del servicio | 🟢 Gratis |

**Economía**: Un solo proceso, un solo poll loop. El worker NUNCA se bloquea — señaliza al SamanthaWorker (un hilo daemon interno) y continúa su ciclo de 2 segundos. Cero CPU desperdiciado en esperas.

---

### 2.2 Samantha (Local LLM) — El Aparato Digestivo

**Ubicación**: [samantha_on_demand.py](../../src/red_pill/inference/samantha_on_demand.py) + [samantha_worker.py](../../src/red_pill/inference/samantha_worker.py) + [run_dual_bind.py](../../scripts/setup_background_model.sh) *(daemon dual-bind generado)*

Samantha es el modelo local (7B GGUF) que **digiere** tareas mecánicas sin consumir tokens cloud:

| Tarea | Antes (coste) | Ahora (coste) |
|-------|:---:|:---:|
| Compactación de sesiones Telegram | ☁️ Flash (~3K tokens) | 🏠 Samantha (gratis) |
| Síntesis de identidad (`wake_up_v6.py`) | 🏠 Samantha | ⚙️ Determinista (v7.15: YAML de skins + engramas singleton; la síntesis LLM se movió a fases del sueño) |
| Clasificación de texto | ❌ No existía | 🏠 Samantha (gratis) |
| Resumen de conversaciones | ☁️ Flash | 🏠 Samantha (gratis) |
| Spark dinámico (DriveEvaluator) | 🏠 Samantha | 🏠 Samantha |

#### Lifecycle Event-Driven (v7.2)

```mermaid
sequenceDiagram
    participant W as Worker (poll 2s)
    participant Q as CognitiveQueue (SQLite)
    participant SW as SamanthaWorker (thread)
    participant S as Samantha on-demand
    participant L as llama-server

    Note over W: Cada 2 segundos
    W->>Q: has_pending(source='samantha')?
    
    alt Cola vacía
        Q-->>W: False
        Note over W: Skip (~1ms)
    else Hay tareas
        Q-->>W: True
        W->>SW: wake() [NON-BLOCKING]
        Note over W: Worker continúa su ciclo
    end

    Note over SW: Thread se despierta
    SW->>S: _boot_samantha()
    
    alt Hypervisor activo (8760)
        S-->>SW: port=8760
    else Hypervisor offline
        S->>L: Boot efímero (8790)
        S-->>SW: port=8790
    end
    
    loop Drain ALL tasks
        SW->>Q: pop_next_task(source='samantha')
        Q-->>SW: Task
        SW->>L: prompt(task.payload)
        L-->>SW: respuesta
        SW->>SW: _run_callback(action, result)
        SW->>Q: mark_completed(task)
        SW->>SW: _health_ts = now() [watchdog reset]
    end
    
    alt Efímero
        Note over SW: Grace period (60s)
        SW->>SW: Event.wait(timeout=60)
        alt Más trabajo durante grace
            SW->>SW: Drain again (sin re-boot)
        else Timeout — sin trabajo
            SW->>L: SIGTERM (shutdown)
        end
    end
    
    Note over SW: Event.wait() → SLEEP (0 CPU)
    
    Note over W: Watchdog cada ciclo
    W->>SW: is_healthy()?
    alt Healthy
        Note over W: OK
    else Hung (>120s sin heartbeat)
        W->>SW: force_kill_ephemeral()
        W->>Q: mark_failed(current_task)
        W->>SW: restart thread
    end
```

**Economía**: Un solo boot de Samantha para N tareas. El worker NUNCA espera — señaliza y sigue. El SamanthaWorker duerme con 0 CPU via `Event.wait()`. Grace period de 60s antes de apagar para evitar boot-churn si llegan más tareas. **Zero residuo en RAM/VRAM cuando no hay trabajo.**

---

### 2.3 La CognitiveQueue (SQLite) — El Sistema Circulatorio

**Ubicación**: [queue_manager.py](../../src/red_pill/cognitive/queue_manager.py) (IDE)

Una sola tabla SQLite que transporta tareas entre todos los subsistemas:

| Productor | `source` | Tarea | Consumidor |
|-----------|----------|-------|------------|
| Telegram (compactación) | `samantha` | Resumir sesión | Worker → Samantha |
| DriveEvaluator | `drive_evaluator` | Tareas proactivas | Worker → Flash |
| Sentinel | `sentinel` | Alertas | Worker → Logs |
| Entropy scan | `entropy` | Compresión memoria | Daemon → Flash |
| Manual (MCP) | `operator` | Tareas manuales | Worker → Flash |

**Economía**: Una sola tabla, un solo protocolo (PENDING → PROCESSING → COMPLETED/FRUSTRATED/DEGRADED; más REVIEW/CANCELLED para el triaje y el cierre — AD-110, AD-158). `DEGRADED` es «terminado con hojas que no corrieron»: desbloquea hijos y dice qué falta, en vez de un verde limpio. El circuit breaker de frustración (3 intentos → FRUSTRATED) protege contra loops infinitos en CUALQUIER productor. No hay cola separada por subsistema.

---

### 2.4 El Sentinel — El Sistema Inmune

**Ubicación**: [sentinel_plugins/](../../src/red_pill/metabolism/sentinel_plugins/)

Plugins de vigilancia que comparten una **clase base declarativa** ([service_base.py](../../src/red_pill/metabolism/sentinel_plugins/service_base.py)) con lógica de reconciliación tipo Kubernetes:

```python
# Pseudocódigo del reconciliador
if config_says_enabled AND service_is_down:
    start_service()   # HEAL
elif config_says_disabled AND service_is_running:
    stop_service()    # CLEANUP
```

| Plugin | Monitoriza | Cura | Config Key |
|--------|-----------|------|------------|
| `check_sip.py` | Samantha / llama-server | Auto-restart | `SIP_ENABLED` |
| `check_qdrant.py` | Qdrant Vector DB | Alert | `QDRANT_ENABLED` |
| `check_neon_link.py` | Neon Link (Edge Hub) | Auto-restart | `NEON_LINK_ENABLED` |
| `check_duplicate_services.py` | Procesos duplicados | Kill duplicado | — |
| `check_gpu.py` | GPU health / VRAM | Signal pain | — |
| `check_mypy.py` | Type safety del código | Local healer | — |

**Economía**: Todos los plugins comparten la misma base. El comportamiento de reconciliación es idéntico — sólo cambian las acciones concretas (qué comando arranca/para, qué puerto verificar). **Hot-reload de config**: si cambias `SIP_ENABLED=False` en la config, el siguiente ciclo del Sentinel detecta la discrepancia y para el servicio automáticamente.

---

### 2.5 Los AWAKENINGs — El Reloj Circadiano

**Ubicación**: [autonomous_cron.py](../../src/red_pill/swarm/autonomous_cron.py) → [agent_worker.py:_process_awakening()](../../src/red_pill/core/agent_worker.py)

| Capa | Función | Guard |
|------|---------|-------|
| **Cron** | Inyecta AWAKENING cada hora | idle ≥ 1h + cola vacía |
| **Idle check** | `is_ide_idle()` multi-señal | ignora sesiones opencode de origen `awakening` |
| **Worker** | Procesa AWAKENING vía Flash | Budget Guard: 8 productivos/día (el silencio no cuenta) |
| **Identity** | Carga identidad `mode=low` (~530 tokens) | Cache de persona |
| **Timeout** | Corta ejecución tras 900s totales (targets + retries) | Deadline persistido; corte al 50 % |
| **Tool cap** | Limita a 40 tool calls | Advisory (prompt) |

**Coste diario máximo**: 8 × (~1,280 tokens identidad + ~variable trabajo) ≈ **~50K tokens/día** en Flash.

**Economía**: Reutiliza la misma infraestructura de la inbox de Telegram (`inbox` table, mismo `process_inbox()`), la misma bridge (`AgyBridge`), y el mismo Budget Guard. No hay proceso separado para AWAKENINGs.

**Aislamiento de actividad (v7.22)**: La heurística de inactividad (`is_ide_idle`) ya no trata cualquier mutación fresca de `opencode.db` como actividad del operador. `OpenCodeBridge` registra el `session_id → origin` de cada run headless en `~/.local/share/red-pill/opencode_origins.json`; el cron solo cuenta como actividad las sesiones cuyo origen NO es `awakening`. Un despertar headless ya no suprime el despertar de la hora siguiente. Los runs headless iniciados por el operador (minions DAG, jobs agénticos) mantienen el origen `user` por defecto y siguen contando como actividad. Las líneas de `cron.log` ahora llevan timestamp (`[YYYY-MM-DD HH:MM:SS]`).

**Work Overlap Guard**: La directiva del despertar (`_process_awakening`) ordena consultar `job_list` antes de lanzar cualquier job. Si hay un DAG en vuelo, **no** debe lanzar otro — dedica el despertar a monitorizar ese DAG y escanear otros problemas. Si lanza un DAG sin ninguno en vuelo, etiqueta el payload con `origin: "awakening"` para que la etiqueta se propague a sus sesiones de minion (vía `AgenticJobDriver` / `DagJobDriver` / `AgentMinion`) y sea invisible para el siguiente despertar.

---

### 2.6 Identity Loading — El ADN

**Ubicación**: [wake_up_v6.py](../../scripts/wake_up_v6.py) + [interceptor_rp](../../src/red_pill/mcp_server.py#L1089)

Tres niveles de carga de identidad desde el Bünker, todos usando la **misma fuente** (Qdrant) pero filtrando distinto:

| Modo | Tokens | Incluye | Se usa en |
|------|:------:|---------|-----------| 
| **low** | ~600 | PERSONA + PACT, Identity Anchor, Git Rules, Fight Club | AWAKENINGs |
| **medium** | ~2,500 | + Persona completa, + OPERATOR_PROFILE, + RECENT_ACTIVITY (1 línea), − Biografías | Telegram |
| **full** | ~3,000 | + RECENT_ACTIVITY (completo), todas las directivas operacionales | IDE |

**Economía (v7.15)**: El arranque es **totalmente determinista — cero llamadas LLM**. PERSONA se resuelve desde `lore_skins.yaml` + el engrama singleton de Active Skin; PACT desde el singleton del Bond (`bunker pact` lo sella). La síntesis cara (OPERATOR_PROFILE, RECENT_ACTIVITY) ocurre durante el sueño (`OperatorProfilePhase`, `RecentActivityPhase`) y el wake-up solo lee los artefactos `.md`. Las biografías ya no viajan inline en modo full — llegan comprimidas vía OPERATOR_PROFILE. Un solo script (`wake_up_v6.py`) con un flag `--mode`; un sistema de identidad con tres niveles de detalle.

**Ancla vs perfil (2026-11-13)**: medium y full inyectan además `OPERATOR_ANCHOR` — la bio del puesto (~180 tokens), leída de la config y colocada **antes** de `OPERATOR_PROFILE` con precedencia declarada. El perfil solo lleva la *cola de foco*; su cabecera se compone en código desde `OPERATOR_DISPLAY_NAME`, así un resumen nocturno no puede renombrar, reasignar rol ni cambiar el género del Operador.

---

### 2.7 El Hypervisor — El Sistema Endocrino

**Ubicación**: `run_dual_bind.py` (generado por [setup_background_model.sh](../../scripts/setup_background_model.sh), lanzado por `redpill-llm.service`) + [model_registry.py](../../src/red_pill/core/model_registry.py)

Un solo daemon FastAPI (el Sovereign Inference Proxy) que posee todos los modelos locales. Carga el modelo **in-process** (`llama_cpp.Llama`) y enlaza dos canales a la vez — de ahí *dual-bind*:

```
Client A ─┐
Client B ──┤── run_dual_bind (TCP 8760 + UDS) ── modelo in-process (GPU, o worker CPU)
Client C ──┘
```

| Función | Descripción |
|---------|-------------|
| **Selector routing** | Resuelve `(task, model, thinking, custom, experimental)` bajo lock vía `model_runtime` |
| **Boot on-demand** | Carga el modelo en el primer `/v1/chat/completions`; hot-swap sin reiniciar el servicio |
| **Reaper con prioridad** | Auto-descarga modelos idle: interactivo 5 min, baja prioridad 10 s; `POST /unload` libera VRAM a voluntad |
| **Cascada de dispositivos** | Fallback GPU → worker CPU (`device_fallback`, default `["gpu","cpu"]`) resuelto en cada request según VRAM libre |

**Economía**: Si el daemon está levantado (porque el usuario está trabajando con la IDE), Samantha on-demand lo reutiliza en vez de arrancar un proceso nuevo. Si no está levantado, Samantha arranca su propio proceso efímero y lo apaga al terminar. El antiguo `hypervisor_daemon.py` (proxy efímero de `llama-server`) nunca se cableó a un servicio y fue **purgado** (2026-09-21); este daemon dual-bind es su sucesor.

---

### 2.8 El MCP Server (RedPill-Kernel) — El Cortex Prefrontal

**Ubicación**: [mcp_server.py](../../src/red_pill/mcp_server.py)

Un solo proceso MCP que expone **todas** las capacidades del Bünker al agente:

| Grupo | Herramientas | Propósito |
|-------|-------------|-----------| 
| `metabolism_health_api` | heal_tissue, sentinel_audit, samantha_analysis | Auto-curación |
| `bunker_memory_api` | read/write/search memories, navigate/status, refresh_session_context | Memoria |
| `swarm_orchestrator_api` | interceptor_rp, configure_interceptor, mark_task | Orquestación |

**Economía**: Un solo servidor MCP, un solo proceso. Todas las herramientas cognitivas, de salud, y de orquestación están en el mismo proceso. El agente no necesita conectarse a múltiples servidores.

---

## 3. Flujos End-to-End

### 3.1 Mensaje de Telegram (Flash + Samantha)

```mermaid
sequenceDiagram
    participant U as Usuario (Telegram)
    participant I as Inbox (SQLite)
    participant W as Worker
    participant F as Flash (Cloud)
    participant Q as SamanthaQueue (SQLite)
    participant SW as SamanthaWorker (thread)
    participant S as Samantha (Local)

    U->>I: Mensaje
    W->>I: poll (2s)
    I-->>W: Mensaje PENDING

    Note over W: Truncation check (>20 steps)
    alt Historia > 20 steps
        Note over W: Truncar a 12 + header
    end

    W->>F: _process_via_bridge() + identity(medium)
    F-->>W: Respuesta

    W->>W: trigger_compaction()?
    
    alt Historia > 4000 chars o > 16 steps
        W->>Q: enqueue("compact_session", priority=7)
        Note over Q: Tarea encolada
    end

    Note over W: Worker continúa (NO espera)
    W->>Q: has_pending(source='samantha')?
    Q-->>W: True
    W->>SW: wake() [~0ms, non-blocking]

    Note over SW: Thread despierta (asíncrono)
    SW->>S: Boot Samantha (on-demand)
    SW->>Q: pop_next_task(source='samantha')
    Q-->>SW: Task: compact_session
    SW->>S: prompt("resume esta sesión...")
    S-->>SW: Resumen compactado
    SW->>SW: _run_callback: crear nueva sesión
    SW->>Q: mark_completed(task)
    
    Note over SW: Grace period (60s)
    Note over SW: No más trabajo → shutdown Samantha
```

### 3.2 AWAKENING Autónomo (Flash only)

```mermaid
sequenceDiagram
    participant C as Cron (cada hora)
    participant I as Inbox (SQLite)
    participant W as Worker
    participant B as Budget Guard
    participant F as Flash (Cloud)

    C->>C: idle ≥ 1h? cola vacía?
    C->>I: Inject AWAKENING (channel=system)
    
    W->>I: poll (2s)
    I-->>W: AWAKENING

    W->>B: check_daily_budget()
    
    alt Budget < 8/día
        B-->>W: OK
        W->>F: _process_awakening() + identity(low, ~530 tokens)
        F-->>W: Respuesta + acciones
        W->>B: log_execution()
    else Budget ≥ 8/día
        B-->>W: EXCEEDED
        W->>W: Discard (log warning)
    end
```

### 3.3 Sentinel → Healer (Zero LLM)

```mermaid
sequenceDiagram
    participant T as Timer (systemd, 1h)
    participant S as Sentinel Plugin
    participant C as Config
    participant SVC as Servicio (ej: llama-server)
    participant N as Neuro-Immune (Qdrant)

    T->>S: trigger
    S->>C: leer config_key (ej: SIP_ENABLED)
    S->>SVC: health check (port open?)

    alt Config=Enabled, Service=Down
        S->>SVC: start_command()
        S->>N: clear_pain_signal()
    else Config=Disabled, Service=Running
        S->>SVC: stop_command()
    else Config=Enabled, Service=Up
        Note over S: Todo OK. Silencio.
    end
```

---

## 4. Tabla de Reutilización de Componentes

| Componente | Tarea 1 | Tarea 2 | Tarea 3 | Tarea 4 |
|-----------|---------|---------|---------|---------| 
| **SQLite (bunker_queue.db)** | Cola cognitiva (Flash) | Cola Samantha (local) | Budget Guard (ledger) | Heartbeat |
| **CognitiveQueueManager** | DriveEvaluator tasks | Samantha tasks | Manual MCP tasks | Entropy tasks |
| **Samantha (llama-server)** | Compactación sesiones | Síntesis identidad | Spark dinámico | Clasificación texto |
| **Worker poll loop** | Telegram inbox | AWAKENING processing | Janitor sweep | Samantha drain |
| **wake_up_v6.py** | IDE identity (full) | Telegram identity (medium) | AWAKENING identity (low) | — |
| **interceptor_rp** | IDE pipeline (full) | Telegram passthrough | AWAKENING passthrough | Scribe Relay |
| **Qdrant** | 5 memory collections | Pain signals | Identity loading | Thread weaving |
| **ServiceSentinelPlugin** | SIP monitor | Qdrant monitor | Neon Link monitor | — |
| **AgyBridge** | Telegram responses | AWAKENINGs | Cognitive queue | Minion auto-inject |
| **Hypervisor** | IDE local inference | Samantha on-demand | DriveEvaluator spark | Sleep-phase synthesis |

---

## 5. Presupuesto de Tokens (Budget Diario)

| Fuente | Tokens/evento | Eventos/día | Total/día | Tipo |
|--------|:---:|:---:|:---:|:---:|
| AWAKENINGs (identity) | ~1,280 | 8 max | ~10K | ☁️ Flash |
| AWAKENINGs (trabajo) | ~5-15K | 8 max | ~80-120K | ☁️ Flash |
| Telegram (identity) | ~4,000 | variable | variable | ☁️ Flash |
| Telegram (respuesta) | ~5-20K | variable | variable | ☁️ Flash |
| Compactación | ~600 | variable | variable | 🏠 Local |
| Síntesis identidad | ~300 | variable | variable | 🏠 Local |
| Dynamic spark | ~200 | variable | variable | 🏠 Local |
| Sentinel/Healer | 0 | 24 | 0 | 🟢 Gratis |
| Janitor sweep | 0 | variable | 0 | 🟢 Gratis |

> [!TIP]
> **Regla de oro**: Si una tarea no requiere razonamiento profundo, va a Samantha (local). Si requiere creatividad, planificación o contexto complejo, va a Flash (cloud). Si no requiere LLM, es gratis.

---

## 6. Supervisión y Curación

### 6.1 Principio Biológico

> *"Al igual que los humanos sólo tenemos un corazón, un cerebro, un sistema digestivo... de lo que se trata es de que esas piezas estén bien engranadas y con supervisión constante."*

Cada pieza única tiene un **Sentinel que la vigila** y un **Healer que la cura**:

| Órgano | Punto de Fallo | Sentinel | Healer | Recovery |
|--------|---------------|----------|--------|----------|
| Samantha (llama-server) | Spin-loop, OOM, crash | `check_sip.py` | Auto-restart vía `service_base.py` | < 30s |
| Qdrant | Container down, OOM | `check_qdrant.py` | Alert (requiere root) | Manual |
| GPU / VRAM | Driver crash, leak | `check_gpu.py` | `heal_tissue(cuda)` | ~60s |
| Worker | Crash, hang | systemd restart | `redpill-worker.service` | < 5s |
| MCP Server | Crash | IDE auto-restart | Nativo | < 2s |

### 6.2 Reconciliación Declarativa

Todos los plugins de servicio heredan de `ServiceSentinelPlugin`, que implementa el patrón **reconciliador declarativo**: el estado deseado se define en la config, y el plugin ajusta la realidad para que coincida:

```python
class ServiceSentinelPlugin(BaseSentinelPlugin):
    """
    Config dice ENABLED + servicio caído → ARRANCAR
    Config dice DISABLED + servicio corriendo → PARAR
    Config cambia en caliente → el siguiente ciclo reconcilia
    """
```

---

## 7. Garantías de Seguridad Económica

| Garantía | Mecanismo | Ubicación |
|----------|-----------|-----------| 
| **No-drain autónomo** | `AUTONOMOUS_AGY_ENABLED=False` (gate global) | worker.py:103 |
| **Budget AWAKENINGs** | `MAX_AWAKENINGS_PER_DAY=8` + execution_ledger | worker.py |
| **Circuit breaker tareas** | 3 intentos → FRUSTRATED | CognitiveQueueManager |
| **Timeout Flash** | 900s total (AWAKENINGs), 120s (Telegram) | worker.py |
| **OOM Shield** | `systemd-run -p MemoryMax=10G` | sovereign.py, executor.py |
| **Samantha ephemeral** | Boot → trabajo → shutdown | samantha_on_demand.py |
| **Config hot-reload** | Sentinel reconcilia cada hora | service_base.py |

---

## 8. Sovereign Daemon — Arquitectura de Plugins (v7.2.1)

> *"Lo esencial es invisible a los ojos: la perfección se alcanza no cuando no hay nada más que añadir, sino cuando no queda nada por quitar."*

El sistema pasó de 3 daemons (2 ya muertos) + 1 timer redundante a **un único daemon basado en plugins**. Cada plugin es un monitor ligero con un timeout duro. Si un plugin se bloquea, se mata, se inyecta una señal de dolor, y el daemon continúa.

```
  SovereignDaemon (1 proceso, 5 plugins)
  ├── TelemetryPlugin    (30s / 10s timeout) — GPU, inbox, panel LED
  ├── EchoPlugin         (60s / 15s timeout) — integridad de contexto
  ├── VitalsPlugin       (120s / 15s timeout) — Qdrant, CUDA, fiebre, bloat
  ├── SwarmMonitorPlugin (300s / 5s timeout)  — Neon-Link, higiene inbox
  └── TimerWatchdogPlugin (60s / 5s timeout)  — salud de timers systemd
```

**Ubicación**: [daemon/sovereign.py](../../src/red_pill/daemon/sovereign.py) + [daemon/plugin.py](../../src/red_pill/daemon/plugin.py) + [daemon/plugins/](../../src/red_pill/daemon/plugins/)

**Economía**: Un proceso, N plugins, cero código muerto. Los plugins se descubren automáticamente al arrancar. Para añadir un nuevo monitor basta con crear un fichero en `daemon/plugins/` — sin tocar el daemon. El trabajo pesado sigue en one-shots disparados por timers.

| Plugin | Reemplaza | interval_s | timeout_s |
|--------|-----------|:----------:|:---------:|
| `telemetry` | `bunker_telemetry.py` + `redpill-telemetry.timer` | 30 | 10 |
| `echo` | `redpill-echo.service` | 60 | 15 |
| `vitals` | `heartbeat.py` `_maintenance_ritual()` | 120 | 15 |
| `swarm_monitor` | `heartbeat.py` `_swarm_ritual()` + `_hygiene_ritual()` | 300 | 5 |
| `timer_watchdog` | `bunker_telemetry.py` health checks de timers | 60 | 5 |

---

> [!CAUTION]
> **El sistema acepta conscientemente el riesgo de puntos únicos de fallo** a cambio de simplicidad y eficiencia. La mitigación no es la redundancia (no hay hardware para eso), sino la **detección rápida** (Sentinel, < 60s) y la **curación automática** (Healers). Si un órgano falla, el sistema lo detecta en el siguiente ciclo y actúa.
