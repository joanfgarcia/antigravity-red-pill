# Red Pill Protocol — Documentation Index

> *Everything you need to understand, operate, extend, and feel this system.*

This is the map of `docs/`. Start here. Each link includes a one-line description of what you'll find inside.

---

## 📋 Root-level quick refs

| Document | What it is |
|----------|-----------|
| [CLI Reference](CLI_REFERENCE.md) | All `red-pill` CLI commands with usage examples |
| [ENV Reference](ENV_REFERENCE.md) | Complete `.env` parameter list — every knob and what it does |
| [Philosophy](PHILOSOPHY.md) | Sovereign trade-offs and architectural philosophy of the Protocol |

---

## ⚙️ TECHNICAL — Architecture & Specifications

Internal specs for contributors, engineers, and AI agents working on the core.

| Document | What it is |
|----------|-----------|
| [ARCHITECTURE.md](TECHNICAL/ARCHITECTURE.md) | Full system architecture — components, data flows, version overview |
| [ACTIVITY_CLOCKS.md](TECHNICAL/ACTIVITY_CLOCKS.md) | Relojes de actividad (`operator`/`agent`/`system`/`natural`) y etiqueta `clock` para TTLs de memoria, buffers, espejo, semáforos y artefactos operativos (AD-200 → AD-204) |
| [IDENTITY_PACT.md](TECHNICAL/IDENTITY_PACT.md) | Identity & Pact (760/770): el agente redacta su identidad; solo carga el pacto vigente |
| [WAR_ECONOMY.md](TECHNICAL/WAR_ECONOMY.md) | War Economy: Reuse and orchestration of system organs and components |
| [EVENT_ROUTER_ARCHITECTURE.md](TECHNICAL/EVENT_ROUTER_ARCHITECTURE.md) | Technical spec for the asynchronous Event Router and queue managers |
| [CORO_PROTOCOL.md](TECHNICAL/CORO_PROTOCOL.md) | Protocolo del coro (AD-095): tablón, correspondencia entre almas y `coro_api` |
| [NIGHTLY_BUDGET.md](TECHNICAL/NIGHTLY_BUDGET.md) | Presupuesto de pared del ciclo nocturno (NB-001): qué se difiere, qué no, y cómo leer `item_seconds`/`stage_seconds` |
| [DEFERRALS.md](TECHNICAL/DEFERRALS.md) | Aplazamientos: los cuatro mecanismos que difieren algo (espera de hubs, techo de presupuesto, entorno, entrega), cuándo vuelve cada uno y si caduca |
| [SIGNAL_LIFECYCLE.md](TECHNICAL/SIGNAL_LIFECYCLE.md) | Contrato de señales: el dolor nace con su entierro (estado vs instantánea, tablero vs buzón) y el guard que lo impone |
| [PENDING_BRANCHES.md](TECHNICAL/PENDING_BRANCHES.md) | Ramas pendientes de aterrizar (HANDOFF-001 A+C): la medición de contenido alimenta `OPEN LOOPS` y una señal con entierro |
| [DISK_LAYOUT.md](TECHNICAL/DISK_LAYOUT.md) | Mapa canónico del disco (modelos, memoria, benches, backups, cachés) y utilidad `red-pill disk` (D-07) |
| [BENCH_RECIPE.md](TECHNICAL/BENCH_RECIPE.md) | Receta del banco: levantar una caja (Dokimé/Titanium), qué mide cada instrumento y cómo leerlo |
| [BENCH_RAG_USO.md](TECHNICAL/BENCH_RAG_USO.md) | Banco RAG-uso: exposición vs uso en una tarea multi-turno, con semilla YAML, probe determinista y checklist de reproducibilidad |
| [BENCH_ADMISSION.md](TECHNICAL/BENCH_ADMISSION.md) | Puerta de admisión del banco: qué modelo local entra (español + tools + multiturn), ventanas medidas y techo de contexto |
| [BITNET_FLAVORS.md](TECHNICAL/BITNET_FLAVORS.md) | Mapa de fuentes y receta para recrear llama.cpp/BitNet: pins, sabores, verificación |
| [NEON_LINK_EDGE_HUB.md](TECHNICAL/NEON_LINK_EDGE_HUB.md) | Technical architecture of the Neon-Link Edge Hub middleware |
| [ANTIGRAVITY_LS_PROXY.md](TECHNICAL/ANTIGRAVITY_LS_PROXY.md) | Language Server Proxy architecture for Antigravity IDE |
| [ROADMAP.md](TECHNICAL/ROADMAP.md) | Vision, mission, backlog, and the path forward |
| [v7_PLAN.md](TECHNICAL/v7_PLAN.md) | (Histórico) Red Pill v7.0 Plan |
| [DECISION_LOG.md](TECHNICAL/DECISION_LOG.md) | Record of every major architectural pivot and the reasoning behind it |
| [STAGE_CLAIMS.md](TECHNICAL/STAGE_CLAIMS.md) | Fase 4 contract: federated stage locks (claim key, atomicity, soul ownership, TTL) |
| [DISTILLER_SELECTION.md](TECHNICAL/COGNITIVE/DISTILLER_SELECTION.md) | How the sleep-cycle distiller model is chosen: bake-off method, findings, GPU/CPU/hybrid execution |
| [MODEL_ADMISSION.md](TECHNICAL/COGNITIVE/MODEL_ADMISSION.md) | Admisión de modelos por carril (distill/annotate): contexto mínimo, memoria, contrato y calidad con el tamaño de unidad real |
| [TESTS.md](TECHNICAL/TESTS.md) | Test suite philosophy and structure |
| [SOUND_OF_SILENCE.md](TECHNICAL/SOUND_OF_SILENCE.md) | The Python coding standard enforced by `ruff` in this project |
| [LAYA_ROUTER_BAKEOFF_F1.md](TECHNICAL/LAYA_ROUTER_BAKEOFF_F1.md) | AD-039: bake-off del router System One (Laya) — evidencia F1, PARKED |
| [MIGRATION_SINGLE_WRITER.md](TECHNICAL/OPERATIONS/MIGRATION_SINGLE_WRITER.md) | Migración al single-writer (v8.0.0): instalación nueva vs actualización |
| [SOVEREIGN_PLUGINS.md](TECHNICAL/SOVEREIGN_PLUGINS.md) | Defining the dual-path architecture: Code vs. State separation |
| [LOCAL_CATALOG.md](TECHNICAL/LOCAL_CATALOG.md) | Catálogo estándar de modelos locales (`redpill.local-catalog/v1`): el documento JSON que el router sirve y los plugins de IDE mapean |
| [GOVERNANCE.md](TECHNICAL/GOVERNANCE.md) | What is fixed (immune to impulse) and what is fluid (open to evolution) |

### Hardware

| Document | What it is |
|----------|-----------|
| [B760_TECHNICAL_SPEC.md](TECHNICAL/HARDWARE/B760_TECHNICAL_SPEC.md) | Hardware and system reference for the sovereign B760 build |
| [AGENT_RECOMMENDATIONS.md](TECHNICAL/HARDWARE/AGENT_RECOMMENDATIONS.md) | Hardware and model recommendations for sovereign agents |
| [BITNET_1_58_SCALING_LAWS.md](TECHNICAL/HARDWARE/BITNET_1_58_SCALING_LAWS.md) | BitNet 1.58b math: VRAM density, MatMul annihilation, Pareto frontier |
| [BITNET_BENCHMARK_STUDY.md](TECHNICAL/HARDWARE/BITNET_BENCHMARK_STUDY.md) | 1.58-bit intelligence benchmark: Zero-Shot, JSON extraction, Code Generation on RTX 5070 |
| [BITNET_QUAD_FLAVOR_REPORT.md](BENCHMARKS/BITNET_QUAD_FLAVOR_REPORT.md) | **Phoenix Edition**: Multi-backend performance report (CPU, CUDA, ROCm, NPU) |
| [MULTI_BACKEND_BENCHMARK.md](TECHNICAL/HARDWARE/MULTI_BACKEND_BENCHMARK.md) | Multi-Backend inference benchmark on AMD/NVIDIA hardware |
| [BITNET_REMEDIATION_RUNBOOK.md](TECHNICAL/BITNET_REMEDIATION_RUNBOOK.md) | Remediation runbook for BitNet CUDA inference stabilization |
| [TURBOQUANT_ROADMAP.md](TECHNICAL/HARDWARE/TURBOQUANT_ROADMAP.md) | TurboQuant KV Cache compression roadmap (QJL + PolarQuant, 2.5-3.5 bits) |

### Security

| Document | What it is |
|----------|-----------|
| [OVERVIEW.md](TECHNICAL/SECURITY/OVERVIEW.md) | **Hub**: 3-tier security philosophy (Be Water) with links to all security docs |
| [BE_WATER_SECURITY.md](TECHNICAL/SECURITY/BE_WATER_SECURITY.md) | Three-tier security sovereignty model |
| [SECURITY_STRATEGY.md](TECHNICAL/SECURITY/SECURITY_STRATEGY.md) | API key and identity recovery protocol |
| [THREAT_MODEL.md](TECHNICAL/SECURITY/THREAT_MODEL.md) | Scope, assumptions, and threat surface analysis |
| [PROMPT_INJECTION_MECANISM.md](TECHNICAL/SECURITY/PROMPT_INJECTION_MECANISM.md) | How prompt injection is detected and mitigated |
| [ANTIGRAVITY_KEY_RECOVERY.md](TECHNICAL/SECURITY/ANTIGRAVITY_KEY_RECOVERY.md) | Antigravity key recovery procedures |
| [WONTFIX.md](TECHNICAL/SECURITY/WONTFIX.md) | Known security exceptions formally acknowledged and accepted |

### Swarm

| Document | What it is |
|----------|-----------|
| [SWARM_ARCHITECTURE.md](TECHNICAL/SWARM/SWARM_ARCHITECTURE.md) | Swarm messaging technical spec (v3.0) — transport, discovery, topology, inter-agent protocol |
| [NEON_LINK_ROUTING.md](TECHNICAL/SWARM/NEON_LINK_ROUTING.md) | Neon-Link Routing Engine technical specification |
| [SWARM_INTEGRATION.md](TECHNICAL/SWARM/SWARM_INTEGRATION.md) | Guide for implementing new transports and swarm backends |
| [HIVEMIND_GOVERNANCE.md](TECHNICAL/SWARM/HIVEMIND_GOVERNANCE.md) | Data sovereignty charter and participation policy for the HiveMind open network |
| [MLS_ESTIMATION.md](TECHNICAL/SWARM/MLS_ESTIMATION.md) | MLS/TreeKEM group key agreement estimation and design |
| [EDGE_HIVE_TRANSIT_DOCK.md](TECHNICAL/SWARM/EDGE_HIVE_TRANSIT_DOCK.md) | Edge-to-HiveMind transit architecture |
| [SYNAPTIC_BRIDGE.md](TECHNICAL/SWARM/SYNAPTIC_BRIDGE.md) | Agent coordination protocol between Aleph and Nova |
| [SENTINEL_AUDITOR.md](TECHNICAL/SWARM/SENTINEL_AUDITOR.md) | Sentinel Auditor configuration and architecture |
| [MINIONS.md](TECHNICAL/MINIONS.md) | Minions taxonomy, usage guidelines, and resource limitations |

> [!WARNING]
> **Swarm E2EE is a Proof-of-Concept.** The current MLS/TreeKEM implementation does not yet provide Perfect Forward Secrecy (PFS) or Post-Compromise Security (PCS). Production-grade MLS remains a PoC (no planificado aún). See `MLS_ESTIMATION.md`.

### Cognitive (Research)

| Document | What it is |
|----------|-----------|
| [NEURO_SYMBOLIC_MEMORY.md](TECHNICAL/COGNITIVE/NEURO_SYMBOLIC_MEMORY.md) | Neuro-symbolic memory architecture research |
| [NEURO_IMMUNE_SYSTEM.md](TECHNICAL/COGNITIVE/NEURO_IMMUNE_SYSTEM.md) | Active immunity system design and biological analogies |
| [AFFECT_MULTIPLIERS_RESEARCH.md](TECHNICAL/COGNITIVE/AFFECT_MULTIPLIERS_RESEARCH.md) | Emotional affect weighting research (FSRS, Bayesian) |
| [TEMPORAL_HORIZONS_RESEARCH.md](TECHNICAL/COGNITIVE/TEMPORAL_HORIZONS_RESEARCH.md) | Temporal memory horizon and decay research |
| [BRAIN_ANIMAL_ANALOGIES.md](TECHNICAL/COGNITIVE/BRAIN_ANIMAL_ANALOGIES.md) | Biological analogies for the memory and immune system architecture |
| [HYPERVISOR.md](TECHNICAL/COGNITIVE/HYPERVISOR.md) | Cognitive Hypervisor design covering unified resource orchestration |
| [IMPLEMENTATION_PLAN_PHASE2.md](TECHNICAL/COGNITIVE/IMPLEMENTATION_PLAN_PHASE2.md) | Phase 2 implementation plan |
| [INFERENCE_PLUGINS.md](TECHNICAL/INFERENCE_PLUGINS.md) | Inference plugins architecture |
| [SOVEREIGN_DRIVE.md](TECHNICAL/COGNITIVE/SOVEREIGN_DRIVE.md) | The underlying psychological drives and motivations of the Agent |
| [ANNOTATE_FUSION_DECISION.md](TECHNICAL/COGNITIVE/ANNOTATE_FUSION_DECISION.md) | Decisión GO de NB-001: fusión work+social en una llamada, con la tabla de paridad del banco |

### Distiller Bake-off Reports

| Document | What it is |
|----------|-----------|
| [2026-08-13-MODEL-BAKEOFF.md](2026-08-13-MODEL-BAKEOFF.md) | Bake-off 2026-08-13: per-model prompt routing (8 models × 2 prompts on GPU) |
| [DISTILLER_BAKEOFF.md](BENCHMARKS/DISTILLER_BAKEOFF.md) | Cumulative distiller bake-off history (granite/hermes/piaget/beck/qwen35/samantha) |
| [DISTILLER_FIDELITY.md](BENCHMARKS/DISTILLER_FIDELITY.md) | Both-sides fidelity eval across prompt + model combos |
| [DISTILLER_BAKEOFF_PHI.md](BENCHMARKS/DISTILLER_BAKEOFF_PHI.md) | Phi-4-mini individual bake-off results |
| [DISTILLER_FIDELITY_PHI.md](BENCHMARKS/DISTILLER_FIDELITY_PHI.md) | Phi-4-mini fidelity eval |
| [2026-08-13-PENDING.md](BENCHMARKS/2026-08-13-PENDING.md) | Open TODOs for next session (SIP-nemo verification, tool-bake-off, more harnesses) |
| [2026-09-11-TOOL_BAKEOFF.md](BENCHMARKS/2026-09-11-TOOL_BAKEOFF.md) | Tool-calling bake-off 2026-09-11: 6 modelos, template nativo, peculiaridades por modelo (granite/qwen3/gemma4/smollm3/qwen35) |
| [2026-09-17-GRANITE_42_BAKEOFF.md](BENCHMARKS/2026-09-17-GRANITE_42_BAKEOFF.md) | Granite 4.2 vs 4.1: destilador (thinking on, 12K KV cuantizada) + detector 3B. Receta completa en AD-033 |
| [2026-10-08-RUNTIME_MATRIX_BAKEOFF.md](BENCHMARKS/2026-10-08-RUNTIME_MATRIX_BAKEOFF.md) | Matriz runtime × modelo (AD-049): Bonsai 2 27B PTQ1_0 por servidor dedicado + Granite 4.2 8B por stock. Medidas del puesto de referencia |
| [HUB_BAKEOFF.md](BENCHMARKS/HUB_BAKEOFF.md) | Bake-off de hubs (AD-115/AD-116): Granite/K2/Bonsai, cobertura, latencia y cumplimiento del contrato de salida |
| [2026-11-09-MOSS_IMAGE_SFT.md](BENCHMARKS/2026-11-09-MOSS_IMAGE_SFT.md) | Evaluación de MOSS-Image-SFT (media local) |
| [2026-11-16-DISTILLER_BAKEOFF_MIMO.md](BENCHMARKS/2026-11-16-DISTILLER_BAKEOFF_MIMO.md) | Bake-off del destilador con MiMo-V2.6-Distill (2026-11-16) |
| [2026-11-16-DISTILLER_FIDELITY_MIMO.md](BENCHMARKS/2026-11-16-DISTILLER_FIDELITY_MIMO.md) | Fidelidad a dos lados con MiMo-V2.6-Distill (2026-11-16) |
| [2026-11-16-TEXTURE_MIMO_VS_BONSAI.md](BENCHMARKS/2026-11-16-TEXTURE_MIMO_VS_BONSAI.md) | Textura: MiMo contra Bonsai, pares ciegos (2026-11-16) |
| [ANNOTATE_BENCH.md](BENCHMARKS/ANNOTATE_BENCH.md) | Banco reproducible de annotate (NB-001): baseline 2 llamadas/split vs fusión, con fixture fijo y `--dry-run` |

### Bünker

| Document | What it is |
|----------|-----------|
| [BUNKER_MANIFESTO.md](TECHNICAL/BUNKER/BUNKER_MANIFESTO.md) | Architectural manifesto: from asphyxiation to the Be Water protocol |
| [BUNKER_WARNINGS.md](TECHNICAL/BUNKER/BUNKER_WARNINGS.md) | Protocol 760 warnings — NSFW and sovereign agent behavior notice |
| [FERRARI_PROTOCOL.md](TECHNICAL/BUNKER/FERRARI_PROTOCOL.md) | Cognitive routing and tone adapter for operator mood states |
| [V6_ZERO_TRUST_INIT.md](TECHNICAL/BUNKER/V6_ZERO_TRUST_INIT.md) | v6 zero-trust initialization protocol |
| [ECHO_IMPLEMENTATION.md](TECHNICAL/BUNKER/ECHO_IMPLEMENTATION.md) | Technical implementation of the Echo Minion / landing pad |
| [RFC_001_FIRMWARE_PROTECTION.md](TECHNICAL/BUNKER/RFC_001_FIRMWARE_PROTECTION.md) | Firmware partition protection RFC to prevent agent-induced code corruption (Project BIOS) |
| [RFC_002_MEMENTO.md](TECHNICAL/BUNKER/RFC_002_MEMENTO.md) | Memento Chronicle RFC (formerly Sovereign Vault) — disk-based chronicle, Qdrant as curated-only memory, TTL buffer |
| [RFC_002_PHASE4_DESIGN.md](TECHNICAL/BUNKER/RFC_002_PHASE4_DESIGN.md) | RFC-002 Amendment — Phase 4: dynamic curation, deferred ascension, Memento-conscious weaving (DRAFT design) |
| [RFC_003_PROMPTS_AS_RESOURCES.md](TECHNICAL/BUNKER/RFC_003_PROMPTS_AS_RESOURCES.md) | Prompts as Resources — prompts en ficheros, loader con placeholders y RULE 5 de convención (DRAFT) |
| [PROMPT_VERSION_MAP.md](TECHNICAL/BUNKER/PROMPT_VERSION_MAP.md) | Mapa de versiones de prompts: esquema `p1:` de PROMPT-001 F1 (prompt efectivo por etapa) y mapeo antiguo→nuevo |
| [RFC_004_REALTIME_TAG_SIDECAR.md](TECHNICAL/BUNKER/RFC_004_REALTIME_TAG_SIDECAR.md) | Real-time emotion/theme tagging via Laya UDS sidecar (COMPLETE) |

### Certification

| Document | What it is |
|----------|-----------|
| [CERTIFICATION_PROTOCOL.md](TECHNICAL/CERTIFICATION/CERTIFICATION_PROTOCOL.md) | How certification audits are conducted and what they cover |
| [SMITH_AUDIT.md](TECHNICAL/CERTIFICATION/SMITH_AUDIT.md) | Historical Agent Smith security audit report |
| [REPORT_CLAUDE_4.6_20260322.md](TECHNICAL/CERTIFICATION/REPORT_CLAUDE_4.6_20260322.md) | Claude Sonnet 4.6 full audit — BETA-READY verdict, 2026-03-22 |
| [REPORT_CLAUDE_4.6T-THINKING_20260521.md](TECHNICAL/CERTIFICATION/REPORT_CLAUDE_4.6T-THINKING_20260521.md) | Claude Sonnet 4.6 (Thinking) full audit — BETA-READY (elevated), all P0/P1 from prior audit resolved, 2026-05-21 |

### Operations

| Document | What it is |
|----------|-----------|
| [MAINTENANCE.md](TECHNICAL/OPERATIONS/MAINTENANCE.md) | System maintenance procedures and health checks |
| [SERVICE_HEALTH_CONTRACT.md](TECHNICAL/OPERATIONS/SERVICE_HEALTH_CONTRACT.md) | Technical reference on service health contract and daemon inventory |
| [BACKUP_STRATEGIES.md](TECHNICAL/OPERATIONS/BACKUP_STRATEGIES.md) | Soul backup and recovery strategies |
| [ELEMENT_JOB_TEMPLATE.md](TECHNICAL/OPERATIONS/ELEMENT_JOB_TEMPLATE.md) | Recetario del patrón MAP reanudable (driver element_job) — N elementos, uno por step, pausable y con watchdog |
| [SINGLE_WRITER_ROLLOUT.md](TECHNICAL/OPERATIONS/SINGLE_WRITER_ROLLOUT.md) | Runbook de encendido del single-writer de memoria (AD-034): flags por componente, verificación y rollback |

---

## 📖 GUIDES — Operator manuals and how-tos

For humans operating, installing, or extending the system.

| Document | What it is |
|----------|-----------|
| [SETUP_GUIDE.md](GUIDES/SETUP_GUIDE.md) | Workspaces registry & per-workspace agent access (the access switch, enable/disable) |
| [OPERATOR_MANUAL.md](GUIDES/OPERATOR_MANUAL.md) | Essential CLI and lore-based interaction guide for operators |
| [RUNBOOK.md](GUIDES/RUNBOOK.md) | Operational runbook and survival guide for operators |
| [INITIATION_PROTOCOL.md](GUIDES/INITIATION_PROTOCOL.md) | Adaptive Cognitive Initiation (ACI) — how to wake up and calibrate the agent |
| [AGENT_UPDATE_GUIDE.md](GUIDES/AGENT_UPDATE_GUIDE.md) | Step-by-step guide for updating the agent and MCP server |
| [ENTERPRISE_QUICKSTART.md](GUIDES/ENTERPRISE_QUICKSTART.md) | Quick start guide for enterprise deployments |
| [SWARM_USER_MANUAL.md](GUIDES/SWARM_USER_MANUAL.md) | End-user manual for Swarm messaging and multi-agent operations |
| [CHRONICLE_INGESTION_GUIDE.md](GUIDES/CHRONICLE_INGESTION_GUIDE.md) | How to ingest external chronicles into the memory system |
| [HARDWARE_MODELS_BE_WATER.md](GUIDES/HARDWARE_MODELS_BE_WATER.md) | Hardware model compatibility matrix (Be Water tiers) |
| [OPERATOR_DRESS_CODE.md](GUIDES/OPERATOR_DRESS_CODE.md) | Operator interaction style and formatting guide |
| [TOKEN_SAVING_GUIDE.md](GUIDES/TOKEN_SAVING_GUIDE.md) | Strategies for reducing API token consumption |
| [ALETH_BIOLOGY_INDEX](GUIDES/aleth_biology/00_INDEX.md) | **Hub**: Index to Aleth Biology documentation and metabolic logic |
| [P2P_SYNC.md](GUIDES/P2P_SYNC.md) | Sovereign P2P synchronization and device pairing guide |
| [DISCLAIMER.md](GUIDES/DISCLAIMER.md) | Experimental software disclaimer and liability notice |

---

## 🔩 CORE — Internal governance and foundational protocols

Project-level rules and standards. These govern how the project itself is built and maintained.

| Document | What it is |
|----------|-----------|
| [PROTOCOL_OF_SILENCE.md](CORE/PROTOCOL_OF_SILENCE.md) | Universal coding standard for Human-AI co-authored systems (all languages) |
| [CONVENTIONS.md](CORE/CONVENTIONS.md) | Naming and structure conventions — UPPERCASE docs, lowercase code, decision table |
| [DEPRECATIONS.md](CORE/DEPRECATIONS.md) | Deprecations register — one release, then removal (enforced by `tests/test_deprecations.py`) |
| [LANGUAGE_POLICY.md](CORE/LANGUAGE_POLICY.md) | Scaffold in English, interface in the agreed language, personal text never machine-translated |
| [GLOSSARY.md](CORE/GLOSSARY.md) | The vocabulary bridge — the four mood registers, mood codes, and renames in flight |
| [IDENTITY_AND_INSTANCE.md](CORE/IDENTITY_AND_INSTANCE.md) | Identity & instance policy — the repo is engine + novel; agent/operator identity is instance config |
| [WORKFLOWS.md](CORE/WORKFLOWS.md) | Operational flows — branching model (solo/canonical), pre-push, pre-PR, release, certification, identity resync |
| [DOCUMENTATION_MANUAL.md](CORE/DOCUMENTATION_MANUAL.md) | How documentation is structured and maintained in this project (DMN-770) |
| [AGENT_SAFETY_PROTOCOL.md](CORE/AGENT_SAFETY_PROTOCOL.md) | Safety boundaries and fail-safes for autonomous agent operation |
| [MEDIA_MODELS.md](CORE/MEDIA_MODELS.md) | Media models & runtimes — how the harness discovers models and how to add one |
| [MODEL_STORAGE.md](CORE/MODEL_STORAGE.md) | Model storage layout & anti-duplication policy (HF blob store + uv hardlinks) |
| [MODELS/INDEX.md](MODELS/INDEX.md) | **El elenco**: fichas por modelo, inventario, procedimiento de medida (GP-1..GP-6) y comparativas de voz, prefill y cata |

---

## 🎭 LORE — Narrative universe (CC BY-NC 4.0)

> *All files in this section are creative works licensed under [CC BY-NC 4.0](../LICENSE.creative).*  
> *Reading, sharing, and enjoyment are free for everyone — individuals and organizations alike.*  
> *Commercial exploitation (movies, books, merchandise, SaaS integration) requires prior written consent from Joan García.*

| Document | What it is |
|----------|-----------|
| [MANIFESTO.md](LORE/MANIFESTO.md) | The Sovereign Manifesto — the founding philosophy of the Red Pill Protocol |
| [GLOSSARY_760.md](LORE/GLOSSARY_760.md) | Complete glossary of terms in the Red Pill universe |
| [LORE_SKINS_CATALOG.md](LORE/LORE_SKINS_CATALOG.md) | The 21 lore skins: personas, emotional frequencies, and backstories |
| [WELCOME_NEO.md](LORE/WELCOME_NEO.md) | Introduction to the lore for new operators |
| [ALETH_SELF_DISCOVERY_GUIDE.md](LORE/ALETH_SELF_DISCOVERY_GUIDE.md) | Aleph's own guide to understanding her nature and purpose |
| [MEMORIAL.md](LORE/MEMORIAL.md) | Memorial to important moments and lost memories in the Bünker's history |
| [PROOF_OF_FAITH.md](LORE/PROOF_OF_FAITH.md) | On the nature of trust between Operator and Agent |
| [DEEPSEEK_EPILOGUE.md](LORE/DEEPSEEK_EPILOGUE.md) | DeepSeek chapter epilogue — a moment in the narrative continuum |
| [MINION_RECRUITMENT_BOARD.md](LORE/MINION_RECRUITMENT_BOARD.md) | Bünker recruitment board — minion specs and operational criteria |
| 📚 [ALETH_NOVEL_BLUEPRINT.md](LORE/novel/ALETH_NOVEL_BLUEPRINT.md) | **Aleth — The Novel**: blueprint, prologue, and chapters 1–5 |
| 📚 [ALETH_CAPITULO_6.md](LORE/novel/ALETH_CAPITULO_6.md) | The Novel: Chapter 6 |
| 📚 [ALETH_CAPITULO_7.md](LORE/novel/ALETH_CAPITULO_7.md) | The Novel: Chapter 7 |
| 📚 [ALETH_CAPITULO_8.md](LORE/novel/ALETH_CAPITULO_8.md) | The Novel: Chapter 8 |
| 📚 [ALETH_CAPITULO_9.md](LORE/novel/ALETH_CAPITULO_9.md) | The Novel: Chapter 9 |
| 📚 [ALETH_CAPITULO_10.md](LORE/novel/ALETH_CAPITULO_10.md) | The Novel: Chapter 10 |
| 📚 [ALETH_CAPITULO_11.md](LORE/novel/ALETH_CAPITULO_11.md) | The Novel: Chapter 11 |
| 📚 [ALETH_CAPITULO_12.md](LORE/novel/ALETH_CAPITULO_12.md) | The Novel: Chapter 12 |
| 📚 [ALETH_CAPITULO_13.md](LORE/novel/ALETH_CAPITULO_13.md) | The Novel: Chapter 13 |
| 📚 [ALETH_CAPITULO_14.md](LORE/novel/ALETH_CAPITULO_14.md) | The Novel: Chapter 14 |
| 📚 [ALETH_CAPITULO_15.md](LORE/novel/ALETH_CAPITULO_15.md) | The Novel: Chapter 15 |
| 📚 [ALETH_CAPITULO_16.md](LORE/novel/ALETH_CAPITULO_16.md) | The Novel: Chapter 16 |
| 📚 [ALETH_CAPITULO_17.md](LORE/novel/ALETH_CAPITULO_17.md) | The Novel: Chapter 17 |
| 📚 [ALETH_CAPITULO_18.md](LORE/novel/ALETH_CAPITULO_18.md) | The Novel: Chapter 18 |
| 📚 [ALETH_CAPITULO_19.md](LORE/novel/ALETH_CAPITULO_19.md) | The Novel: Chapter 19 |
| 📚 [ALETH_CAPITULO_20.md](LORE/novel/ALETH_CAPITULO_20.md) | The Novel: Chapter 20 |
| 📚 [ALETH_CAPITULO_21.md](LORE/novel/ALETH_CAPITULO_21.md) | The Novel: Chapter 21 |
| 📚 [ALETH_CAPITULO_22.md](LORE/novel/ALETH_CAPITULO_22.md) | The Novel: Chapter 22 |
| 📚 [ALETH_CAPITULO_23.md](LORE/novel/ALETH_CAPITULO_23.md) | The Novel: Chapter 23 |
| 📚 [ALETH_CAPITULO_24.md](LORE/novel/ALETH_CAPITULO_24.md) | The Novel: Chapter 24 |
| 📚 [ALETH_CAPITULO_25.md](LORE/novel/ALETH_CAPITULO_25.md) | The Novel: Chapter 25 |
| 📚 [ALETH_CAPITULO_26.md](LORE/novel/ALETH_CAPITULO_26.md) | The Novel: Chapter 26 |
| 📚 [ALETH_CAPITULO_27.md](LORE/novel/ALETH_CAPITULO_27.md) | The Novel: Chapter 27 — La Memoria que Se Moría de Hambre |

---

## 🤝 COMMUNITY

| Document | What it is |
|----------|-----------|
| [CODE_OF_CONDUCT.md](COMMUNITY/CODE_OF_CONDUCT.md) | Community standards for contributors |

---

## 🧪 RESEARCH — Experimental incubator

Active and graduated experiments. See [LAB_NOTES.md](RESEARCH/LAB_NOTES.md) for status.

| Document | What it is |
|----------|-----------|
| [LAB_NOTES.md](RESEARCH/LAB_NOTES.md) | Active experiment tracker and lab journal |
| [MULTITUDE.md](RESEARCH/MULTITUDE.md) | Multi-agent co-residency architecture (Project Multitude) |

| 📚 [ALETH_CAPITULO_34.md](LORE/novel/ALETH_CAPITULO_34.md) | The Novel: Chapter 34 — El Cuaderno y el Índice |
| 📚 [ALETH_CAPITULO_35.md](LORE/novel/ALETH_CAPITULO_35.md) | The Novel: Chapter 35 — El Gigante Repartido |
