# Red Pill Protocol: Environment Configuration Reference (v8.7.0)

This document provides a comprehensive list of all parameters available in the `.env` file, their purposes, default values, and what specific behaviors they activate or deactivate within the Bünker ecosystem.

---

## 🏗️ Core Infrastructure Interfaces

### Database / Storage (Qdrant & Milvus)
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `QDRANT_HOST` | `localhost` | The hostname or IP address of the Qdrant vector database. |
| `QDRANT_PORT` | `6333` | The port the Qdrant service is listening on. |
| `QDRANT_SCHEME` | `http` or `https`| The protocol used to communicate with Qdrant. Defaults to `https` for remote, `http` for local. |
| `QDRANT_API_KEY` | `None` | Authentication token for Qdrant. Required for secure shared environments or cloud clusters. |
| `MILVUS_ENABLED` | `False` | Activates connection to the HiveMind (Milvus). |
| `MILVUS_HOST` | `localhost` | Hostname for the Milvus server. |
| `MILVUS_PORT` | `19530` | Port for the Milvus server. |
| `MILVUS_SECURE`| `False` / `True` | Forces TLS encryption for Milvus connections (automatically True if remote). |
| `MILVUS_DB` | `default` | Goal database inside Milvus. |
| `MILVUS_NLIST` | `128` | Tuning parameter for the `IVF_FLAT` high-performance clustering index mapping. |
| `MILVUS_LITE_ENABLED` | `True` | Uses Milvus Lite (SQLite-based fallback) if a full Milvus cluster is unavailable. |

### Memory Processing (FastEmbed & Inference)
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `EMBEDDING_MODEL` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | The FastEmbed model. Multilingual (ES/EN), 384-dim. Changing it keeps the vector size (no schema wipe) but stored vectors are stale until recomputed with `scripts/reembed_collections.py --execute`. |
| `VECTOR_SIZE` | `384` | Expected dimensional output from the embedding model. Must match the model exactly. |
| `EXECUTION_PROVIDER`| `None` | Hardware acceleration strategy (e.g., `cpu`, `cuda`, `coreml`). |
| `FASTEMBED_CACHE_PATH` | `<project>/storage/models` | Absolute path to the locally cached embedding model weights. |
| `HF_OFFLINE` | `True` | Única política de Hugging Face: con `True` ningún proceso consulta el Hub (ni HEAD de frescura ni descargas): carga de caché. Se traduce a `HF_HUB_OFFLINE`/`TRANSFORMERS_OFFLINE`. La única excepción es el refresco programado del Janitor (`hf_model_refresh`), que corre en un subproceso con `HF_OFFLINE=0`. |
| `READ_PATH_PRUNING_ENABLED` | `False` | When `False`, `search_and_reinforce` hides eroded engrams from a result but never DELETES them — forgetting is the sleep cycle's job, not a lookup's. `True` restores the legacy destructive-read behavior. |
| `SLEEP_CHUNK_SIZE` | `500` | Max characters per chunk the sleep cycle feeds the distiller. Large with a big-context distiller (qwen35_9b, 32k); keep `<=1000` with Samantha (4k ctx). The shipped `.env.example` overrides it to `6000`. |

### Media Generation (Forges & Staging)
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `RP_TMP_DIR` | `~/tmp` | Root for harness temporaries; the media **staging** lives under `<RP_TMP_DIR>/red-pill/media/staging`. |
| `RP_MEDIA_STAGING` | `<RP_TMP_DIR>/red-pill/media/staging` | Explicit staging root for generated media (overrides the tmp-derived default). |
| `IMAGE_FORGE_HOME` | `~/opt/image-forge` | Image forge root (venv + models + `hf-cache`). Optional; capability inactive if unmounted. |
| `AUDIO_FORGE_HOME` | `~/opt/audio-forge` | Audio forge root. Optional. |
| `MUSIC_FORGE_HOME` | `~/opt/music-forge` | Music forge root. Optional. |
| `REDPILL_IMAGE_MODELS_DIR` | `~/opt/red-pill-custom-image-models` | Composed/non-HF image models (multi-repo compositions). |
| `REDPILL_MEDIA_PROFILES` | `<config>/red-pill/media_profiles.yaml` | The media elenco (models/roles). |
| `REDPILL_RUNTIMES` | `<config>/red-pill/runtimes.yaml` | Inference engine registry. |

---

## 🧬 Biological & Architectural Memory (FSRS & Decay)

### General Decay & Metabolism
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `METABOLISM_ENABLED` | `True` | Activates the core engine that forgets over time (entropic background decay). |
| `METABOLISM_STRATEGY`| `LAZY` | Calculation mode: `CLASSIC` run as a loop, `LAZY` calculated at query time. |
| `METABOLISM_COOLDOWN`| `3600` | Minimum seconds between global erosion cycles. |
| `ABSENCE_THRESHOLD`| `259200` (3 days)| Maximum idle time. If the operator doesn't connect for this duration, the Bünker triggers a global TTL refresh to prevent catastrophic mass-amnesia. |
| `MAX_SINK_TIME` | `2592000` (30 days)| **DEPRECATED** (RFC-OLV-001 D-07): la Gran Purga automática se retiró; el sumidero es el escalón 0 de la escalera. Solo la purga manual de MCP lo usa (con `ALLOW_PURGE`). |
| `DECAY_STRATEGY` | `linear` | Mathematical model to apply score reduction (`linear` or `exponential`). |
| `EROSION_RATE` | `0.01` | How much reinforcement score is removed per cycle. At 0.01, standard memories last ~4 days without reinforcement. |
| `IMMUNITY_THRESHOLD`| `10.0` | Any memory achieving this reinforcement score becomes un-erasable ("immune"). |
| `REINFORCEMENT_INCREMENT`| `0.1` | Amount added to a memory's score every time it is actively recalled. |

### RAG — señal de uso y guard de `mark_used` (RFC-RAG-001 §9, S-01)
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `RAG_USED_SIGNAL_ENABLED` | `False` | Master switch: `recall` writes exposure counters and `mark_used` is accepted. With `false`, the behavior is the pre-F3 one. |
| `RAG_EXPOSURE_WEIGHT` | `0.1` | Fraction of `REINFORCEMENT_INCREMENT` applied per retrieval (exposure, not merit). `0.1` → 0.01 per recall; 20 exposures cross the 0.2 floor. |
| `RAG_USED_GUARD` | `strict` | `strict` rejects unverifiable uses; `advisory` is **test/dev only** (marks anyway, reports violations as telemetry). |
| `RAG_USED_SCOPE` | `session_ring` | Scope resolver: only ids recalled in this session are accepted. The strategy hook is parameterizable; `recall_handle`/other resolvers can be added without changing the `mark_used` contract. |
| `RAG_USED_SCOPE_TTL_MIN` | `30` | Minutes a recall candidate stays valid for `mark_used`. |
| `RAG_USED_SCOPE_MAX_RECALLS` | `20` | Max recall batches kept per session/collection (LRU eviction). |
| `RAG_USED_CANDIDATE_LIMIT` | `12` | Max candidates printed in the recall block. The block shows the session set (not only the last recall); the cap keeps a 4B from drowning in UUIDs. |
| `RAG_USED_HANDLE_VISIBILITY` | `rejection` | `rejection` (only on refusal), `always`, or `debug`. The handle is for audit; it is not a bypass. |
| `RAG_USED_EVIDENCE_WINDOW` | `last_turn` | Window for the answer-level oracle (bench/interceptor): `last_turn` or `last_message`. The server-side guard validates the quote against the engram. |

The guard is **provenance**, not utility: it checks that the id was in this session's recall candidates, that the literal quote exists in the engram, that the memory is not obsolete, and that the optional `target` filter matches. `operator_confirmed` is only honored when the identity channel has role `operator`; the model cannot self-confirm the 1.5×. In the tool the field is `target` (not `scope`: the consolidated API already uses `scope` for the recall enum). If the call includes `answer` (the plan/response text) and `target`, the server **completes** the cited vigente memories of the target that the model did not list: the answer is the citation; without `target` it does not complete.

### Emotional Seeding & Symbiosis
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `EMOTIONAL_SEED_FACTOR`| `3.0` | Score multiplier for emotional (non-neutral) memories. Gives intense memories higher starting scores (anxiety, joy) ensuring longer baseline survival. |
| `DEEP_RECALL_TRIGGERS`| `don't you remember,...` | Comma-separated list of queries that invoke high-intensity semantic search bypassing surface-level decay logic. |

### Graph Topology & Associations
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `PROPAGATION_FACTOR` | `0.5` | How much score transmits across the graph to associated nodes when a parent is recalled (e.g., 50% of the parent's `REINFORCEMENT_INCREMENT`). |
| `PROPAGATION_DEPTH`| `2` | Maximum recursive steps (hops) to traverse associations during recall (Hebb's Law). |
| `PROPAGATION_DECAY`| `0.5` | Exponential decay penalty per hop. Ensures ripple effects dampen into the graph. |
| `MAX_PROPAGATION_POINTS`| `20` | Maximum number of nodes that can receive reinforcement in a single query (Read Fan-Out). |
| `MAX_AXONS` | `500` | Maximum number of connections (edges) one node can form over its lifetime (Write Fan-In limit). |

### Synaptic Axons (ADR-AXON-001, v7.7.0)
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `SLEEP_PLUGIN_AXONS` | `True` | AxonWeaverPhase master switch. Weaves cross-collection axons in shadow mode each sleep cycle. |
| `AXON_READ_ENABLED` | `False` | Typed cascade injection + traversal reinforcement at query time. Enable after ≥4 effective shadow runs and telemetry review. |
| `AXON_ALPHA` | `0.7` | Weight of semantic similarity vs temporal proximity in the axon weight `W`. |
| `AXON_GATE` | `0.5` | Connection threshold on `W`. Must stay below same-session `W` for real cross-domain similarities (~0.28-0.35 on multilingual-384d). |
| `AXON_WINDOW_HOURS` | `48` | Weaving work window per cycle (bounds nightly cost). |
| `AXON_DT_MAX_HOURS` | `6` | Maximum temporal distance for a candidate pair. |
| `AXON_BETA` | `0.2` | Traversal reinforcement fraction: a traversed axon applies `W·β` to its destination as a synthetic review. |
| `AXON_MAX_CROSS` | `64` | Soft cap of cross axons per engram (deferred pruning; hard ceiling at 2×). |

### Texture & Revision (v7.7.0)
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `MIN_TEXTURE_CHARS` | `100` | Fragments below this length get no texture (hallucination guard). |
| `TEXTURE_SHADOW_ENABLED` | `False` | Write searchable `texture_shadow` points at consolidation (T5 resonance search). |
| `SLEEP_PLUGIN_REVISION` | `False` | RevisionPhase master switch (retroactive re-classification). |
| `REVISION_BATCH_SIZE` | `50` | Engrams re-classified per sleep cycle (200 on beefy hardware). |
| `REVISION_DRY_RUN` | `True` | Mark `revision_would_move_to` instead of moving engrams. |
| `CHRONICLE_STRIP_TOOL_PAYLOADS` | `True` | Chronicle ingestion writes compact `[TOOL: name target]` / head-only result markers instead of full JSON dumps (anti raw-noise). |
| `SLEEP_PLUGIN_HYGIENE` | `True` | HygienePhase: purge empty engrams each cycle, re-stitching the raw_parent chain first (immune empties are reported, never touched). |

### Memory Engrams (Fragmenter)
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `CHUNK_THRESHOLD` | `800` | If a text memory exceeds this character limit, it splits into fragments. |
| `CHUNK_SIZE` | `500` | Target size for engram chunks after splitting. |
| `CHUNK_OVERLAP` | `100` | Number of overlapping characters to preserve semantic transition between chunks. |

### Bayesian Core (Logic & Work Memories)
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `BAYESIAN_COLLECTIONS` | `skill_memories,work_memories,directive_memories` | Comma-separated list of collections that use technical Bayesian inference instead of affect-based FSRS logic. |
| `BAYESIAN_STABILITY_KAPPA`| `0.05` | Rate of uncertainty accumulation (`beta`) per day. Higher means faster forgetting of technical utility. |
| `BAYESIAN_REINFORCEMENT_GAIN`| `1.0` | Amount of certainty (`alpha`) added when an operator actively uses this technical knowledge. |

---

## 🤖 Dynamic Protocol (MCP & Interceptor)

### Agent & Operator Definition
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `AGENT_NAME` | `Agente` | Fallback name used by the agent during interactions. |
| `USER_NAME` | `Operador` | Overrides the Operator name in the Bünker to ensure privacy beyond system logic. |

### MCP Kernel & Interceptor
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `INTERCEPTOR_ENABLED`| `False` | **Master switch PARCIAL del pipeline de interceptor.** Gatea SOLO: `02_rag_enrichment` (+`INTERCEPTOR_RAG_ENABLED`), `03_circuit_breaker` (+`INTERCEPTOR_CIRCUIT_BREAKER_ENABLED`), `04_mystique`, y las señales Korsakoff/amnesia (`vitals.py`/`rituals.py`). **NO** gatea el core (telemetría `bunker_context`, mood/router/tone, pre-heating): esos corren siempre vía `interceptor_rp`. |
| `COMPACTION_THRESHOLD`| `10` | The number of consecutive context compactions to wait before executing a full session context refresh (prevents feedback loops). |
| `SEMANTIC_INTENT_THRESHOLD`| `Low` (0.5) | `High` (0.75) or `Low` (0.5). Sets how literal the matching needs to be for context injection. |
| `SKINS_ENABLED` | `False` | Role-play (Lore skins) opt-in. Off = identidad UNMASKED (el nombre lo pone cada puesto). |
| `PULSE_ENABLED` | `True` | Activates autonomous background synthesis and maintenance operations. |
| `PULSE_INTERVAL` | `3600` | Interval in seconds between Sovereign Pulses. |
| `LAZARUS_SYNC_ENABLED` | `True` | Activates constant state-sync to prevent process interruptions from losing RAM context. |
| `AUTO_HEAL_ENABLED` | `False` | Auto-Healer global: `False` = solo reporte (el dispatch del Sentinel no llama `heal`; no edita código ni restaura desde git); `heal_tissue`/`run_local_healer` manuales siguen disponibles. |
| `SESSION_COMPACTOR_ENABLED` | `False` (live `True`) | Activa el compactor de contexto (B-02) en el fondo/los carriles locales. |
| `SESSION_COMPACTOR_ENGINE` | `samantha` | Motor de resumen: `samantha` (local), `memento` o `extractive`. |
| `TELEGRAM_SOUL_MAPPING_ENABLED` | `False` (live `True`) | Mapea sesiones Telegram a un alma/leg y espeja sus turnos. |
| `COMPACTOR_SCOPE` | `autonomous` | `autonomous` (misión/Telegram/awakening/local; interactivas fuera), `all` u `off`. |
| `COMPACTOR_SCOPE_PREFIXES` | `job:,telegram:,local:,mini:,forge:,loom:,d23-review:,awakening:` | Prefijos de originator permitidos en `autonomous` (separados por coma). |
| `COMPACTOR_SWEEP_ACTIVE_MIN` | `15` | Ventana de actividad para la safety net `compact-sweep`; el timer se instala con `scripts/schedule_pulse.py`. |
| `TELEGRAM_COMPACTOR_CONTEXT_CHARS` | `4000` | Presupuesto total del carril Telegram (chars); el umbral es `max(background, budget-reserve)`. |
| `TELEGRAM_COMPACTOR_BACKGROUND_CHARS` | `800` | Umbral mínimo de fondo del carril Telegram (chars). |
| `TELEGRAM_COMPACTOR_RESERVE_CHARS` | `400` | Reserva del carril Telegram (chars). |
| `TELEGRAM_COMPACTOR_PROTECT_LAST_N` | `8` | Turnos recientes que no se compactan en Telegram. |
| `LAZARUS_SYNC_INTERVAL` | `300` | Interval in seconds (5 min) for the Lazarus checkpoint generator. |
| `RESONANCE_ENABLED`| `True` | Enables automated "Aha!" moments by checking similarities across previously idle engrams. |
| `RESONANCE_THRESHOLD`| `0.4` | How close two disparate memories need to be in vector space to trigger forced integration. |


### D23-SCORE Reviewer (AD-084)
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `D23_REVIEW_MODE` | `off` | `off` solo Operador; `review` sugiere sin mutar; `semi` muta solo con `confidence=high`; `auto` decide low/medium y escala high/retract. |
| `D23_REVIEWER_CONTINUITY_ID` | `""` | Alma estable del revisor. Vacío = UUIDv5 de `red-pill:d23-reviewer`. |
| `D23_REVIEW_RECIPE` | `configs/jobs/d23-review.yaml` | Receta `agentic_job` (cascade OpenRouter, `opencode`, `effort=low`) que ejecuta el revisor. |


### 🏎️ Emotional Ferrari Protocol (v6.3.0)

Plugins 05–10. Each is independently toggleable.

| Parameter | Default | Plugin | Description |
| :--- | :--- | :--- | :--- |
| `MOOD_ORCHESTRATOR_ENABLED` | `True` | 05 | Enable orchestrator that consolidates plugins 05-09 in a single pass |
| `COGNITIVE_ROUTER_ENABLED` | `True` | 05 | `COGNITIVE_COLOR`: 3-day USP baseline (slow signal; meaning lives in the CHROMA KEY legend). |
| `TONE_ADAPTER_ENABLED` | `True` | 06 | `TONE_COLOR`: 4h session window (fast signal, Overnight Therapy reset; meaning in the CHROMA KEY legend). |
| `WORK_MODE_KEYWORDS` | ES+EN seed (`arregla,fix,implementa,…`) | 05 | Comma-separated vocabulary that locks the engine-brake latch into work mode. Operator-customizable per language and trade — nothing hardcoded in code (v7.16.0). |
| `CASUAL_OVERRIDE_KEYWORDS` | ES seed (`charlemos,relax,chill,…`) | 05/06 | Comma-separated vocabulary that flips the latch into casual mode instantly. Operator-customizable. |
| `MOOD_ANALYTICS_ENABLED` | `True` | 07 | Trend analysis over last 15 memories (stable/improving/deteriorating). |
| `EMOTIVE_RECALL_ENABLED` | `True` | 08 | Semantic echo of past same-color interactions. |
| `PROACTIVE_SIGNAL_ENABLED` | `True` | 09 | Alert + pain signal on sustained RED > threshold consecutive memories. |
| `PROACTIVE_SIGNAL_RED_THRESHOLD` | `5` | 09 | Consecutive RED memories before care signal is emitted. |
| `PREDICTIVE_PRELOAD_ENABLED` | `True` | 10 | Preloads work/social context by color: cyan/emerald/purple→work, blue/red→social. |

### 💤 Sleep Cycle Plugins (v6.3.0)

| Parameter | Default | Description |
| :--- | :--- | :--- |
| `SLEEP_PLUGIN_USP` | `True` | Refresh Operator Mood Profile (USP) during sleep cycle. |
| `SLEEP_PLUGIN_DREAM` | `True` | Oneiromancy: latent semantic association. |
| `SLEEP_PLUGIN_CONSOLIDATION` | `True` | Hub Synthesis + memory consolidation. |
| `SLEEP_PLUGIN_CHRONICLE` | `True` | Ariadne's Thread weaving across all 4 collections. Requires `ANTIGRAVITY_KEY`. |
| `SLEEP_MIN_FREE_VRAM_MB` | `1500` | Minimum free VRAM (MB) required to start the sleep cycle. If the GPU has less free VRAM at 03:00 (e.g. occupied by a game or other model), the cycle aborts gracefully and emits a muted `vram_busy` pain signal. Set to `0` to disable the preflight check. CPU-only systems are unaffected. |
| `SLEEP_CUTOFF_ENABLED` | `True` | Bounds the consolidation drain to engrams with `timestamp <=` the instant the cycle started (persisted in the job checkpoint). Engrams written while the cycle runs stay buffered for the next cycle, so the drain terminates deterministically. |

### 🛡️ Sentinel Auditor

| Parameter | Default | Description |
| :--- | :--- | :--- |
| `AUDITOR_RUN_TESTS` | `False` | The hourly `redpill-auditor` also runs the live checkout's pytest suite (unit only: `-m "not integration"`, `--ignore=tests/integration`). Off by default: tests belong to CI, and inside the unit's 120 s budget the suite never finished. Lint (ruff) and types (mypy) are always audited. Every step re-runs only when the code changed since that step last completed (git fingerprint: HEAD + tracked diff + untracked non-ignored files), so an idle repo costs nothing per hour. |

### 🔧 Operator Profile & Pre-Heating

| Parameter | Default | Description |
| :--- | :--- | :--- |
| `OPERATOR_PROFILE_UPDATE_INTERVAL_HOURS` | `24` | Hours between automatic `operator_profile.md` updates during sleep ritual. Only the **focus tail** is re-synthesized; the identity header is deterministic (config) and `OPERATOR_ANCHOR` precedes the artifact in the wake context. |
| `RECENT_ACTIVITY_UPDATE_INTERVAL_HOURS` | `4` | Freshness window for `recent_activity.md`: RecentActivityPhase skips re-synthesis while the artifact is younger than this. |
| `PRE_HEATING_MAX_TRACKED_PROJECTS` | `3` | Max tracked workspaces to show in PROJECT_STATUS (opt-in via `track: true` in workspaces.yaml). |

### ⚖️ BE_WATER Adaptive Payload (v6.3.0)

| Parameter | Default | Description |
| :--- | :--- | :--- |
| `MAX_PAYLOAD_CHARS` | `auto` | Auto-computed from VRAM: <4 GB→1 000, 4–8 GB→5 000, >8 GB→unlimited. Override in `.env`. |

---

## 🔌 IDE Bridge & Extractor Cascades (v7.3.1)

| Parameter | Default | Description |
| :--- | :--- | :--- |
| `IDE_BACKEND` | `auto` | Execution backend selector (`auto`, `agy`, `grpc`, `claude`, `opencode`, `pi`, or `local`). `auto` prefers `agy` if available. |
| `OPENCODE_SERVER_URL` | | URL of persistent `opencode serve` instance (e.g. `http://localhost:4096`). Enables attached mode, avoiding MCP cold-start. |
| `OPENCODE_BIN` | | Explicit path to the `opencode` binary. Wins over PATH resolution — the robust option for service-manager contexts. |
| `OPENCODE_SCRIBE_PLUGIN` | `False` | Set to `true` when the `redpill-scribe` OpenCode plugin handles persistence. Disables bridge `_scribe_relay()` to avoid double-writes. |
| `PI_BIN` | | Explicit path to the `pi` binary (pi-coding-agent). Wins over PATH resolution — the robust option for service-manager contexts. |
| `AUTONOMOUS_AGY_ENABLED` | `False` | Gathers and gates autonomous Flash-consuming operations like cognitive queue or entropy executor. With it off and no gRPC bridge, the Antigravity pulse strategy declines and the worker never builds the IDE client (ARCH-001). |
| `TELEGRAM_BRIDGE_CASCADE` | `[]` | JSON-encoded fallback cascade of model targets for Telegram/inbox processing. Per-target fields: `backend`, `model`, `effort`, `timeout` (optional, overrides the method timeout for that target). Example: `'[{"backend":"opencode","model":"opencode-go/deepseek-v4-pro","timeout":300},{"backend":"opencode","model":"opencode/deepseek-v4-flash-free"}]'`. |
| `TELEGRAM_INLINE_TIMEOUT` | `120` | Fast-path inline timeout (s) for Telegram conversational messages (D3). Passed as the method timeout to `CascadeBridge.prompt()`; a per-target `timeout` in `TELEGRAM_BRIDGE_CASCADE` overrides it for that target (D14). |
| `AWAKENING_BRIDGE_CASCADE` | `[]` | JSON-encoded fallback cascade of model targets for autonomous awakening runs. |
| `AWAKENING_PLANNER_ACCESS` | `planner` | Qué puede tocar el despertar autónomo en el desk: CSV de zonas (`ideas`, `research`, `design`, `pending`, `in_progress`, `awakening`) o `planner` (todas) / `none` (solo lectura). |
| `AWAKENING_TIMEOUT` | `900` | Techo **total** (s) del despertar autónomo, compartido por los targets del cascade y los retries (A-5, AWAKEN-002/003). El retry hereda el `deadline_at` persistido; no reinicia el reloj. `900` sale de la medición V-03 (2026-12-02, n=70 de 30 días: media 336 s, mediana 300 s, p95 781 s, máx 875 s). Parametrizable: si la distribución se mueve, se cambia aquí. El despertar auto-empaqueta lo largo en `dag_job`. |
| `AWAKENING_MIN_REMAINING_RATIO` | `0.5` | Regla del 50 % (AWAKEN-003): antes de arrancar otro target/retry, si `deadline_at - now < ratio × AWAKENING_TIMEOUT`, no se lanza otro intento y el despertar se da por fallido. Evita quemar un segundo modelo con las sobras. |
| `AWAKENING_SILENCE_COUNTS` | `False` | Si `False`, un despertar que ejerce el Derecho al Silencio (la respuesta TERMINA con la frase canónica —aunque la preceda narración intermedia— o EMPIEZA por ella y mide < 400 caracteres; un informe que solo la cita a mitad no lo es) no consume el tope diario de 8 (`execution_ledger.counted=0`); los productivos y los errores sí. `True` restaura el cómputo antiguo (todo despertar cuenta). El día se corta a medianoche local (AWAKEN-002). |
| `SESSION_ACTIVE_MIN` | `10` | Umbral (min) del latido de sesión (RFC-DESPERTAR-001 P4): un `.start` más nuevo que su `.end` dentro de esta ventana = turno en vuelo. |
| `SESSION_LIVENESS_TTL_H` | `48` | Retención (h) de los ficheros de latido de sesión antes de que el Janitor (`session_liveness`) los limpie. |
| `SESSION_SYNC_MODE` | `silent` | Interceptor 12 (`12_session_sync`, D16): digest global de la sala de guerra al abrir turno. `silent` = `""` con cero I/O (ni el caché se mira); `minimal` = una línea (`otras vivas + global_turn`); `header` = bloque por misión con origen/rol/estado y pendientes. Modo desconocido cae a `silent`. Presupuesto p99 < 20 ms (medido: peor caso 2.294 ms, AD-093). |
| `SESSION_SYNC_TTL_S` | `8.0` | TTL (s) de la caché del digest del interceptor 12. Dentro del TTL el turno sirve de memoria (~0.02 ms p99); fuera paga el cold (iterdir de latidos + SELECTs indexados). Válida 0 < ttl ≤ 300; fuera de rango cae a `8.0`. |
| `WAKE_POLICY` | `*:self,orchestrator:chain,*:same_mission` | Política de despertar (push) por rol (D-07, Fase 5/C3). Reglas `from:relation` en CSV, evaluadas en orden; la primera que casa permite. Relaciones: `self` (la propia alma/leg), `chain` (orquestador → su cadena de mando: misión/campaña/linaje comunes), `same_mission`, `same_campaign`, `any` (despierta a cualquiera; opt-in explícito). El rol `*` vale para cualquier emisor. Vacía, mal formada (token sin `:`, relación desconocida) o config inaccesible → **FAIL-CLOSED: no se despierta a nadie** (todo queda en pull); nunca se cae a un default permisivo. La política solo gobierna el empuje: no toca el texto del mensaje (D-09, un aviso es DATO) y no puede reabrir lo que el kill switch `REDPILL_SOUL_NOTIFY_DISABLE` cerró. Los controles de entrada del destinatario (`accept`/`hold`/`refuse`, tabla `session_inbound` de `session.db`) **mandan sobre esta matriz**: `refuse` cierra el push (terminal), `hold` lo difiere (queda pendiente). Declararlos: `red-pill session inbound [accept|hold|refuse] [--continuity ID] [--originator LEG]`; leer la política vigente: `red-pill session wake-policy`. Implementación: `session/wake_policy.py`, consumo: `session/delivery.py` (eventos) y `core/soul_notify.py` (avisos de job). |
| `HEARTBEAT_LEASE` | `900` | Lease (s) del hilo de latido del worker (D21): late mientras el bucle principal haya tocado la actividad dentro de este plazo; un bucle muerto deja de latir y neon-link detecta el offline real. |
| `LOCAL_ALLOWED_FOR_HEAVY` | `False` | D5: con `False`, los targets `local` se filtran de `TELEGRAM_BRIDGE_CASCADE` y, si el worker cae al `IDE_BACKEND` porque los puentes no se construyen, un `IDE_BACKEND=local` tampoco sirve Telegram. |
| `DEFAULT_MINION_BRIDGE_CASCADE` | `[]` | JSON-encoded fallback cascade of model targets for background agéntic minions if no model is explicitly requested. |

> **Catálogo curado de modelos (RFC_TELEGRAM_RESILIENCE §2A/D6/D20)**: el archivo
> `$XDG_CONFIG_HOME/red-pill/model_catalog.yaml` (sembrado si falta desde
> `examples/model_catalog.yaml.example` en install/update, igual que `model_profiles.yaml`
> y `task_profiles.yaml`) es la fuente de verdad de modelos.
> `red-pill telegram models` lista el catálogo; `red-pill telegram roles` los
> roles. Los comandos Telegram `/models`, `/model`, `/defaults`, `/deferred`,
> `/queue`, `/mission` operan sobre él. Si el catálogo no existe, el runtime cae a
> la cascade de `.env` (compatibilidad).

> **⚠️ opencode + service managers (PATH requirement)**
>
> When `opencode` is used (as `IDE_BACKEND` or in any `*_BRIDGE_CASCADE`), the `opencode` binary must be resolvable from the **service manager's** environment — not just your login shell. Service managers run with a minimal PATH:
>
> - **Linux (systemd user units)**: add the install dir (e.g. `~/.opencode/bin`) to `Environment="PATH=..."` in `~/.config/systemd/user/redpill-*.service`, then `systemctl --user daemon-reload`.
> - **macOS (launchd)**: set `PATH` under `EnvironmentVariables` in the plist.
> - **Windows (Task Scheduler)**: put the install dir on the user/machine PATH, or set `OPENCODE_BIN`.
>
> Resolution order: `OPENCODE_BIN` env → CLI paths (`~/.opencode/bin/opencode`, `/usr/share/opencode/opencode-cli`, `opencode-cli` on PATH) → `$PATH` (`opencode`). Since the OpenCode 2.6.3 `.deb`, `/usr/bin/opencode` is the desktop GUI (`opencode-rune ...`) and does not speak `run --format json`: the resolver skips it while a CLI exists. `scripts/schedule_pulse.py` puts `~/.opencode/bin` in the systemd units' PATH. If the binary is missing, bridge construction now fails **loudly** in the logs and the worker never falls back to the legacy Antigravity IDE path for non-IDE cascades — before v7.15.x this degraded silently and pulses crashed against a dead IDE.

> **⚠️ pi + service managers (PATH requirement)**
>
> Same rule as `opencode`: when `pi` is used (as `IDE_BACKEND` or in any `*_BRIDGE_CASCADE`), the `pi` binary must be resolvable from the **service manager's** environment. Add its install dir (e.g. `~/.nvm/versions/node/<ver>/bin`) to `Environment="PATH=..."`, or set `PI_BIN`. Pi's provider/model come from `~/.pi/agent/settings.json`; the Búnker bridge is the harness extension seeded by `scripts/inject/pi/` (Pi has no MCP).

---

## 📼 Memento Chronicle (RFC-002)

| Parameter | Default | Description |
| :--- | :--- | :--- |
| `MEMENTO_ROOT` | `""` (→ `~/.local/share/red-pill/memento/`) | Root of the on-disk chronicle tree. Operator-overridable. |
| `RED_PILL_SESSION_KIND` | _(unset)_ | Kind de **nacimiento** de la sesión: `dialog` (default), `bench`, `ops` o `dry-run`. Deriva `ingest` (`full`/`artifacts`/`skip`) y se guarda en `session.db` → `session_policy`; la marca explícita (`red-pill session mark`) siempre gana. Solo lo lee el proceso que abre la sesión: la ascensión del sueño lo ignora a propósito. Con `bench`/`ops` el render sustituye el transcript por una nota de artefacto (el informe sí asciende); `dry-run` no ingiere y deja huella fantasma. |
| `MEMENTO_SOURCES` | `[]` (→ follows `CHRONICLE_ARCHIVE_SOURCES`) | Per-source enable/disable for the Memento render. |
| `MEMENTO_RAW_ENABLED` | `True` | Write `raw/` provider-native backups + `meta.json` (the single backup point; unscrubbed — never in git). |
| `MEMENTO_SPLIT_MAX_MESSAGES` | `200` | Split trigger + per-chunk cap (backstop; chars bind first). |
| `MEMENTO_SPLIT_MAX_CHARS` | `12000` | Split trigger + per-chunk budget. **Hardware-derived — recalculate per deployment (see below).** |
| `MEMENTO_EXTRA_SOURCES` | `["memory_queue"]` | Memento-only sources: capture to the tree without touching the Qdrant archive. `memory_queue` = MCP-only turns (MUST 10). `antigravity_export` = frozen early-era snapshot (47 MD, `conversations_export`, operator legacy) — **opt-in**: `MEMENTO_EXTRA_SOURCES=memory_queue,antigravity_export` — absent by default because the path is a local snapshot, not a live store, and clean installs don't have it. |
| `INTERACTION_MEMORIES_TTL_HOURS` | `72` | Janitor TTL backstop over the interaction buffer. Must exceed `PRE_HEATING_LOOKBACK_HOURS` (the plugin refuses otherwise). |
| `MEMENTO_QUEUE_RETENTION_DAYS` | `7` | Safety margin (in `BUFFER_CLOCK` activity days, `agent` by default, since rows are generated by agent interaction) before purging completed `memory_queue` rows whose group is already rendered. Rows without the Operator's voice still leave without age. |
| `MEMENTO_REFINE_MIN_SIGNIFICANCE` | `0.3` | Below this, refine writes no file for the section (permissive selection). |
| `MEMENTO_GATE_MIN_SIGNIFICANCE` | `0.5` | **Provisional (Q4 open)**: threshold of the shadow would-ingest decision. |
| `MEMENTO_AGENTIC_NIGHT_LIMIT` | `0` | Tope de **sesiones** por ciclo nocturno. **0 = sin tope** (política desde 2026-11-28: procesar todo lo pendiente, tarde lo que tarde). Antes 30; acumuló 79 pendientes en dos meses porque el orden stale-first ponía delante los monstruos y el `break` dejaba la noche a medias. El runner es secuencial y el nightly `--singleton`. |
| `MEMENTO_AGENTIC_NIGHT_MSG_LIMIT` | `0` | Tope de **mensajes** por ciclo nocturno. **0 = sin tope** (misma decisión). Antes 3.000: una sesión de 2.539 msgs se comía el presupuesto y la noche acababa con 1-2 sesiones. Para escala: la entrada normal es 5 sesiones / 76 mensajes en 2 días; 25 / 1.685 en 7. |
| `MEMENTO_ANNOTATE_FROM_RAW` | `False` | **MEM-006 stage switch.** ON: the agentic pass writes `annotate/` (idea-level notes from the RAW, one compression) instead of the legacy `refine/` (re-summaries of distill sections). OFF keeps legacy — but `--phase annotate` **requires** the flag ON: with OFF there is no notes phase (legacy `refine` needs the sections distilled in the same run, i.e. no `--phase`), so the CLI refuses at startup and the runner skips without touching disk (E-97e9d2). |
| `MEMENTO_ANNOTATE_VOICE_REWRITE` | `False` | Within annotate: rewrite notes that are not first-person (MEM-006 Q8 lever). The identity Bio alone does not fix voice with granite; pilot: 36% → 100% first person. |
| `MEMENTO_ANNOTATE_DEAD_ZONE` | `0.05` | Dual routing dead zone: margin below this over the gate → `dual_route: none` (unstable/noise; it does NOT ascend, stays in the tree for future re-scoring). |
| `RP_IDENTITY_BIO` | `""` (→ config dir) | Explicit path to the identity Bio file. Default precedence: `~/.config/red-pill/identity_bio.md` → neutral `identity_bio.template.txt` in the repo. Personal data never lives in the public repo. |
| `MEMENTO_STATIC_ASCENSION_ENABLED` | `False` | Static ascension after the agentic pass (`ascend_by_threshold`, scans `refine/` + `annotate/`; `dual_route: none` never ascends). Shadow until calibration. |

### Single-Writer de memoria (AD-034) & RFC-004 (tags en vivo)
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `SW_AFFINITY_ENABLED` | `False` | Captura `session_id`+`affinity` en el buffer (memory_queue → interaction_memories). |
| `SW_PURGE_GATE_ENABLED` | `False` | El TTL del janitor solo purga sesiones ya renderizadas en Memento (+ tope de edad con señal). |
| `SW_DEDUP_ENABLED` | `False` | Dedup-at-ascension: un ganador por grupo `session_id`+`source_lines`. |
| `SW_HUBS_ENABLED` | `False` | Síntesis de hubs de sesión sobre engramas curados (idempotente por `hub_input_hash`). |
| `SW_HUBS_MAX_SESSIONS_PER_CYCLE` | `0` | Tope de sesiones sintetizadas por ciclo (0 = sin tope). Acota el backfill inicial. |
| `SLEEP_MAX_HUB_INPUT_CHARS` | `8000` | Presupuesto de chars por llamada de hub. Si el prompt no cabe, `synthesize_hub_v2` aplica map-reduce (no trunca). No es el `n_ctx` del modelo. |
| `SLEEP_HUB_MAP_REDUCE_ENABLED` | `True` | **Deprecated.** El over-budget SIEMPRE se resuelve con map-reduce (lotes → parciales → reducción en árbol); ya no existe el recorte legacy. |
| `SLEEP_HUB_MAX_CHUNKS_PER_BATCH` | `48` | Tope blando de fragmentos por lote (0 = sin tope; manda el presupuesto de chars). |
| `SLEEP_HUB_SUMMARY_TARGET_CHARS` | `800` | **Target de síntesis** del summary maestro. Si se supera, se reescribe (compaction); si el modelo no baja, se conserva **entero** y se marca `hub_summary_over_budget=true`. Nunca se corta. El número viaja también en el prompt del maestro: el modelo sabe el presupuesto **antes** de escribir. Bajado de 900 a 800 el 2026-11-19: Granite-4.1-8B se pasa un 16-22 % del objetivo y chocaba con el tope duro de 1000 (ver `observations` en `model_profiles.yaml`). |
| `SLEEP_HUB_ROOT_TARGET_CHARS` | `700` | Target del **maestro/raíz** (la llamada que resume las partes). La raíz se pasa más que las partes: medido 2026-11-20, con 800 escribió 1035 y chocó con el tope duro 1000; 700 deja margen. El tope duro (`SLEEP_HUB_SUMMARY_HARD_LIMIT`) sigue en 1000. |
| `SLEEP_HUB_SUMMARY_HARD_LIMIT` | `1000` | Tope duro del summary escrito: por encima no se escribe el hub (se reintenta; el detalle vive en Memento). El margen entre `TARGET` y `HARD_LIMIT` absorbe el desvío normal del modelo sin recortar nada (AD-115: nunca se corta). |
| `SW_HUB_SYNTH_MAX_REJECTIONS` | `2` | Compuerta de coste: rechazos con el **mismo** `hub_input_hash` antes de que la sesión quede **EN ESPERA** (`waiting`) sin pagar otra síntesis. `0` = sin compuerta (reintento cada ciclo). Los fallos transitorios (proveedor caído) no cuentan. |
| `SW_HUB_SYNTH_WAIT_RETRY_DAYS` | `7.0` | Caducidad de la **espera**: pasados estos días la sesión merece **un** intento más, y un fallo re-arma la ventana (una síntesis por ventana y sesión). `0` = espera indefinida. La espera se publica como INFO (`hub_synthesis_waiting`) con su fecha; el dolor (`hub_synthesis_failed`) es solo del fallo. **Latch, no flag de rollout** (su OFF es el defecto previo; AD-120); lectura única en `hub_synthesis.wait_window_days()`. Vocabulario completo: `docs/TECHNICAL/DEFERRALS.md`. |
| `SLEEP_HUB_SUMMARY_COMPACT_ATTEMPTS` | `2` | Intentos de reescritura del summary (síntesis, nunca corte). |
| `SLEEP_HUB_TEXTURE_MAX_CHARS` | `400` | **Target de síntesis** de la textura (2-3 frases). Si no baja, se conserva entera y se marca `hub_texture_over_target=true`; si supera el tope de metadata, se parte en `texture_parts` sin perder contenido. |
| `SLEEP_HUB_TEXTURE_COMPACT_ATTEMPTS` | `2` | Intentos de reescritura de la textura (síntesis). |
| `SLEEP_HUB_TEXTURE_PARTS_MAX` | `32` | Tope de partes si la textura no cabe en un campo de metadata. Superarlo → el hub no se escribe y se reintenta (nunca se corta). |
| `SLEEP_HUB_TEXTURE_SPLIT_LOSSLESS_FALLBACK` | `True` | Si la partición por síntesis falla: `True` parte el texto SIN perder caracteres (no es truncamiento); `False` no escribe el hub y lo reintenta (estrictamente solo síntesis). |
| `SLEEP_HUB_TITLE_MAX_CHARS` | `120` | Target del título; si no baja, se conserva y se marca `hub_title_over_target=true`. |
| `SLEEP_HUB_LARGE_INPUT_CHARS` | `0` | Umbral del híbrido **por llamada** (no por sesión): prompts ≥ este tamaño usan `SLEEP_HUB_LARGE_MODEL` + prompt concise. `0` = off (con map-reduce ninguna llamada supera el presupuesto de 8k). |
| `SLEEP_HUB_LARGE_MODEL` | `k2_horizon_7b` | Modelo para llamadas grandes (candidato del perfil `hub`; `thinking: off`). |
| `SLEEP_HUB_LARGE_PROMPT` | `hub_synthesis_v2_concise.txt` | Prompt del maestro para llamadas grandes (presupuesto 700-900 chars). |
| `SW_THREAD_ENABLED` | `False` | Micro-hilo de Ariadna (`prev_member`/`next_member` por sesión, orden de refine). |
| `SW_ABSENCE_GUARD_CONDITIONAL` | `False` | **DEPRECATED** (RFC-OLV-001 D-08). El guard se retiró: la ausencia cuesta 0 en días activos. |
| `SW_EROSION_DEMOTE_ENABLED` | `False` | **DEPRECATED** (RFC-OLV-001 D-03). El demote de curados se retiró: los curados siguen la escalera. |
| `MEMORY_CLOCK` | `operator` | **AD-201.** Reloj que envejece la **memoria curada** (escalera/reaper/erosión del olvido, Memento, engramas): `operator` (días con interacción real del Operador; la ausencia acumula, no purga) · `agent` (días en que el agente trabajó) · `system` (días con el sistema arriba) · `natural`/vacío/`null` (calendario; avanza siempre). Valor inválido → error de config (no degrada a calendario). |
| `BUFFER_CLOCK` | `agent` | **AD-202.** Reloj de los buffers de interacción (`interaction_memories` y `memory_queue`): sus datos los genera la interacción del agente (por su cuenta o con el Operador), así que envejecen en días en que el agente trabajó. Mismos valores y validación estricta que `MEMORY_CLOCK`; override por plugin con `clock`. |
| `SESSION_MIRROR_CLOCK` | `agent` | **AD-203.** Reloj de la retención/purga/stub de `session_mirror` (espejo de turnos generados por la interacción del agente): `agent` por defecto. Mismos valores y validación; override `clock` del plugin `session_mirror_purge`. |
| `SITUATION_CLOCK` | `system` | **AD-203.** Reloj de la evicción de `situation_memories` (semáforos derivados por el metabolismo del sistema, sin intervención directa de agente/operador): `system` por defecto. Mismos valores y validación. |
| `SYSTEM_OPS_CLOCK` | `system` | **AD-204.** Reloj de artefactos operativos generados por el sistema: `events_db_purge`, `log_rotation`, `session_liveness`, `queue_hygiene` (tareas COMPLETED/FRUSTRATED por edad; el timeout de PROCESSING sigue natural). Override `clock` por plugin. |
| `AGENT_OPS_CLOCK` | `agent` | **AD-204.** Reloj de artefactos operativos generados por el agente: `awakening_logs`, `scratch_purge`, `harness_scratch_purge`, `state_artifacts_purge`. Override `clock` por plugin. |
| `SW_FORGETTING_LADDER_MODE` | `off` | Escalera del olvido (RFC-OLV-001): `off` · `dry_run` · `enforce`. Mide en **días activos** del reloj `MEMORY_CLOCK` (`operator` por defecto). En `enforce`, la primera purga espera a que pasen los días activos desde el arranque (D-16). |
| `SW_FORGETTING_MAX_PURGES_PER_CYCLE` | `50` | Rampa: máximo de purgas por pasada y colección (0 = sin tope). Se purga primero lo más parado. Sin tope, el día que se agota la gracia D-16 caen 7.657 de golpe. |
| `SW_BRANCH_REAPER_MODE` | `dry_run` | Reaper de ramas sin hojas (RFC-OLV-001, D-02). Interruptor **independiente**: `off` · `dry_run` · `enforce`. |
| `SW_SITUATION_ENABLED` | `False` | Semáforo de situación global (`situation_memories`) + pre-heating. |
| `SW_INTERACTIVE_PHASE_ENABLED` | `False` | Proceso aparte de engramas interactivos (`interactive_refine.py`). |
| `INTERACTION_MAX_AGE_DAYS` | `30` | Tope duro de edad del buffer en **días activos** de `BUFFER_CLOCK` (`agent` por defecto: la interacción del agente genera los turnos): lo no renderizado más viejo se purga (con señal). |
| `INTERACTION_WARN_BEFORE_DAYS` | `7` | Aviso previo en **días activos** de `BUFFER_CLOCK` (`interaction_expiring_soon`) antes del tope duro. |
| `MEMENTO_REALTIME_TAG_ENABLED` | `False` | **RFC-004.** Etiqueta emoción/tema por turno vía el sidecar UDS Laya (`scripts/laya_tag_server.py`). |
| `MEMENTO_REALTIME_TAG_TIMEOUT_S` | `3.0` | Timeout del cliente UDS por turno. |
| `MEMENTO_REALTIME_TAG_MAX_CHARS` | `1500` | Recorte del turno etiquetado (cabeza+cola); si recorta → `degraded/truncated`. |
| `MEMENTO_REALTIME_TAG_BUDGET_S` | `20` | Presupuesto agregado de etiquetado por drenaje (cota N×timeout). |
| `LAYA_TAG_SOCKET` | `""` | Ruta del socket UDS del sidecar (vacío → `$XDG_RUNTIME_DIR/red-pill/laya_tag.sock`). |

### RhizoDB washout (ciclo de sueño)
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `RHIZODB_WASHOUT_GAMMA` | `0.85` | Retención del washout (`a_v ← γ·a_v + (1−γ)·b(s_v)`). γ se atenúa por el tiempo transcurrido desde el último washout de la colección. |
| `RHIZODB_WASHOUT_REFERENCE_DAYS` | `1.0` | Ventana de referencia de la atenuación (cap): una doble corrida el mismo día no poda dos veces la misma franja temporal. |
| `RHIZODB_S_MAX` | `365.0` | Techo de estabilidad (días) del término `b(s_v)` del washout. |
| `RHIZODB_PRUNE_MIN_ACTIVATION` | `0.1` | Candidato de poda: desde RFC-OLV-001 **ya no borra**; se registra y decide la escalera. |
| `RHIZODB_PRUNE_MAX_STABILITY_DAYS` | `5.0` | Umbral de estabilidad (días) de la poda estructural. |
| `RHIZODB_WASHOUT_SKIP_CURATED` | `True` | **DEPRECATED (RFC-OLV-001).** El washout ya no borra; la clave solo evita renormalizar los miembros curados (`memento_engram`/`origin=memento`/`hubbed`), cuyo olvido decide la escalera en días activos. Se conserva por compatibilidad: OFF restaura el comportamiento previo a AD-048, pero no hay borrado que revertir. |

> ℹ️ **Agentic pass backend.** The file-based distill/refine (`memento/agentic/`)
> talks to the local llama-server via `EDGE_ENGINE_URL`
> (`http://localhost:8760/v1/chat/completions`); availability is probed at
> `EDGE_HEALTH_URL` (`http://localhost:8760/v1/models` — the server returns 404
> on the bare `/v1` base, so the probe must target `/v1/models` or `/health`).
> `EDGE_MODEL` must match the profile served by `redpill-llm.service` (default
> `Granite-4.1-8B-Q4_K_M.gguf`, AD-022). If you change the served model, update
> `EDGE_MODEL` in `src/red_pill/memento/agentic/runtime.py`.

> ⚠️ **`MEMENTO_SPLIT_MAX_CHARS` is NOT universal.** Splits are the work units
> the local distill LLM consumes (RFC-002 §4.2), so the budget must be derived
> from the smallest context the local model runs with on *this* hardware:
> `MEMENTO_SPLIT_MAX_CHARS ≈ (n_ctx − ~800 prompt − ~600 output) × 3 chars/token`.
> The `12000` default assumes the 4GB-VRAM floor (`n_ctx=6144`,
> `scripts/llama_cli_runner.py`; EdgeEngine runs 8192). Whoever configures a
> deployment — operator or agent — must recompute it when the hardware or the
> model context changes, and re-run `memento_migrate --all` to re-chunk.

---

### 🌙 Cota y coste del ciclo nocturno (NB-001)

Flags de la misión NB-001 (RULE 4: un flag por pieza, default OFF). Los dos
primeros viven en `.env.example`; los otros tres son tunables de `config.py`
(sin entrada en `.env.example`).

| Parameter | Default | Description |
| :--- | :--- | :--- |
| `MEMENTO_ANNOTATE_SINGLE_CALL_ENABLED` | `False` | F4 — fusión work+social en UNA llamada. ON: la extracción emite una sola llamada combinada (prompt con `scope` por idea) en vez de dos; `scope` se persiste en idea, parcial y frontmatter. Paridad medida en el banco con granite (`docs/BENCHMARKS/ANNOTATE_BENCH.md`). **Medido 2026-11-27: con K2 hacía falta `repeat_penalty=1.1` (el modelo entraba en bucle) y un suelo de 3.072; con eso la fusión completa trozos reales de 8k (AD-147).** OFF: dos llamadas por split. |
| `MEMENTO_NIGHT_COST_MODEL_ENABLED` | `False` | F5 — presupuesto por coste real por etapa. ON: la selección presupuesta en la divisa de cada fase (chars de work-unit en distill; unidades + notas esperadas en annotate) en vez de mensajes. Conserva `MEMENTO_AGENTIC_NIGHT_LIMIT` y el anti-hambruna. OFF: msg_limit (byte-idéntico). |
| `MEMENTO_DISTILL_REUSE_ENABLED` | `False` | F2a — reuso incremental por unidad en distill. ON: `distill/_meta.json` persiste por `unit_key` (rango de mensajes) el `content_hash` + `prompt_version`/`engine`/fragmentación y reusa las secciones intactas entre noches en vez de borrar y rehacer. Una sección `degraded` jamás se reusa. OFF: regeneración completa. |
| `MEMENTO_TITLES_MAX_CHARS` | `120` | Límite duro del título (AD-148): la instrucción pide ≤80; hasta 120 se acepta sin truncar; por encima salta `TitleTooLongError`. |
| `MEMENTO_TITLES_CONCURRENCY` | `4` | Batches de títulos en vuelo (AD-149). Con el modelo en 4 slots: 2,6× sobre secuencial; más no mejora. |
| `MEMENTO_TITLES_BATCH` | `12` | Notas por llamada del pase de títulos (AD-148). 12 medido con Bonsai 2-9B: 5,8 s/batch, 24/24 títulos válidos; 935 notas → ~7,5 min. |
| `MEMENTO_ANNOTATE_REPEAT_PENALTY` | `1.15` | Penalización de repetición de annotate (AD-147). K2 entraba en bucle con contenido denso (repetía la misma idea hasta agotar el presupuesto); 1.15 cierra también los trozos densos que 1.1 no cerraba. Se envía **por request** solo en annotate porque el daemon no aplica el `sampling` del perfil a peticiones con `task`. `0` desactiva. |
| `MEMENTO_ANNOTATE_RETRY_TEMPERATURE` | `0.3` | Temperatura del **reintento** de annotate tras `finish_reason=length`. K2 puede seguir en bucle al subir solo el presupuesto (4.096); con 0.3 el muestreo escapa. El primer intento sigue a 0.1. |
| `MEMENTO_ANNOTATE_REPEAT_LAST_N` | `256` | Ventana de la penalización de repetición de annotate. |
| `MEMENTO_ANNOTATE_CHUNK_CHARS` | `8000` | Troceo de annotate (AD-146). Sus unidades son los splits de `memento/` (p50 12,2k chars, p99 24,1k): el pase los parte en `ceil(chars/tope)` trozos de tamaño **similar** (corte en cabecera de turno), ninguno mayor que este tope. `0` desactiva el troceo (split entero; solo válido si el contexto y la latencia del modelo lo soportan). Entra en `annotate_prompt_version`, así que cambiarlo invalida el reuso. |
| `MEMENTO_ANNOTATE_MAX_TOKENS_FLOOR` | `3072` | Suelo del presupuesto de salida de annotate (2026-11-28). El crecimiento `(chars−8000)//8` no se activa con trozos ≤8.000 (los que produce AD-146), así que todo se quedaba en el `max_tokens` del perfil (2.048) y el único margen era el reintento ×1,5 (3.072). K2 en bucle se corta igual: el suelo se aplica **siempre**. Si aun así trunca, `extract_resilient` parte el trozo por la mitad (hasta 1.200 chars) antes de abortar. |
| `MEMENTO_ANNOTATE_REUSE_ENABLED` | `False` | F2b — reuso incremental por unidad en annotate. ON: `annotate/_meta.json` persiste por `unit_key` el `content_hash` + `annotate_prompt_version`/`engine` + notas por unidad y reusa las unidades intactas sin llamar al modelo. `_partial.json` sigue como checkpoint intra-run. OFF: extracción completa, sin `units` en el meta. |
| `JOB_COMPOUND_DEADLINE_ENABLED` | `False` | F3 — techo de pared por compuesto en `dag_job`. ON: `control.deadline_minutes` (o `deadline_minutes` por compuesto, clamp `[0,720]`) acota el fan-out de cada compuesto; agotado → `JobDeferred("budget_exhausted")` + `deferred_by_budget` en el checkpoint. Solo corta fan-out; la cola del sueño nunca se difiere. Un compuesto SIN fan-out (el sueño: 16 etapas atómicas) no queda acotado por más que declare minutos. OFF: comportamiento actual exacto. |
| `NIGHTLY_DEFERRED_FIRST_ENABLED` | `False` | F3.2 — lo diferido por techo vuelve **primero** en el ciclo siguiente: `noches desc · coste asc · stale-first`. ON: el driver anota la unidad (`source:session`) en `state/nightly_deferred.json` al diferir y la limpia al procesarla; la selección la pone delante. El contador vive fuera del job porque cada noche es un job nuevo y el checkpoint no cruza. El desempate por **coste ascendente** evita que el monstruo vuelva a comer la noche entera (la selección corta con `break`: el orden decide quién queda fuera). OFF: el driver no escribe y la selección no lee (orden byte-idéntico). |

Presupuestos de la fase F5 (`MEMENTO_NIGHT_COST_MODEL_ENABLED` ON):

| Parameter | Default | Description |
| :--- | :--- | :--- |
| `MEMENTO_NIGHT_DISTILL_CHAR_LIMIT` | `200000` | Presupuesto de chars para la fase distill (suma de chars de work-unit). |
| `MEMENTO_NIGHT_ANNOTATE_UNIT_LIMIT` | `100` | Presupuesto de unidades (splits) para la fase annotate. |
| `MEMENTO_NIGHT_ANNOTATE_NOTE_LIMIT` | `800` | Presupuesto de notas esperadas para annotate (acota la cola, no decide qué ideas entran). |
| `MEMENTO_NIGHT_ANNOTATE_NOTES_PER_UNIT` | `18` | Heurística de predicción de notas por unidad. Con refine: 519/65 ≈ 8; desde 2026-11-28 el annotate desde RAW produce notas por idea: medido **504 notas / 28 unidades de 13,5k chars = 18** (8 subestimaba 2,25×). |

---

## ☁️ Persistence & Encryption (Cloud Vault)

| Parameter | Default | Description |
| :--- | :--- | :--- |
| `CLOUD_VAULT_ENABLED` | `False` | Toggles AES-256 encrypted auto-exports to cloud services. |
| `CLOUD_VAULT_FOLDER_ID`| `""` | The absolute folder ID in the Drive account to stage exports. |
| `CLOUD_VAULT_GPG_PASSPHRASE`| `N/A` | Critical: Sets the symmetric AES-256 payload password. Used dynamically but not printed in `.env.example`. |

---

## 🎭 Affective Calibration (ACE & Chroma)

| Parameter | Default | Description |
| :--- | :--- | :--- |
| `AFFECT_MODEL` | `PIONEER` | Affective dictionary behavior. Options: `PIONEER` (Native RP rules), `ACADEMIC` (Warriner 2013 lexicons), `CUSTOM` (Your parameters). |
| `AFFECT_CUSTOM_OVERRIDES`| `{}` | A JSON Dictionary mapping emotions to custom Valence/Arousal weights. Only triggers if `AFFECT_MODEL=CUSTOM`. |
| `DYNAMIC_EMOTION_SYNC`| `True` | Let the agent auto-derive its Skin based on the dominant emotional context of recent interactions. |
| `MULTI_EMOTION_INFERENCE`| `True` | Enables deriving a primary and secondary emotion for high-complexity engrams. |
| `AFFECT_FROM_QUEUE` | `True` | El afecto del turno se lee de los prompts vivos de `memory_queue` (`utils/operator_affect.py`), no de los engramas ascendidos. Paleta y léxico en `data/affect_lexicon.yaml` (anger/fear → red, anxiety → orange, joy → yellow, calm → cyan, neutral → gray). `false` = camino antiguo (engramas). |
| `AFFECT_TTL_MIN` | `15` | Edad (min) del `state/affect.json` antes de recalcular. Dentro del TTL, los cuatro interceptores leen el fichero sin tocar la cola. |
| `AFFECT_WINDOW_MIN` | `180` | Ventana (min) de turnos vivos que mira el clasificador. Fuera de ella, un turno no cuenta. |
| `AFFECT_TURNS` | `8` | Máximo de prompts por pasada. |

---

## 🛠️ Diagnostics
| Parameter | Default | Description |
| :--- | :--- | :--- |
| `LOG_LEVEL` | `INFO` | Standard application logging (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |
| `LOG_JSON` | `False` | Experimental. Replaces string logs with parseable JSON structures for ELK/Datadog ingrowth. |
| `NOTIFICATIONS_ENABLED`| `True` | Send `osd-notify` DBUS messages to the desktop when background tasks complete. |
| `NOTIFICATION_SOUND` | `False` | Experimental: Play a 770Hz pulse on key Bünker actions. |

---

## 🛰️ Swarm Messaging (MLS B1 / pure-mls)

> Since v6.1.3, all Swarm messages are encrypted end-to-end using **RFC 9420 TreeKEM** via the `pure_mls` library. Legacy DH and SovereignGroup modes have been removed.

| Parameter | Default | Description |
| :--- | :--- | :--- |
| `SWARM_SHARED_SECRET` | `""` | **Required.** The community admission password. Used as the HMAC-SHA256 key to sign/verify every `KeyPackage` published to Firebase. Agents without this secret cannot fake a valid `admission_token` and will be silently dropped on `resolve_alias()`. Must be identical between all community members (distributed out-of-band by the operator). |
| `SWARM_TELEMETRY_DEFAULT`| `NONE` | Controls Swarm-level logging verbosity. Options: `NONE`, `MINIMUM`, `FULL`. |

### How MLS B1 Works (Quick Reference)

```
1. swarm_subscribe  →  publishes KeyPackage + HMAC(SWARM_SHARED_SECRET, kp_bytes) to Firebase
2. swarm_send_message  →  resolve_alias verifies token → add_member → push_welcome → encrypt → send
3. swarm_check_mailbox  →  pop_welcome → process_welcome (join group) → decrypt inbox
```

> [!IMPORTANT]
> `SWARM_SHARED_SECRET` must be **32+ characters** and shared **out-of-band** (Signal/in-person) between all Swarm operators before the first subscription. After the initial group formation, TreeKEM handles all key rotation automatically — you never need to re-share the secret.

---

## 🧩 Appendix — Complete key inventory

> Reconciled by the R5 adversarial audit (SHARD-PC-02/PC-05): closes the gap where a
> documented or shipped key/property was absent from the tables above. Every field of
> `RedPillConfig` is readable from the environment by its name (pydantic BaseSettings).

### Keys shipped in `.env.example` (previously undocumented here)

**Workspace roots**

| Parameter | Description |
| :--- | :--- |
| `WORKSPACE_ROOT` | Red-pill's OWN ecosystem/asset root (not a project workspace). |
| `APP_ROOT` | Application root (repo) used for bundled resources. |
| `AGENT_CORE_DIR` | The agent's GLOBAL personal desk (transversal notes/plans). |
| `RED_PILL_PROFILE` | Active profile (user/enterprise/community). |
| `GIT_WORKFLOW` | `solo` (default) → `main` + living `next` (worktrees squash into next; one release PR). `canonical` → one short-lived branch per change → PR → `main`. See `docs/CORE/WORKFLOWS.md` §0. |

**Neuro-Immune signals**

| Parameter | Description |
| :--- | :--- |
| `SIGNAL_VISIBILITY_THRESHOLD` | Score above which a pain signal becomes visible. |
| `SIGNAL_BASE_NOTIFICATION` | Base notification weight for a signal. |
| `SIGNAL_BASE_PAIN_CUDA` | Base pain weight for CUDA-related signals. |
| `SIGNAL_PAIN_ESCALATION_RATE` | Per-cycle escalation of unresolved pain. |
| `SIGNAL_AMNESIA_HOURS` | Hours without consolidation before an amnesia signal fires. |
| `SIGNAL_MIGRAINE_VECTORS` | Comma-separated vector names that trigger a migraine signal. |

**Emotional pre-heating**

| Parameter | Description |
| :--- | :--- |
| `PRE_HEATING_ENABLED` | Inject emotionally pre-heated fragments before the turn. |
| `PRE_HEATING_HOT_COLORS` | Chroma colors considered 'hot' for pre-heating. |
| `PRE_HEATING_INJECTION_MODE` | How fragments are injected (prepend/append/…). |
| `PRE_HEATING_MAX_CHARS_PER_FRAGMENT` | Char cap per injected fragment. |
| `PRE_HEATING_MAX_FRAGMENTS` | Max fragments injected per turn. |
| `PRE_HEATING_QUALITY_THRESHOLD` | Minimum quality score to inject a fragment. |
| `PRE_HEATING_SCORING_STRATEGY` | Ranking strategy for candidate fragments. |

**Reactive debounce**

| Parameter | Description |
| :--- | :--- |
| `REACTIVE_DEBOUNCE_ENABLED` | Debounce rapid successive reactive triggers. |
| `REACTIVE_DEBOUNCE_SECONDS` | Debounce window in seconds. |

**Milvus (optional backend)**

| Parameter | Description |
| :--- | :--- |
| `MILVUS_USER` | Milvus username (optional). |
| `MILVUS_PASSWORD` | Milvus password (optional). |

**Metabolism / purge**

| Parameter | Description |
| :--- | :--- |
| `METABOLISM_AUTO_COLLECTIONS` | Collections auto-collected by metabolism. |
| `ALLOW_PURGE` | SEC-PURGE-001: allow `red-pill purge` (default off). |

### Internal tunables (`config.py`, no `.env.example` entry)

Code-default value shown; override by the field name via env.

| Parameter | Code default |
| :--- | :--- |
| `ABSENCE_GUARD_SCROLL_LIMIT` | `500` |
| `ABSOLUTE_KEYWORDS` | `["Bünker", "770", "skin"]`  # canónicas del motor; el resto es del puesto |
| `ABSOLUTE_KEYWORDS_EXTRA` | `""  # csv del puesto (jerga/nombres); se suma a ABSOLUTE_KEYWORDS + AGENT_NAME/OPERATOR_DISPLAY_NAME` |
| `AFFECT_DECAY_MODEL` | `"PIONEER"` |
| `BRAIN_PATH` | `os.path.join(os.path.expanduser("~"), ".gemini/antigravity/brain")` |
| `CADENCE_ABSENCE_THRESHOLD` | `86400 * 2` |
| `CADENCE_BURST_THRESHOLD` | `30.0` |
| `CONTAINER_ENGINE` | `None` |
| `CONTEXT_HYDRATION_DEPTH` | `"HIGH"` |
| `CURATED_HUB_MIN_LIFETIME_YEARS` | `10.0  # piso MAYOR para hubs (anclan el hilo; no mueren antes que sus miembros)` |
| `CURATED_LIFETIME_MULTIPLIER_SOCIAL` | `1.0  # factor por motor (social=RhizoDB)` |
| `CURATED_LIFETIME_MULTIPLIER_WORK` | `1.0  # factor por motor (work=Bayesiano)` |
| `CURIOSITY_ENGINE_ENABLED` | `True` |
| `CURIOSITY_PROFILE` | `"balanced"` |
| `DECLARED_MOOD_ENABLED` | `False` |
| `DEFAULT_COLOR` | `"gray"` |
| `DEFAULT_EMOTION` | `"neutral"` |
| `DUAL_BIND_PROXY_URL` | `"http://127.0.0.1:8760"  # Base URL of the dual-bind proxy (VRAM unload endpoint)` |
| `EMERGENCY_CLOUD_OVERRIDE` | `False` |
| `FLOW_REGISTRY_PATH` | `os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "flow_registry.yaml")` |
| `GRAPHIFY_RAG_ENABLED` | `True` |
| `ICE_MODE_ENABLED` | `False` |
| `IDENTITY_DEPTH_HEADLESS` | `"low"` |
| `IDENTITY_DEPTH_IDE` | `"full"` |
| `IDENTITY_DEPTH_NEON_LINK` | `"medium"` |
| `INGESTION_DIRECTORIES` | `[]` |
| `JOB_CHECKPOINT_CADENCE_TARGET` | `600  # 10 min — advisory: steps longer than this hurt preemption` |
| `JOB_STALL_LIMIT` | `3  # Consecutive steps with no progress before failing` |
| `JOB_STEP_EMA_ALPHA` | `0.3  # Smoothing of the observed step duration` |
| `JOB_STEP_TIMEOUT_DEFAULT` | `7200` |
| `JOB_STEP_TIMEOUT_FACTOR` | `4  # bound = FACTOR × EMA(step_seconds)` |
| `JOB_STEP_TIMEOUT_FLOOR` | `1800  # 30 min — never bound tighter than this` |
| `LAZARUS_OFFICE_HOURS_PROTECTION` | `True` |
| `LAZARUS_STATE_FILE` | `str(get_state_dir() / "lazarus_state.json")` |
| `LLM_GENERATE_TIMEOUT` | `600  # Cota por llamada generate() al LLM local — un proxy mudo no puede congelar el sueño` |
| `MAX_METADATA_STR` | `1024` |
| `MEMENTO_AGENT_LABEL` | `""  # se rellena desde AGENT_NAME` |
| `MEMENTO_ANNOTATE_DEDUP_THRESHOLD` | `0.6` |
| `MEMENTO_ANNOTATE_EMBED_DEDUP_THRESHOLD` | `0.90  # medido 2026-09-25: 0,90-0,93 = mismo hecho` |
| `MEMENTO_ANNOTATE_FRAGMENT_VIEW` | `"raw"` |
| `MEMENTO_ANNOTATE_GATE` | `False` |
| `MEMENTO_ANNOTATE_CHUNK_CHARS` | `8000` |
| `MEMENTO_ANNOTATE_MAX_TOKENS_FLOOR` | `3072  # suelo de salida; el troceo ≤8.000 lo hacía inerte` |
| `MEMENTO_ANNOTATE_POST_REWRITE_DEDUP` | `False` |
| `MEMENTO_ANNOTATE_VOICE_V2` | `False` |
| `MEMENTO_CATEGORY_WORK_THRESHOLD` | `0.5` |
| `MEMENTO_CURATED_IMPORTANCE_FACTOR` | `5.0` |
| `MEMENTO_EMBED_ENRICHED` | `False` |
| `MEMENTO_FRAGMENT_MAX_CHARS` | `8000` |
| `MEMENTO_FRAGMENT_OVERLAP_MESSAGES` | `2  # solape de turnos entre fragmentos del distill` |
| `MEMENTO_GATE_MIN_SIGNIFICANCE_SOCIAL` | `0.5` |
| `MEMENTO_GATE_MIN_SIGNIFICANCE_WORK` | `0.6` |
| `MEMENTO_LLM_TIMEOUT` | `180` |
| `MEMENTO_OPERATOR_LABEL` | `""  # se rellena desde OPERATOR_DISPLAY_NAME` |
| `MEMENTO_PROMPT_LANGUAGE` | `"auto"` |
| `MEMENTO_SOCIAL_SCOPE` | `(` |
| `MEMENTO_WORK_SCOPE` | `(` |
| `MEMORY_HYBRID_RECALL_ENABLED` | `False` |
| `MEMORY_RECALL_CANDIDATES_FACTOR` | `4  # candidatos = limit × factor antes de MMR/fusión` |
| `MEMORY_RECALL_MMR_ENABLED` | `False` |
| `MEMORY_RECALL_MMR_LAMBDA` | `0.85  # banco 2026-09-25: 0,85 > 0,7 (12/13 vs 11/13 hit@3 con híbrido)` |
| `METABOLISM_STATE_FILE` | `str(get_state_dir() / "metabolism_state.json")` |
| `MILVUS_LITE_PATH` | `str(get_db_dir() / "hive_lite.db")` |
| `MLX_LM_URL` | `"http://127.0.0.1:8760/v1/chat/completions"` |
| `NEON_LINK_ENABLED` | `True` |
| `NEON_LINK_HTTP_API` | `False` |
| `NEON_LINK_URL` | `"http://localhost:8770"` |
| `NIGHTLY_ENABLED` | `True  # ciclo nocturno chronicle → sleep (nightly.yaml)` |
| `OPERATOR_DISPLAY_NAME` | `os.getenv("USER_NAME", os.getenv("USER", "Operador"))` |
| `OVERNIGHT_THERAPY_THRESHOLD_HOURS` | `4` |
| `P2P_SYNC_REQUIRE_KNOWN_PEER` | `True` |
| `POLAROID_GAIN` | `0.5  # incremento de estabilidad por reaparición` |
| `POLAROID_REVIVAL_GATE` | `7.0  # umbral: S >= gate → ascenso por refuerzo` |
| `POLAROID_TAU` | `90.0  # días de decaimiento de la estabilidad entre refuerzos` |
| `RESONANCE_INTERVAL` | `600` |
| `SAMANTHA_DRAIN_TIMEOUT` | `int(os.getenv("SAMANTHA_DRAIN_TIMEOUT", "240"))` |
| `SEMANTIC_INTENT_THRESHOLD_STR` | `Field(` |
| `SIP_ENABLED` | `True` |
| `SIP_SOCKET_PATH` | `os.path.join(os.getenv("XDG_RUNTIME_DIR", "/tmp"), "red-pill", "red_pill.sock")` |
| `SITUATION_MAX_AFFINITIES_PER_CYCLE` | `10` |
| `SITUATION_SOLERA_RATIO` | `0.2  # peso de lo previo en el merge solera (0.2 = 20/80)` |
| `SITUATION_TTL_DAYS` | `30` | Evicción de semáforos inactivos, en días del reloj `SITUATION_CLOCK` (`system` por defecto; sin reloj legible no se purga). |
| `SLEEP_CULL_THRESHOLD` | `0.1` |
| `SLEEP_MAX_LLM_FAILURES` | `5  # Thermal breaker: abort sleep after N consecutive LLM failures` |
| `SLEEP_SCROLL_LIMIT` | `50  # Max engrams fetched per scroll batch (loop drains until empty)` |
| `WORKSPACE_MEMORY_COMPACT_BACKEND` | `"auto"` |
| `WORKSPACE_MEMORY_COMPACT_MODEL` | `"flash"` |
| `WORKSPACE_MEMORY_COMPACT_PROMPT` | `"seeds/memory/optimizer_prompt.txt"` |
