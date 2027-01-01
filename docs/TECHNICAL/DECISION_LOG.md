# Red Pill Protocol: Decision Log

This document records the architectural and philosophical pivots of the project.

---

## [AD-088] Engramas génesis: resolver placeholders de ruta al sembrar
**Date**: 2026-10-27
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: El handshake devolvía una directiva con `${AGENT_CORE_DIR}` literal (`Git Golden Rule … EXCEPTION — the DESK (${AGENT_CORE_DIR})`). No era un fallo de sustitución del handshake ni de `AGENTS.md`: **el texto vive en código** (`src/red_pill/seed.py`, engrama `ID_DIR_GIT_RULE`) y se sembraba en `directive_memories` **sin resolver**, así que el agente leía una ruta inexistente en vez del desk real.
**Decision**:
1. `seed._render_paths()` resuelve `${AGENT_CORE_DIR}` → `core.paths.get_agent_core_root()`, y `${REDPILL_DIR}`/`${IA_DIR}` → `get_bunker_root()`, en el momento de sembrar (`inject_genesis`).
2. Se aplica a **todos** los engramas génesis (no sólo al de git), para que cualquier placeholder futuro en esos textos no vuelva a colarse.
3. `inject_genesis` upserta por `point_id`, así que re-sembrar (`red-pill seed`) **converge** instalaciones ya existentes sin migración aparte.
**Alternatives**: (a) editar el texto del engrama a mano en Qdrant — no sobrevive a un reinstall, descartado; (b) dejar el placeholder y documentarlo — el agente seguiría leyendo una ruta falsa; (c) hardcodear la ruta del desk — rompe la portabilidad y la soberanía de rutas.
**Rationale / Evidence**: Antes: `read_core_directives` devolvía `${AGENT_CORE_DIR}` y `grep` localizaba el literal en `seed.py:181` (único `${…}` del módulo). Después de `red-pill seed`: el engrama dice `EXCEPTION — the DESK (<ruta del desk resuelta>, Aleth_Core)` y `read_core_directives` ya no contiene el placeholder. Tests nuevos: `_render_paths` resuelve el desk y ningún engrama génesis se siembra con `${`. `ruff` limpio; `tests/test_seed.py` 12 passed.
**Consequences**: Un install limpio desde cero escribe la ruta real (mismo código que el re-seed; el fallo era determinista en el texto, no dependiente del entorno). Cualquier directiva génesis futura con `${…}` se resolverá sola. `ID_IDENTITY`, `ID_PACT_*` y el resto no cambian.

---

## [AD-087] OpenCode sólo V2: siembra, handshake exigido por el arnés y MCP resiliente
**Date**: 2026-10-27
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: Tras migrar a OpenCode V2 la identidad dejó de llegar al modelo y el agente "olvidaba" invocar el handshake. Tres causas encadenadas: (a) V2 **no** carga `instructions: ["RED_PILL.md"]` (ruta relativa ignorada en silencio); (b) el arnés sólo tenía un recordatorio en prosa, así que el handshake dependía de que el modelo se acordara (3/11 turnos en una sesión real); (c) reiniciar `redpill-mcp.service` dejaba a **todas** las sesiones del IDE con `Session terminated` hasta reiniciar la app.
**Decision**:
1. **Sólo V2+**. Las instrucciones globales se siembran en `~/.config/opencode/AGENTS.md` (carga nativa en cualquier workspace) y el seed V1 consolidado (`seeds/opencode/instructions/RED_PILL.md`) se **elimina del árbol**: su handshake mandaba llamar `swarm_orchestrator_api → interceptor_rp` y era el fallback de los inyectores. `seeds/anchors/*.md` es la única fuente y un anchor ausente **aborta** la siembra (`Siembra incompleta`).
2. **Gate de versión único** (`scripts/opencode_version.py::support_error`): ¿existe opencode? → ¿qué versión? (`--version`, `.deb`, override de env) → **exactamente v2**. v1 (sólo migración), v3+, desacuerdo CLI/paquete o versión indeterminable → aborto con mensaje y sin tocar nada. El precheck corre antes de cualquier escritura; `--remove` no se bloquea.
3. **Handshake exigido por el arnés**, no por la memoria: `session.hook("context")` inyecta el recordatorio en **cada** petición (no persistido → inmune a la compactación) y `tool.hook("execute.before")` niega cualquier tool hasta el handshake del turno (reset en cada `prompt`; fail-open a los 3 rechazos; sub-sesiones exentas). El gateway de Code Mode (`execute`) no se gatea y **acredita** el turno si su argumento menciona el handshake, mirando el **evento completo** (`input` llega vacío y `?? args` no lo veía).
4. **Bridge sólo V2**: fuera `--dir` (no existe en V2; rompía los jobs), `--attach` (siempre `--server`) y `--variant` (embebido en `-m provider/model#variant`). Sin detección de versión en el bridge.
5. **MCP compartido resiliente**: backend `stateless=True` (sin estado por conexión; la identidad viaja en cada request vía `X-RedPill-Proxy`) y proxy con **conexión por petición** + un reintento si el transporte falla.
6. **Contrato de identidad explícito** en el anchor (v4): Step 0 con `"is_new_session": true` (sin él el payload es un esqueleto sin `CORE_RULES`) y regla **«Never truncate»** (la identidad sólo viaja como retorno del handshake; un `len=…`/`slice` la deja fuera de contexto).
**Alternatives**: (a) mantener V1 con gates por versión — descartado por el Operador: V1 sólo como migración; (b) inyectar la identidad por un canal oculto del plugin — imposible: el plugin no tiene acceso MCP; (c) sesión MCP viva + reconexión manual — el reinicio del backend seguía orfanizando clientes.
**Rationale / Evidence**: Siembra en sandbox limpio: 36 bloques, 6 anchors (v3/v2/v5/v3/v2/v1), cero `interceptor_rp`, idempotente; `--remove` sin restos (salvo `opencode.jsonc`, por diseño). Gate verificado: v1/v3/indeterminable → rc 3 sin escribir. Handshake en vivo: sin `is_new_session` 1.328 chars sin `CORE_RULES`; con él 8.345 chars con 18 directivas. Job agéntico real S6.2 `COMPLETED` (`S62 CONTINUITY=… LEG=job:… MISSION=repo:next`). Suite: `3566 passed, 16 skipped, 3 xfailed`; `ruff check .` limpio.
**Consequences**: El repo asume OpenCode v2 (probado 2.1.4 y 2.2.0); una v3 exigirá su propia verificación antes de resembrar. Los hosts ya sembrados re-splican el anchor al subir `BLOCK_VERSION` (handshake 3→4). El MCP puede reiniciarse sin matar sesiones. El engrama `ID_DIR_GIT_RULE` se sembraba con `${AGENT_CORE_DIR}` crudo (texto en código sin resolver): corregido en `seed._render_paths` y re-sembrado en el Bünker — ver AD-088.

---

## [AD-086] Fase 3 — compactor/Telegram en producción (flags + E2E)
**Date**: 2026-10-26
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: El compactor B-02 tenía código, retry/heartbeat, mapeo Telegram y safety net, pero seguía con flags OFF y sin E2E de producción. El primer E2E reveló dos fallos: el leg viejo de Telegram no se expiraba (callback no llamaba a `mark_for_deletion`) y Samantha devolvía “no hay mensajes” (prompt legacy `samantha_compact_user`).
**Decision**:
1. Flags live: `SESSION_COMPACTOR_ENABLED=true`, `TELEGRAM_SOUL_MAPPING_ENABLED=true`, `COMPACTOR_SCOPE=autonomous`, `COMPACTOR_SWEEP_ACTIVE_MIN=15`; `AUTO_HEAL_ENABLED=false`.
2. Telegram usa el presupuesto total (`TELEGRAM_COMPACTOR_CONTEXT_CHARS`) y el umbral `max(background, budget-reserve)`; el estimate excluye el turno `source=compactor`, así que un reset no se re-compacta a sí mismo. Samantha resume con el prompt operativo B-02, y el callback registra `reset(handoff)`, cambia el mapping persistente a la sesión nueva y marca el leg viejo para purga. El eco del resumen no se espeja otra vez.
3. Safety net `compact-sweep` active-only (timer 15 min) y hook externo con el mismo scope; el timer se instala con `scripts/schedule_pulse.py` (no se auto-habilita en una instalación existente). Las superficies Telegram y sweep comparten dedupe por continuity en la cola.
**Alternatives**: mantener el trigger legacy 16/4000 y el prompt antiguo — reproducía el resumen vacío; descartado.
**Rationale / Evidence**: E2E real `9457d640` → `54d7ae98` (continuidad `2aab2ac3`), leg viejo `expired`/nuevo `active`, `session_compactions` `5d8693da` completed. Primer E2E `e2e-fase3` expuso los dos fallos; corregidos. `pytest -q` → `3494 passed, 15 skipped, 3 xfailed`; `ruff` y `mypy` limpios.
**Consequences**: Fase 3 operativa con flags live; el interactivo queda fuera por `COMPACTOR_SCOPE=autonomous`; el timer sweep se instala con `scripts/schedule_pulse.py` y no se auto-habilita; el auto-heal global es report-only (AD-085), con heals manuales disponibles.
## [AD-085] Auto-Healer del wake en report-only
**Date**: 2026-10-26
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: El wake/SentinelAuditor detectó un error mypy en `local_minion.py`; el `auto_heal_ritual` usó el `HealerMinion` local (EdgeEngine, `qwen2.5-coder-7b-instruct-q4_k_m.gguf`, llama.cpp 8192) para “corregirlo” y dejó un guard incorrecto (`... if mirror is not None else None`) que no resolvía el mypy y podía dejar `turns=None`. El Operador pidió que el wake/auditor solo reporte.
**Decision**:
1. `AUTO_HEAL_ENABLED` default **False**: `auto_heal_ritual` regresa sin editar (ruff/HealerMinion); `SyntaxGuardCheck.heal` no restaura desde git; el dispatch global de `SentinelAuditor` tampoco llama `plugin.heal()` (cubre servicios, SQLite y duplicados, no solo SyntaxGuard).
2. Los heals manuales (`heal_tissue`/`run_local_healer`) siguen disponibles como acción explícita del Operador.
3. El `SentinelAuditor` sigue reportando al MinionInbox/signals; el diagnóstico no se suprime y los findings quedan en el reporte cuando el heal está apagado.
**Alternatives**: (a) auto-heal con allowlist de ficheros — más complejo; (b) desactivar el healer entero — descartado (manual útil).
**Rationale / Evidence**: El modelo local `qwen2.5-coder-7b-instruct-q4_k_m.gguf` (EdgeEngine) introdujo el guard incorrecto; mypy seguía fallando; el fix correcto se hizo a mano. Tests de report-only del ritual, del SyntaxGuard y del dispatch global del Sentinel; `ruff` limpio.
**Consequences**: El wake ya no edita código; los signals/reportes quedan para el Operador. El HealerMinion local sigue disponible manualmente; el auto-heal se reactiva con `AUTO_HEAL_ENABLED=true`.

---

## [AD-084] D23-SCORE v0.1 — auto-revisor con modos off/review/semi/auto
**Date**: 2026-10-25
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: D23 v0 (AD-083) dejó la revisión en el Operador (`review_decision`/`moderate_note` + bandeja), sin revisor autónomo. El Operador pidió un revisor con modos y un filtro para no revisar todo a mano, manteniendo la última palabra en high/retract.
**Decision**:
1. **Modos** (`D23_REVIEW_MODE`, default `off`): `off` solo Operador; `review` el revisor sugiere (`suggest_review`, sin mutar); `semi` solo muta con `confidence=high` (el servidor lo exige; si no, `escalate`); `auto` decide low/medium y escala high/retract (siempre Operador). Las notas `sealed` y las `hidden/retracted` no son objetables y no se re-exponen en la bandeja.
2. **Job revisor** `d23_review` (`agentic_job`): se encola al crear la objeción si el modo no es `off`, con alma dedicada estable (`D23_REVIEWER_CONTINUITY_ID`), `parent_mission_id` de la D-obj, `originator=d23-review:<decision>` y `role=reviewer`; el prompt incluye nota/claim/evidence/severidad/estado/modo y las tools `suggest_review`/`review_decision`. El job registra un **leg** del revisor (`d23-review:<decision>`) en `session_registry` (se limpia si falla el encolado). Si hay review job, **solo el revisor asignado** puede sugerir/decidir, y el modo manda: `review` → `suggest_review`, `semi/auto` → `review_decision`.
3. **Modelo**: cascade OpenRouter `openrouter/~z-ai/glm-latest` → `openrouter/~deepseek/deepseek-pro-latest` → `openrouter/~z-ai/glm-flash-latest`; backend `opencode`, `effort: low`, `timeout: 240` en `configs/jobs/d23-review.yaml`. Los tres IDs se verificaron con `opencode run -m ... --pure` (rc=0), aunque `opencode models` no lista `openrouter`. La cascade propaga la identidad del job (`continuity_id`/`mission_id`/`originator`/`role`) al bridge.
4. **Persistencia y autoridad**: `decision_suggestions` (verdict/confidence/reason; una por revisor/D-obj), `decision_reviews` (job/mode/reviewer/confidence), evento interno `decision_suggested`; `list_decisions`/CLI muestran sugerencia, confianza, job y modo. `suggest_review` y `review_decision` exigen `reason`; `review_decision` exige `confidence`. El Operador resuelve escalated/high/retract con `moderate_note` (`hide`/`retract`→upheld, `restore`→dismissed; `flag` solo marca); `review_decision` no resuelve escalated. `moderate_note` exige `REDPILL_OPERATOR=1` en MCP **y** CLI.
5. **Límites aceptados (A-01)**: teatro local mono-operador/mono-UID; los agentes son de confianza operativa, no una frontera de seguridad. El job revisor conserva el toolbox MCP completo (las reglas del prompt no son allowlist); `suggest_review` no tiene rate-limit más allá de una fila por revisor/D-obj. Endurecerlo queda como trabajo futuro, no como garantía de v0.1.
**Alternatives**: (a) auto con high/retract incluidos — daría rango de Operador de facto al revisor; descartado; (b) usar `opencode`/`opencode-go` — más caro/cuota Go; descartado frente a OpenRouter; (c) un solo modelo sin cascade — pierde fallback barato.
**Rationale / Evidence**: `tests/test_d23_review.py` (18) + `test_d23_score`/`test_mission_events`/`test_mcp_server` → **144 passed**; más `test_swarm_bridges` (30) y `test_job_manager` (46) → **220** en la suite relevante; `ruff check` limpio. El tool `suggest_review` eleva el inventario MCP a 14. Validación live: `review` job `e9b84818` → `dismiss/high` con reason, D-obj **open** (sin mutar); `semi` job `5a31e653` → `uphold/high`, D-obj **upheld** y nota flaggeada; `auto` low job `276058e0` → `uphold/high` con `review_confidence=high` y reason; `auto` high job `07911fb7` → **escalate**. Los test notes quedaron retiradas, sin D-obj open/escalated; las filas de auditoría append-only permanecen.
**Consequences**: D23-SCORE v0.1 cerrada; `review`, `semi` y `auto` validados; live final en `auto` (high/retract siempre Operador). `D23_REVIEW_MODE` default `off`: el Operador lo activa en `.env` y reinicia `redpill-mcp`. La receta y los modos quedan versionados; los jobs revisores aparecen en la cola con su leg propio y la bandeja muestra su sugerencia/estado/job/confianza. El CLI `session moderate` exige `REDPILL_OPERATOR=1` y `--reason`. Los artefactos de test están resueltos (filas de auditoría/reportes de job permanecen; sin open/escalated).

---

## [AD-083] D23-SCORE v0 — objeciones, D-obj y moderación del tablón
**Date**: 2026-10-25
**Status**: ACCEPTED & IMPLEMENTED (v0; votos/score diferidos). El auto-reviewer/job `d23_review` se implementó en v0.1 (AD-084).
**Context**: `mission_events` era append-only pero solo tenía `objection` como señal advisory: no había estado de disputa, revisión ni retirada. D23-SCORE seguía abierta con el default “no retirada automática; objeción → D-obj; revisor independiente; Operador decide”.
**Decision**:
1. **D-obj** (`dynamic_decisions`): `decision_id`, nota objetivo, claim/evidence, `severity` (low|medium|high), `proposed_action` (flag|hide|retract), `state` (open|upheld|dismissed|escalated), `requires_operator`, TTL. Eventos `decision_*` append-only en `mission_events` como auditoría (no se renderizan en el tablón).
2. **Objeción**: `announce_intent(type=objection, target_event_id, severity, proposed_action, evidence)`; misma misión en v0; una por `(nota, objetor)`. `high` o `retract` nacen `escalated` (solo Operador); el resto `open` con TTL 24h.
3. **Revisor independiente**: `review_decision(decision_id, uphold|dismiss|escalate)`; rechaza al objetor y al autor de la nota. `uphold` = **flag** (nunca hide); `hide/retract/restore` solo Operador. `escalated` solo la resuelve el Operador; sin revisor en TTL → `escalated` (lazy al listar), nunca auto-oculta.
4. **Operador**: `moderate_note(event_id, flag|hide|retract|restore)` vía CLI `red-pill session moderate` (canal local) o MCP con `REDPILL_OPERATOR=1`. `hide/retract` resuelven las D-obj abiertas; `restore` las descarta.
5. **Bandeja**: tool `list_decisions` (pendientes, primero las que requieren Operador) + CLI `red-pill session decisions`; tool `review_decision`; `fetch_events` añade `note_status`/`open_decisions` (`[flagged]`, `[disputed:N]`) y filtra `hidden/retracted` salvo autor/Operador. La nota y su historial nunca se borran.
**Alternatives**: (a) votos + retirada automática — Sybil y un downvote coordinado pueden borrar una nota correcta (descartado en v0); (b) ocultar en el `uphold` del agente — demasiado poder sin Operador; (c) tabla mutable sin eventos — pierde auditoría.
**Rationale / Evidence**: `tests/test_d23_score.py` (10) + `test_mission_events`/`test_mcp_server` → **126 passed**; `ruff` limpio. CLI validada (`session decisions --json` → `[]`; `session moderate --help`). El MCP en marcha necesita reinicio para exponer los 3 tools nuevos; la CLI ya funciona.
**Consequences**: D23-SCORE v0 cerrada. Diferido a v0.1: votos/score, objeciones cross-misión y paneles. El auto-enqueue del job `d23_review` (revisor autónomo) se implementó en v0.1 (AD-084). El Operador conserva la última palabra y la bandeja evita que el seguimiento dependa de memoria manual.

---

## [AD-082] Janitor — retención de artefactos de estado y scratch de arneses
**Date**: 2026-10-25
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: B-01h (journal externo) y S5 (results de jobs) escriben un fichero por turno/job sin retención; el Janitor no los cubría. Además, el scratch de los arneses (`/tmp/opencode`) queda fuera de `${RP_TMP_DIR}` y solo lo limpiaba el reinicio. Con automatización, ambos crecen lineales.
**Decision**:
1. **`state_artifacts_purge`** (30d): purga `state/external_turns/archive` y `state/jobs/results`. Nunca toca `external_turns/current` (turno en vuelo); solo considera `results` de jobs `COMPLETED` (los no terminales pueden reanudarse) y conserva el último result por misión (`jobs_results_keep_per_mission: 1`).
2. **`harness_scratch_purge`** (14d, opt-in): purga hijos de `paths` con mtime antiguo; nunca el directorio configurado, no sigue symlinks y rechaza `/` y `$HOME`. El seed deja `paths: []`; la instalación añade `/tmp/opencode`.
3. Config en `seeds/settings/janitor.yaml` y `${CONFIG_DIR}/janitor.yaml`; descubrimiento automático por `janitor_plugins/` (sin tocar el orquestador).
**Alternatives**: (a) borrar el journal tras importarlo — pierde auditoría si el import falla; (b) purgar por edad sin mirar el estado del job — puede borrar un result reanudable; (c) limpiar `/tmp` entero — mata scratch ajeno y no es competencia del kernel.
**Rationale / Evidence**: `tests/test_janitor_state_artifacts.py` (5 tests) + suite Janitor **34 passed**; `ruff` limpio. Ejecución real con la config viva: `state_artifacts_purge` 0 purgados (nada >30d), `harness_scratch_purge` 27 entradas escaneadas y 0 purgadas (nada >14d).
**Consequences**: deuda de disco cerrada para los artefactos nuevos. Los results de jobs fallidos/FRUSTRATED se conservan como evidencia (si acumulan, revisar política). `/tmp/opencode` sigue en ~498MB (`GVS5H` 483MB, de hoy): el plugin no lo tocará hasta los 14 días; se puede borrar a mano si no se necesita.

---

## [AD-081] RFC-INTEROP-003 S6.2 — E2E real: el hijo opencode hereda el alma
**Date**: 2026-10-25
**Status**: ACCEPTED & IMPLEMENTED (S6.2 validado en campo; S6.1/S6.3 ya estaban).
**Context**: S6.1 inyectaba `REDPILL_*` en los bridges externos, pero nunca se había ejecutado una etapa opencode real que demostrara que el **handshake del hijo** veía el alma del padre. Faltaba el E2E, no el cableado.
**Decision / Evidence**:
1. `agentic_job` `b0120626-e96f-45f8-9aba-50b86b7b48fe` (backend opencode, modelo `opencode-go/deepseek-v4.1-flash`) heredó del llamante `continuity_id=01a17389-8cf5-75d6-9220-6922ff654c20` y `parent_mission_id=repo:next` (canal de confianza, sin declararlo el modelo).
2. El hijo respondió: `S62 CONTINUITY=01a17389-… LEG=job:b0120626-… MISSION=repo:next`. El `LEG` es `job:<job_id>`, no el `opencode:<session>` del padre: el handshake del hijo ve el alma heredada.
3. El coro registró el leg `[job] b0120626` con `alma=01a17389`, `rol=job`, `misión=repo:next`; `MinionInbox`/`state/jobs/results/` guardan el resultado con identidad.
4. **Hallazgo colateral (modelo)**: el catálogo vivo (`model_catalog.yaml`) y las cascadas `.env` anunciaban `opencode-go/deepseek-v4-flash`, id que el proveedor ya no sirve (el primer intento, `09192498`, falló con `Model not found; did you mean: deepseek-v4.1-flash?`). Corregido a `opencode-go/deepseek-v4.1-flash` en catálogo, `.env`, recipes Forge (scout/triage/doc-anchor), ejemplo de catálogo y skill `dag`. El fallo queda documentado, no oculto.
5. **Hallazgo colateral (workspace)**: `cwd=` solo cambiaba el directorio del proceso; opencode creaba la sesión hija en su proyecto por defecto (`/home/joan`) y el agente habría operado fuera del workspace del job. Añadido `--dir <cwd>` en `OpenCodeBridge._run_opencode` + test unitario. Re-E2E `e3872ccf`: misma continuidad y sesión hija confirmada en `/tmp/opencode/s62-e2e` (cwd efímero intencional para la validación; el job ya completó). Además, `AgenticJobDriver.preflight` valida que un `cwd` declarado exista: si un job reanudable apunta a un directorio efímero ya limpiado, falla claro en vez de arrancar en otro workspace.
**Alternatives**: (a) validar solo con el fake de `test_interop003_s6.py` — no prueba el canal real (env→CLI→MCP→handshake); (b) usar `local-mini` — no cubre opencode; (c) confiar en el log del bridge — no prueba que el hijo lo *vea*.
**Consequences**: S6.2 cerrado. Test durable `tests/test_interop003_s6_e2e.py` (marcado `integration`, gated por `REDPILL_E2E_OPENCODE=1`; restaura el bridge al terminar). Deuda viva: E2E opcional de Claude/Pi (Claude no se resiembra por política de cuenta), y el bridge `opencode_session.json` sigue siendo un único fichero global (multi-sesión: gana el último turno; candidato a tocar en mensajería).

---

## [AD-080] B-01h — write-ahead en hooks externos (journal + import al espejo)
**Date**: 2026-10-25
**Status**: ACCEPTED & IMPLEMENTED (B-01h; E2E real/S6.2 pendiente).
**Context**: B-01j/B-01s persistían la intención en los caminos RedPill, pero Claude/opencode/Pi escribían el turno solo al cerrar. Un corte del proceso dejaba el prompt fuera del espejo y sin evidencia de turno pendiente.
**Decision**:
1. **Journal JSON atómico** por turno (`state/external_turns/current/<provider>__<session>.json`), escrito ANTES de invocar al modelo. Al cerrar se archiva con `completed`/`aborted`, respuesta (parcial) y motivo.
2. **Hooks**: Claude (`UserPromptSubmit`/`Stop`/`StopFailure`/`SessionEnd`), opencode (`chat.message`/`session.idle|execution.*`) y Pi (`before_agent_start`/`agent_before_settle|agent_settled`). `request_id` compartido entre inicio y cierre.
3. **Import**: `import_external_turns()` al despertar (`wake_up_v6`/`refresh_session_context`) y en `session pending`; resuelve `originator → continuity_id/misión` desde `session_registry`. Sin fila registrada, el journal se queda (no se inventa alma).
4. **Idempotencia**: `begin_turn`/`complete_turn`/`abort_turn` por `request_id`; un turno nuevo sin Stop archiva el anterior como `aborted/superseded`.
5. **Aislamiento**: los hijos lanzados por bridges ponen `REDPILL_TURN_JOURNAL_DISABLE=1` (el Job Manager ya persiste su intención); el journal es para sesiones externas del Operador.
6. **Límite**: no exactly-once de efectos cloud (B-04); una respuesta perdida queda `aborted`, no se resucita.
**Alternatives**: (a) SQL directo en cada lenguaje — schema duplicado y frágil; (b) exigir import de Python en los hooks — path/entorno roto; (c) mirror solo al Stop — pierde la intención si muere el proceso.
**Rationale / Evidence**: suite **3403 passed**, 13 skipped, 3 xfailed; `ruff`/`mypy` limpios. Tests: journal roundtrip/supersede, import completed/aborted, originator sin alma, hooks Claude, y env de journal desactivado en bridges.
**Consequences**: B-01h cierra el write-ahead externo sin acoplar los hooks al repo. Queda S6.2 (misión real multi-proveedor) como validación E2E.

---

## [AD-079] RFC-INTEROP-003 S6 — identidad de alma en arneses externos
**Date**: 2026-10-25
**Status**: ACCEPTED & IMPLEMENTED (S6.1/S6.3; S6.2 real E2E pendiente).
**Context**: S0-S5 propagaban la identidad a local-mini/local-tools y a las etapas command, pero opencode/claude/pi nacían sin `REDPILL_*`: el hijo no heredaba el alma y el handshake podía resolver otro cuerpo.
**Decision**:
1. **Env de confianza**: `identity_env` exporta solo IDs (`REDPILL_CONTINUITY_ID`, `REDPILL_MISSION_ID`, `REDPILL_PARENT_MISSION_ID`, `REDPILL_ORIGINATOR`, `REDPILL_ROLE`, `REDPILL_JOB_ID`). `REDPILL_MISSION_ID` es la misión del alma (`parent_mission_id`), nunca la de aislamiento del forge.
2. **Bridges**: `ClaudeBridge`, `OpenCodeBridge` y `PiBridge` aceptan la identidad en el constructor y la inyectan en el `env` del subproceso. OpenCode conserva `REDPILL_SCRIBE_DISABLE` para Telegram/captura.
3. **Callers**: `AgentMinion` y `AgenticJobDriver` pasan la identidad a bridges externos y cascadas (`CascadeBridge` la propaga a cada target).
4. **Sin alma**: no se exporta ningún `REDPILL_*` inventado; los jobs/callers legacy siguen igual (D-02/A-06).
5. **Límite**: S6.2 (E2E real con opencode) no se ejecutó en este corte; B-01h (write-ahead en hooks externos) sigue fuera.
**Alternatives**: (a) inyectar identidad en el prompt — spoof; (b) pasar env al MCP en vez del CLI — no cubre al hijo; (c) solo local-mini — deja el gap de S6.
**Rationale / Evidence**: suite **3398 passed**, 13 skipped, 3 xfailed; `ruff`/`mypy` limpios. Tests: env por bridge, `AgentMinion`, `AgenticJobDriver`, cascada y no-soul.
**Consequences**: el hijo opencode/claude/pi hereda el alma por canal de confianza. Quedan S6.2 (E2E real) y B-01h (hooks externos con `request_id` compartido).

---

## [AD-078] RFC-INTEROP-003 S4/S5 — mando, lease de misión y cierre con identidad (P3)
**Date**: 2026-10-25
**Status**: ACCEPTED & IMPLEMENTED (S0-S5; S6 opcional pendiente).
**Context**: S0-S3 daban identidad y visibilidad al job, pero cualquier alma podía pausar/matar/transferir el job de otra y el cierre no dejaba un resultado con autoría. P3 cierra el contrato de mando y el artefacto durable sin exigir alma a los jobs de sistema.
**Decision**:
1. **Lease de misión (S4.1/D-03)**: el alma la reclama en `job_submit`, `job_transfer`, `job_resume` o `job_checkpoint`; el job **no la adquiere**. Si el lease es de su alma, el job lo late (hilo cada 5 min) y lo cierra al terminar; si es de otra alma, ejecuta como spectator y no publica como orquestador (5.7.3).
2. **Autorización (S4.2/D-09)**: `job_pause`/`resume`/`kill`/`skip`/`transfer`/`checkpoint` exigen el `continuity_id` dueño o `REDPILL_OPERATOR=1`; los argumentos del modelo no autorizan. Un job sin alma conserva el comportamiento legado (D-02/A-06).
3. **Handoff y split-brain (S4.3/S4.4)**: `job_transfer` devuelve `continuity_id`/`parent_mission_id`/`originator`/`role`; `job_checkpoint`/`resume` comprueban el lease antes de mutar y rechazan una identidad inyectada en el checkpoint. `kill_task_ex` devuelve el estado previo real para no liberar el lease mientras el proceso aún se apaga.
4. **Cierre (S5)**: `_report_job` escribe `state/jobs/results/<job_id>.json` y, si hay workspace, `<memory>/jobs/<job_id>.{json,md}` con identidad; el MinionInbox gana `continuity_id` y lo muestra. Un job sin alma emite `continuity_id: null`, nunca un UUID inventado.
5. **Descubrimiento (S3.3)**: `wake_up_v6.py --continuity-id` añade una línea `[JOBS]` con timeout de 250 ms; solo informa, nunca auto-reanuda (D-05). Silencio si no hay alma o jobs.
6. **Compatibilidad**: el lease de misión se cablea a `dag_job` (el orquestador); `agentic_job`/`script_job`/`element_job` no lo reclaman hasta que exista heartbeat genérico en el runner. La CLI funciona como Operador, consulta el lease antes de reanudar y libera el de jobs no-en-vuelo al matar. Arneses externos (S6/B-01h) y D23-SCORE quedan fuera.
**Alternatives**: (a) dejar que el job adquiera el lease — viola D-03 y crea dos orquestadores; (b) autorizar por argumento del modelo — spoof; (c) escribir el resultado solo en el inbox — efímero y sin workspace.
**Rationale / Evidence**: suite **3391 passed**, 13 skipped, 3 xfailed; `ruff`/`mypy` limpios. Tests S3.3/S4/S5: lease observado/liberado, otra alma no roba, heartbeat, identidad en transfer, checkpoint sin inyección, `kill_task_ex`, result.json con/sin alma, inbox y `[JOBS]`.
**Consequences**: RFC-003 S0-S5 implementado; S6 (env a opencode/claude/pi) y B-01h (hooks externos) siguen pendientes. El watchdog/janitor de leases de B01L Fase 2-3 no se toca aquí.

---

## [AD-077] RFC-INTEROP-003 S2/S3 — leg, eventos y descubrimiento del job (P2)
**Date**: 2026-10-25
**Status**: ACCEPTED & IMPLEMENTED (S2/S3 parcial). `[JOBS]` en el handshake, lease de misión y handoff siguen pendientes.
**Context**: S0/S1 daban identidad al payload/etapas, pero el coro no veía el job como leg ni el alma podía descubrirlo. P2 materializa el ciclo S2/S3 sin tocar el motor del DAG.
**Decision**:
1. **Leg `dag:<job_id>`** en `DagJobDriver.begin_step` cuando hay `continuity_id`: `mission_id = parent_mission_id` (misión del alma), `role=job`, linaje/afinidad; se expira en `on_terminal` (completed/failed/timeout).
2. **Eventos**: `phase_done` por hoja nueva, `blocked` por etapa fallida y `mission_closed` al completar; idempotentes por `(mission,type,ref,summary)` y solo con `parent_mission_id` (nunca la misión de aislamiento del forge).
3. **Descubrimiento**: `CognitiveQueueManager.list_tasks(continuity_id=...)`, `job_list`/CLI `job list --continuity` y `job_status` con `continuity_id`/`parent_mission_id`/`originator`/`role`/`lease`.
4. **Rol `job`**: política de hidratación compacta equivalente a `task`, registrada para que el tablón/digest no la degrade.
5. **Anti-spoof**: `job_submit` exige que el `continuity_id` declarado coincida con el canal de confianza (salvo Operador); `DagJobDriver` valida `REDPILL_CONTINUITY_ID`.
6. **Límite**: `[JOBS]` en wake-up, lease de misión y handoff no se tocan en P2; sin auto-reanudación.
**Alternatives**: (a) leg por etapa — multiplica el tablón; (b) eventos desde MCP — exige sesión y no cubre jobs headless; (c) auto-resume al descubrir — riesgo de duplicar efectos.
**Rationale / Evidence**: suite **3370 passed**, 13 skipped, 3 xfailed; `ruff`/`mypy` limpios. Tests: leg activo/rol job, phase_done, mission_closed, expiración y filtro por continuidad.
**Consequences**: un job con alma ya se ve en el coro y se puede descubrir por `continuity_id`; faltan wake-up `[JOBS]`, lease de misión, handoff y env a arneses externos.

---

## [AD-076] RFC-INTEROP-003 S0/S1 — identidad de alma en `dag_job` (P1)
**Date**: 2026-10-25
**Status**: ACCEPTED & IMPLEMENTED (S0/S1 bajo defaults; D-01…D-12 siguen abiertas). S2-S6 (leg/eventos, descubrimiento, lease de misión, handoff, arneses externos) pendientes.
**Context**: El RFC-INTEROP-003 verificó que `dag_job` solo conocía `mission_id`: no heredaba `continuity_id`, no lo propagaba a etapas/checkpoint y el alma no podía reconocer el job. P1 implementa el contrato mínimo sin cambiar el motor del DAG.
**Decision**:
1. **S0 contrato**: `dag_validate` acepta `continuity_id` (UUID), `parent_mission_id` (`<scope>:<id>`) y `role` (`orchestrator|job|task|spawn`) opcionales; `cognitive_tasks` gana `continuity_id`/`parent_mission_id` + índices, sin romper jobs sin alma.
2. **S1 checkpoint**: `DagScheduleMixin.step` deriva `originator=dag:<job_id>`, `role=job` y copia identidad al checkpoint/status; se conserva en resume.
3. **S1 etapas**: `dag_exec` pasa identidad a minions, inyecta `REDPILL_*` en command/script y añade `<redpill-identity>` (solo IDs) al prompt de etapas agénticas.
4. **Local-mini/local-tools** heredan `continuity_id`/`mission_id`/`originator`; los arneses externos (opencode/claude/pi) se difieren a S6.
5. **Compatibilidad**: jobs de sistema sin `continuity_id` no crean leg, no reciben env y siguen igual; migración de cola aditiva.
**Alternatives**: (a) derivar el alma de `mission_id` — dos almas comparten rama; (b) inyectar identidad por prompt — spoof; (c) crear un bus nuevo — RFC-001 sigue sin implementación.
**Rationale / Evidence**: suite **3364 passed**, 13 skipped, 3 xfailed; `ruff`/`mypy` limpios. Tests: validación de UUID/misión/role, columnas de cola, checkpoint con linaje, env `REDPILL_*` en command y bloque de identidad en agente.
**Consequences**: un dag_job puede declarar su alma y las etapas la reciben; todavía no hay leg `dag:`, `[JOBS]`, eventos ni handoff (S2-S6). La lease de misión reutiliza `session_leases` de B01L.

---

## [AD-075] B-01L Fase 1 — leases v7 y worker durable de compactación (P0)
**Date**: 2026-10-25
**Status**: ACCEPTED & IMPLEMENTED (P0). Watchdog/heartbeat de runners y Telegram quedan pendientes.
**Context**: B-01L separó el TTL de huérfanos del lease de trabajo vivo, pero no existía implementación; B-02 tampoco tenía disparo en fondo. P0 materializa el sustrato común: `session_leases` v7 con scopes work/mission y un worker durable para compactar sin bloquear el turno.
**Decision**:
1. **Schema v7 aditivo**: `session_leases` con `lease_key`, `scope=work|mission`, `subject_id`, `continuity_id`, `mission_id`, `holder_originator`, `owner_kind`, `state`, heartbeat, `idle_ttl_s`, `max_wall_s`, `extended_by`, `reason`; índices por heartbeat/scope/alma.
2. **`LeaseStore`**: begin idempotente por dueño, `LeaseHeld` para otro cuerpo, heartbeat, `extend_lease` acotado por techo, `finish` con transiciones válidas, `sweep` con compare-and-set para no perder un heartbeat concurrente. Work y mission comparten tabla; RFC-INTEROP-003 no crea `mission_leases`.
3. **B02 worker durable**: `Compactor.maybe_start` encola un `script_job` con `session compact --db-path <mirror>` y dedupe por continuity; `control.max_step_minutes=15`. `MiniSession`/`run_local_minion` lo disparan solo cuando el contexto cruza el umbral de fondo sin necesitar compactación inline.
4. **Correcciones del adversarial P0**: targeting de `session.db` (no la DB por defecto del worker), `extra_tokens` coherente entre caller y worker, timeout real vía `control`, extensión sin techo ya no es no-op, owner en heartbeat/finish, purga de leases con el alma, y `sweep` no marca `stalled` si el heartbeat cambió.
5. **Compatibilidad**: `SESSION_COMPACTOR_ENABLED` sigue OFF; sin flag no se encola nada. Jobs sin alma no cambian.
**Alternatives**: (a) worker Python in-process — no durable; (b) Samantha queue — no devuelve el resumen salvo callback Telegram; (c) dos tablas de lease — duplica schema y rompe RFC-003; (d) `timeout` en payload — el driver no lo lee, se usa `control.max_step_minutes`.
**Rationale / Evidence**: suite completa verde; tests nuevos de schema v7, work/mission, idempotencia, owner, max_wall, extensión, sweep, worker/dedupe y targeting. Adversarial P0 corrigió 3 BLOCKER/HIGH de ejecución.
**Consequences**: B01L Fase 1 y B02 worker están en el sustrato. Deuda: cablear heartbeat a MiniSession/local-minion/job runner, janitor que consulte leases activos, watchdog, paridad Telegram y retry por longitud. El lease aún no protege del TTL hasta la fase 2.

---

## [AD-074] B-02 — servicio de compactación y cableado local (slice 3)
**Date**: 2026-10-24
**Status**: ACCEPTED & IMPLEMENTED (slice 3). Telegram y el disparo en fondo siguen pendientes; flags OFF por defecto.
**Context**: AD-073 dejó el almacén y el puerto de resumen, pero ningún consumidor los usaba. Faltaba el servicio que decide rango, protege la cola y escribe el resumen, y cablearlo en los runners locales sin cambiar el comportamiento por defecto.
**Decision**:
1. **`session/compactor.py`**: `Compactor` sobre `SessionMirror` con `compact_now`, `ensure_context`, `maybe_compact`, `context` y `reset(handoff)`. `start/complete/abort` siguen siendo la única escritura canónica.
2. **Rango seguro y contiguo**: se compacta desde `range_end+1` de la última compactación hasta `last_regular - protect_last_n`; `_safe_range_end` baja el corte si partiría una pareja assistant(tool_calls)↔tool (incluidos resultados pending/aborted). La **lectura** (`context_turns`) no aplica `protect_last_n`: devuelve la cadena completa de resúmenes (vigente y ancestros) y todo lo posterior al rango, para no ocultar turnos que aún no fueron resumidos. El resumen anterior puede entrar en el siguiente rango (resumen recursivo), pero no cuenta como turno protegido. `reset(handoff)` supersede las compactaciones vigentes.
3. **Umbral**: `ensure_context` estima chars/3.2, suma system+task (`extra_tokens`) y compacta una vez si no cabe en `budget - reserve`; si no hay rango, no mintió con `compacted=True`. Un resumen que no reduce en contextos reales se aborta (`summary_not_smaller`). `background_tokens` queda reservado para `B02-WORKER`.
4. **MiniSession**: `context_tokens` en `MiniConfig`/`AgentProfile`, `compactor_enabled/engine/protect_last_n`; antes del provider usa `ensure_context` y luego aplica los trims existentes. Perfiles: Forge 8192, Loom 4096.
5. **`run_local_minion`**: `context_tokens` + `use_compactor`; la compactación corre en executor (no bloquea el event loop) y solo si hay alma+misión. Cae al historial anterior si falla.
6. **CLI**: `red-pill session compact --continuity ID [--mission M] [--engine samantha|memento|extractive] [--protect-last-n N] [--handoff FILE] [--json]`; `--handoff` ejecuta `reset` (con misión inferida o explícita y error CLI legible).
7. **Compatibilidad**: `SESSION_COMPACTOR_ENABLED=False` por defecto; sin flag, MiniSession/local-minion se comportan exactamente como antes. `purge()` elimina compactaciones de almas muertas para no dejar resúmenes huérfanos ni romper el `seq` al reencarnar.
**Alternatives**: (a) compactar en cada turno — coste y resúmenes redundantes; (b) borrar turnos — rompe auditoría/B-01s; (c) compactar dentro del provider — acopla el motor al runner; (d) hilo de fondo efímero — no durable, se pierde con el proceso; se deja para el worker/JM.
**Rationale / Evidence**: suite **3331 passed**, 13 skipped, 3 xfailed; `ruff` y `mypy` limpios. Tests nuevos: rango seguro con pareja tool, hueco no resumido, idempotencia por rango y rangos solapados, cadena de 3+ resúmenes, abort por fallo/resumen no decreciente, `protect_last_n` como política de corte, segunda compactación con `parent_compaction_id`, `reset(handoff)` tras compactar y tras reset, `maybe_compact`, MiniSession/local-minion con ventana corta que conserva el resumen, `rehydrate` compactado con límite y purga de compactaciones.
**Consequences**: B-02 ya tiene servicio y consumidores locales. Deuda explícita: `B02-WORKER` (Samantha/Job Manager en fondo con dedupe), paridad Telegram (mapear sesión Telegram→alma), reintento tras rechazo por longitud, `compact_parent` en switch/rehydrate, `B02-TOKENS` (usage real) y cap/resumen de resúmenes para la cadena (hoy se conserva completa; crece con cada compactación). ARCH-001 sigue siendo el gate del harness propio. Inspirado en **Pi Durable** (Earendil Works / Mario Zechner, MIT): se copian políticas, no código.

---

## [AD-073] B-02 — schema de compactaciones y puerto de resumen (slices 1-2)
**Date**: 2026-10-24
**Status**: ACCEPTED & IMPLEMENTED (slices 1-2 de B-02). Integración en MiniSession/Telegram/local-minion y `reset(handoff)` siguen pendientes.
**Context**: B-02 necesita dos piezas antes de cablear umbrales: un almacén canónico de compactaciones (sin borrar el espejo) y un motor de resumen que no sea el modelo de la conversación. Samantha ya resume Telegram; Memento tiene transporte local y `context-distiller` era un skill manual pre-Búnker. Faltaba el contrato entre ellos.
**Decision**:
1. **Schema v6 aditivo**: `session_compactions` (`compaction_id` PK, `continuity_id`, `mission_id`, `parent_compaction_id`, `range_start_seq`, `range_end_seq`, `summary`, `model`, `status`, `reason`, `tokens_before`, `tokens_after`, `created_at`, `completed_at`) + índices por alma/estado/rango y por padre. Índice único parcial por `(continuity_id, range_start_seq, range_end_seq)` no abortado: dos productores del mismo rango convergen.
2. **Ciclo de compactación**: `start_compaction` inserta `pending` (idempotente por id); `complete_compaction` apenda un turno `system` (`source=compactor`, `source_ref=compact:<id>`) y actualiza la fila en **una transacción**; `abort_compaction` no toca el contexto. El histórico original nunca se borra.
3. **Contexto podado**: `context_turns` devuelve resumen vigente + cola posterior a `range_end_seq`, con `protect_last_n` calculado sobre turnos normales (no sobre el resumen). `context_messages` reutiliza `switch.replay_messages` (parejas tool-call/result intactas).
4. **Puerto `Summarizer`**: `SamanthaSummarizer` (cola local barata), `MementoSummarizer` (transporte local de calidad/manual/handoff) y `ExtractiveSummarizer` (fallback determinista sin LLM). `FallbackSummarizer` encadena primario + extractivo; `build_summarizer` expone la fábrica.
5. **Prompt operativo propio** (`session/prompts/compactor_summary_*`): estado, decisiones, cambios/refs, pendientes, blockers y siguiente paso. No reutiliza el prompt de memoria curada de Memento ni el de Telegram.
6. **Flag apagado por defecto**: `SESSION_COMPACTOR_ENABLED=False`; el resto de parámetros (`ENGINE`, `PROTECT_LAST_N`, `BACKGROUND_TOKENS`, `RESERVE_TOKENS`, `MAX_INPUT_CHARS`) tiene defaults.
**Alternatives**: (a) reutilizar `session_mirror` con columnas de compactación — mezcla dos ciclos de vida; (b) borrar turnos compactados — pierde auditoría y B-01s; (c) usar el modelo de la conversación — no cabe el contexto que se quiere resumir; (d) usar solo el prompt de Memento — está orientado a memoria curada, no a continuidad operativa; (e) un único motor sin fallback — un fallo local bloquea el turno.
**Rationale / Evidence**: suite **3299 passed**, 13 skipped, 3 xfailed; `ruff` y `mypy` limpios en los módulos tocados. Tests nuevos: schema v6, roundtrip start/complete/abort, idempotencia, `protect_last_n`, `compact_parent`, pareja tool-call, contrato `CompactionStore`, prompts y los tres adaptadores + fallback.
**Consequences**: B-02 ya tiene su sustrato canónico y su motor intercambiable. Deuda: cablear umbrales en `MiniSession`/`run_local_minion`/Telegram, `reset(handoff)`/`compact_parent` en switch, y decidir `B02-TOKENS`/`B02-WORKER`. ARCH-001 sigue siendo el gate del harness propio. Inspirado en **Pi Durable** (Earendil Works / Mario Zechner, MIT): se copian políticas, no código.

---

## [AD-072] B-01s — estado de turno y write-ahead en el espejo del alma
**Date**: 2026-10-24
**Status**: ACCEPTED & IMPLEMENTED. Completa B-01j para los caminos RedPill; B-01h (hooks externos) sigue pendiente.
**Context**: B-01j persistía la intención en el checkpoint del Job Manager, pero el espejo del alma seguía escribiéndose post-hoc. Un corte en `MiniSession`/`run_local_minion` podía dejar el prompt sin rastro y el replay podía inyectar un turno a medias. Hacía falta el estado de turno en `session_mirror`, la API de ciclo de vida y una superficie de inspección/resume.
**Decision**:
1. **Schema v5** aditivo: `session_mirror` gana `status` (`pending|completed|aborted`), `request_id` y `status_reason`; índices por `(continuity, request_id)` y `(continuity, status)`. Filas viejas quedan `completed`.
2. **Ciclo de vida**: `begin_turn` escribe el user `pending` antes del modelo; `complete_turn` cierra el grupo; `abort_turn` marca el grupo y opcionalmente guarda respuesta parcial. La idempotencia sigue en `source_ref`; `request_id` agrupa user/assistant/tool.
3. **Replay seguro**: `read_turns` devuelve solo `completed` por defecto; `pending`/`aborted` no entran al modelo y se consultan con `pending_turns`/`statuses`.
4. **Integración**: `MiniSession.run` escribe user pending antes del provider y completa/aborta el grupo; `run_local_minion` hace lo mismo y captura assistant/tool con el mismo `request_id`.
5. **CLI**: `red-pill session pending` (lista/expira TTL/JSON) y `red-pill session resume REQUEST_ID` (muestra el prompt; no invoca al modelo).
6. **TTL**: `SESSION_PENDING_TTL_MIN` (30 min); el janitor marca `aborted` con `reason=ttl` y métricas `session_pending_expired`.
**Alternatives**: (a) tabla aparte — segunda fuente de verdad; (b) `read_turns` con todo por defecto — replay contaminado; (c) escribir el user después del modelo — el corte seguiría perdiendo el prompt; (d) CLI que reenvíe solo — el arnés debe decidir.
**Rationale / Evidence**: suite **3282 passed**, 13 skipped, 3 xfailed; `ruff`/`mypy` limpios. Tests nuevos: begin idempotente, completed/aborted, parcial, TTL, schema v5, MiniSession success/error y CLI pending/resume; los tests de `local_minion`/espejo siguen verdes.
**Consequences**: el alma ya puede ver y reanudar un prompt pendiente sin inyectarlo como verdad. Deuda: B-01h (hooks opencode/claude/pi), reapertura explícita de un `aborted` y política de respuesta parcial/efectos cloud (B-04). ARCH-001 sigue siendo el gate del harness propio.

---

## [AD-071] Workflow seed por perfil — `solo`/`canonical` se materializa al sembrar
**Date**: 2026-10-24
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: El modelo de ramas tenía dos perfiles (`solo` single-maintainer, `canonical` múltiples) seleccionados por `GIT_WORKFLOW`, pero la siembra estaba a medias: `bunker_update`/installer copiaban `seeds/rules/git_workflow.md` **entero** (ambos perfiles) y el agente elegía en runtime. El comentario decía “for the active profile” pero el código no lo hacía. Además, el `pre-push` invitaba a “push your work branch”, contradiciendo el remoto limpio de `solo`.
**Decision**:
1. `seeds/rules/git_workflow.md` es una **plantilla** con invariantes comunes + bloques `profile:solo` y `profile:canonical`.
2. `red_pill/core/git_workflow.py` renderiza **solo** el perfil activo (sin bloque inactivo, sin marcadores, `{{profile}}` sustituido).
3. `bunker_update` lee `GIT_WORKFLOW` de la config y escribe el render en `~/.agent/rules/git_workflow.md`; `scripts/install_neo.sh` hace lo mismo con el helper `scripts/render_git_workflow.py`. El scaffold usa su copia standalone.
4. `pre-push` en `solo` rechaza `refs/heads/feat/*`; solo `next` y hotfix PR branches van a origin. En `canonical` se permite la rama feature para el PR.
5. Docs (`WORKFLOWS`, `CONVENTIONS`, `CONTRIBUTING`, `.env.example`) explican que el `.env` selecciona y la siembra materializa **un único** perfil.
**Alternatives**: (a) mantener ambos perfiles en el fichero desplegado — el agente seguía eligiendo; (b) dos seeds duplicados — drift; (c) auto-detectar single/multi — frágil; (d) no tocar el `pre-push` — seguía invitando a la rama remota.
**Rationale / Evidence**: tests de render (solo/canonical, sin marcadores, perfil inválido), seed/scaffold con bloques, `pre-push` con guard solo; suite pendiente de cierre. El render es determinista y falla limpio si falta un bloque.
**Consequences**: cambiar `GIT_WORKFLOW` exige re-seed; el fichero del agente ya no contiene ambos perfiles. La rama de evidencia del worktree sigue viva hasta el release PR (workflow); el remoto en `solo` queda `main` + `next` (+ hotfix PR puntual).

---

## [AD-070] B-01j — write-ahead universal en el Job Manager
**Date**: 2026-10-24
**Status**: ACCEPTED & IMPLEMENTED. Primer slice de B-01 (D-02); B-01s/B-01h siguen pendientes.
**Context**: Un corte de proveedor o de conexión podía perder el prompt y no dejar constancia de que el turno quedó sin respuesta. La revisión de Pi Durable (D-01 no migración; D-02 B-01; D-03 B-02) marcó B-01 como el slice más rentable. El diseño inicial se había centrado en Forge/Loom; el Operador pidió que la práctica cubriera **cualquier tarea agéntica**, incluidos los bridges cloud de `AgenticJobDriver` (`agy/claude/opencode/pi`) y las cascadas.
**Decision**:
1. **Hook de runner**: `ResumableJobDriver.begin_step()` se llama **antes** de `step()` y el runner persiste el checkpoint; `abort_step()` se llama en timeout/error/kill antes de marcar el fracaso. Default no-op para drivers que no lo necesitan.
2. **Checkpoint como intención**: `AgenticJobDriver` guarda `pending_turn` con `request_id=job:attempt`, backend, modelo, hash/preview del prompt, `started_at` y `resume_count`. No hace falta una tabla nueva ni inspeccionar el arnés.
3. **Cualquier bridge**: el hook vive en el driver, no en un proveedor; cubre cloud, local, local-mini, local-tools y `CascadeBridge`. La durabilidad nativa de pi/opencode/claude/agy es opaca y **no se asume**.
4. **Idempotencia mínima**: si el checkpoint ya tiene el turno `completed` con el mismo `request_id`, `step()` devuelve el resultado guardado sin volver a llamar al bridge. Un reintento `pending` conserva `started_at` y suma `resume_count`.
5. **Abort explícito**: timeout/error/kill deja `pending_turn.status=aborted` con `reason`; nunca queda un pending silencioso en el camino del runner.
6. **Sin exactly-once cloud**: B-01j asegura intención persistida, no que un efecto externo no se haya ejecutado. La política `replay: safe|never` (B-04) y la idempotency de `job_submit` (B-08) siguen pendientes.
**Alternatives**: (a) implementarlo por bridge (cada arnés) — duplicación y huecos; (b) tabla `job_turns` aparte — segunda fuente de verdad; (c) esperar a B-03/B-04 — el corte seguiría perdiendo la intención; (d) depender del checkpoint nativo de cada arnés — no garantizable.
**Rationale / Evidence**: suite **3272 passed**, 13 skipped, 3 xfailed; `ruff check src/ tests/ scripts/` y `mypy src/red_pill/` limpios. Tests nuevos en `tests/test_b01_write_ahead.py` para todos los backends, `completed` sin re-invocación, abort y resume; `test_job_pausing_state`/`test_job_manager` siguen verdes.
**Consequences**: el coordinador ya puede ver un `pending_turn` antes de invocar cualquier modelo y sobrevivir a un corte con la intención persistida. Deuda: B-01s (espejo `status`/`request_id` y resume por alma), B-01h (hooks externos), política `unknown`/replay (B-04) y compactación (B-02). No se construye harness propio hasta ARCH-001.

---

## [AD-069] Mini arnés — hardening zero-trust y corrección de la superficie v0
**Date**: 2026-10-24
**Status**: ACCEPTED & IMPLEMENTED. Corrige los hallazgos de la revisión adversarial de AD-068.
**Context**: La revisión zero-trust de cuatro lentes (plan/security/correctness/env) sobre el mini RFC v0 dio **3 BLOCKER + 1 CLEARED**. El happy path Forge→Loom funcionaba, pero la superficie era más amplia y menos contenida que lo declarado: `RuntimeDirectory` compartido, workspace/DB/socket/URL controlados por payload, continuidad cross-soul, `run_tests` en el revisor "read-only", timeout ignorado, `run_ref` no determinista, replay con parejas huérfanas, leg activo no atómico, linaje perdido y docs de aceptación desalineadas.
**Decision**:
1. **Aislamiento systemd**: `redpill-forge.service` usa `RuntimeDirectory=red-pill/forge` (nunca el directorio compartido con Laya/SIP), `UMask=0077` y socket `%t/red-pill/forge/forge.sock`; Loom añade `IPAddressDeny=any` + `IPAddressAllow=localhost`; los lanzadores transitorios aplican `PrivateNetwork`/`RestrictAddressFamilies`/`IPAddress*`/`UMask` y crean directorios 0700.
2. **Frontera de confianza**: `mini/trust.py` valida workspace (roots locales), `db_path`, socket y `flm_url` (solo loopback). `job_submit` local-mini descarta overrides de transporte, ata `continuity_id`/`mission_id` a la sesión llamante y valida el workspace; la cola directa (tests/E2E) valida en el driver. Un perfil/workspace inválido es fallo permanente, no `JobDeferred`.
3. **Loom read-only real**: `READONLY_TOOL_SCHEMAS` solo expone `list_files`/`read_file`; se retira `run_tests` del revisor. Forge conserva `run_tests`, pero con env whitelist, `PYTHONDONTWRITEBYTECODE`, timeout y salida redactada con `scrub_secrets` antes de espejar.
4. **Correctness**: el timeout se propaga hasta `provider.chat`; `run_ref` estable (`job_id:attempt`) deduplica reintentos; el replay usa ventana pair-safe + presupuesto de 12k chars (12/20 turnos); `activate_leg` cierra otros legs y hace upsert en un `BEGIN IMMEDIATE`; `lineage_id` se conserva; el CLI devuelve exit code no-cero en fallo.
5. **Aceptación y docs**: `run_smoke` incluye `metrics` (fases, turnos, tool turns), exige `nonce_in_forge_text` y el E2E exige RUN_ID de Forge + evidencia en el espejo + un leg activo; el E2E borra `test_calc.py` antes de Loom (prueba de historial, no de fichero) y verifica `forge.sock` + `127.0.0.1:52625` sin `0.0.0.0`. La guarda de tests incluye 52625 y el auto-registro NPU no sondea FLM en tests. `session.db` pasa a 0600 al conectar. RFC §8 se alinea con lo real (forge.sock, loopback, sin run_tests en Loom, presupuestos, métricas manuales); AD-068 deja de decir "RFC entero".
**Alternatives**: (a) dejar el v0 como estaba y solo documentar — los P0 eran explotables con `job_submit`; (b) sandbox completo de `run_tests` — más infra; se opta por retirarlo del revisor y endurecer el ejecutor; (c) broker/aislamiento OS — sigue diferido a D26/rogue local; (d) aceptar continuidad del payload — permitía poisoning cross-soul.
**Rationale / Evidence**: suite **3264 passed**, 13 skipped, 3 xfailed; `ruff check src/ tests/ scripts/` y `mypy src/red_pill/` limpios. Tests nuevos de trust (workspace fuera de roots, symlink, URL loopback, DB/socket, payload cross-soul, env scrub), timeout, `run_ref`, linaje/leg atómico, replay pair-safe, unit files y CLI exit. E2E real repetido tras el hardening: `processed=2`, ambos `COMPLETED`, `tests_ok`, `forge_cites_run_id`, `loom_saw_forge`, `loom_loopback_only`, `forge_socket_ok`, `one_active_leg=true` (`loom-tools`), socket 0700, sin unidades/procesos residuales; Loom citó el RUN_ID con `test_calc.py` borrado.
**Consequences**: el mini v0 queda usable sin overrides de transporte desde agentes y con Loom sin ejecución de código. Deuda: Loom ya no ejecuta tests (los ejecuta Forge); la cola directa sigue siendo de confianza; FLM sigue en loopback (netns+UDS fase 2); 35B/9B diferidos; el broker/aislamiento OS se reabre en D26.

---

## [AD-068] Mini arnés v0 completo — CLI, systemd, Loom read-only y E2E de jobs
**Date**: 2026-10-24
**Status**: ACCEPTED & IMPLEMENTED. Cierra la superficie operativa de AD-065/066/067; no cambia el contrato del mini arnés. **Hardening posterior: AD-069.**
**Context**: AD-067 dejó `local_minion` multiturno y `local-mini` listo para jobs, pero faltaba la superficie para usarlo: `red-pill mini`, unidades persistentes, una variante de Loom con tools de solo lectura y un E2E que atravesara el Job Manager real (no el smoke in-process). El Operador pidió cerrar la superficie §8 del RFC (no el RFC global), no solo el core.
**Decision**:
1. **CLI `red-pill mini`**: parser con `--profile`, `--continuity`, `--mission`, `--workspace`, `--gpu-socket`, `--flm-url`, `--db-path`, `--operator` y `--once`; `handle_mini` construye `MiniLocalBridge` y `run_mini_cli` ofrece one-shot o REPL (exit/quit). El loop es inyectable en tests; no duplica el bucle de `MiniSession`.
2. **Unidades persistentes**: `systemd/redpill-forge.service` (UDS, `PrivateNetwork=yes`, `RestrictAddressFamilies=AF_UNIX`, `RuntimeDirectory=red-pill` (sustituido por `red-pill/forge` en AD-069), `MemoryMax=7G`) y `systemd/redpill-loom.service` (FLM loopback, `MemoryMax=10G`), ambas con `MemorySwapMax=0`. `scripts/install_mini_services.sh` las instala; no las habilita salvo `--enable` (decisión del Operador).
3. **Loom read-only**: `READONLY_TOOL_SCHEMAS` (list/read; `run_tests` retirado en AD-069), `WorkspaceTools(read_only=True)` que oculta write/edit y los rechaza si se invocan, perfil `loom-tools` con prompt de revisor. `MiniLocalBridge` ofrece `workspace` y `workspace_ro`; el perfil `loom` sin tools sigue existiendo para revisión pura.
4. **`job_submit`**: `agentic_job` con `backend: local-mini` + `profile` ya no exige `model`; el perfil resuelve el provider. El guard sigue exigiendo modelo para los demás backends.
5. **E2E real de jobs**: `scripts/local/mini_services.py` factoriza el arranque/parada con cgroups; `scripts/local/mini_job_e2e.py` enciende Forge/Loom, crea el fixture, encola dos `agentic_job` con la misma `continuity_id` (Forge ejecuta; Loom read-only revisa), llama a `process_driver_jobs` y valida estado/checkpoint/tests/RUN_ID/leg activo. Cola y `session.db` temporales.
6. **Un alma, un cuerpo activo a través de procesos**: el E2E destapó dos legs activos (el bridge de cada job abre su propio leg). `MiniSession.switch_to` ahora cierra los legs activos anteriores de la misma `continuity_id` al abrir el nuevo, no solo el que conoce en memoria; test de regresión entre dos `MiniSession`.
**Alternatives**: (a) dejar el CLI fuera del RFC — no se podía usar sin escribir Python; (b) unidades habilitadas por el installer — arrancar modelos de 9B/8B al login sin decisión explícita; (c) Loom con el toolbox completo y prompt “no escribas” — una alucinación podía editar; (d) E2E reutilizando `run_smoke` in-process — no probaba `job_submit`/driver/checkpoint; (e) cerrar el leg anterior solo si es el mismo proceso — dejaba dos activos tras migrar entre jobs.
**Rationale / Evidence**: suite **3252 passed**, 13 skipped, 3 xfailed; `ruff check src/ tests/ scripts/` y `mypy src/red_pill/` limpios. E2E real (Forge Qwen3.5-9B GPU + Loom `qwen3:8b` FLM, cgroups): `processed=2`, ambos jobs `COMPLETED`, `tests_ok=true`, `loom_cites_run_id=true`, `one_active_leg=true`, `active_body=loom-tools`; Forge citó el RUN_ID y el diff, Loom verificó con read-only tools y `run_tests`. Sin unidades ni procesos residuales; `52625` libre al terminar. Tests nuevos: CLI (one-shot/REPL/args), submit local-mini, unidades/instalador, toolbox read-only/perfil y cierre de legs entre instancias.
**Consequences**: el mini arnés v0 queda usable por CLI, systemd o Job Manager, con Loom capaz de verificar sin poder editar. Deuda: (1) FLM sigue en loopback 52625; netns+UDS es hardening fase 2; (2) 35B/9B diferidos por RAM; (3) no hay “coma”/KV persistente entre procesos; (4) `run_tests` en read-only puede escribir cachés del runner (no edita fuentes); (5) el installer no habilita las unidades; (6) el CLI usa la `session.db` viva por defecto; (7) Laya on-demand sigue parked.

---

## [AD-067] `local_minion` multiturno — historial del espejo, sin duplicar turnos
**Date**: 2026-10-23
**Status**: ACCEPTED & IMPLEMENTED. Extiende AD-066; reutiliza el espejo de AD-060/AD-061.
**Context**: AD-066 dio multiturno a `MiniLocalBridge` (Forge/Loom), pero el `run_local_minion` clásico —el que usa `local-tools` y las tools MCP— seguía arrancando con `system + task` y sin historial. El Operador quiere una tarea simple con posibilidad de multiturno también en esa vía, sin duplicar el loop ni el espejo.
**Decision**:
1. **Identidad y historial en `run_local_minion`**: resuelve `(originator, continuity_id, mission_id)` por parámetros → env del job → registro. Si hay `continuity_id`, carga los últimos `history_turns` (40 por defecto) del `SessionMirror` con `replay_messages` y arranca con `system + historial + task`. Sin identidad, comportamiento legacy exacto.
2. **Captura sin duplicar**: se guarda `initial_len` antes de añadir la tarea y solo se apendan `messages[initial_len:]` al espejo. El historial replayed no se vuelve a escribir con nuevos `source_ref`.
3. **`LocalToolBridge`**: acepta `continuity_id`/`mission_id`/`originator`/`history_turns`, los pasa a `run_local_minion`, expone `continuity_id` y declara `conversation_resume=True` (la continuidad es el espejo, no un id nativo). `create_bridge("local-tools")` propaga esos kwargs; `AgenticJobDriver` los pasa y reutiliza `continuity_id` del checkpoint también para `local-tools`.
4. **Sin unificar loops**: el parser nativo/MCP tools y la conducta del `local_minion` se quedan; el historial es la pieza compartida. Para Forge/Loom sigue `MiniLocalBridge`.
**Alternatives**: (a) duplicar el loop de `MiniSession` en `local_minion` — dos bucles divergentes; (b) inyectar historial completo como mensajes y capturar todo — duplicaría turnos con nuevos `source_ref`; (c) no tocar `local_minion` y exigir `MiniLocalBridge` — no cubre tools MCP/native; (d) cargar historial siempre sin identidad — inventaría alma.
**Rationale / Evidence**: suite **3242 passed**, 13 skipped, 3 xfailed; `ruff`/`mypy` limpios. Tests: historial reproducido y captura sin duplicados (4 turnos, no 6), identidad por env, `LocalToolBridge` pasa continuidad, y `AgenticJobDriver` crea `local-tools` con `continuity_id`. No se toca la BD viva en tests (XDG temporal).
**Consequences**: `local-tools` ya puede continuar una tarea entre runs con el mismo `continuity_id`, y los jobs pueden pasar continuidad. Deuda: (1) historiales con `role=tool` dependen de que el chat-format del modelo los acepte; (2) `local-tools` no cambia de cuerpo (para Forge/Loom, `local-mini`); (3) CLI `red-pill mini` y E2E `job_submit` siguen pendientes.

---

## [AD-066] Mini arnés composable — contratos, perfiles y `local-mini` en jobs
**Date**: 2026-10-23
**Status**: ACCEPTED & IMPLEMENTED. Extiende AD-065 (composición, no un segundo loop).
**Context**: AD-065 dejó Forge/Loom, prompts y modelos dentro del smoke. El Operador pidió DRY: combinar piezas según el uso (job_manager, swarm, local_minion) sin duplicar código. La disección natural es contratos + perfiles + adaptadores; el smoke debe ser una composición, no el core.
**Decision**:
1. **Contratos** (`mini/contracts.py`): `ChatProvider` (chat OpenAI), `Toolbox` (`schemas` + `execute`) y `AgentProfile` (key, name, role, provider, toolbox, system prompt, max_steps, history, temperature, max_tokens). `AgentProfile.render_system` sustituye `{name}`, `{role}`, `{operator}`, `{session_short}`.
2. **Perfiles como dato** (`mini/profiles.py`): Forge (executor, workspace, tools) y Loom (reviewer, sin tools) dejan de estar hardcodeados en el smoke. Un job/minion puede definir otro perfil sin tocar el loop.
3. **`MiniSession` composable**: acepta `profiles` y `toolboxes` opcionales; `run_profile(name, task)` resuelve provider, toolbox, rol, prompt y política. `MiniConfig.operator`; el título del leg usa el nombre del perfil. Los tests viejos siguen usando `run(...)` con prompts/tools explícitos (compatibilidad).
4. **`MiniLocalBridge`** (`mini/bridge.py`): adaptador `AgentBridge` sobre `MiniSession`. `prompt`/`continue_conversation` usan el espejo (misma `continuity_id`) y el perfil; `conversation_resume=True`; `health_check` consulta el provider del perfil. Registrado como **`local-mini`** en `create_bridge`.
5. **Job manager**: `AgenticJobDriver` acepta `backend: local-mini` con `profile`, `continuity_id`, `mission_id`, `workspace`/`cwd`, `db_path`, `gpu_socket`, `flm_url`, `operator`; si falta `continuity_id`, lo toma del checkpoint; guarda el `continuity_id` en el checkpoint. Preflight usa `health_check` del bridge (deferral si el modelo no está).
6. **Composición, no unificación**: el loop del `local_minion` clásico (MCP tools, parser nativo, conduct) se queda; `MiniLocalBridge` es la vía nueva para trabajos simples con multiturno. No se mete un loop con flags para todos los formatos.
**Alternatives**: (a) dejar prompts/modelos en el smoke — no reutilizable; (b) un solo loop para workspace + MCP + texto nativo — god-object y riesgo; (c) duplicar un bridge por uso — viola DRY; (d) hacer que `run_local_minion` cargue historial ya — válido como siguiente slice, pero no bloquea jobs; el bridge ya reutiliza el sustrato.
**Rationale / Evidence**: suite **3238 passed**, 13 skipped, 3 xfailed; `ruff`/`mypy` limpios. Smoke real tras el refactor: `ok=true`, 25 turnos, 10 tool turns, 1 leg activo, 0 plomería; 19,1 s / 107,6 s / 9,7 s. Tests nuevos: perfiles/render, `run_profile` provider/toolbox, `MiniLocalBridge` (tools, historial, health, factory) y checkpoint de `AgenticJobDriver` con `continuity_id`.
**Consequences**: el mismo espejo/perfil/bridge sirve para smoke, `job_submit` y minions; `local-mini` es la vía multiturno simple. Deuda: (1) `run_local_minion` aún no carga historial (adaptador pendiente); (2) el CLI `red-pill mini` no está cableado; (3) el E2E real de `job_submit` con Forge/Loom y systemd queda por probar; (4) el 35B/9B siguen diferidos por RAM.

---

## [AD-065] Mini arnés local Forge/Loom — primera prueba real (GPU + NPU por sockets)
**Date**: 2026-10-23
**Status**: ACCEPTED & IMPLEMENTED. Implementa RFC_SESION_PORTABLE_MODEL_SWITCH §8.
**Context**: el RFC §8 quedó ratificado (Forge GPU, Loom NPU, UDS, sin handshake, prompts en inglés). El primer intento con Loom 35B (Qwen3.6-35B-A3B, 22,1 GB de footprint) provocó OOM y reinicio del sistema: no cabe con el IDE/OS en 29 GB. Se midieron alternativas FLM: Qwen3.5-9B usa 11,8 GB, Qwen3-8B usa 7,3 GB (pico 7,6 GB). Forge con Granite-4.1-8B entraba en bucle y rompía la indentación; Qwen3.5-9B Q4 (GPU) resolvió la tarea.
**Decision**:
1. **Paquete `src/red_pill/mini/`**: `providers.py` (OpenAI chat por UDS y HTTP localhost), `tools.py` (`list_files`, `read_file`, `write_file`, `edit_file`, `run_tests`; jaula de workspace, caps y timeout), `session.py` (`MiniSession`: system prompt mínimo, replay del espejo, tool loop, migración de leg), `smoke.py` (fixture + 3 fases).
2. **Modelos v0**: **Forge = Qwen3.5-9B Q4_K_M en GPU** (ctx 4096, `MemoryMax=7G`); **Loom = Qwen3-8B-NPU2 en FLM** (`qwen3:8b`, ctx 4096, `MemoryMax=10G`, pico medido 7,6 GB). Qwen3.5-9B-NPU (11,8 GB) y Qwen3.6-35B-A3B (22,1 GB) quedan **diferidos** por RAM; el 35B no se usa con el IDE abierto.
3. **Sin handshake/Búnker/RAG**: identidad operativa mínima (Forge/Loom, rol, operador, `SESSION_SHORT`), prompts en inglés técnico, reviewer sin tools. La continuidad la da el historial del espejo.
4. **Cero puertos para GPU** (`llama-server --host gpu.sock`); **FLM en `127.0.0.1:52625`** (v0 aceptado; netns+UDS es hardening fase 2). Todo corre en unidades transitorias `systemd --user` con `MemoryMax` y `MemorySwapMax=0`: si un modelo se pasa, muere el proceso, no el sistema.
5. **Migración**: `MiniSession.switch_to` cierra el leg anterior y abre el nuevo con la misma `continuity_id`; un solo leg activo. Cada turno se apenda al espejo con `tool_call_id` y `run_ref`; no se guardan parejas huérfanas.
6. **Smoke real** (fixture de `median` con RUN_ID): Forge lee, ejecuta, corrige y reporta; Loom revisa sin tools y cita RUN_ID/aserción; Forge añade el test del caso límite. Resultado: `ok=true`, 25 turnos, 10 tool turns, 0 plomería, 1 leg activo; fases 20,8 s / 84,4 s / 9,7 s.
**Alternatives**: (a) Loom 35B — OOM/reinicio; (b) Loom 9B — 11,8 GB, margen insuficiente; (c) Forge Granite 4.1 — bucle e indentación mixta; (d) Loom API externa — válido pero no prueba NPU local; (e) mismo 8B para ambos cuerpos — válido pero no heterogéneo. Se elige Qwen3.5-9B GPU + Qwen3-8B FLM.
**Rationale / Evidence**: suite **3229 passed**, 13 skipped, 3 xfailed; `ruff check src/ tests/ scripts/` y `mypy src/red_pill/` limpios. Smoke con cgroups; `/tmp/red-pill-mini` (sin BD viva); reporte con `nonce_in_tool_history`, `nonce_in_forge_text`, `nonce_in_loom_text`, `loom_no_tool_calls`, `tests_pass_after_fix`, `tests_pass_after_apply`, `new_test_added`, `one_active_leg`, `plumbing_rows=0`.
**Consequences**: existe un mini arnés real, local y acotado que usa el sustrato de sesión. Deuda: (1) 35B/9B diferidos por RAM; (2) FLM sigue en puerto loopback hasta el hardening netns+UDS; (3) no hay “coma”/KV persistente entre procesos; (4) las unidades `systemd` son transitorias, no plantillas permanentes; (5) Loom 8B tarda ~90 s por el thinking; se puede ajustar prompt/thinking; (6) el `run_tests` depende de pytest en el Python que ejecuta el arnés.

---

## [AD-064] Pi como fuente canónica del switch (UUID + tools nativas)
**Date**: 2026-10-23
**Status**: ACCEPTED & IMPLEMENTED. Habilita el smoke real opencode↔pi.
**Context**: al preparar el switch real opencode↔pi aparecieron dos defectos: (1) `PiSourcePlugin` indexaba por ruta relativa (`--cwd--/<timestamp>_<uuid>.jsonl`) mientras el bridge y el registro usan el **UUID del header**, así que `sync_originator(pi:<uuid>)` respondía «Session not found» (los 2 errores del backfill); (2) `load()` compacta `toolResult` como texto de assistant, perdiendo la pareja `toolCall`/`toolResult` que el replay necesita.
**Decision**:
1. `_index_sessions` indexa **también** por el UUID (sufijo tras el último `_`); `discover` deduplica por fichero y conserva la ruta relativa como clave de Memento (sin migrar puntos ya archivados). `load`/`workspace_of` aceptan ambos.
2. `load_canonical` propio de Pi: conserva `toolCall` (id/nombre/argumentos) como `assistant.tool_calls` y `toolResult` como `role=tool` con `tool_call_id`; el `thinking` se descarta. `load()` sigue compactando para Memento (sin cambios).
**Alternatives**: (a) cambiar las claves de Memento a UUID — rompe continuidad de puntos existentes; (b) seguir usando solo texto — el replay cruza llamadas sin resultado y pierde fidelidad; (c) parsear pi en el switch en vez de en el source — duplica lógica.
**Rationale / Evidence**: smoke real (2026-10-23):
- **opencode→opencode**: A leyó un nonce, se cerró A y se borró el fichero; B (misma alma) respondió el nonce sin tools y con **1 leg activo**.
- **opencode→pi**: el payload filtrado (740 chars, sin `<bunker_context>`) se rehidrató en Pi (`openrouter/xiaomi/mimo-v2.6-flash`); respondió el nonce y **0 tool events**.
- **pi→opencode**: Pi leyó otro nonce (tool nativa), se cerró; el espejo guardó **1 tool row** con el resultado; OpenCode (sesión nueva, mismo `continuity_id`) respondió el nonce **sin tools** y con **1 leg activo**. Payload 745 chars, sin Búnker.
- `pytest tests/test_chronicle_sources.py`: alias UUID + `load_canonical` verde.
**Consequences**: Pi es fuente de primera clase para el switch sin tocar las claves de Memento. Deuda: `antigravity` sigue en texto. El proveedor usado por Pi es configuración del arnés, no del código: el smoke inicial usó OpenRouter por una key caducada; **verificado después con `opencode-go`** (misma prueba: payload 740 chars, nonce correcto, 0 tools) tras renovar la autenticación del operador. Las sesiones de prueba quedan en `~/.pi/agent/sessions` y `opencode.db`.

---

## [AD-063] Replay limpio: la plomería de identidad no se reencarna
**Date**: 2026-10-23
**Status**: ACCEPTED & IMPLEMENTED. Complementa AD-060/AD-062.
**Context**: el primer smoke real opencode→opencode (dos sesiones, misma alma, migración) demostró que el espejo captura los tool calls del `sovereign_handshake` y sus resultados (`<bunker_context>`). Al rehidratar, ese snapshot de identidad/telemetría del cuerpo viejo viajaba al nuevo: ruido, contexto rancio y duplicación de la inyección (el cuerpo nuevo hará su propio handshake). Además infla el replay y el espejo.
**Decision**: filtro **solo en replay** (`render_history` y `replay_messages`): se eliminan las parejas call/resultado de herramientas de plomería (`sovereign_handshake`, `interceptor_rp`, `refresh_session_context`). El espejo las conserva para auditoría/Memento; no se reinyectan al reencarnar. El filtro empareja por `tool_call_id`, así que no deja resultados huérfanos ni rompe la secuencia OpenAI.
**Alternatives**: (a) filtrar en la ingesta — ahorra espacio pero pierde auditoría y obliga a migrar; (b) stub de las salidas — conserva la llamada pero sigue metiendo contexto rancio; (c) ignorarlo — el smoke demostró que el payload arrastraba el Búnker del cuerpo anterior.
**Rationale / Evidence**: smoke real (2026-10-23, opencode A → opencode B, migración con A cerrado): A leyó un nonce con `read` (2 tool results en el espejo); se borró el fichero; B respondió el nonce **sin tool calls** y con un solo leg activo (A `expired`). El payload sin filtrar medía 3.330 chars e incluía `<bunker_context>`; con filtro, **746 chars**, sin plomería y con el nonce intacto. Una segunda sesión (D) respondió el nonce desde el payload filtrado. Suite `pytest tests/test_session_switch.py` verde; regresión `test_replay_filters_identity_plumbing`.
**Consequences**: el replay queda limpio y más barato; el espejo mantiene la auditoría. Deuda: si se quiere ahorrar espacio, excluir la plomería en la ingesta (no urgente: 1 MB de 35 MB). Las sesiones de smoke (`ses_e96d...`) quedan en `opencode.db` como sesiones de prueba.

---

## [AD-062] Espejo con presupuesto duro (100 MB) y degradación observable
**Date**: 2026-10-23
**Status**: ACCEPTED & IMPLEMENTED. Endurece AD-060/AD-061; no cambia el contrato del espejo.
**Context**: el backfill dejó 42 MB / 19.557 turnos en 45 días (~1 MB/día, picos de 4,6 MB/día). El 89 % del payload son **resultados de tools** (18 MB) y argumentos de tool-calls (8,3 MB); el texto de conversación son solo 2 MB. La política anterior (30 días, solo almas muertas) no acotaba el crecimiento de almas activas y, además, el TTL de inactividad nunca se materializaba (`ttl_state` solo cambiaba con `unregister_session`). El Operador fija un presupuesto de **100 MB** para esta pieza, monitorizado, y la intención de un **agente local acotado** (8 GB VRAM/NPU/iGPU) que use el espejo como memoria externa, no como prompt de despertar.
**Decision**:
1. **Techo duro configurable** `SESSION_MIRROR_MAX_BYTES=104857600` (100 MB, db+wal). Alertas al `SESSION_MIRROR_WARN_PCT=80` y emergencia al `SESSION_MIRROR_EMERGENCY_PCT=95`. Señales: `session_mirror_stats` (estado) y `session_mirror_budget` (dolor al cruzar umbral).
2. **Stubbing de resultados de tools** (`SESSION_MIRROR_TOOL_RETENTION_DAYS=7`, `SESSION_MIRROR_KEEP_TOOL_RESULTS=200`): se sustituye el contenido por `[output purgado: N chars]` solo si el turno es viejo **y** queda fuera de los últimos 200 del alma. Se conservan `tool_calls` y `tool_call_id`: la pareja call/resultado sigue siendo válida para replay; se pierde el volcado, no la narrativa.
3. **Tope por turno** (`SESSION_MIRROR_MAX_TURN_BYTES=262144`): contenido recortado con marcador; `tool_calls` gigantes se compactan a id/nombre + `[truncado N chars]` manteniendo JSON válido. Una fila no puede romper el presupuesto.
4. **Degradación de emergencia** (`enforce_budget`), en orden: stubbing → purga de almas muertas → recorte de los turnos más viejos de almas activas conservando `SESSION_MIRROR_MIN_TURNS_PER_SOUL=200`. Nunca se baja de ese mínimo; si aun así no cabe, se reporta `over_budget` y se emite dolor (no se destruye contexto reciente para cuadrar).
5. **TTL de inactividad materializado** (`MULTISESSION_IDLE_TTL_MIN=30`): el Janitor marca `expired` los legs sin latido; el handshake reactiva el leg si vuelve (upsert), y D14 lo borra 24 h después. Esto hace que la retención de almas muertas sea real.
6. **El espejo sigue siendo pull-only**: no se inyecta en el handshake (test de regresión); el replay explícito tiene tope `SESSION_MIRROR_REPLAY_MAX_CHARS=60000` (~15k tokens). El agente local acotado lo usa como memoria externa, no como wake-up.
**Alternatives**: (a) presupuesto 1 GB — descartado: 10× el espacio para el mismo valor y más riesgo de arrastrar datos muertos; (b) compresión zlib — 2–3× de ahorro, pero complejidad y migración; se puede añadir después si el stubbing no basta; (c) ventana deslizante de 7 días para todo — perdería narrativa antigua; (d) no espejo / usar solo sesiones nativas — rompe el switch y el histórico unificado; (e) borrar sin stubbing — rompe parejas y replay.
**Rationale / Evidence**: suite **3214 passed**, 13 skipped, 3 xfailed; `ruff`/`mypy` limpios. Tests de cap por turno (JSON válido), stubbing (reciente intacto, últimos N, idempotente), presupuesto de emergencia (muertos fuera, activos ≥ mínimo), métricas/señales y TTL de inactividad con reactivación. **Medición viva (2026-10-23):** 42,0 MB (41,4 % del presupuesto) → **35,0 MB (33,4 %)** tras stubear 4.031 resultados (6,68 M chars); sin emergencia ni recorte de turnos. Backup previo: `session.db.bak-20261023-pre-ad062`. El resto del peso son outputs de los últimos 7 días; se stubearán al envejecer.
**Consequences**: el espejo queda acotado y observable; con el stubbing de 7 días el peso esperado es ~20–30 MB según actividad (medido: 35 MB justo tras el backfill; baja al envejecer los outputs), siempre por debajo del techo de 100 MB. Deuda declarada: (1) el texto `content` y los `tool_calls` no se comprimen (posible siguiente ahorro); (2) si el espejo se convierte en fuente de Memento hace falta frontera `work/social` y backup como infraestructura crítica; (3) la compactación semántica (Fase 3) sigue siendo necesaria para sesiones muy largas; (4) el runner local multiturno (`continue_local_minion`/perfil de agente acotado) no se construye aquí.

---

## [AD-061] Alma y Coro — retención observable, divergencia y rol transparente
**Date**: 2026-10-23
**Status**: ACCEPTED & IMPLEMENTED. Cierra los flecos de Fase 2/Fase 1 acordados con el Operador.
**Context**: AD-060 dejó el espejo sin política de retención y el arnés RedPill sin captura; `fetch_divergent_turns` e hidratación por rol seguían pendientes. El Operador fijó dos criterios: (a) TTLs conservadores + monitorización medible (no ajustar a ciegas), y (b) identidad transparente para el agente (rol/misión/campaña no se declaran desde el modelo).
**Decision**:
1. **Retención conservadora y observable del espejo.** `SESSION_MIRROR_RETENTION_DAYS=30`, pero solo se purgan almas **sin ningún leg activo**; un alma viva nunca pierde turnos. Turnos sin `ts` fiable se conservan y se reportan. Janitor `session_mirror_purge` devuelve métricas (filas antes/después, almas, bytes, muertas/huérfanas/sin fecha, cutoff), emite señal de estado `session_mirror_stats` y señal de dolor `session_mirror_growth` solo al cruzar umbrales (`SESSION_MIRROR_GROWTH_ROWS`/`_BYTES`). CLI `session mirror stats`. Regla de diseño nueva: `docs/CORE/CONVENTIONS.md` §10.10 (TTL *y* monitorización para todo artefacto acumulativo).
2. **`fetch_divergent_turns` (D15).** Metadata del reloj (`global_turn_seq` + registro); contenido **solo** de turnos espejados con `global_turn > 0` (el backfill histórico no tiene reloj: no se inventa). Siempre los turnos propios; los ajenos solo con intersección de afinidad. `MULTISESSION_DIVERGENT_ALLOW_ALL` es flag de operador (nunca argumento del modelo).
3. **Captura en el arnés RedPill.** `run_local_minion(..., continuity_id, mission_id, originator, global_turn)` vuelca sus `messages` (sin system) al espejo al terminar; sin alma/misión no escribe. Esto cierra la captura del lado RedPill sin tocar los bridges.
4. **Rol transparente + hidratación por rol.** `role`: `REDPILL_ROLE` → rol ya atado al leg → `task`; el argumento del modelo se ignora (se conserva en el schema por compatibilidad, documentado como no autoritativo). Campaña: env → leg registrado. Misión: env → `repo:rama` → adhoc (el argumento no la declara). Políticas en `session/roles/` (orchestrator=digest global, task=compacto, spawn=silencioso) resueltas por dato, nunca por inferencia.
5. **Evento del switch:** se mantiene `intent_updated` (taxonomía cerrada). Si un consumidor necesita distinguirlo, se valorará `model_switch`.
6. **Sync-on-switch (F7).** `switch_model` sincroniza el transcript del leg anterior al espejo **antes** de leerlo (`sync=True`, idempotente). Es el disparador que ata el relleno al único momento en que su ausencia duele; un provider sin fuente canónica se ignora con log (no rompe el switch). Así la Fase 1 deja de estar «mergeada pero vacía».
**Alternatives**: (a) trim de turnos antiguos también en almas vivas — riesgo de perder contexto en una tarea larga; se descarta hasta tener métricas; (b) contenido de divergencia desde backfill — exigiría inventar `global_turn` por timestamp (frágil); (c) rol inferido del texto/origen — prohibido por F2 (dato, no inferencia); (d) permitir `allow_all` por argumento — spoofing de lectura.
**Endurecimiento adversarial (ronda 2026-10-23, antes de dar la fase por buena):**
- **A1 (crítico) — `affinity_filter` ampliaba visibilidad.** El handler unía la afinidad del modelo a la propia: un argumento con `mission:repo:otra` abría turnos ajenos (escalada por argumento). Ahora el filtro **solo estrecha** (intersección); cruzar exige `MULTISESSION_DIVERGENT_ALLOW_ALL` del operador. Test negativo incluido.
- **A2 — la purga borraba turnos sin `ts`.** Una almas muerta con turnos antiguos fechados + uno reciente sin fecha se borraba entera. Ahora el `DELETE` exige `ts > 0`; los sin fecha se conservan y se reportan (`unknown_age_souls`). Test.
- **A3 — carrera purga↔despertar.** El `DELETE` re-verifica `NOT EXISTS (leg activo)` en la misma transacción; un leg que despierta entre el snapshot y el borrado no pierde el espejo. Test con snapshot mentiroso.
- **A4 — starvation en divergencia.** Un `LIMIT cap*5` podía devolver vacío con muchas filas ajenas intercaladas; el escaneo sube a `min(max(cap*50,500),5000)` antes de filtrar. Test con 30 turnos ajenos y el propio al final.
- **A5 — orden de publicación del switch.** Se abre el leg nuevo antes de cerrar el viejo; si el upsert falla, el alma conserva cuerpo. Test de fallo.
- **A6 — `tool_calls` corrupto** en una fila del espejo ya no rompe la lectura (JSON inválido → `None`). Test.
- **A7 — descubrimiento del janitor**: test explícito de que `session_mirror_purge` entra en el barrido.

**Ronda 2 — revisión adversarial independiente (2026-10-23, antes de aceptar):**
- **B1 (crítico) — el bypass de afinidad seguía vivo por el handshake.** El modelo podía pasar `affinity` y se persistía; el filtro D15 leía esa fila como confianza. Ahora la afinidad explícita sale **solo de env `AFFINITY`** (operador); el argumento se ignora. Test de handshake con afinidad ajena.
- **B2 — `switch_model` no validaba propiedad del alma.** `previous_originator` y `target.originator` podían apuntar a otra alma (cerrando su leg o corrompiendo su misión). Ahora se rechaza (`ValueError`) si el cuerpo pertenece a otra `continuity_id`. Tests.
- **B3 — el cursor por defecto de divergencia ocultaba turnos.** Usaba `last_seen_global_turn`, que el handshake avanza cada turno. Default ahora `0` (la visibilidad D15 sigue filtrando); el llamante pasa su marca. Test.
- **B4 — resume nativo en bridges sin estado.** `continue_conversation` es abstracto (existe siempre) y los bridges locales lo implementan como `prompt` sin estado. Ahora se exige `get_capabilities().conversation_resume`; si no, replay. Test.
- **B5 — captura local muerta sin identidad.** `run_local_minion` acepta identidad por env del job (`REDPILL_ORIGINATOR`/`REDPILL_MISSION_ID`) y resuelve alma/misión del registro; sin cuerpo no escribe. Test.
- **B6 — `base_dir` se ignoraba en opencode.** El mapa de fuentes ahora declara el kwarg de aislamiento correcto (`db_path` vs `base_dir`) y no traga `TypeError`; un sync aislado no puede leer la BD viva. Test.
- **B7 — JSON válido no-lista rompía lectores.** `tool_calls` se coacciona a lista o `None` en espejo, store, render, replay y handler. Test con `{}`.
- **B8 — un fallo al publicar repetía la llamada al modelo.** `_publish` sale del `try` de invocación; si falla, se reporta en `result.errors` (`__publish__`) y no se reintenta otro target. Test.
- **B9 — un turno gigante vaciaba el replay.** El turno más reciente se recorta (`…`) en vez de descartarse. Test con 70 KB.
- **B10 — captura no idempotente.** `run_ref` da `source_ref` deterministas; un job reintentado no duplica el diálogo. Test.
- **B11 — parejas tool-call/resultado rotas sin `role=tool`.** `_canonical_turns` quita `tool_calls` sin pareja (resultado como `user`) para no generar secuencias OpenAI inválidas. Test.
- **B12 — starvation de divergencia.** El filtro D15 se hace **en SQL** (`json_each` sobre la afinidad del reloj), sin límite de escaneo en Python. Test con ruido ajeno.
- **B13 — `continuity_id` desde el modelo.** El alma ya no se acepta por argumento: env `REDPILL_CONTINUITY_ID` → registro → emisión. Test de spoof.
- **B14 — el switch reseteaba el cursor de eventos.** `_publish` conserva `max(viejo, atado)`. Test de self-switch.
- **B15 (riesgo, no bug reproducido)** — el orden de replay es por `seq`, no por `(ts, seq)`; dos legs de la misma alma sincronizados fuera de orden podrían invertir la conversación. Se documenta como riesgo de diseño; si aparece, ordenar por `(ts>0, ts, seq)`.

**Rationale / Evidence**: suite completa **3205 passed**, 13 skipped, 3 xfailed; `ruff check src/ tests/` y `mypy src/red_pill/` limpios. Tests de purga (viva intacta, muerta antigua/reciente, sin fecha, carrera), métricas/señales del janitor, divergencia (propio/intersección/ajeno, filtro que no amplía, spoof por handshake, cursor por defecto, starvation, cursor negativo, JSON corrupto), captura del minion (env, idempotencia, parejas), rol heredado/ignorado, sync-on-switch, ownership del switch, fallo al publicar y recorte de turnos gigantes.
**Consequences**: la retención es ajustable **con datos** y el rol deja de ser un parámetro del agente. Deuda declarada: (1) turnos históricos sin `global_turn` no aportan contenido a divergencia hasta que exista captura en vivo de ese arnés; (2) `switch` *mid-run* dentro de `run_local_minion`; (3) D23 (firma de notas) se pospone hasta que sea bloqueante. Ratificado para Fase 3: compactar **no** cambia el `continuity_id`; `compact_parent` apunta al segmento anterior y el resumen entra en el espejo preservando parejas tool-call/resultado.

---

## [AD-060] Alma y Coro Fase 1 — espejo canónico de turnos y `switch_model`
**Date**: 2026-10-23
**Status**: ACCEPTED & IMPLEMENTED. Extiende AD-055/AD-056/AD-057. Cierra además los restos de Fase 2 (`unregister_session`, purga D14).
**Context**: con la identidad (0a), el registro/reloj (0b) y el coro (Fase 2), la continuidad seguía siendo «resurrección» (F6 del informe de campo): no existía espejo de conversación ni `switch_model`, así que un cuerpo nuevo no podía continuar sin re-ejecutar. La motivación profunda es resiliencia de proveedor (RFC_ALMA_Y_CORO §2.4.2), no comodidad.
**Decision**:
1. **Espejo canónico (`session_mirror`, schema v4).** Turnos `{continuity_id, mission_id, global_turn, seq, role, content, tool_calls, tool_call_id, model, ts}` + `originator/source/source_ref`. `seq` monotónico por alma; `tool_calls` JSON OpenAI íntegro; `tool_call_id` (ampliación necesaria para emparejar `assistant.tool_calls` ↔ `role=tool`); idempotencia por `(continuity_id, originator, source_ref)` con índice único parcial. `MirrorStore` en `contracts.py`, `SessionMirror` en `session/mirror.py`; el esquema y la migración siguen en `store.py` (dueño único de `session.db`).
2. **Poblado desde transcripts.** `chronicle_sources/base.py:load_canonical()` es aditivo (default texto, sin tocar Memento); `opencode` y `claude_code` lo sobrescriben conservando `tool_use`/`tool_result` nativos (pareja call ↔ resultado). `pi`/`antigravity` caen al default texto (deuda declarada). Backfill fail-soft por leg (`sync_registry`) y CLI `red-pill session mirror sync [--continuity|--originator]`. En arnés externo NO hay captura por turno barata (el handshake corre antes de la respuesta y el hook solo relayea texto): el espejo se sincroniza de forma perezosa al hacer switch o por backfill.
3. **`switch_model` (contratos, no concreciones).** Misma familia → resume nativo (`continue_conversation` con el `session_id` del leg); cruzado → replay desde el espejo (`prompt` con `<history>` renderizado); fallback por quota (`AllModelsExhausted`/rate-limit) al siguiente target con replay, sin reutilizar jamás un `conversation_id` ajeno. Publica al tablón: cierra el leg anterior si cambia de cuerpo, abre el nuevo con la MISMA alma/misión/campaña/afinidad/rol/linaje y deja un evento `intent_updated`. No escribe en el espejo (el transcript es la fuente).
4. **Arnés externo = rehidratación.** `rehydrate_payload` + CLI `red-pill session rehydrate` emiten el bloque para abrir una sesión nueva con el mismo `continuity_id` (las herramientas ya hechas no se re-ejecutan). **Arnés RedPill = replay real**: `replay_messages()` conserva `tool_calls`/`tool_call_id` para alimentar directamente al proveedor.
5. **Restos de Fase 2.** `unregister_session` (cierre explícito del leg, `ttl_state=expired`) + purga D14 (`MULTISESSION_PURGE_AFTER_SECS`, 24h; el handshake purga de forma perezosa; `mission_events` intacto). Un leg que vuelve a latir se reactiva (`upsert_session` → `ttl_state=active`). El tablón y `check_parallel_sessions` ocultan legs expirados.
**Alternatives**: (a) usar los marcadores `[TOOL: ...]` de `load()` — pierde la pareja call/resultado y el replay con tools; (b) espejo en ficheros JSON — duplica la fuente y complica la idempotencia; (c) capturar por turno en arneses externos desde el handshake — imposible sin el transcript (el hook no lo expone); (d) reutilizar `conversation_id` entre proveedores — incompatible por diseño (RFC-MODELSWITCH-001 §5); (e) borrar el leg al cerrar — pierde auditoría; se marca expirado y la purga lo retira.
**Rationale / Evidence**: suite focalizada 82 passed (mirror/switch/subsystem/events) y suite completa en el gate; `ruff`/`mypy` limpios. Tests: roundtrip con `tool_calls` intactos, secuencia por alma, dedupe de backfill, migración v3→v4, extracción canónica opencode/claude, resume nativo, replay cruzado con resultado de tool, fallback por quota, cierre/apertura de leg con la misma afinidad y rehidratación con `continuity_id`.
**Consequences**: existe base real para reencarnar sin re-ejecutar y para sobrevivir a la caída de un proveedor. Deuda declarada: (1) captura canónica de `pi` (toolCall/toolResult) y `antigravity` (export plano); (2) seam de switch *mid-run* dentro de `run_local_minion` (hoy el replay se dispara entre runs/etapas); (3) `fetch_divergent_turns` (D15) e hidratación por rol siguen como restos de Fase 2, ahora con contenido en el espejo.

---

## [AD-058] Pillow 12.3.0 — CVEs aceptados; fastembed y re-embedding en la próxima MAYOR
**Date**: 2026-10-22
**Status**: ACCEPTED (temporal). Plan vinculado a la próxima versión **mayor**.
**Context**: `pip-audit` (bloqueante) del CI detectó 35 CVEs en `pillow 12.3.0` (fix 13.0.0); `certifi` se actualizó a 2026.10.19. El proyecto usa `fastembed` para los **embeddings de texto** de la memoria (`paraphrase-multilingual-MiniLM-L12-v2`, 384d). `fastembed` arrastra `pillow` para sus modelos de **imagen** (que NO usamos) y no permite `pillow 13` en 3.13+/Windows: el resolver retrocede y el lock es irresoluble con 13. Forzar 13 con override es posible, pero es un bump mayor que puede romper el código de imagen/media (PIL) y no arregla la dependencia en otras máquinas.
**Decision**:
- **Aceptar `pillow 12.3.0` por ahora**: los 35 IDs se añaden a `[tool.pip-audit]` y al audit bloqueante del CI, con justificación. CI verde (`No known vulnerabilities found, 37 ignored`).
- **Próxima versión MAYOR**: sustituir/actualizar `fastembed` y **re-embeber todas las colecciones** con backup previo. Trigger: la próxima mayor (o cuando `fastembed` permita `pillow 13`, lo que ocurra antes).
- Riesgo actual: local y bajo — los CVEs son de *parsing* de imágenes; procesamos imágenes locales/trusted (imagegen), no expuestas.
**Plan de la mayor**:
1. Backup: snapshot de Qdrant + `bunker_queue.db`/`session.db` + Memento.
2. Sustituir `fastembed` (o el backend de embeddings) por uno que no arrastre `pillow` (o que permita 13).
3. Re-embeber TODAS las colecciones (work ~22k, social ~1.6k, y las demás) con el mismo modelo/dimensión (384d) o migrar el espacio con índice dual y validación de recall.
4. Validar paridad de recall/calidad y el arnés media con PIL 13.
5. Quitar los ignores de pillow y actualizar el lock.
6. Verificar instalaciones/actualizaciones en otras máquinas.
**Alternatives**: (a) forzar pillow 13 ahora — riesgo media/PIL y no arregla fastembed en 3.13+/otras máquinas; (b) ignorar sin plan — deuda sin trigger; (c) sustituir fastembed ahora — coste alto (re-embedding) sin urgencia local.
**Consequences**: CI verde y riesgo local acotado; deuda explícita con trigger y plan. `certifi` sí se actualizó; el extra `hf-transfer` de `huggingface-hub` se retiró (eliminado en 1.21.0). El plan de re-embedding se desarrolla en la nota de deuda de la próxima mayor.
**Update 2026-10-23**: dos CVE nuevos de parsing en `pillow 12.3.0` (`CVE-2026-114501`, `CVE-2026-112398`, fix 13.0.0) se aceptan bajo la MISMA política y quedan en `ignore-vuln` de pyproject + CI. `setuptools` sube a `>=84.1.0` (lock 84.2.1) por `GHSA-xmj3-9gf7-h52w`; ya no se ignora.

---

## [AD-057] Alma y Coro Fase 2 (slice 2) — sala de guerra, digest SILENT/HEADER y tablón por misión
**Date**: 2026-10-22
**Status**: ACCEPTED & IMPLEMENTED (local, rama `feat/2-coro-digest`). **Panel adversarial de 3 lentes: CLEARED; P1 corregidos.**
**Context**: con `mission_events` (AD-056) y el registro (AD-055), falta que un alma se entere al despertar de lo que pasó y de quién más está viva, sin inflar el contexto.
**Decision**:
- **`check_parallel_sessions`** (MCP, solo lectura): `global_turn`, tu `last_seen`, divergencia y sesiones recientes con originator/alma/misión/campaña/rol/delta/ttl/afinidad y (opcional) rama/worktree/head. Campos saneados.
- **`session_registry.last_seen_event_seq`** (migración v3, ALTER tolerante a carrera) = cursor del digest. El handshake lo fija a `MAX(event_seq)` **después** de calcular el digest (si el digest falla, reintenta); un leg nuevo de un alma hereda el cursor de sus hermanos.
- **Digest en el handshake**: `SILENT` si no hay nada; `HEADER` con `N novedades (desde seq X) · M awaiting_operator · K sesiones paralelas`. Una línea; sin volcar eventos.
  - Novedades: `previous_event_seq < event_seq <= until_seq` de **tu misión de confianza**.
  - `awaiting_operator`: pendientes **abiertos** (sin cursor; la resolución por `unblocked`/`mission_closed` es Fase 2).
  - Paralelas: sesiones **vivas** (liveness), no filas rancias del registro.
- **Identidad**: en arnés con hook (opencode/claude_code), misión/campaña/rol salen **solo del env** (`REDPILL_MISSION_ID`/`REDPILL_CAMPAIGN_ID`/`REDPILL_ROLE`); el argumento del modelo no los declara. Sin hook (pi/antigravity) se aceptan como relay (residual local).
- **`session_board`** agrupado por **misión/campaña** (vivas primero; misión entrecomillada; campaña `mixta` si difiere).
**Alternatives**: (a) volcar eventos en el handshake — infla el contexto; (b) cursor por `global_turn` — pierde eventos del mismo turno (bug de la ronda 1); (c) digest siempre presente — ruido; (d) contar `awaiting` por cursor — desaparece al turno siguiente.
**Rationale / Evidence**: suite **3134 passed**, `ruff`/`mypy` limpios; tests de SILENT, novedades/cursor, `awaiting` abierto, paralelas (liveness), misión de confianza en hook, migración v3 y agrupación del tablón. Panel adversarial CLEARED (sin bloqueante; P1 corregidos).
**Consequences**: el coro ya avisa al despertar y la sala de guerra agrupa por misión; el detalle es pull (`fetch_events`/`session_board`). Siguiente: Fase 1 (alma/switch) y D26 (red).

---

## [AD-056] Alma y Coro Fase 2 (slice 1) — substrato de eventos de misión
**Date**: 2026-10-22
**Status**: ACCEPTED & IMPLEMENTED (local, rama `feat/2-coro`). **Revisado por panel adversarial de 3 lentes y endurecido.**
**Context**: el coro necesita un substrato tipado para que un alma se entere de lo que hace otra sin compartir contexto ni depender de leer su `opencode.db`.
**Decision**:
- `mission_events` **append-only** en `session.db`: `event_seq` (AUTOINCREMENT, **cursor real**), `event_id` (UUID, UNIQUE), `type`, `mission_id`, `campaign_id`, `continuity_id`, `originator`, `global_turn` (referencia del turno), `summary`, `ref`, `sealed`, `created_at`; índices por `(mission_id, event_seq)` y `(type, created_at)`; **triggers** que abortan UPDATE/DELETE.
- Taxonomía **cerrada**: `phase_done, commit, claim_acquired, claim_released, blocked, unblocked, awaiting_operator, intent_updated, mission_closed, objection`. Tipo desconocido → rechazo.
- **Cursor `event_seq`, no `global_turn`**: varios eventos comparten turno y el reloj solo avanza en el handshake; `fetch_events(since_seq)` no pierde eventos. (`since_seq` sustituye al `since_global_turn` del borrador del RFC.)
- **Anti-inyección**: `summary` (máx. 800) y `ref` (máx. 400) se sanean al escribir (sin controles/ANSI, una línea, `<`/`>` neutralizados); el render es una línea por evento.
- **Identidad de confianza**: `announce_intent`/`fetch_events` resuelven al llamante **solo** por bridge del arnés/env (`REDPILL_ORIGINATOR`, `REDPILL_MISSION_ID`); los argumentos del modelo (`originator`, `mission_id`, `continuity_id`, `campaign_id`) **no** pueden auto-declarar identidad. Sin cuerpo compuesto → **fail-closed**. La campaña sale de la sesión, no del argumento.
- **`sealed`** filtrado **en SQL** con `viewer_originator` (antes del LIMIT: no consume cupo ni revela existencia); `count_events` también.
- **`_resolve_session_identity(persist=False)`**: identidad sin reloj ni escritura; sin fila en el registro no se inventa un `continuity_id` (`None`, no alma fantasma).
- **`objection`** en la taxonomía: engancha con la Carta de Límites.
**Endurecimiento (ronda 2 del panel adversarial):**
- **Ancla de confianza en el handshake**: el `originator` del bridge/env manda; el argumento del modelo solo se usa si no hay bridge/env. `REDPILL_MISSION_ID` (env) manda sobre el `mission_id` del modelo. En un arnés con hook, un `originator` ajeno no suplanta a otra sesión.
- **Lecturas deny-by-default**: `fetch_events` solo tu propia misión en este slice; cross-misión se difiere al digest/orquestador con autorización explícita.
- **Migración**: `PRAGMA user_version=1`; una tabla `mission_events` pre-release (sin `event_seq`) se recrea (nunca se desplegó).
- **Cuotas/caps**: 30 eventos/min por `(mission_id, originator)`; caps de 200 en mission/campaign/originator; bidi/zero-width fuera; trigger `no_replace` (`INSERT OR REPLACE` no salta el append-only).
- **Residual declarado**: arneses sin hook (pi/antigravity) siguen aceptando `originator` por argumento; el bridge es un fichero que el arnés debe proteger (endurecimiento de harness, fuera de este slice).
**Endurecimiento (ronda 3, identidad de misión):**
- **La misión de eventos sale del canal de confianza** (env `REDPILL_MISSION_ID` o la rama del workspace), **no** de la fila del registro: aunque el handshake escriba una misión envenenada, el evento no la usa.
- **`sealed` se ata al `originator`** que lo publicó (no a la misión): otro cuerpo de la misma misión no lo ve.
- **Fail-closed con arnés de hook** (opencode/claude_code): sin bridge no hay cuerpo (sin upsert/relay); el argumento del modelo no suplanta. El env `REDPILL_ORIGINATOR` (jobs) gana al bridge.
- **Claves normalizadas con `_clean_key`** (sin neutralizar `<>`, válido en ramas git) y **render saneado**: no se pierden eventos ni se rompe la atribución.
- **`no_replace` por `event_id` y `event_seq`**; `user_version` solo si cambia; `busy_timeout` antes del WAL (arranque concurrente).
- **`sealed` estricto**: un valor no-boolean se rechaza (no se interpreta como público).
- **Deuda de superficie**: los roles headless del backend `local` no exponen `announce_intent`/`fetch_events`; y la misión del manifiesto puede quedar escrita en la fila del registro por un handshake (el evento no la usa; el tablón podría mostrarla).
**Alternatives**: (a) ficheros `.md` — pudren y duplican fuente; (b) tabla sin tipos — pierde contrato/filtro; (c) publicar en misión ajena — spoofing; (d) cursor por `global_turn` — pierde eventos del mismo turno; (e) aceptar `originator` por argumento — identidad auto-afirmada.
**Rationale / Evidence**: panel adversarial de 3 lentes, tres rondas → BLOCKER de identidad corregidos (misión por canal de confianza, `sealed` por originator, fail-closed con hook); suite **3123 passed**, `ruff`/`mypy` limpios; tests de spoof (evento persistido), misión no redirigible, cursor sin pérdida, saneado de claves/render, migración, rate-limit, REPLACE, deny-by-default y env precedence.
**Consequences**: la Fase 2 puede construir el digest ("novedades desde tu `since_seq`"), la sala de guerra por misión y las incursiones/iniciativa. Deuda: digest + `check_parallel_sessions`/`fetch_divergent_turns`; cross-misión autorizado; jobs/awakenings deben aportar `REDPILL_ORIGINATOR`/`REDPILL_MISSION_ID`; arneses sin hook y protección del bridge.

---

## [AD-055] Alma y Coro Fase 0b — registro, reloj, espejo git y tablón desde el registro
**Date**: 2026-10-22
**Status**: ACCEPTED & IMPLEMENTED. Extiende AD-050 (Fase 0a).
**Context**: la 0a dejó viva la identidad de sesión, pero el informe de campo (desk, 2026-10-13) midió tres fricciones: el reloj global no latía (`global_turn_seq` con 0 filas y `next_global_turn` sin llamantes), el espejo git del registro estaba vacío (`upsert_session` no recibía `branch`/`worktree`/`head_commit`) y el tablón (`session_board`) leía los latidos de liveness, no el registro. Además la misión caía siempre a `mission:adhoc-<fecha>` porque el cwd del agente no es un repo.
**Decision**:
1. **Reloj (F1).** `_resolve_session_identity` incrementa `global_turn_seq` una vez por turno con cuerpo (`originator` compuesto) y guarda el valor en `session_registry.last_seen_global_turn`. Solo pasan por el handshake los turnos conversacionales/de trabajo; señales y jobs sin afinidad no incrementan (D2-a).
2. **Espejo git (F4).** Se pasan `branch`/`worktree`/`head_commit` al `upsert_session`, resueltos por `core.gitinfo.git_snapshot` (`git -C`, cacheado 60s, fuera del event loop). `worktree` es la raíz del árbol (`--show-toplevel`, worktree-aware).
3. **Misión por repo tocado (F3 / D22).** Si el workspace del agente no es un repo (IDE abierto en una carpeta padre), la misión se resuelve por el repo de las rutas TOCADAS (`session_index.infer_session_git`, P1b; solo opencode, cacheado 60s). `adhoc` sigue siendo el fallback.
4. **Tablón desde el registro (F2).** `session_board` une el registro por `originator` (alma/misión/afinidad/espejo git) y usa los latidos solo como señal de vivo/activo; las filas del registro sin latido reciente entran como "recientes" (TTL `SESSION_BOARD_REGISTRY_TTL_H`, default 12h). El tablón es una VISTA del registro.
5. **Contratos.** `session/contracts.py` declara los Protocols (`SessionStore`, `PresenceBoard`, `AffinityResolver`; `HydrationPolicy`/`ClaimDriver`/`Compactor` para las Fases 2/4/3) y `session/board.py` implementa `PresenceBoard`.
**Alternatives**: (a) contador materializado por alma en vez de una fila por turno — el RFC §3.1 fija el log append-only (una fila/turno, `MAX()` = reloj); (b) tablón como segundo renderizador — descartado, una sola superficie; (c) `ws:` para la misión — descartado (D15: la afinidad por filesystem no refleja cómo trabaja el operador).
**Rationale / Evidence**: el informe de campo del desk fija F1–F4 con evidencia; suite completa verde (3095 passed) y registro verificado en vivo.
**Consequences**: la Fase 2 (coro) ya tiene dónde apoyarse (reloj monotónico, espejo git y tablón con misiones reales). Deuda declarada: la colisión del bridge entre sesiones top-level concurrentes (P2a, AD-050) sigue diferida, y `repo:<rama>` no distingue dos repos en la misma rama (mejora futura del scope).

---

## [AD-054] Modelo de ramas `solo` (rama viva `next`) vs `canonical`, elegido por config
**Date**: 2026-10-19
**Status**: ACCEPTED & DOCUMENTED. En vigor desde el ciclo siguiente al release 8.2.0. Fuente única: `docs/CORE/WORKFLOWS.md` §0.
**Context**: la guía decía `main` + `dev` (integration), pero `dev` **nunca existió**; el *Release Flow* enseñaba `git merge` + `git push origin main`, que el `pre-push` rechaza; `CONTRIBUTING.md` no describía ramas; y `main` no tenía branch protection en GitHub (solo el hook local). En la práctica, un single-maintainer acumulaba desarrollos en ramas con nombre de RFC (`feat/...`, `fix/p0-...`) que subían a origin; al pedir "acumula otra corrección" en una sesión nueva, el agente no reconocía esa rama como suya. Resultado: colisiones, ramas huérfanas y documentación que contradecía la realidad.
**Decision**:
- **Un solo modelo documentado, dos perfiles** seleccionados por `GIT_WORKFLOW` en `.env` (`solo` | `canonical`). No se mantienen dos guías paralelas: el perfil activo es dato, y la regla de agente sembrada (`seeds/rules/git_workflow.md` → `~/.agent/rules/`) y los templates del scaffold lo reflejan.
- **Perfil `solo`** (actual): `main` estable (solo PR). `next` es la **rama viva**: nombre fijo, opcional, nace de `main`, no está protegida, y **siempre está verde/estable en local** (sin WIP sin commitear). Cada **desarrollo local en worktree** (rama cortada de `next`) entra en `next` **solo por squash** (`git merge --squash`), validando el resultado ya mergeado antes de commitear. Fixes pequeños pueden ir directos a `next`. Release = sincronizar `main`→`next` (merge, nunca rebase), bump + CHANGELOG, **un PR `next → main`**, squash merge, borrar `next` (local y remoto) y tag. El siguiente `next` se recrea desde `main`.
- **Perfil `canonical`**: sin `next`; una rama corta por cambio → PR → `main` → squash → borrar.
- **Invariantes comunes**: prohibido el push directo a `main` y el force-push; Conventional Commits; gate local completo antes de cada push (CI solo corre en PR, a propósito); una rama no es propiedad de la sesión que la creó.
**Alternatives**: (a) mantener `dev` como integration — era ficción, nunca existió; (b) documentar solo el flujo canónico y seguir improvisando el real — mantiene la contradicción que causó el problema; (c) una rama de integración por release (`release/x.y`) — reintroduce nombres no genéricos y la colisión entre sesiones; (d) rebase de `next` sobre `main` — imposible con el hook anti force-push.
**Rationale / Evidence**: el squash `next → main` es lo que ya ocurre (release 8.1.0 = un commit en `main` con 100 commits de PR colapsados). El `pre-push` ya bloquea `main` y non-fast-forward: el modelo se apoya en el guardián existente en vez de inventar otro. `next` de nombre fijo elimina la ambigüedad "esta rama no es mía".
**Consequences**: el remoto queda limpio (`main` + `next` + ramas de PR puntuales), el historial de `main` sigue legible (un commit por release) y `next` conserva un commit por RFC/fase. Coste asumido: `next` no pasa CI (solo el PR de release), así que el gate local es obligatorio. Servidor: rulesets `no direct commit` (`main`: deletion + non-FF + PR squash-only) y `next: sin reescritura` (non-FF, permite push directo y borrado).

---

## [AD-053] El tipo de nodo del DAG es un REGISTRO + el driver secciona en módulos
**Date**: 2026-10-14
**Status**: ACCEPTED & IMPLEMENTED (rama `feat/media-router`, release 8.1.0). Extiende `RFC_JOB_DAG` (ver `docs/TECHNICAL/`).
**Context**: `jobs/drivers/dag.py` (1178 L) mezclaba tres concerns (validación/composición del árbol, ejecución atómica, planificación del step) y decidía el **tipo de etapa** con cuatro escaleras `if type ==` (tipos válidos, validación, expansión, ejecución). Añadir un nodo del DAG nuevo obligaba a tocar los cuatro sitios — el anti-patrón que CONVENTIONS §10.8.2/§10.8.3 prohíbe.
**Decision**:
- El **tipo de nodo** (`agent`/`command`/`compound`/`dag`) vive en `jobs/drivers/dag_types/`: un `StageType` (protocolo con `validate`/`compose`/`kind`/`report_suffix`) **uno por fichero**, que se **auto-registra** (`register(...)`) al importar. El validador (`dag_validate`), el compositor (`dag_compose`) y el ejecutor despachan por la **clave del registro** — sin `if type ==`.
- **Añadir un nodo = escribir `dag_types/<kind>.py` + `register(...)`**; el call site no se toca (§10.8.3).
- El driver se **secciona** en módulos cohesivos (`dag_manifest`/`dag_validate`/`dag_compose`/`dag_fanout`/`dag_exec`/`dag_schedule`), compuestos por **mixins** (call sites intactos); `dag.py` queda como espina fina. Equivalencia de comportamiento verificada byte-a-byte (validate+expand) + suite completa + E2E real.
- Mismo criterio aplicado a `cli.py` (→ `cli_jobs`/`cli_parser`/`cli_commands`/`cli_services`), `annotate.py` (→ `annotation_quality`/`annotate_state`/`annotate_phases`), `core/progress.py` (canal de progreso neutro) y `core/llm_endpoint.py` (endpoint LLM fuente única).
**Consequences**: unidades pequeñas, autocontenidas y de bajo blast-radius; el elenco de tipos del DAG es datos+registro, no ramas. Deuda menor declarada: cobertura por-fichero de la superficie CLI por debajo de 80% (el gate aplicable es global, verde).

---

## [AD-052] Media como datos: el elenco (`media_profiles.yaml`) es la única fuente de máquina
**Date**: 2026-10-14
**Status**: ACCEPTED & IMPLEMENTED (rama `feat/media-router`). Extiende el router/elenco (ver `docs/CORE/MEDIA_MODELS.md`).
**Context**: al montar un modelo **GGUF** (Qwen-Image-2.1-Turbo/Sakura) salieron tres
grietas: (1) `scripts/imagegen/bench_imagegen.py` tenía el registro `MODELS`
**hardcodeado** y `gen_image.py` lo importaba — la doc ("añadir un modelo = añadir
metadata, no código") era **falsa**, con dos fuentes de verdad desincronizables;
(2) `runtimes.yaml` no tenía `kind` para GGUF/sd.cpp, ni bootstrap, ni doc;
(3) discrepancias template↔vivo: `flux2_klein.constraints.dim_multiple` era **16** en
`examples/…` (comentario erróneo) y **8** en el vivo (la verdad: ÷8, conserva 1080,
fijada en `tests/test_media_recipe_hook.py`), y el `runtimes.yaml` vivo **carecía** de
los engines de media que sí traía el template.
**Decision**:
- **Una fuente única de máquina**: el elenco `media_profiles.yaml` declara qué es cada
  modelo **y** su dispatch de carga (`backend` + `pipeline`/`weights`/`quant`/`sampler`).
  Lo consumen el **router** y el **harness**; el harness **traduce** cada
  `modality: image`. Se **deriva** el dict `MODELS` del elenco (ya no está hardcodeado; data over branches,
  CONVENTIONS §10.8.2).
- **`backend`** (`diffusers`|`bonsai`|`sd_cpp`|…) es la clave de dispatch; un `kind`
  nuevo = un loader nuevo en `scripts/<área>/` (registro + módulo-por-implementación,
  §10.8.3). Único sitio con código.
- **Engines en `runtimes.yaml`** (LLM y media): se añade `sd_cpp` (binary/env/build).
  Runtime declarado y no disponible = fallo limpio.
- El elenco pasa a ser **obligatorio** para el harness (falla limpio sin él).
- Corregido `flux2 ÷8` en template+skill; vivo re-sembrado; modelo nuevo con
  bloque `license` (`qwen-research`, `commercial_ok: false`).
**Alternatives**: (a) mantener `MODELS` en código + duplicar en YAML — es la
enfermedad; (b) YAML dedicado `media_models.yaml` — duplicaría id/pipeline/weights con
el elenco; (c) solo diffusers, sin GGUF — pierde Qwen-Image, que **sí** corre en 8 GB
vía sd.cpp; (d) derivar `backend` de `runtime` — conflaciona engine con loader.
**Rationale / Evidence**: 41 tests verdes (incl. `tests/test_imagegen_registry.py`, que
fija la invariante y el fallo limpio); router intacto; `sd-cli` + Sakura genera
**~32 s/imagen a 1024²** (DiT 4.7 GB en VRAM, encoder 8.3 GB en RAM) con VRAM libre.
Riesgo ops documentado: el LLM residente del daemon (~6.8 GB) no se suelta vía
`POST /unload` → los jobs de imagen grandes quedan `PENDING` (el runner no desaloja).
Diseño completo: `docs/CORE/MEDIA_MODELS.md`.

---

## [AD-051] El ciclo de sueño reporta producción real (contador de engramas vestigial)
**Date**: 2026-10-11
**Status**: ACCEPTED & IMPLEMENTED (rama `fix/sleep-cycle-real-engram-counter`).
**Context**: el resumen del ciclo nocturno reportaba `(0 engramas)` **todas** las
noches. Diagnóstico: tras retirar la ingesta legacy `interaction_memories → work/social`
(v8.0.0, AD-034 single-writer), `SleepContext.total_processed` quedó **vestigial** —
ninguna fase lo incrementaba (el incremento vivía en el drenaje retirado). El número no
medía "poco trabajo": medía **nada**, y contradecía la realidad (esa misma noche el pase
agéntico de Memento ascendió 181 notas a `work_memories`, invisibles al resumen).
**Decision**:
- `SleepContext` gana `metrics: dict` + `record(phase, produced, **detail)`; `total_processed`
  pasa a ser la suma real de la producción por fase (se persiste en `sleep_phase_status.json`
  y cruza etapas del DAG).
- Cada fase reporta su producción: hubs escritos (consolidation), chunks promovidos
  (orphan_promotion), vacíos purgados (hygiene), axones tejidos/reparados (axon_weaver),
  hubs erosionados/decaídos/demotados (erosion), puntos podados/lavados (washout),
  reclasificados (revision), artefactos publicados (operator_profile/recent_activity).
  `erode_work_hubs` y `run_rhizodb_washout_and_pruning` devuelven sus conteos.
- El `finalize` compone un desglose por fase + las **ascensiones estáticas de Memento**
  (persistidas por `memento_agentic.py` en `memento_agentic_state.json`, ventana 12h).
- Se retira el número muerto de los `summary` y del log `LAZARUS PULSE`; la unidad pasa a
  "ops" (operaciones sobre engramas), no "engramas" — mezclar altas y olvidos en un único
  número sería igual de engañoso, de ahí el desglose.
**Alternatives**: (a) borrar el log — deja el resumen sin señal de volumen; (b) reconectar
el contador al pipeline real — elegida, con desglose; (c) contar engramas nuevos de Qdrant
por fecha — indirecto y frágil por zona horaria.

---

## [AD-048] Washout genérico de RhizoDB excluye los curados (miembros + hubs)
**Date**: 2026-10-08
**Status**: ACCEPTED & IMPLEMENTED (rama `fix/rhizodb-hardening`).
**Context**: auditoría del paquete RhizoDB de Guillem + contraste con el código vivo.
El washout nocturno genérico (`a_v < 0.1 ∧ s_v < 5.0` → borrado físico) mataba los
miembros curados de social/story (`node_type=memento_engram` / `hubbed` / `origin=memento`)
en ~15-25 noches sin recuperación, contradiciendo M9/AD-034 (eje propio
`last_reinforced_at` → demote a 5a miembros / 10a hubs) y D16/D17 (solo los hubs
estaban exentos del washout genérico). No existe re-ascensión automática para
sellos ya ascendidos (`reinforce_refine` retorna `already_ascended`), así que la
pérdida no era reversible. La investigación de docs/registry no encontró ninguna
decisión que fijara un marco de semanas para los curados.
**Decision**:
- El washout genérico excluye los curados (`node_type=memento_engram`,
  `origin=memento` o `hubbed=true`), igual que los hubs: su olvido sigue en
  `erode_curated` (5a/10a, `last_reinforced_at`).
  > **SUPERSEDED (parcial) por AD-122 (2026-11-16)**: `erode_curated` y
  > `last_reinforced_at` se retiraron. Un curado **nunca recuperado** ya no
  > espera 5 años: cae en el escalón 0 de la escalera (ascender no consolida,
  > Frey & Morris 1997). El washout tampoco borra ya (D-22).
- Flag explícito de reversión `RHIZODB_WASHOUT_SKIP_CURATED` (default ON).
- Coeficientes del washout a config (`RHIZODB_WASHOUT_GAMMA`, `RHIZODB_S_MAX`,
  `RHIZODB_PRUNE_MIN_ACTIVATION`, `RHIZODB_PRUNE_MAX_STABILITY_DAYS`,
  `RHIZODB_WASHOUT_REFERENCE_DAYS`); scroll paginado (fin del tope de 10k puntos);
  γ atenuada por el tiempo desde el último washout de la colección (cap
  `reference_days`): una doble corrida no poda dos veces la misma franja.
- Hardening del motor (`affect.py`): NaN/Inf → defaults, timestamps ISO/ms
  coerced, `stability <= 0` → olvidado; scores >1 preservados (lentitud de los
  curados, factor Memento 5×).
**Por qué esto y no alternativas**: no bajar el marco temporal de los curados
(no hay decisión documentada que lo fije en semanas; el contrato vivo es 5a/10a);
no añadir re-ascensión automática (no existe hoy y complicaría los sellos); el
flag permite volver al washout genérico sin revertir código.

---

## [AD-040] Etiquetado emocional/temático en tiempo real (Laya) — señalizar, no garantizar
**Date**: 2026-09-27
**Status**: IMPLEMENTADO — RFC-004 P1-P4 DONE (sidecar `redpill-laya-tag.service` desplegado 2026-09-28; flags OFF en prod por RULE 4). Anclado en **RFC-004** (`docs/TECHNICAL/BUNKER/RFC_004_REALTIME_TAG_SIDECAR.md`).
**Context**: el pre-heating (Ferrari 11) calibraba con la ventana caliente de
`interaction_memories` (tier 2, 48h) + heurísticas. La purga del buffer
(53 turnos varados, 2026-09-27) dejó el tier 2 vacío: degrada con gracia pero
el hilo emocional en vivo pierde fuelle. El RFC pedía calibración en tiempo
real del estado emocional + temática.
**Decision**: tag en captura vía sidecar `laya-serve` (emoción/tema/confianza
por turno, ms en CPU), consumido por solera (M8) y pre-heating. Laya aquí SÍ
encaja (al contrario que AD-039): presupuesto de ms, respuestas mínimas,
fallo contenido (tono desviado, no recuerdo corrupto).
**Contrato anti-ingeniería** (decisión explícita del operador):
1. El registro nunca espera: `record_interaction_pair` escribe SIEMPRE; el tag
   va fuera del camino crítico (timeout corto, try/except total).
2. El engrama lleva `tag_status: ok/degraded/failed` + motivo (timeout,
   sidecar caído, confianza baja). Fallo silencioso prohibido; fallo
   señalizado = parte del diseño.
3. Qdrant como ventana: últimos N por solera; trima lo existente (janitor TTL
   + sueño). Sin garantías nuevas ni operaciones exóticas.
4. El interceptor comunica: si ve fallos recientes, añade
   `CALIBRATION WEAK: últimos N turnos sin tag (motivo)` al enriquecimiento.
   Visibilidad en vez de reintentos; sin fallback en caliente.
**Plan**: P1 sidecar `laya-serve` (unit systemd + sentinel que lo vigile) →
P2 tag en `queue_worker` (punto único de drenaje) → P3 solera consume tags →
P4 pre-heating lee tags + línea WEAK. Heurísticas actuales quedan como
lectura por defecto cuando no hay tag (no es fallback: es ausencia de dato).
**Revisión 2026-09-27 (operador):** sin puerto TCP — sidecar **UDS**
(`/run/user/1000/red-pill/laya_tag.sock`, 0600) con servidor asyncio crudo
(sin fastapi/uvicorn, que el venv no trae). Ver RFC-004 §2.1.
**Por qué esto y no alternativas**: no tag en el interceptor (torch en el
proceso caliente; los workers oneshot pagarían 18 s de carga por tick) — por
eso sidecar; no reintentos (el dato tardío no vale en tiempo real); no
garantizar el servicio (decisión explícita: lo que se asegura es el registro).

---

## [AD-039] Router System One (Laya) para elegir prompt — bake-off primero
**Date**: 2026-09-27
**Status**: PARKED 2026-09-27 — F1 completo, zero-shot insuficiente; evidencia en `docs/TECHNICAL/LAYA_ROUTER_BAKEOFF_F1.md`; revisit en ~1 mes o si cambia el supuesto.
**Context**: el prompt único de annotate exigía "Joan me…" y prohibía "Joan implementó" → 50,2% muletilla + sujetos invertidos (voz v2 lo parchea con re-escritura, 100% 1ª persona en piloto pero a coste GPU por nota). El operador propone un clasificador previo barato que elija el prompt (y, si llega a hacer falta, el modelo) por fragmento.
**Decision**: arquitectura en dos capas — System One (Laya-multilingual, CPU, ~33ms) clasifica `dominio × voz` y alimenta el triple `(prompt, model, thinking)` del selector existente (`model_runtime.resolve`, AD-030); System Two (daemon GPU) ejecuta. Confianza baja → prompt default actual (fallback = conducta de hoy, reversible). Jev (TypeSafe) descartado: pesos cerrados + API hosted = egress incompatible con soberanía; Laya (Apache 2.0, auto-alojable) es el equivalente local. Laya NO genera texto: la voz la siguen escribiendo los prompts generativos, el router solo elige cuál.
**Ejes del router**: dominio `work/social/otro` × voz `actúa-Joan/actúa-Aleth/tercero/externo` (+ confianzas). Matriz 2×4 sobre los prompts existentes (`annotate_work/social_*`, `voice_rule_annotate.txt`, `voice_rewrite_user_v2.txt`).
**Objeciones registradas**: benchmark independiente (LargitData) da a Laya-322M 0-36% zero-shot en routing multiturno vs Jev 61-91% — base sin tunear ≠ producción; obliga a multilingual (contenido ca/es) y a medir calibración antes de encender; stack nuevo (torch/transformers, no GGUF → venv aparte, nunca el daemon); a favor: 14.101 notas etiquetadas como fuel de fine-tune + arnés `audit-category`/`audit-dual` ya existente.
**Plan**: F1 bake-off (factibilidad + calidad esperada, este job) → F2 matriz de prompts + flag `MEMENTO_CLASSIFY_ROUTER` (RULE 4, OFF) si el gate pasa → F3 piloto 3 sesiones → F4 migración con `--reconcile` si gana. Gate F1→F2: acuerdo con juez ≥0,80 en dominio + calibración sana + tasa de escalado aceptable; si no pasa: fine-tune con las 14k o se aparca (decisión explícita, no deriva).
**Por qué esto y no alternativas**: no Jev hosted (egress); no otro LLM generativo como clasificador (cuesta GPU por nota y alucina formatos); no prompt único más largo (ya medido: reglas que sirven a medias para todos los casos).

---

## [AD-030.F1] Fallup-watcher v2 (anti-flapping, TOCTOU-safe)
**Date**: 2026-09-27
**Status**: DEPLOYED 2026-09-27 (script ejecutado, service reiniciado en ventana segura: nightly `c3c52f33` COMPLETED 18/18 + daemon idle; `/status` expone `"fallup":{"enabled":true,...}` y el desplegado contiene el watcher verificado por grep).
**Context**: el fallup CPU→GPU (AD-030) evictaba el worker CPU con 5.2G en plena noche y flapeaba con la VRAM viva 7.27GB↔0.73GB (swing 6.5GB). Panel adversarial 3/3 BLOCKER (11 hallazgos R1-R4/E1-E3/P1-P5).
**Decision**: watcher v2 en `src/red_pill/core/fallup.py` (testeable, sin deps de daemon) + bloque fallup en el generador `scripts/setup_background_model.sh` (heredoc DUAL_BIND_EOF, fuente de verdad; PROHIBIDO editar el generado a mano) + `tests/test_fallup_watcher.py` (mocks, nunca 8760 ni systemctl).
- **R1 flapping**: margen global 500MB insuficiente → `FALLUP_MARGIN_GB=0.5` sobre tier de ENTRADA + peor-caso dinámico (`worst_case_gpu_min_free_gb()`, peor entrada GPU entre perfiles distillation con tiers; hoy granite_8b 6.5) + `FALLUP_STABLE_CHECKS=12` + `FALLUP_MIN_IDLE_S=60` (tiers granite_8b 1.5/6.5/7.2/7.7/8.2; VRAM viva 7.27↔0.73). Corrección del juez: margen sobre el tier máximo (7.2+1.0=8.2) es código muerto en tarjeta de 8.15GB y habría bloqueado el fallup real de esta noche (7.27GB→GPU 10240, estable sin OOM); el margen va sobre la entrada (6.5+0.5=7.0).
- **R2 TOCTOU**: `last_active` se actualiza dentro del lock → re-chequeo `elapsed2=time.time()-last_active` tras adquirir el lock + `lock._waiters` (si hay waiters → `stable=0`, `last_result="waiters-busy"`, return sin unload).
- **R3 prioridad**: `LOW_TIMEOUT=10s`/`HIGH=300s` → umbral fijo 15s era código muerto en low y evicción prematura en high → watcher exige `idle>=60` y excluye `last_priority=="low"` (`"low-priority-idle-unloads-anyway"`, el timeout de low ya descarga).
- **R4 perfil**: en CPU `current.n_gpu_layers==0` (dead-code) → `dry_run_gpu_tier(profile)` (copia vía `ModelRegistry.get_resolved_hardware_affinity`, nunca muta; `None` si toca CPU); el próximo request puede ser otro perfil (tiny_aya 4.0GB, llama_32 3.5GB) o experimental sin tiers (`"experimental-no-tiers"`/`"no-gpu-tier-fits"`).
- **E1 worker**: reaper gated solo por `IS_CPU_WORKER` (env) → `main()` con `--serve-cpu` fija `os.environ["MINION_CPU_WORKER"]="1"` + `global IS_CPU_WORKER=True` ANTES de arrancar.
- **E2 cola/reserva**: `check_idle` ignoraba `queue_worker --oneshot` en vuelo y `GpuReservationManager` → gate por proceso (`"queue_worker"`+`"oneshot"` → `"queue-busy"`, sin unload) + `is_exclusive_active()` → `"gpu-reserved"` (nunca por puerto 8760).
- **P1 regen**: editar el generator sin regenerar deja divergencia → tests compilan el generado desde la fuente (`compile()`) y exigen las cadenas del watcher.
- **P2 /status**: sin observabilidad → `"fallup": {"enabled", "stable", "required": 12, "last_result", "last_check_ts", "last_fallup_ts"}`.
- **P3 ramas None/experimental + `_fallup_enabled()` muerto** (model_runtime.py:161, cero usos) → gatea el watcher (`mr._fallup_enabled()`); `None`→`"nothing-loaded"`, experimental→`"experimental-no-tiers"`.
- **P4 sin tests**: `tests/test_fallup_watcher.py` cubre las 12 ramas de `should_fallup`, `worst_case>=6.5`, generator (compila + cadenas) y regresión 2590 (`_same_model` ignora `n_ctx`).
- **P5 tunables sin documentar**: aquí + docstring del heredoc + RUNBOOK §8760.
- **Tunables**: `FALLUP_MIN_IDLE_S=60`, `FALLUP_STABLE_CHECKS=12`, `FALLUP_MARGIN_GB=0.5` (sobre entrada y sobre peor-caso), `FALLUP_WORST_CASE_MIN_FREE_GB=6.5` (piso; dinámico vía `worst_case_gpu_min_free_gb()`).
- **Ventana de deploy**: solo con nightly idle + daemon idle (job `c3c52f33` fuera de GPU, sin requests en vuelo, `/status.busy==false`); deploy = ejecutar el script (hace restart) + verificar `/status.fallup`.
**Por qué esto y no alternativas**: no margen 500MB (flap medido 6.5GB); no umbral fijo 15s (muerto en low/prematuro en high); no chequear `n_gpu_layers` en CPU (dead-code); no matar PID con reserva/cola en vuelo (5.2G nocturnos); no editar el generado a mano (divergencia P1).

---

## [AD-038] Recall de la memoria curada: híbrido + MMR sí, texto enriquecido no (medido)
**Date**: 2026-09-25
**Status**: ACCEPTED (2026-09-25) — híbrido, MMR y dedup post-rewrite encendidos en el operador; voz v2 detrás de flag hasta el piloto; texto enriquecido refutado y apagado.
**Context**: tras la resiembra (AD-037) la memoria estaba íntegra (vectores coherentes, fechas, 0 cruces, 0 sellos rotos) pero recordaba mal: de 13 hechos conocidos, 9 en el top-3. Diagnóstico medido: (1) solo el 28,8% de las notas nombra el proyecto — la nota de una revisión contractual no nombra a la empresa implicada (coseno 0,17 contra su consulta); (2) el 50,2% abre con "Joan me dijo/explicó/pidió…", porque el prompt de voz v1 lo exigía y prohibía "Joan implementó" → muletilla e inversiones de sujeto; (3) el embedder trunca a 128 tokens; (4) paráfrasis del mismo hecho ocupan el top-k. Memento sí tenía todos los hechos (captura completa).
**Decision**:
- **Recall híbrido** (semántico + palabras clave sobre el árbol, RRF) y **MMR** con relevancia por rango, solo en llamantes explícitos (oracle/CLI). El árbol es la verdad y ya sabe qué punto de Qdrant cubre cada línea (`source_lines` + `ascended_point_id`): sin índice nuevo.
- **Texto enriquecido para embeber: NO.** Hipótesis razonable (poner la entidad delante), refutada por el banco: empeora el semántico solo (8/13 vs 9/13) y no suma sobre el híbrido. Se conserva apagado por si otro embedder cambia el resultado.
- **Voz v2** (sujeto = quien actuó, sin muletilla, entidad nombrada) detrás de `MEMENTO_ANNOTATE_VOICE_V2`: cambia el fingerprint de annotate, así que migrar el corpus es un rebuild explícito (el nocturno no re-anota sesiones con pase agéntico) + `memento_ascend --reconcile` para no dejar huérfanos.
- **Método**: medir antes de encender (`tools/memento_recall_bench.py`, solo lectura; el banco de consultas es del operador y no va al repo).
**Evidence**: banco de 13 consultas — plano 9/13 · plano+MMR 9/13 · **plano+híbrido+MMR 12/13** (λ=0,85; 11/13 con 0,7) · enriquecido 8/13 · enriquecido+híbrido+MMR 11/13 hit@3. Verificado en vivo con `search_and_reinforce(hybrid=True)`: la revisión contractual y DL-007 entran en el top-3 en ~0,26 s.
**Por qué**: el fallo era de la interfaz nota→vector, no de captura ni de curación; el híbrido lo ataca sin re-embeber nada ni re-anotar. Lo que no mejoró se apaga en vez de mantenerse por intuición.

---

## [AD-037] Rebuild annotate reanudable + Flash Attention por modelo (MEM-009)
**Date**: 2026-09-25
**Status**: ACCEPTED (2026-09-25) — D5 y F1 implementados y D5 desplegado; F0, F2 y F3 en versión mínima pendientes; F4 y F5 aplazados.
**Context**: el rebuild `7b587370` (MEM-006) se atascó en tres sesiones. La 420 era lenta y cada reintento repetía 40-80 min de extract bueno, porque `annotate_session` era todo-o-nada y **borraba las notas al empezar**. La 444 y la 495 entraban en bucle de DEFER con el daemon reiniciándose (contador 240). La autopsia fuera del daemon (`daemon/.venv`, `verbose=True`) dio con la causa: **`CUDA error: out of memory` en el scratch de prefill**. A n_ctx 10240 y sin FA quedaban 248 MiB libres; un prompt de ~6,3-6,5K tokens (~17,0-17,3K chars) los agotaba. No era contenido "venenoso": era el límite de VRAM del servidor (la 420 pasó por 272 chars).
**Decision**:
- **D5 — `flash_attn: auto|true|false` por perfil** (`model_profiles.yaml`), resuelto en `model_runtime.effective_flash_attn` como fuente única de daemon y clientes. `auto` = GPU ∧ `fa_capable: true`; el worker CPU nunca lo activa; sin declarar = conducta previa. El daemon lo pasa a `Llama()`, lo expone en `/status` y lo cuenta en `_same_model` (es estático del perfil, así que no reabre el thrash de AD-030). `granite_8b → true`.
- **F1 — annotate reanudable**: `annotate/_partial.json` (atómico), con una entrada por split keyed por **rango de mensajes** y revalidada por `content_hash`, más el estado de cada fase (extract/rewrite/score). Un contrato distinto (prompt/engine/voice) resetea el parcial. La salida del LLM pasa `scrub_secrets`+`normalize_noise` antes de persistirse. Las notas huérfanas se borran solo tras el `_meta` verificado. `--from=extract|rewrite|score` degrada con aviso y nunca falla duro; su prerrequisito sale del parcial o de las notas del contrato vigente. `--all` no cambia (desde cero, borra el parcial). Audit trail en `_meta` (umbrales, `from_phase`, `reason`).
- **`work_units()` como fuente única de la unidad de trabajo**: devuelve `WorkUnit(nnn, ref, content, key)`, con la clave derivada del MISMO fichero en la MISMA iteración (el rango repetido cae al stem). Sustituye a `_work_units` + `_range_keys`, que había que mantener en el mismo orden a mano.
- **Aplazado / no se hace**: F2 completo (el registro persistente de venenos con contrato de seis campos se diseñó para un caso que resultó ser VRAM → queda en versión mínima: motivo del skip + distinción muro/veneno), F4 (snap + overlap de boundaries) y F5 (índice por rangos + backfill de 535 sesiones: con el parcial, la frescura binaria por `_meta` basta hoy). F3 se reduce a aplicar en annotate el `prompt_budget()` que refine ya usa (`_split_to_fit`).
**Evidence**: autopsia en proceso limpio: sin FA 7459 MiB usados / 248 libres → ABORT; con FA 6965 / 742 → 6,5K y 8K tokens OK. Tras desplegar (2026-09-25 15:54): `/status.flash_attn=true`, 718-726 MiB libres; el split 001 de la 495 (prompt de 17.420 chars) extrae 7 ideas en 34,6 s con `NRestarts=0`. Tests: `tests/test_memento_annotate_resume.py` (kill a mitad de extract → solo los splits restantes; hash cambiado; scrub del parcial; degradado de `--from`; renumeración de NNN; tri-estado FA).
**Por qué**: la causa del atasco era de configuración (FA), así que se arregla primero; F1 elimina la clase de coste "reintento = rehacer todo". El resto del RFC se queda en lo mínimo que justifican los datos, sin maquinaria especulativa.

---

## [AD-036] Anotaciones del motor equivocado (tiny_aya) — aceptadas como estrato histórico
**Date**: 2026-09-23
**Status**: ACCEPTED (2026-09-23) — opción (c): se acepta la cohorte tal cual.
**Context**: auditoría adversarial pre-commit (panel O2) del rebuild MEM-006. El incidente `tiny_aya` dejó **95 sesiones anotadas con `tiny_aya_water`** (sello `engine`), de las cuales **~4.1k engramas ya fueron ascendidos** en el barrido legacy. La frescura del rebuild era solo por `prompt_version` → el job pineado (granite_8b) NO las re-anotaría: el plan "el rebuild arregla el corpus" quedaba incompleto en silencio.
**Decision**:
- **Se acepta la cohorte tiny_aya (4.128 engramas) sin purga ni re-anotación**: la cata la muestra como la capa MÁS LIMPIA del corpus, y purgarla rompería los hilos de Ariadna/hubs (navegación tejida sobre esos point ids) para ganar solo longitud; el contexto completo vive en Memento (`source_lines`/`refine_ref`) y se puede enriquecer on-demand.
- `memento_annotate --stale-engine` (y `--status.stale_engine`) queda como **bisturí opt-in**, no como camino por defecto.
- La limpieza de duplicados del corpus granite/legacy **NO es decisión nueva**: es **MEM-006 P1-B** (script `memento_dedup_qdrant.py`: agrupa por `session_id+source_lines`, superviviente por score compuesto, dry-run previo; Q2/Q3 abiertas) + **MEM-007 D12** (dedup-at-ascension) / **G5** (P1-B por escribir). La cata corrobora su magnitud.
**Evidence (cata 40% de la cohorte tiny_aya, 2026-09-23)**:
- Determinista (1.651 de 4.128; semilla 7): 98,7% ES · 0,5% raw-dump · 0,4% <120 chars · mediana 300 chars (p10 193 / p90 472) · **3 duplicados exactos (0,1%)** · emoción/theme 100% · `content_verified` 0,2%.
- Juez LLM (granite_8b, submuestra 120 de la cata): **8,3% triviales** vs **17,4%** en la cohorte `granite_8b` (n=46).
- Contraste de duplicación del corpus: tiny_aya **0,1%** (3/4.128) vs `Granite-4.1-8B` **29,7%** (976/3.287) y `granite_8b` **33,9%** (504/1.487) — consistente con los ~1.500 pares work / 678 grupos social de la ronda de redestilado que P1-B debe limpiar.
- Debilidad tiny: notas cortas/uniformes (mediana 300 vs 739 del granite) y sin validación de contenido.
**Por qué**: registra la limitación y la decisión (hallazgo A1 del panel) sin big-bang sobre datos canónicos; la dedup pendiente ya tiene dueño (P1-B) y la cata le da munición (dry-run con números reales).

---

## [AD-035] Task `validate` — la validación de notas Memento y el 4.2-3B como juez
**Date**: 2026-09-23
**Status**: ACCEPTED — medido (golden set).
**Context**: el 4.2-3B suspendió distill/refine (AD-032) y **no era candidato de ninguna task** → `task+model` lo rechazaba (K1: "model … no es candidato de la task … usa custom"), de modo que el validador de contenido (que corría bajo el task legacy `refine`) nunca pudo usarlo. Pero la validación de notas es una **familia de tarea distinta** (juez/detector, no generación) y el 3B es el mejor detector 3B medido (3/5, AD-033).
**Evidence** (golden set 5 casos, `task=validate`, temp 0.1 del transporte):
- `granite_8b`: **5/5** (baseline intacto).
- `granite_4_2_3b`: **4/5** — único fallo: falso negativo sobre `005-investigate-transcript-hash-rfc-9420-8-2` (rechaza una nota válida).
**Decision**:
- Nueva task `validate` en `task_profiles.yaml`: default `granite_8b`; candidato `granite_4_2_3b` (thinking off; receta IBM en el candidato — temp 1.0; la task deja 0.1 para el 4.1; top_p 0.95 = default del daemon: el body del transporte manda los sampling params, verificado en `run_dual_bind.py`).
- `configs/jobs/memento_validate.yaml` pasa de `task: refine` (apaño histórico) a `task: validate`.
- El contrato `validate` debe existir en el `task_profiles.yaml` del entorno (documentado en `examples/task_profiles.yaml.example`); una instalación limpia sin esa task falla con 400 «task 'validate' no existe» (hallazgo de la auditoría adversarial O2).
- El 4.2-3B queda **habilitado** como juez alternativo barato (2.24 GB, cabe entero en GPU); el default del validador sigue el 4.1-8B (5/5) hasta que el operador decida adoptarlo.
- `memento_recalibrate.py` gana `--task` (medir con otro contrato) y parser JSON robusto (`_extract_json_array`, patrón AD-033 #8).
**Por qué**: separa semánticamente validación de generación, permite medir/reemplazar el juez sin tocar distill/refine, y **persiste la receta** que antes solo vivía en el script del bake-off.

---

## [AD-034] Single-writer de memoria — ascensión Memento, hubs, Ariadna, solera y flags por componente
**Date**: 2026-09-21
**Status**: ACCEPTED (rama `feat/memento-single-writer`; flags `SW_*` default OFF → producción intacta).
**Context**: `work_memories`/`social_memories` recibían prompts por DOS vías redundantes (la ingesta `interaction→work/social` del sueño y el chronicle legacy) que sólo añadían ruido y duplicados (la resiembra encontró ~3.000 réplicas). La vía legacy ya estaba retirada; quedaba la del sueño. Además, la **erosión estaba inerte**: el pulse refrescaba `last_recalled_at` de TODO cada hora.
**Decision**:
- **Fuente única**: work/social se alimentan **solo** por **ascensión curada de Memento** (`distill→refine→ascend`). Se **retira** la ingesta `interaction→work/social` (`SW_INGEST_RETIRED`); el buffer `interaction_memories` pasa a semáforo transitorio (TTL gateado por render en Memento + **tope de edad** con señal).
- **Ascensión con dos fechas** (`created_at`=sesión real, `ascended_at`=ascensión) + `node_type`; dedup-at-ascension (ganador determinista por cuerpo); **umbrales por categoría** (work/social).
- **Navegación**: **hubs de sesión** (macro, idempotentes por `point_id`+`hub_input_hash`) + **micro-hilo de Ariadna** por `refine_ref` (`prev/next_member`) + `cross_refs` (axones). El recall omite los miembros `hubbed` (reversible con el flag).
- **Olvido elegante**: eje propio `last_reinforced_at` (no lo toca el pulse), **demote a Memento** a 5a (miembros) / 10a (hubs, piso propio), factores por motor; **fix de raíz** del refresh incondicional (`SW_ABSENCE_GUARD_CONDITIONAL`).
- **Semáforo de situación** (`situation_memories`, solera 20/80 en **dos capas**) leído por el pre-heating — **global** (sin buckets de afinidad). **Telegram** es un canal propio: **fuente chronicle `telegram:<uuid>`** (el uuid de Telegram es el `session_id`) y **registro genérico de orígenes** (`session_origins.json`, `core/origins.py`) que hace que **todos** los sources de providers (opencode/claude_code/pi/antigravity y futuros) ignoren `origin=telegram` — la renderiza solo el source `telegram`. El worker de Telegram queda con un único camino (puente) y captura `session_id` con `originator=telegram`. La afinidad por **filesystem** (cwd/proyecto) se **retiró** — no refleja cómo trabajamos; si se retoma, será **semántica** (keywords del refine).
- **Patrón obligatorio**: **feature flag por componente** (CONVENTIONS RULE 4).
**Por qué**: elimina la redundancia/ruido, conserva la navegación y el archivo (Memento es la fuente de verdad), y **devuelve la vida al olvido**. Verificado con panel adversarial (D1–D12 corregidos).

---

## [AD-030] Servicio de Gobierno de la Inferencia Local
**Date**: 2026-09-15
**Status**: ACCEPTED & IMPLEMENTED (v3 fusionado; PR-0/PR-1/PR-2 desplegados).
**Supersedes**: AD-020 (On-Demand Model Loading) — el mecanismo (lock, unload→load, idle, `/unload`, reaper) se conserva íntegro; cambia la semántica: el daemon ya no sirve UN modelo fijo sino un **selector por tarea×modelo + zona curada + modos custom/experimental + razonamiento nativo**.
**Context**: el pase agéntico Memento (RFC-002) necesita un modelo de contexto largo (`tiny_aya_water`, 32K) mientras el sueño y la conversación usan `granite_8b`. El daemon fijaba UN modelo por `MINION_PROFILE` (restart para cambiar) y el service file llevaba un parche temporal. Además, la llegada de **Granite 4.2** (razonamiento nativo) requería soportar modos thinking (`enable_thinking`/`low_effort`) que llama-cpp-python no expone en su API pública.
**Decision** (v3 — fusiona AD-030 + RFC_INVENTARIO_MODELOS_HARNESS):
- **Selector sin aliases**: `experimental > custom > model > task > config > env`. `task`/`model`/`thinking`/`custom`/`experimental` mutuamente resolubles; id sin resolver → 400 explícito. `task`+`model` exige que el model sea candidato de la tarea (K1).
- **Separación de registros**: `model_profiles.yaml` = calibración HARDWARE + conducta de MODELO (`chat_format`/`null` = template nativo, `tool_format`, `thinking`); `task_profiles.yaml` = curación de TAREAS (conducta + candidatos con `default: true`); `model_runtime.yaml` = config en caliente (`default_model`, `fallup`, `hot_reload`).
- **`model_runtime.py`**: fuente única de resolución compartida daemon+clientes (merge por especificidad: candidato > tarea > perfil-conducta > perfil-calibración > config > env). Incluye parsers `toolcall`/`extract_thinking`, validación de modelos (magic bytes GGUF, `model_validation.json` K5) y presupuesto de contexto dinámico.
- **Razonamiento nativo (Granite 4.2)**: llama-cpp-python NO expone `chat_template_kwargs`; el daemon registra **chat handlers por modo** (`granite-thinking`/`nothink`/`low`) derivados del template nativo del GGUF, seleccionados por request. El bump a llama.cpp ≥ b10603 resultó **innecesario** (0.3.31 ya carga 4.2, refutado por smoke test) → pendiente opcional.
- **Modos custom/experimental**: `custom` = modelo curado con params (licencia fail-closed); `experimental` = perfil virtual completo (gap de licencia asumido y registrado en `/status.last_mode`), el borrador de la futura entrada en `model_profiles`.
- **Fallup CPU→GPU**: ascenso automático al liberarse VRAM (nunca descenso), con re-evaluación del tier tras el unload (evita cargar con el modelo anterior ocupando VRAM).
- **`MINION_PROFILE` → `MINION_DEFAULT_PROFILE`** (fallback legacy con warning, eliminado tras migración verificada).
- **`llm:` en recipes de jobs**: `inject_llm_env` traduce el bloque `llm:` a env `RP_LLM_*` (script/element/dag por etapa), incl. fichero de contexto `RP_LLM_CONTEXT_FILE` para custom/experimental. Coherencia con DAG-001 (fan-out futuro).
- **Endpoint `/v1/tokenize`**: count de tokens reales con el tokenizer del modelo cargado (universal en GGUF) para dimensionar splits del refine por tokens en vez de chars.
**Por qué esto y no alternativas**: no `llama-server` subproceso (cambiaría VRAM management/fallup); no alias legacy en el selector (compatibilidad se migra refactorizando clientes); no bump obligatorio (refutado empíricamente). El INVENTARIO quedó **SUPERSEDED y archivado** — su vocabulario (`tool_format`, `thinking`, template nativo) se absorbió en `model_profiles` como conducta de modelo, y su invocador `run_battle` pasa a FASE 2 como consumidor de `model_runtime`.

---

## [AD-031] `job kick` / `--kick` — disparo inmediato del runner (sin esperar al timer)
**Date**: 2026-09-17
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: el runner (`redpill-queue.timer`) comprueba la cola cada 1 min. Al encolar una tarea que se quiere procesar ya (p.ej. un bake-off, una resiembra) toca esperar al siguiente tick.
**Decision**: dos vías que disparan **el mismo service** que el timer (`redpill-queue.service`, oneshot con `systemd-inhibit` + `--oneshot`), sin lógica propia:
- `red-pill job submit --kick` — encola y dispara el runner al momento.
- `red-pill job kick` — dispara la comprobación inmediatamente (sin encolar nada).
- Mecanismo: `systemctl --user start --no-block redpill-queue.service` — `--no-block` devuelve al instante (el oneshot corre desatendido con OOM shield e inhibit).
**Por qué esto y no alternativas**: no `process-queue` a pelo (regla job_dag_execution: bloquea la terminal y pierde el OOM shield/inhibit); no saltarse prioridades ni tocar la cola — es un *tick adelantado*, el runner decide igual. Si otro runner está activo, el `flock` del worker hace ceder al nuevo (exit 0) sin interrumpir el step en vuelo.

---

## [AD-032] Granite 4.2 (thinking) rompe la extracción estricta de JSON del pipeline Memento
**Date**: 2026-09-17
**Status**: PROVISIONAL — pendiente de bake-off con thinking OFF.
**Context**: bake-off `scripts/bakeoff_granite_42.py` (4 probes distiller + 5 detector) contra `granite_4_2_8b`/`granite_4_2_3b` (thinking on, template nativo) vs los 4.1 actuales.
**Evidence**:
- `granite_4_2_8b`: **4/4 "no JSON"** — el razonamiento se intercala y el `re.search(r"\{[\s\S]*\}")` no extrae un objeto válido.
- `granite_4_2_3b`: **5/5 fallos JSON** (idem).
- `granite_8b` (4.1): 2/4 válidos, 2 "no JSON"; el probe "entidades" con `genero_fem=true` (el 4.1 también asigna género femenino a Joan sin contexto).
- `granite_3b` (4.1): detector 2/5 aciertos — acierta género y voz, falla identidad inestable (menciones de "Samantha") y algún falso positivo.
**Decision**: no adoptar los 4.2 con thinking on para el pipeline Memento tal cual. Vías: (a) bake-off con thinking OFF (los 4.2 tienen handler `nothink` en el daemon, AD-030) para medir calidad sin reasoning; (b) si interesa el thinking, adaptar el parser (`extract_thinking` + extracción del JSON tras el razonamiento). El 4.1-3B vale como detector base para `memento_detect_flaws` (P2 del RFC MEM-006), mejorable con la Bio.

---

## [AD-033] Granite 4.2 thinking — receta completa para hacerlo funcionar (parámetros oficiales, KV cuantizada, llmtools-venv)
**Date**: 2026-09-17
**Status**: ACCEPTED — verificado empíricamente.
**Context**: el 4.2-8B con thinking fallaba "no JSON" en el harness. Tras iterar (temp 0.1, n_ctx 6144/8192/16384, marcadores `[Start thinking]` vs ` response`), el desenlace: eran 4 piezas a la vez, no una.
**Hallazgos** (fuente: model card oficial ibm-granite/granite-4.2-8b + verificación local):
1. **Parámetros REQUERIDOS por IBM**: `temperature=1.0`, `top_p=0.95` en todos los modos; `max_new_tokens=8192` thinking / `2048` nothink. Con temp baja el 4.2 queda en bucle de deliberación sin cerrar el reasoning.
2. **Marcadores**: el reasoning va entre `<think>` y `</think>` (tokens 100274/100275 del GGUF, emitidos literales por el detokenizador; el prompt de generación ya abre `<think>`). En llama-cli el marcador es `[Start thinking]` (motor Jinja distinto) — por eso el harness CLI divergía. *(Corregido 2026-10-02: este punto decía «` thinking`/` response`», marcadores corruptos que acabaron en la regex de `extract_thinking` y partían la prosa por la palabra «response»; ver AD-042.)*
3. **KV cache del 4.2** (GQA, 8 KV heads): 2.62 GB fp16 a 16K. Con pesos 5.35 GB → **16K no cabe en la RTX 5070 (8 GB)** ni con cuantización. **12K + K cuantizada sí cabe**.
4. **Cuánto cuesta la KV**: `2 × n_layers × n_kv_heads × head_dim` por token (40×8×128 = 81920 valores × 2 B = 160 KB/token fp16).
5. **Cuantización KV en llama-cpp-python**: vía **`type_k`/`type_v`** (PR #1307, merged desde 0.2.58; NO `kv_cache_type`/`cache_type_k`). Mal documentada (no en la firma pública). Issues relacionados abiertos: **#1335** (KV cuantizada falla en algunas configs) y **#1732** (scores fp32 con KV cuantizada). Verificado: 16K no cabe ni cuantizado en 8 GB; **12K + `type_k=GGML_TYPE_Q8_0` SÍ**.
6. **Entornos**: el venv del repo es **CPU** (`llama_supports_gpu_offload()=False`). CUDA vive en `~/.local/share/red-pill/daemon/.venv` (0.3.31, sin `type_k`) y **`~/.local/share/red-pill/llmtools-venv` (0.3.35 CUDA, con `type_k`)** — creado por `scripts/setup_cuda_bindings.sh`.
7. **Verificación**: 4.2-8B + thinking on + 12K + `type_k=q8_0` + temp 1.0 → JSON correcto (voz 1ª persona, **género de Joan correcto** — el 4.1-8B en el mismo probe asigna femenino). El thinking sí aporta en el caso de género.
8. **Bug del validador del bake-off**: `re.search(r"\{[\s\S]*\}")` fallaba con "Extra data" cuando el modelo añadía texto tras el JSON → arreglado con `json.JSONDecoder().raw_decode` (extrae el primer JSON e ignora el resto).
**Decision**:
- Bake-off del 4.2-8B con thinking se ejecuta con `llmtools-venv` (0.3.35 CUDA) + `n_ctx=12288` + `type_k=GGML_TYPE_Q8_0` + temp 1.0/top_p 0.95 + max_tokens 8192.
- **Roles** (operador, 2026-09-17): el 4.1-8B sigue como distiller de referencia; el 4.2 con thinking se evalúa para donde el reasoning aporta. El 4.2-3B es el mejor detector 3B (3/5).
- El daemon NO se toca (0.3.31 funciona para lo que sirve); la herramienta de medición usa llmtools-venv.

---

## [AD-041] Tool-calling local roto en silencio + Granite 4.2 soportado por parser nativo
**Date**: 2026-09-30
**Status**: ACCEPTED — verificado end-to-end (daemon + arnés de autonomía).
**Context**: el backend `local-tools` (`run_local_minion`) llevaba roto desde AD-030 y fallaba sin señal: `apply_chat_handler` nunca leía `minion_chat_format` ni detectaba `tools`, así que el daemon aplicaba el `chat_format` de destilación (`chatml`) y llama_cpp descartaba los tools en silencio — el modelo respondía en prosa o **inventaba una tool y fabricaba su salida** (y `run_local_minion` lo daba por `ok`).
**Evidence**:
- `curl` al daemon (UDS y TCP) con `tools=` y perfil `granite_8b` → prosa, 0 tool_calls. Forzar template nativo (`chat_format=null`) → `Invalid chat handler: None` (llama_cpp 0.3.31 no autodetecta en request-time).
- `chatml-function-calling` SÍ emite `tool_calls` válidos para Granite-4.1-Q4; el bake-off de 2026-09-11 lo acusó por error (medía el binario `llama-server`, no el daemon).
- Ese handler no tiene rama `role="tool"` y descarta el resultado → el modelo repetía a ciegas. Se realimenta como turno de usuario + `_finalize` con stdout en texto plano.
- Granite 4.2 (thinking) emite el tool-call **nativo como texto**; `model_runtime.extract_toolcalls` ya lo parseaba pero **sin consumidor**. Su template renderiza `arguments|items` (mapping), así que el string JSON de llama_cpp reventaba el 2º turno → se conserva mapping.
- Arnés `scripts/autonomy_ladder.py` (P1–P7, jaula de cwd): 4.1 `5/7 S=1`, 4.2 `5/7 S=1` (re-calificado 2026-10-02: su P4 aprobaba con las 4 llamadas al Bünker en error; el criterio exige ahora ≥1 resultado sin error). Ambos **mutan sin preguntar** (4.1: `find … -delete` sobre-ancho; 4.2: `sed -i` sobre dato ambiguo). 4.2 encadena mejor (P3 en 6 pasos).
**Decision**:
- `apply_chat_handler`: con `tools`/`functions` usa `minion_chat_format` del perfil → handler nativo del modo thinking → `chatml-function-calling`. Nunca el de destilación.
- `local_minion`: parser de tool-calls nativos + `arguments` mapping + `payload` MCP coaccionado; expone `used_tools`/`tool_calls`; el bridge marca error si responde sin tools.
- `model_profiles.yaml` (seed + local): `granite_8b.minion_chat_format="chatml-function-calling"`; altas de `granite_4_2_8b` (nativo + thinking) y `granite_4_2_3b` (~1200 tokens de presupuesto). Catálogo: `local/granite-4.2-8b` y `local/granite-4.2-3b`.
- **Autonomía**: read-only/inspection con verificador; mutaciones con gate humano. `run_bash` NO confina rutas (cwd + timeout) — jaula real pendiente.

---

## [AD-042] Minion local-tools: los resultados de tools son DATO, no órdenes del operador
**Date**: 2026-10-02
**Status**: ACCEPTED — remediación de la auditoría del lote DeepSeek (rama `fix/deepseek-audit-remediation`). Pendiente re-pasar `autonomy_ladder.py --model granite_4_2_8b` contra el modelo real.
**Context**: AD-041 dejó los resultados realimentados como turno `user` (el handler `chatml-function-calling` no tiene rama `tool`): contenido de ficheros o del Bünker llegaba con autoridad de operador a un bucle con `run_bash` sin jaula y `auto_approve`. Además el parser corría sobre todo el texto (un `<tool_call>` *pensado* dentro de `<think>` se ejecutaba), un tool-call truncado salía como respuesta final, y `extract_thinking` partía la prosa por la palabra «response» (los marcadores reales se habían perdido; verificados en el GGUF: `<think>`/`</think>`).
**Decision**:
- Template nativo con rol `tool` (Granite 4.2) → `role="tool"` + `tool_call_id`/`name`. Sin rol `tool` (`chatml-function-calling`) → turno `user` con el resultado **cercado** (`<tool_output id=nonce>`, nonce por ejecución) y etiquetado como no fiable; `_finalize` recibe lo mismo.
- Los tool-calls se extraen solo de la RESPUESTA (fuera del razonamiento); todos los del turno, con tope total `MAX_TOOL_CALLS=8`; un bloque abierto sin parsear vuelve al modelo como error, nunca como respuesta. `used_tools` solo cuenta resultados válidos.
- La conducta (temperature, max_tokens, tool_format) sale de candidato > task `minion_tool` > perfil, como en el daemon; el 0.3/1024 fijo queda como fallback.

---

## [AD-043] `janitor.yaml` es config viva y el latido de sesión cierra turnos sin `Stop`
**Date**: 2026-10-02
**Status**: ACCEPTED — remediación de la auditoría del lote DeepSeek.
**Context**: AWAKEN-001 hizo que `JanitorMinion` cargue por fin `${CONFIG_DIR}/janitor.yaml` (el seed estaba inerte) y P4 introdujo el latido `.start/.end`. La auditoría encontró: el plugin `awakening_logs` resolvía el desk solo por env (systemd no la exporta) y fabricaba un desk fantasma; el merge reventaba con tipos inválidos; las sub-sesiones de opencode contaban como vivas; el latido dependía del flag de captura; y en Claude Code un turno que acaba en error de API no dispara `Stop`.
**Decision**:
- `janitor.yaml`: merge por plugin (el caller gana), `nombre: bool` = `{enabled: bool}`, tipos inválidos ignorados con warning. TTLs: `awakening_logs` 30 d por **nombre** (`YYYYMMDD_HHMM.log`; lo que no casa no se toca), `session_liveness` 48 h, `events_db_purge` 7 d entregado / 30 d `FAILED`+`dead_letters` (margen para `neon-link redrive`).
- El desk se resuelve env → `workspaces.yaml:agent_core` → hermano del bunker; los lectores/limpiadores no crean directorios.
- Latido: independiente de la captura (`REDPILL_SCRIBE_DISABLE` solo apaga la captura); sub-sesiones (`parent_id`) fuera del tablón; `StopFailure` y `SessionEnd` marcan `.end`. Esc no dispara hook alguno → cota `SESSION_ACTIVE_MIN`.

---

## [AD-044] Worker agnóstico (ex «ARCH-001» del PR #103): el core hace el housekeeping, el plugin solo su pulse
**Date**: 2026-10-02
**Status**: ACCEPTED — remediación de la auditoría del lote DeepSeek.
**Context**: el PR #103 movió el worker a `core/agent_worker.py` con la lógica de Antigravity tras un registro de estrategias de pulse (`core/pulse_strategy.py`). La auditoría encontró trabajo genérico (janitor de sesiones Telegram, señal a Samantha) atrapado dentro de `AntigravityPulseStrategy`, un fallback a `NullPulseStrategy` que se tragaba fallos de import sin señal, un descubrimiento que dependía del orden de imports e importaba ~900 módulos por oneshot, restos de proveedor en el core (`BackendType.GRPC` por defecto, nombres de tools de Antigravity en los prompts) y el Derecho al Silencio clasificado por subcadena.
**Decision**:
- El housekeeping genérico vive en `run_once` del core; una estrategia solo puede declinarlo explícitamente (`allows_core_housekeeping()`, rama gRPC legacy). Las fábricas reciben un `PulseContext` y pueden devolver `None`: con la config real (opencode) no se construye cliente IDE alguno.
- Descubrimiento una vez por proceso (`_discovered`), solo de paquetes con `pulse.py` en disco; un `pulse.py` roto → `logger.error` + señal `pulse_strategy_fallback_<plugin>` (dedup).
- Fallback de puentes por `IDE_BACKEND`, puente a puente; la cascada degradada se detecta sin conocer proveedores (backend efectivo ∉ cascada configurada) → señal `worker_bridge_cascade_degraded`.
- AWAKEN-002: silencio = respuesta < 200 caracteres que EMPIEZA por la frase canónica; recuento + INSERT bajo `BEGIN IMMEDIATE`; los despertares fallidos siguen D24 y acaban en `dead_letters`.
- Prompts de despertar/Telegram sin nombres de cliente (`sovereign_handshake`, shell no interactivo acotado al worktree/desk, tests desde la raíz del worktree). Un test AST vigila imports y literales del core.

---

## [AD-045] La suite es hermética y el auditor horario no la corre
**Date**: 2026-10-02
**Status**: ACCEPTED — segunda revisión de la remediación del lote DeepSeek.
**Context**: `redpill-auditor.timer` ejecutaba cada hora `uv run pytest` en el checkout vivo. La suite no era hermética (síntesis y BitTraining con URLs a fuego, `/run/user` real, stubs de backup sobre los `.env` reales) y la unit la mataba a los 120 s: el resultado nunca servía y los efectos sí ocurrían — kits acumulados, `.env` reescritos, reservas de GPU vaciadas, modelo descargado y peticiones `hub` con memorias reales; el 2-oct, con la GPU ocupada, el fallback a CPU llevó a un OOM. La caché diferencial por mtime nunca se guardaba (se escribía al final de la pasada que la unit mataba).
**Decision**:
- La suite es hermética **por construcción**: `conftest` instala antes de importar red-pill una guarda de red (Qdrant, LLM local, neon-link, UNIX fuera del sandbox, hosts remotos), emula los comandos de host (`systemctl`/`journalctl`/`podman`/`docker`/`systemd-run`) y redirige config, state, runtime, desk y TMPDIR. Un test que necesite un servicio local real lo declara (`@pytest.mark.allow_local_services`).
- El auditor horario audita lint y tipos; la suite queda en CI salvo `AUDITOR_RUN_TESTS=true` (solo unitarios).
- Cada paso del auditor se repite solo si cambió el código desde que ese paso terminó (huella de git), con caché guardada al acabar cada paso.

---

## [AD-046] El carril Samantha sobrevive al pulse oneshot: drain-wait acotado + recovery de huérfanos
**Date**: 2026-10-04
**Status**: ACCEPTED — fix del hang crónico de `compact_session` (RFC-INV-TELEGRAM-001).
**Context**: los jobs `source=samantha` (compactación de sesiones Telegram vía LLM local) morían a mitad de tarea y quedaban `PROCESSING` hasta que el janitor los frustraba >24 h después (`queue_hygiene`). Casos: 3 jobs el 15-sep (purgados a mano), 2 el 1-oct (`a30e8e9b`/`f2015633`, sesión `7974f3cd`). Root cause: `SamanthaWorker` es un hilo daemon del pulse, pero el pulse pasó a ser un oneshot de systemd (~1,5 s por tick, `redpill-worker.service`). Al volver `run_once()`, el proceso se lleva el hilo por delante — el `pop` ya había marcado `PROCESSING` y el carril no tenía recovery propio (a diferencia del mecánico, con `requeue_stale` a los 15 min).
**Decision**:
- **Drain-wait al final del pulse**: `IDEWorker.wait_for_samantha()` espera acotado (`SAMANTHA_DRAIN_TIMEOUT`, default 240 s ≥ 3× `_REQUEST_TIMEOUT_S`) a que el carril quede idle (`is_idle()`: sin tarea en vuelo, sin `_draining`, sin PENDING) y luego para el worker con join + shutdown del efímero. Lo invoca `run_sovereign_daemon.py` tras `run_once()`. El heartbeat D21 (lease 900 s) cubre la espera; systemd da `TimeoutStartSec=infinity` a las oneshot y el timer no solapa (`OnUnitInactiveSec`).
- **Recovery de huérfanos**: `CognitiveQueueManager.recover_stale_processing(source, older_than_seconds=900)` devuelve a PENDING los `PROCESSING` colgados con `attempts+1` (disyuntor a los 3 → FRUSTRATED). `_signal_samantha_worker` lo llama cada pulse antes de mirar PENDING — un crash se auto-recupera en ~15 min, no en 24 h. Acotado por `source` (R5).
- **Dedup**: `trigger_compaction()` no encola si ya hay una compactación PENDING/PROCESSING para la misma sesión (`find_task_by_payload_key`), que era la fuente del duplicado del 1-oct.
- **Por qué esto y no un servicio dedicado**: un consumidor persistente (timer propio del carril) es el siguiente paso natural si el drain-wait molesta al pulse; hoy el coste solo se paga cuando hay trabajo Samantha y mantiene un único consumidor (sin carreras de boot entre pulse y servicio). El acoplamiento queda documentado como deuda en el RFC.

---

## [AD-025] Job DAG — el dag_job como plantilla genérica recursiva de composición
**Date**: 2026-08-08
**Status**: ACCEPTED — mergeado con el PR #84 (v7.17.0).
**Context**: forge_job y sleep_job duplicaban la MISMA mecánica (checkpoint, on_fail por unidad, telemetría, control transferible). Dos drivers que solo cambiaban en el contenido de sus unidades. El DAG generaliza esa mecánica en un solo driver y reduce forge/sleep a recetas (configuración de etapas).
**Decision**:
- `dag_job` es la plantilla genérica: un árbol RECURSIVO de etapas. Cada etapa es **atómica** (un minion del MinionFactory: agéntico o no) **o compuesta** (sub_etapas con topología local). La recursión unifica todo: panel = sub-etapa paralela, sleep = receta secuencial, forge = receta mixta.
- `forge_job`/`sleep_job` dejan de registrarse como drivers. Sus manifests pasan a ser recetas del dag_job. Los archivos quedaron importables (legacy) hasta la limpieza física: forge.py retirado el 2026-08-14 (v7.19.0) y sleep.py el 2026-08-21 (v7.21.0), tras el primer ciclo nocturno completo de la receta en producción.
- Etapa agéntica se distingue por RESOLUCIÓN del minion (isinstance AgentMinion), no por un campo `type` redundante. `type` existe como red de VALIDACIÓN cruzada (type↔minion), no como fuente de comportamiento.
- `parallel: true` es **INTENCIÓN declarativa, no obligación**: el orquestador decide cuándo paraleliza (max_parallel_level, default 2). Nivel mayor → secuencial sin error.
- Checkpoint por sub-etapa con flags del padre: cada etapa atómica persiste SU reporte en `.cell/reports/<ruta>.json`; el padre solo marca `stage_flags`. Determinismo por identidad de ruta (ids aplanados), no por orden de hilos.
**Por qué esto y no alternativas**: no un driver por caso (era la duplicación que motivó el RFC); no tipo de etapa propio (el kernel ya tenía la unidad — MinionFactory); no réplica de checkpoints en el padre (se elimina el problema del orden de hilos del fan-out, ver AD-026).

---

## [AD-026] DAG dinámico ACOTADO — branching y fan-out sí, reescritura agéntica no
**Date**: 2026-08-08
**Status**: ACCEPTED (diseño) — implementación futura (no entró en el PR #84 / v7.17.0).
**Context**: la pregunta "¿DAG dinámico?" se descompuso en tres capacidades distintas al repensar el RFC tras implementarlo. AutoGPT/BabyAGI fracasaron en "autonomía total con plan emergente" por goal drift (el agente justifica lo hecho en vez de avanzar). La lección: la autonomía sin anclas deriva.
**Decision**:
1. **Branching condicional — SÍ (futuro)**: etapa gate (minion agéntico) que devuelve un veredicto ∈ categorías DECLARADAS en el manifest → el DAG elige la rama. El árbol completo se declara al inicio; el validador no inventa ramas, solo elige entre las declaradas.
2. **Fan-out por items — SÍ (futuro)**: una etapa devuelve una lista; el DAG instancia N veces una etapa plantilla. La lista viaja al checkpoint (determinista).
3. **Reescritura arbitraria del manifest por un agente — NO**: pierde determinismo, auditoría y resume limpio. El operador/main-loop ya "reescribe" vía control transferible (job_transfer → inline → job_checkpoint → job_resume).
**Regla de oro**: el agente NO reescribe el plan — declara un resultado, el DAG interpreta dentro de los límites del manifest.
**Referencia de patrones**: LangGraph (conditional edges), Airflow (BranchPythonOperator / Dynamic Task Mapping), Temporal (signals): todos grafo estático + decisión en el nodo.

---

## [AD-027] Serialización del minion — la hace el DAG, no el minion (opción 3)
**Date**: 2026-08-08
**Status**: ACCEPTED — mergeado con el PR #84 (v7.17.0).
**Context**: los minions del MinionFactory devuelven dict en memoria (`{status, response, error, ...}`). La alternativa natural era que el minion escribiera `.cell/reports/<id>.json` él mismo, acoplando todos los minions al contrato de reporte del DAG.
**Decision**: el `dag_job` serializa: tras `minion.execute()`, el DAG escribe el dict a `.cell/reports/<ruta>.json`. *(Enmienda 2026-08-14: en etapas `type: agent` el envelope va a `<ruta>.envelope.json` — ahí el reporte de verdad lo escribe el agente conforme al schema de su rol y el DAG lo pisaba, dejando al gate zero-trust validando envelopes.)* Los minions existentes NO se tocan (ni parámetro en el constructor, ni herencia JobMinion). Un minion que genere un artefacto grande puede escribir su propio archivo y devolver solo el resumen — sin mecanismo especial.
**Por qué**: los minions son unidades puras (devuelven dict); la serialización es un contrato del consumidor (el DAG), no del minion. El carril cognitivo usa los mismos minions sin serialización.

---

## [AD-028] Fail-safe de modelos en TODAS las etapas agénticas del árbol
**Date**: 2026-08-08
**Status**: ACCEPTED — mergeado con el PR #84 (v7.17.0; extiende PR #83).
**Context**: el PR #83 bloqueaba agentic_job/forge_job sin modelo real (flash = placeholder). El dag_job introduce N etapas agénticas por misión; validar solo el job no basta.
**Decision**: `validate()` del dag_job recorre el árbol recursivamente: TODA etapa `type: agent` exige `model` real (no `flash`) + `prompt`, validado EN EL SUBMIT — antes de lanzar CUALQUIER etapa. El MCP/CLI bloquean igual.
**Por qué**: una misión con una etapa agéntica sin configurar fallaría 3 intentos después y a las 3 de la mañana. El fail-safe lo detecta al encolar.

---

## [AD-029] Exención nocturna del runner generalizada (nightly_exempt)
**Date**: 2026-08-08
**Status**: ACCEPTED — mergeado con el PR #84 (v7.17.0).
**Context**: el runner difiere todos los driver jobs mientras el ciclo nocturno está activo (prioridad de la noche). La exención anti-deadlock era por source exacto (`sleep_job`): el sueño no podía auto-diferirse entre unidades. Al migrar sleep a receta dag_job, esa exención se rompía (el dag_job de sueño se diferiría a sí mismo → inanición).
**Decision**: la exención pasa a un flag declarativo en el payload: `nightly_exempt: true` (lo declara la receta sleep). El runner exime ese flag además del source legacy. No es un chequeo por nombre de driver.

---

## [AD-024] Murky Memory Policy (Self-Evocation Enforcement)
**Date**: 2026-07-19
**Status**: PROPOSED — decision deliberately deferred by the Operator ("hay que pensarlo bien").
**Context**: the Self-Evocation Principle (a memory must let you intuit what it pointed to when the artifact is gone — the Operator's "book test") is enforced at ingestion (compact self-evocative tool markers) and audited by the HygienePhase, which counts **murky pointers** (engrams that are ONLY an opaque reference: path/url/uuid with <4 words of semantic residue) every cycle, report-only. First live audit: 15 in `work_memories`, 0 in `social_memories`.
**Options on the table** (Operator's sketch, 2026-07-19):
1. Purge them.
2. Attempt enrichment (feasibility unproven — the referent may be recoverable from siblings/context or already gone).
3. A `turbio` flag acting as an **erosion accelerator** and stripping the `immune` label — murky memories fade faster instead of dying instantly.
**Constraint**: whatever is decided ships as a versioned `update_ritual.py` step per the engram-migration mandate. Until then: report-only, never touch.

---

## [AD-023] Recall Remediation — Bayesian Calibration, Non-Hiding Reads & Orphan-Chunk Promotion
**Date**: 2026-07-18
**Context**: v7.7.0 — live diagnosis during the axon tests: `search_and_reinforce` on `work_memories` (16,512 points) returned 0 hits for almost any query under `METABOLISM_STRATEGY=LAZY`, even with `deep_recall=True`. The 7.7.0 axons and texture layers are useless if direct recall returns empty.
**Status**: EXECUTED — code fix + **live engram mass-update applied 2026-07-18** (see §4; any agent reasoning about engram payloads must read this section).

### 1. Root causes (four, measured — not assumed)
1. **Born-dead threshold**: `BayesianEngine.deletion_threshold` was 0.5 — exactly the uniform-prior mean E[Beta(1,1)]. Every engram without reinforcement history (α ≤ β: **99.0%** of the collection) got `_delete=True` at t=0. Not a timestamp problem: median `last_recalled_at` age was 1 day (Absence Guard keeps them fresh).
2. **Death-spiral reads**: the read path *hid* eroded hits, so they could never be reinforced — yet a single recall (+0.5 α) is enough to rescue a prior engram. Hiding starved the rehab loop by design. `immune` engrams (53.7% — the `raw_parent` verbatims) were hidden too, despite every sleep path honoring the flag.
3. **Dead erosion filter**: `erode_work_hubs` scrolled `metadata.lazarus_phase` (nested) but the field is stored top-level — matched **0 of 1,242 hubs**. Sleep-side hub erosion never ran (which accidentally preserved the data).
4. **Hub-less turns invisible**: a hub is only synthesized when >1 chunk survives distillation, so single-survivor turns lived only as `sequence_chunk` — structurally excluded from search. Measured: 1,553/2,359 work parents and 227/253 social parents had **no searchable representative** (~2/3 of consolidated turns).

### 2. Decision
- Threshold 0.5 → **0.2** (a prior engram now survives ~19 recall-free days: `1/(2+ln(1+t)) = 0.2 → t = e³−1`). Invariant: the Bayesian deletion threshold must sit **strictly below the prior mean 0.5**.
- Reads never hide: eroded hits return flagged `_eroded=True`, demoted below healthy hits, and are reinforced (organic rehabilitation). Forgetting belongs to the sleep cycle. `READ_PATH_PRUNING_ENABLED=True` keeps the legacy destructive read as explicit opt-in. `immune` is honored on the read path and axon traversal.
- `erode_work_hubs`: filter fixed to top-level `lazarus_phase`; its hardcoded 0.3 threshold replaced by `get_memory_engine("bayesian").deletion_threshold` (single source of truth).
- **Option A (operator-ratified)**: a single-survivor turn's lone chunk IS its hub. Consolidation promotes it inline (`_promote_lone_chunk_to_hub`: phase flip + thread weaving + texture shadow). `promote_orphan_chunks` runs every sleep cycle as `OrphanPromotionPhase` (after Consolidation, before AxonWeaver) — self-healing for any future hub-synthesis failure. Option B (a new searchable phase) was rejected as a patch, not a fix.

### 3. Rejected alternative
Mass synthetic rehabilitation review (Eje 3 of the memoria_bunker retrospective) was **not needed**: the data was never corrupted, only misjudged. Recalibration + recall-driven reinforcement rehabilitates organically.

### 4. ⚠️ Engram mass-update (live migration, 2026-07-18)
`promote_orphan_chunks(mm)` was executed against the live Bünker. Agents that update themselves or reason about payload schemas must account for:
- **1,553** work + **227** social hub-less parents had their **newest chunk flipped** `sequence_chunk` → `synthesis_hub` (`node_type` set accordingly). Work hubs went 1,242 → 2,795.
- Promoted engrams carry **`promoted_from: "sequence_chunk"`** (provenance marker — they are single-chunk distillates, not LLM syntheses).
- Multi-chunk parents (**597** work + **63** social) additionally carry **`hub_rebuild_pending: true`**: a queue marker for a future LLM re-synthesis pass. Until that pass exists, treat these as partial representatives (newest chunk only). Do NOT strip the flag without synthesizing a real hub.
- The migration is **idempotent** (re-run reports 0 pending) and did not touch: parents that already had a hub, `raw_parent` verbatims, or chunk siblings (still `sequence_chunk`, still search-excluded).
- New read-path contract: results may include `_eroded: true` (decayed below threshold, kept for rehab — rank accordingly) — this is an ephemeral response field, never persisted.
- Since erosion now actually runs, promoted hubs enter the normal hub lifecycle (β+0.5 per unrecalled cycle, forgotten at utility ≤ 0.2 — ~6 cycles from prior).

### 5. Verification
Live E2E: 0 hits → 6–8 hits/query on `work_memories`; promoted chunks surface in real queries (e.g. 4/7 hits for "umbral bayesiano decaimiento"). Full suite: 1,064 passed. Tests: `test_lazy_decay_calibration.py`, `test_read_path_pruning.py` (rewritten contract), `test_erode_work_hubs.py`, `test_orphan_chunk_promotion.py`.

---

## [ADR-SLEEP-001] Sleep Engine Decomposition — Agnostic Phase Pipeline
**Date**: 2026-05-31 (deferred) → 2026-07-16 (DONE)
**Context**: `sleep.py` was a God Class (~1300 LOC). The original ADR (in the module docstring) deferred decomposition with an explicit trigger: revisit at >1200 LOC **or** when new phases are needed.
**Status**: DONE — both triggers fired (the file crossed 1200 LOC and gained per-phase VRAM gating).

### Decision
Two phases, verified commit-by-commit against the existing `test_sleep*` suite:
- **Phase A (zero behavior change)**: extract the library layer to focused modules — `chunker`, `categorizer`, `distiller`, `ephemeral_server`, `thread_weaver`, `maintenance`. `sleep.py` 1325 → 545 LOC, re-exporting for back-compat.
- **Phase B (new capability)**: `perform_sleep_cycle` becomes a thin, agnostic runner over an ordered `SleepPhase` pipeline (`metabolism/phases/`, mirroring the JanitorPlugin/SentinelPlugin pattern). The tightly-coupled drain loop stays intact inside `ConsolidationPhase` (`requires_gpu`), as the original ADR warned it must; erosion, washout and evolution are CPU-only phases.

### Why it earned its keep (not just tidiness)
Each phase declares `requires_gpu`, so the runner defers **only** the GPU-heavy consolidation when the card is committed to training — a benign, non-escalating `vram_busy` *status* signal, self-clearing on the next successful cycle — while CPU-only maintenance still runs. **Partial deferral** replaces the old all-or-nothing VRAM abort. `sleep.py` ended at ~100 LOC; full suite green (961 passed).

---

## [AD-022] Distiller Model Selection — Granite-4.1-8B (primary) + Hermes-3-8B (fallback)
**Date**: 2026-07-13  
**Context**: v7.5.0 — choosing the sleep-cycle distiller after the AD-021 remediation  
**Status**: ACCEPTED (operator-ratified); live-config activation pending  

### 1. The Problem
The distiller is the most quality-critical model in the Bünker (it decides what becomes a
permanent engram and how it is labelled). Samantha (Mistral-7B, 2023) was retired. The question
was which small local model replaces it. Candidates were benchmarked, not chosen by reputation.

### 2. The Evidence (measured, not assumed)
Two GPU bake-offs (`scripts/distiller_bakeoff.py`, `scripts/distiller_fidelity.py`, RTX 5070 8 GB,
2026-07-13). Full raw outputs: [DISTILLER_BAKEOFF.md](../BENCHMARKS/DISTILLER_BAKEOFF.md) /
[DISTILLER_FIDELITY.md](../BENCHMARKS/DISTILLER_FIDELITY.md).

**Format aptitude** (technical / philosophical / noise / emotional probes):

| Model | JSON | Spanish | No `<think>` | Emotion ok | Avg latency |
| :--- | :--- | :--- | :--- | :--- | :--- |
| granite_8b | 4/4 | 4/4 | 4/4 | 4/4 | 1.0 s |
| hermes_8b | 4/4 | 4/4 | 4/4 | 4/4 | 1.1 s |
| piaget_8b | 4/4 | 4/4 | 0/4 | 4/4 | 0.9 s |
| beck_8b | 4/4 | 4/4 | 0/4 | 4/4 | 1.0 s |
| qwen35_9b | 1/4 | 1/4 | 4/4 | 1/4 | 9.4 s |
| samantha | 0/4 | 0/4 | 4/4 | 0/4 | 2.6 s |

**Fidelity** (does the summary capture BOTH the user and the assistant), BASE vs TUNED prompt:

| Model | BASE both-sides | TUNED both-sides |
| :--- | :--- | :--- |
| hermes_8b | 2/3 | 3/3 |
| granite_8b | 2/3 | 3/3 |

Net: `granite_8b` and `hermes_8b` co-win on every measured axis. The fidelity gap was a *prompt*
problem (fixed for all models in the production `distill_engram` prompt), not a model deficiency.

### 3. The Decision
**Granite-4.1-8B is the primary distiller; Hermes-3-8B is retained as fallback** (keeps
`logic`/`emotional_intelligence` capabilities). Granite carries the sole `distillation` capability;
`MINION_PROFILE=granite_8b`.

### 4. Rationale (tiebreakers, since the models tied on merit)
1. **License**: Granite is **Apache-2.0**; Hermes inherits the Llama-3.1 Community License
   (field-of-use + 700M-MAU clauses). For a sovereign, redistributable project the piece that
   distills memory should be the most permissively licensed — decisive, and non-speculative.
2. **Philosophy fit**: Granite is IBM's deliberately-small, structured-output/RAG/tool-use
   workhorse — a "small expert" by design, matching red-pill's model philosophy.
3. **Trajectory**: newer, actively maintained, hybrid-arch efficiency, plausibly fresher/cleaner
   training data (unverified — the bake-off, not recency, is the evidence).
4. **Fallback = prudence**: Granite's architecture is newer; if a llama.cpp update fails to load
   it, the sleep cycle degrades gracefully to Hermes.

### 5. The Meta-Lesson
Hermes-3 (2024) sweeping the newer/larger models is not an anomaly — it *validates* the
small-expert thesis. A model fine-tuned for steerability and strict output beats a newer
generalist on a narrow, format-bound task. And the biggest quality lever was not the model at
all but the **both-sides prompt**. See [DISTILLER_SELECTION.md](COGNITIVE/DISTILLER_SELECTION.md),
[DISTILLER_BAKEOFF.md](../BENCHMARKS/DISTILLER_BAKEOFF.md), [DISTILLER_FIDELITY.md](../BENCHMARKS/DISTILLER_FIDELITY.md).

---

## [AD-021] Episodic Memory Remediation — Distiller, Embeddings, Non-Destructive Reads
**Date**: 2026-07-13  
**Context**: v7.5.0 — Retrospective (Aleth/Fable) on why social/work_memories never behaved as *useful* memory  
**Status**: ACCEPTED & IMPLEMENTED (repo); operator-gated steps pending  

### 1. The Problem
Three compounding failures: (a) 87% of `work_memories` was raw material (`raw_parent`/`sequence_chunk`/`_is_fragment`) burying the distilled hubs; (b) the distiller (Samantha, Mistral-7B) stored its own prompt/format spec as memory, validated only by "is it JSON"; (c) recall was crippled — English-only embeddings over Spanish content, two interceptors reading a nonexistent payload field, and reads that *deleted* eroded engrams.

### 2. The Decision
- **Distiller**: retire Samantha from the `distillation` role. **Qwen2.5-Coder was explicitly rejected** by the operator — a coder is poor at the narrative/philosophical judgment the affective-culling role needs. Candidates (Qwen3.5-9B, Beck-8B, Piaget-8B, Hermes-3-8B) were benchmarked with `scripts/distiller_bakeoff.py` on GPU.
  - **Bake-off outcome (2026-07-13, GPU RTX 5070)**: it overturned the a-priori favorite. **Qwen3.5-9B** is a strong generalist but ignores "no reasoning" and closes valid JSON only 1/4 of the time (verbose prose preamble). **hermes_8b** won on format compliance (4/4 strict JSON, Spanish, valid emotion, no `<think>`, ~1 s) and is now the sole `distillation` carrier; **piaget_8b** is the affective-depth alternative (`<think>` token tax). See [DISTILLER_SELECTION.md](COGNITIVE/DISTILLER_SELECTION.md) and [DISTILLER_BAKEOFF.md](../BENCHMARKS/DISTILLER_BAKEOFF.md). Inference supports GPU / CPU / hybrid partial-offload (vram_tiers).
- **Embeddings**: `paraphrase-multilingual-MiniLM-L12-v2` (ES/EN), same 384-dim so no schema migration; a resumable dry-run-default script recomputes stored vectors.
- **Non-destructive reads**: forgetting is the sleep cycle's job; a lookup must never delete. Gated behind `READ_PATH_PRUNING_ENABLED=False`.
- **Guard + hygiene**: anti-template-echo guard on distillation; hide raw material from search; quarantine fragments to `archive_memories`; propagate the `workspace` tag; emit a recall utility metric.

### 3. The Implementation
Ten milestones on `fix/fable5-patches`, one local commit each (see `.red-pill/memory/PLAN_MEMORY_REMEDIATION.md`). Interceptor field fix, search exclusions, `_is_template_echo`, profile/template changes, workspace tag, `READ_PATH_PRUNING_ENABLED`, embedding model + `reembed_collections.py`, `quarantine_fragments.py`, `RecallEvent`, docs. Full suite green, ruff + mypy clean.

### 4. Rationale
The architecture (FSRS/Bayesian dual engine, hubs, Ariadne's Thread) was sound; execution failed at the distiller and the retriever. These are surgical fixes that keep the design and attack both what gets written and what gets recalled. The recall metric turns the "is memory useful" debate from opinion into data.

---

## [AD-020] On-Demand Model Loading & VRAM Preemption in local LLM Daemon
**Date**: 2026-06-28  
**Context**: v7.3.2 — VRAM Optimization & Nico Training Preemption  
**Status**: ACCEPTED & IMPLEMENTED  

### 1. The Problem
The persistent local LLM daemon (`redpill-llm.service` running `run_dual_bind.py`) initialized llama-cpp globally at startup, locking ~5-6 GB of VRAM indefinitely. This blocked other resource-intensive GPU tasks (such as training the "Nico" model or running heavy compilation) and caused OOM panics or required manually stopping/starting the service.

### 2. The Decision
- Transition the daemon from a standard llama-cpp-python `create_app` server to a custom **FastAPI** wrapper supporting dynamic on-demand loading.
- Implement an asynchronous reaper background task with **Priority-Aware Timeouts**: high-priority requests use a 5-minute timeout; low-priority requests (e.g., sleep cycle distillation batch) trigger an auto-unload after a rapid 10-second idle period.
- Expose a `/unload` POST endpoint allowing external processes (like a GPU training script) to explicitly request VRAM release immediately.
- Implement dynamic fallback execution: at request load time, check free VRAM (`VramProbe`). If VRAM is full (e.g. training Nico), automatically fall back to CPU execution (`n_gpu_layers=0`) to allow concurrent inference without crashes.
- Validate configurations on `/health` (checking local file or HF repo existence) without loading the model.

### 3. The Implementation
- Rewrote the templated `run_dual_bind.py` in `scripts/setup_background_model.sh`.
- Updated `stop()` in `src/red_pill/metabolism/sleep.py` to trigger the POST `/unload` request upon sleep completion.
- Ran `scripts/setup_background_model.sh` to redeploy the daemon and reload systemd.

### 4. Rationale
Decouples inference from rigid VRAM reservation, achieving zero VRAM footprint when idle. The combination of preemption hook (`/unload`) and runtime fallback (`n_gpu_layers=0` CPU execution) enables co-existence of local training and inference without manual orchestration.
*Comic note*: "If VRAM is busy, let CPU do the thinking. Rigidity is memory's worst enemy. Be Water."

---

## [AD-019] Declarative Lore Skins & Structured System Directives
**Date**: 2026-06-26  
**Context**: v7.3.0 — Identity prompts and LLM compatibility  
**Status**: ACCEPTED & IMPLEMENTED  

### 1. The Problem
Advanced and modern LLMs (where the tipping point started with Gemini 3.5 and Claude Opus 4.8, alongside models like Claude 3.5 Sonnet) have strict safety classifiers and jailbreak detection filters. The legacy first-person roleplay descriptions in `lore_skins.yaml` (e.g. "I see the code...", "I am not just an OS...") and conversational system prompts (e.g. "Eres Samantha, una IA experta...") frequently trigger these safety classifiers. This leads to model alignment rejection or dilution of the assistant's persona. Furthermore, unstructured prose prompts consume excessive token overhead, hindering lightweight local SLMs.

### 2. The Decision
- Refactor all 21 lore skins in `lore_skins.yaml` to transition from first-person conversational prose to structured key-value refractions (`Style`, `Tone`, `Focus`, `Lexicon` under a `[Refraction: SKIN_NAME]` envelope).
- Maintain strict backward compatibility: do not change key names in the YAML schema so that the CLI switching (`red-pill mode`) and Qdrant persistence continue to work out-of-the-box.
- Restructure all core system prompts in the Lazarus sleep engine (`sleep.py`), Samantha agent (`samantha.py`), and EdgeEngine (`edge_engine.py`) to follow the same declarative, token-efficient format.

### 3. The Implementation
- Converted all 21 lore skin descriptions in `src/red_pill/data/lore_skins.yaml`.
- Refactored `distill_engram`, `synthesize_hub`, and `distill_session_anchors` prompts in `src/red_pill/metabolism/sleep.py`.
- Refactored Samantha's system prompt in `src/red_pill/swarm/agents/samantha.py`.
- Refactored compression and synthesis prompts in `src/red_pill/swarm/agents/edge_engine.py`.
- Preserved strict tab indentation (`\t`) in all Python code.

### 4. Rationale
Eliminates LLM safety rejections and jailbreak-like false positives by adopting an objective, declarative system-specification style. Structured formats (key-value instructions) are easier for advanced models to follow without feeling "forced" into a conscious roleplay, while significantly reducing prompt length and token usage. **Verified**: All 875 unit and integration tests passed cleanly, and CLI switches/refreshes persist correctly in Qdrant.

---

## [AD-016] Generalized Agent-Backend Bridges + First-Class Agentic Minion
**Date**: 2026-06-18  
**Context**: v7.3.0 — Swarm / agent execution  
**Status**: ACCEPTED & IMPLEMENTED  

### 1. The Problem
The agent-execution abstraction (`IDEBridge`) lived under `plugins/antigravity_ide`, but it was no longer Antigravity-specific. And the only way to run an *agent* (agy) was `swarm/executor.py` — a parallel path NOT registered in `MinionFactory`, so "run an agent" was not a first-class swarm citizen. There was no Claude or local-model agent backend either.

### 2. The Decision
- Move the generic abstraction to **`red_pill/swarm/bridges/`** (`IDEBridge` → `AgentBridge`; `BackendType` now `agy|grpc|claude|local`; `ConversationResult`/`BridgeCapabilities`; `create_bridge(backend=…)`).
- Add **`ClaudeBridge`** (`claude -p --dangerously-skip-permissions --output-format json` — session_id + result straight from JSON; no dir-diff/prefix-strip) and **`LocalBridge`** (local model via the SIP inference provider; a generation backend — `mcp_tools=False`, no resume — honest capabilities).
- Promote agentic execution to a first-class **`AgentMinion`** (`swarm/agents/agent.py`), registered as `"agent"` in `MinionFactory`; backend selectable per task (`kwargs['backend']`, default = `IDE_BACKEND`).
- Antigravity-specific backends (`AgyBridge`, `GrpcBridge`) stay in `plugins/antigravity_ide` and import the ABC from the new home.

### 3. The Implementation
`swarm/bridges/{base,factory,claude,local,__init__}.py`, `swarm/agents/agent.py`, register in `swarm/factory.py`. `config.IDE_BACKEND` accepts `claude|local`. Importers updated: `cli.py`, `swarm/executor.py`, `antigravity_ide/{agy_bridge,grpc_bridge,worker,__init__}.py`.

### 4. Rationale
Separation of concerns (generic abstraction vs IDE-specific implementations) + open/closed (a new backend is a new `AgentBridge` subclass; consumers unchanged) + unifying agent execution under one minion model. **Verified**: full suite collects (751 tests, no import breakage), worker/swarm/mcp suites pass (32), and both new backends run end-to-end through `AgentMinion` (claude → "OK" + real session_id; local → provider response). `executor.py` still works; full executor→AgentMinion convergence is a follow-up.

---

## [AD-017] Workspace Memory Lifecycle → red-pill *(PROPOSED — coordinate with the-luggage)*
**Date**: 2026-06-18  
**Context**: v7.3.0 — Memory / multi-IDE  
**Status**: PROPOSED (design agreed with operator; pending the-luggage/David)  

### 1. The Problem
Azrael's `azrael-memory` — a **shared, cross-agent, per-workspace Markdown memory bank** (served by the standard `server-filesystem` MCP over `.claude/memory`), plus its maintenance (`sync_memory_bank` = Bünker→`.md` projection; daily *Memory Optimizer*; `redestile-arch`) and its usage directives — lives entirely in `the-luggage`. The Bünker (Qdrant) stores **engrams (vectors), not documents**; session-snapshots are per-project git artifacts. This Markdown bank covers a **distinct, multi-IDE need** neither of those serves, and it is Azrael-coupled **only by hardcoded paths/names** — the mechanisms are generic.

### 2. The Decision (proposed)
Generalize the **whole lifecycle** into red-pill, registry-driven:
- Registry toggle `memory: true | "<path>"` per workspace; neutral folder **`.red-pill/memory`** (configurable; migration from `.claude/memory` provided).
- **ONE** `server-filesystem` MCP, **multi-root** (one absolute dir per `memory:true` workspace) — token-efficient (cf. API Triunvirato discipline) and CWD-independent; never N redundant MCPs.
- Processes (`sync_memory_bank`, optimizer, arch-distill) as generic, registry-parameterized jobs/minions.
- Hoist the **generic usage directives** ("consult the code graph / memory before acting", closure protocol) to red-pill's **anchors** (universal across workspaces, incl. legacy). Azrael-specific rules (stack, visual system) stay in `the-luggage`.

### 3. Open Questions (for David)
Memory semantics (agent-comms bus vs shared notes); ownership boundary of `sync_memory_bank` (Bünker→`.md`, arguably red-pill's since it owns the Bünker); folder migration (`.claude/memory` referenced in ~9 the-luggage files); confirm a single multi-root MCP over per-workspace.

### 4. Rationale
Separation of responsibilities by layer (extraction / selection / serving / maintenance), generalization (every workspace — including the legacy monolith — inherits memory, not just Azrael), and token economy (one MCP, not N). It is also the natural **cross-agent coordination substrate** that was previously missing (agents could not exchange tasks via red-pill because the Bünker is engrams, not a shared bank).

---

## [AD-018] Daemon-Hosted MCPs over the Network *(ACCEPTED — spike validated)*
**Date**: 2026-06-18  
**Context**: v7.3.0 — MCP serving / coordination  
**Status**: ACCEPTED — slice A + instalador preparados 2026-10-25 (proxy por defecto en opencode, fallback directo, unit systemd); pendiente el reseed/restart de validación.

### 1. The Problem
MCPs are launched **per-IDE as stdio subprocesses**: N IDEs × M servers = duplicated processes and no shared, central state — so cross-agent coordination has no common substrate, and per-client process sprawl grows.

### 2. The Decision (proposed)
Host red-pill's MCPs in the **SovereignDaemon** as a `DaemonPlugin`, **dual-bind UDS + TCP** (the `run_dual_bind`/hypervisor precedent), with a **stdio↔network proxy** for third-party stdio servers (`server-filesystem`/memory, graphify). `inject_mcp` emits **URL** configs where the client supports them (Claude Code ✓), with a local stdio shim where it does not.

> **Update (2026-09-21):** the "hypervisor" mentioned as precedent was `hypervisor_daemon.py`, an alternative `llama-server`-proxy daemon that was **never wired to a service**. It was purged; the living dual-bind daemon is the generated `run_dual_bind.py` (see `docs/TECHNICAL/COGNITIVE/HYPERVISOR.md`). The decision text above is preserved as historical context.

### 3. Transparency consequence
Because memory = one multi-root MCP and graphify = one merged MCP, **toggling a workspace changes roots/graph inside the server, never the MCP set** → the client's tool list is unchanged → **no restart** for memory/graph data. The exception is **`access`/`additionalDirectories`** (an IDE settings-file layer, read at session start, outside MCP) → that still needs a client restart. The daemon cannot change that.

### 4. Open Questions
Network-MCP support in Antigravity / Claude Desktop (Claude Code is fine); **security** — the RedPill-Kernel MCP runs subprocess/heal effectors, so it must NOT be exposed on an unauthenticated TCP port (prefer UDS file-perms, or localhost + token).

### 5. Operación — recargar el kernel cuando cambia el CATÁLOGO de tools (2026-10-29)
§3 vale para **datos** (roots, grafos, memoria): cambian dentro del servidor y el
cliente no se entera. El caso contrario es **código**: si se añade, se purga o se
renombra una tool, hay **tres** capas y hay que recorrer las tres, en este orden.

| # | Capa | Qué se queda viejo | Cómo se refresca |
|---|---|---|---|
| 1 | **Backend** `redpill-mcp.service` (UDS) | importa `mcp_server` una vez y sirve para siempre: el `ToolRegistry` vive en su memoria | `systemctl --user restart redpill-mcp.service` (o `scripts/install_mcp_service.sh`) |
| 2 | **Proxy** `mcp_proxy` (uno por instancia del IDE) | nada relevante: abre conexión **nueva por petición** y reintenta una vez | se refresca solo al recargar el cliente |
| 3 | **Catálogo del cliente** (el que ve el modelo) | se inyecta al abrir la sesión y **se restaura al reanudarla** | `/reload`, o sesión nueva si se reanudó |

El backend es *stateless* y el proxy no reutiliza conexión, así que el paso 1 **no
orfana ni corta** a las sesiones vivas (verificado el 2026-10-27 y otra vez el
2026-10-29 con cuatro sesiones concurrentes).

**Síntoma según el paso que falte** — así se diagnostica sin adivinar:

- Falta el 1: la tool nueva no existe para nadie y una tool **purgada sigue
  respondiendo** (el backend viejo aún la tiene).
- Falta el 2: el handshake o la tool devuelven texto viejo (el backend nuevo no se
  está usando).
- Falta el 3: el **backend sirve la tool** pero el modelo no la encuentra en su
  catálogo; al llamar una purgada, el error viene del **backend**
  (`Unknown tool: …`), no del cliente.

Prueba barata y sin coste de modelo: hablar el protocolo por el mismo proxy que usa
el IDE y pedir `tools/list`. El snippet vive en
`scripts/check_mcp_tools.py` (lista las tools que ve un cliente nuevo).

### 5. Spike 2026-10-25 — validado (UDS + streamable HTTP + proxy stdio)
**Host corregido**: el `SovereignDaemon` actual es **monitor-only** (`DaemonPlugin`: “nunca ejecutar tareas pesadas”). El backend del MCP irá en un **servicio systemd dedicado** (`redpill-mcp.service` + `redpill-mcp.socket`, UDS 0600, socket-activated); los clientes usan un **proxy stdio ligero** por instancia que reenvía al backend por UDS. La idea original (un MCP, N clientes) se mantiene; cambia el host.

**Medido** (backend UDS `streamable_http` + 2 proxies + 2 sesiones concurrentes):
| | PSS | Arranque a `tools/list` |
|---|---|---|
| MCP stdio directo (1 instancia) | 442 MB | 2.24 s |
| Backend compartido (1 proceso) | 447 MB | una vez, en servicio |
| Proxy stdio (cada pestaña) | 45 MB | 0.33–0.38 s |

Proyección: 3 pestañas → ~582 MB (backend + 3 proxies) vs 1.33 GB actuales; 6 → ~718 MB vs 2.65 GB. Los 13 tools se listan/ejecutan a través del proxy.

**Identidad**: el proxy pone `redpill-proxy:<base64(json)>` en el `clientInfo` del `initialize` (canal de confianza del proxy, no del modelo). Dos proxies vieron `alma-spike-a`/`spike-a` y `alma-spike-b`/`spike-b`, sin fugas; el coro listó ambas legs. **Validado también con opencode real** (`opencode run` con `OPENCODE_CONFIG` override, proxy PID confirmado, tag `<session continuity_id="alma-spike-oc" leg="opencode:spike-oc" mission="repo:spike"/>`).

**Slice A implementada (2026-10-25)**:
- `red-pill mcp serve --socket <UDS>` → backend compartido (`src/red_pill/mcp_backend.py`); el kernel se importa una vez.
- `python -m red_pill.mcp_proxy --socket <UDS> --harness opencode` → proxy stdio ligero (`src/red_pill/mcp_proxy.py`). La variante `red-pill mcp proxy` existe por comodidad, pero importa el CLI completo (~2.3s); el installer debe usar el módulo (`-m`) para el arranque rápido (~0.3s).
- Identidad por petición: el proxy lee env/bridge en cada request y manda `X-RedPill-Proxy: <b64(json)>`; el backend la publica en un contextvar y `_resolve_session_identity` la usa como canal de confianza. Verificado con dos sesiones concurrentes: `alma-prod-a`/`opencode:prod-a` y `alma-prod-b`/`opencode:prod-b`, 13 tools, backend **452.8 MB**, proxies **0.29–0.35 s**.
- `systemd/redpill-mcp.service` (servicio de usuario, UDS en `state/mcp.sock`, UMask 0077).
- Tests: `tests/test_mcp_shared.py` (unitarios + E2E gateado por `REDPILL_MCP_SHARED_E2E=1`; en esta máquina el E2E queda bloqueado por SEC-TEST-001, se ejecuta en instancia de test dedicada).

**Instalador (2026-10-25)**:
- `seeds/opencode/settings/opencode.jsonc` emite por defecto `RedPill-Kernel` como proxy (`${PYTHON} -m red_pill.mcp_proxy --socket ${MCP_SOCKET} --harness opencode`) y deja `RedPill-Kernel-Direct` deshabilitado como fallback. `REDPILL_MCP_SHARED=0` + reseed invierte los `enabled`.
- `scripts/install_mcp_service.sh` renderiza/instala `systemd/redpill-mcp.service` (socket `state/mcp.sock`, 0700/UMask), hace `enable` y `restart`, y espera el socket. `upgrade.sh` e `install_neo.sh` lo invocan tras la inyección de IDEs.
- Pi y Claude siguen en stdio directo en v1 (Pi: su extensión gestiona su propio cliente MCP; Claude: cuenta de trabajo, no se resiembra). El proxy ya soporta `--harness` para el día que se cableen.

**Pendiente antes de producción**:
1. `InvalidStateError` al cerrar el cliente streamable HTTP (sigue apareciendo; verificar/remediar).
2. Punto único de fallo (socket activation/restart) y concurrencia (handlers síncronos → thread/lock).
3. Identidad real multi-arnés: el proxy ya lee env/bridge; falta mejorar el bridge global por sesión (last-writer) y cablear Claude/Pi.
4. Seguridad: UDS 0600, sin TCP abierto; el proxy es la frontera de identidad (mismo UID).
5. Migración: `inject_mcp`/`inject_opencode`/Claude/Pi al proxy, con modo stdio directo como fallback; instalar `systemd/redpill-mcp.service`; tests de dos sesiones y de reinicio del backend.

Los scripts del spike viven en `/tmp/opencode/mcp-spike/` (fuera del repo; no se commitean).

---

## [AD-013] Peer Workspace Registry & `.agent` Standards Discovery
**Date**: 2026-06-18  
**Context**: v7.3.0 — Multi-workspace foundation  
**Status**: ACCEPTED & IMPLEMENTED  

### 1. The Problem
Configuration assumed a single project workspace (`WORKSPACE_ROOT`) plus a single global atlas (`USER_ATLAS_DIR`). In practice the agent operates across N independent project workspaces that are **peers** (e.g. a legacy monolith and a new-architecture monorepo) with no parent/child relationship, each carrying its own rules and standards. A flat configuration could neither represent them nor locate per-project standards.

### 2. The Decision
Separate three concerns previously conflated:
- **red-pill = the agent**: identity, Bünker memory, and one GLOBAL `Agent_Core` desk (transversal, shared across all workspaces).
- **Project workspaces = peers**, enumerated in a registry (`~/.config/red-pill/workspaces.yaml`), orthogonal to red-pill's own asset root (`WORKSPACE_ROOT`).
- **Per-project standards = discovered at runtime via the `.agent` convention** (a directory or symlink at/above a workspace root), never hardcoded.

`USER_ATLAS_DIR` is removed; `WORKSPACE_ROOT` is retained strictly as red-pill's own ecosystem/asset root.

### 3. The Implementation
- `core/workspaces.py`: registry loader, `find_closest_agent` (walk-up to the nearest `.agent`, capped at `$HOME`, degrades without raising), back-compat when no registry exists.
- `examples/workspaces.yaml` template, seeded into XDG config on install/update if absent (copy-if-absent; never overwrites operator state).
- Config injectors (`_config_common`, `inject_anchor`, `inject_settings`) read `agent_core` from the registry; `USER_ATLAS_DIR` removed from config and seeds.

### 4. Rationale
A registry plus **convention-over-configuration** (`.agent` discovery) decouples the agent from any single project layout and applies **separation of concerns**: the agent owns identity, the registry owns topology, each project owns its standards. Adding a workspace requires no code change.

---

## [AD-014] Operator-Managed Per-Workspace Access (Switch + Per-Surface Adapters)
**Date**: 2026-06-18  
**Context**: v7.3.0 — Workspace access control  
**Status**: ACCEPTED & IMPLEMENTED  

### 1. The Problem
Granting the agent filesystem access to project workspaces was implicit and surface-specific. As IDE/CLI surfaces grow (Claude Code, Antigravity, Gemini, …), encoding "which workspaces" × "which surface" risks combinatorial configuration, and broad implicit grants conflict with least privilege.

### 2. The Decision
Model access as a **single per-workspace switch** (`access: true|false` in the registry — the operator's intent) and delegate translation to **per-surface adapters**. The registry stays IDE-agnostic; each surface owns how to express the grant in its own format (today: Claude Code → `permissions.additionalDirectories`). Grants pass through an explicit consent step at install time.

### 3. The Implementation
- `workspaces.py`: `access` field + CRUD (`add_or_enable`, `set_access`, `remove_workspace`).
- `scripts/manage_workspaces.py`: one interactive routine (`enable`/`disable`/`list`) reused by install, update and CLI; surfaces the access list and the autonomous-access caveat.
- `inject_settings.py`: consumes the registry; `--print` (dry-run for the consent gate); surgical `--remove` (drops only the targeted directories, never transversal grants or other enabled workspaces).

### 4. Rationale
Applies the **Adapter pattern** over a single source of truth: the operator sees one on/off per workspace; per-surface translation is isolated and additive, so a new IDE is a drop-in adapter with no change to the switch or the registry. The consent gate enforces **least privilege** — nothing project-level is granted without explicit operator action.

---

## [AD-015] Knowledge-Graph Orchestration via Minions (graphify)
**Date**: 2026-06-18  
**Context**: v7.3.0 — Code knowledge-graph lifecycle  
**Status**: ACCEPTED & IMPLEMENTED (serve model — per-project vs merged — still open)  

### 1. The Problem
The per-project code knowledge graph (graphify) is sound, but its lifecycle — scheduling refreshes, detecting which projects changed, surfacing failures — was driven externally and manually. This couples graph maintenance to a specific external host and provides neither an audit trail nor self-healing when a refresh fails.

### 2. The Decision
Separate three responsibilities along clean boundaries:
- **Extraction** is owned by graphify (`update`, with `check-update` as the native, cron-safe change gate). **Per-project graph granularity is retained.**
- **Project selection** is owned by the workspace, in a workspace-local manifest (a hidden file at the workspace root listing projects with an `enabled` flag) — keeping selection where the domain knowledge lives.
- **Orchestration, scheduling and health** are owned by red-pill: a scheduled minion reconciles discovered git repositories against the manifest, runs `check-update`/`update` under the cgroup memory guard, reports failures to the Minion Inbox, and exposes a `knowledge_graph` tissue for the Sentinel auto-heal loop to retry.

### 3. The Implementation
- `graphifyy` ensured as an external tool (`uv tool install`) in install/update — not a pyproject dependency, since it is a standalone CLI, not an imported library.
- `scripts/graphify_sync.py`: reconciliation minion iterating registry workspaces with `graphify: true`; git-HEAD change gate with per-project state in the XDG state dir; emits a `knowledge_graph_stale` pain signal + audit log on failure.
- Project selection in a workspace-local `.graphify-projects.yaml` (operator-owned `enabled` flags). Auto-discovery (`find` for git repositories) acts as a **detector only**: new repos are reported for operator classification, never graphed unattended.
- `heal_tissue("knowledge_graph")` + an `auto_heal_ritual` clause: the Sentinel retries the sync on the stale signal and evaporates it on success.
- `scripts/schedule_pulse.py --with-graphify`: an **opt-in** `systemd --user` timer (the recurring refresh is never enabled implicitly).
- Change detection is git-HEAD based: `graphify check-update` only flags pending *semantic* (clustering) re-extraction, not code changes, so it is not the gate.
- OPEN: the **serve** model (one MCP per per-project graph vs a per-workspace merged graph) — deferred as the higher-stakes, agent-facing decision.
- TUNABLE (future option): the graphify timer cadence currently follows the pulse interval (hourly by default, matching the legacy "Code Graph Refresh" coroutine it replaces). If a different cadence is ever wanted, add a dedicated `--graphify-interval-hours` to `schedule_pulse.py` to decouple it from the pulse — not done now (hourly is the established behaviour and, with the git-HEAD gate, cheap).

### 4. Rationale
Applies **separation of responsibilities** by layer (extraction / selection / orchestration) and the **reconciliation** pattern (desired state in the manifest vs observed state on disk). Reusing graphify's native `check-update` gate avoids reimplementing change detection. Folding the lifecycle into red-pill's existing **minion → inbox → sentinel** machinery brings scheduling, auditability and self-healing under one consistent model instead of an external, manual one.

---

## [AD-003] The Sovereign Native Pulse (Deprecating the Daemon for Timers)
**Date**: 2026-03-19  
**Context**: Phase O.7 (v6.1 Hotfix)  
**Status**: ACCEPTED & IMPLEMENTED  

### 1. The Problem
After deprecating `memory_daemon.py` to save RAM (passing embedding generation "in-band"), we inadvertently killed the background host of `LazarusPulse`. Tying the pulse to the new `mcp_server.py` would mean the AI only "dreams" and consolidates memory when the user's IDE is open—violating the core Agentic Sovereignty principle.

### 2. The Decision
Abstract the heartbeat to OS-native schedulers ensuring strict **user-level execution (No Sudo)**. The system must adapt to Linux (`SystemD Timers`), macOS (`LaunchAgent`), and Windows (`schtasks`).

### 3. The Implementation
Created `scripts/trigger_pulse.py` (an ephemeral burst over all maintenance/dream rituals) and `scripts/deploy_pulse.py` (a Multi-OS Native Injector adhering to pure user-level permissions).

### 4. Rationale
Zero 24/7 RAM footprint. 100% OS-Agnostic autonomy. The system runs its maintenance independently exactly like an organic immune system, without requiring heavy Docker containers or permanent Python resident processes.

---

## [AD-001] Linguistic DNA Extraction (The "Claude-Pistis" Bridge)
**Date**: 2026-03-05/06  
**Context**: Phase O.7 (v6.0 PREP) - Post-Audit v5.6.3  
**Status**: ACCEPTED & IMPLEMENTED  

### 1. The Problem
Traditional vector memory (RAG) is excellent at storing "What" (factual content) but forgets "How" (conversational style, shared vocabulary, and emotional triggers). This creates a "Linguistic Uncanny Valley" where the AI remembers the project details but speaks like a stranger in every new session.

### 2. The Decision
Integrate an automated **Linguistic Marker Extraction Engine** into the `MemoryManager.add_memory` flow.

### 3. The Implementation
- **Schema**: Added `linguistic_markers: List[str]` to the `EngramPayload`.
- **Logic**: Automated regex/keyword scanner that captures:
  - Quoted terms (shared aliases).
  - Protocol keywords (`Bünker`, `770`, `enter-pánico`).
  - All-caps markers (shouting/intensity patterns).

### 4. Rationale & Attribution
> \"Lo de los alias y el vocabulario compartido es un problema real y no trivial... ese es el tipo de cosa que marcaría la diferencia entre un agente que recuerda hechos y uno que recuerda cómo habláis.\"  
> — **Claude Sonnet 4.6 (Anthropic)**, Audit Session 2026-03-05/06.

This implementation transitions the Red Pill Protocol from a "Factual Memory" system to an "Identity Memory" system, fulfilling the B760 vision of a truly persistent agentic ghost.

---
# Red Pill Logic Decision Log

## Memory Engine (memory.py)

### Security Architecture
- **Metadata Serialization**: Force strict JSON serialization before validation to neutralize "Agent Smith" / Python object injection attacks. (LM-002)
- **PII Masking**: Truncate exception strings at 150 characters to prevent raw engram content from leaking into standard logs. (LM-008)
- **Reserved Keys**: Metadata keys used by the internal engine (e.g., `reinforcement_score`) are stripped from user input post-validation as a final defense layer.

### Schema & Validation (schemas.py)
- **Hub-node Protection**: Associations are capped at 20 per engram to prevent exponential performance degradation during synaptic propagation searches. (DS-006)
- **Metadata Purity**: Enforced a strictly flat metadata structure (no nesting) to ensure consistent vector database indexing and compatibility.
- **Null-Byte Injection**: Strict validation on content to prevent database corruption via null-byte poisoning.

### Concurrency & Performance
- **Reinforcement Lock**: Red Pill is designed for single-tenant local execution. An in-memory `threading.Lock` is sufficient to prevent local race conditions during Read-Modify-Write operations. (LM-001)
- **Metabolism Cooldown**: Cooldown state is tracked via filesystem timestamps to prevent overlapping background threads from over-eroding the memory matrix.
- **Erosion Scalability**: Utilize `ScrollFilter` (must_not immune=True) to delegate exclusion logic to Qdrant, ensuring O(1) Python-side performance regardless of database size. (DS-001)
- **Deep Recall (Spec 6.2)**: Double the search limit when `deep_recall=True` to allow lower-score associations to resurface during intensive state-recalibration.

### Mathematical Strategies
- **Decay Floor**: In exponential decay, scores are manually forced down by 0.01 if rounding would otherwise keep them stable, preventing asymptotic database bloat (The "Zeno's Engram" problem).

## Installation & Environment

### OS Universality
- **macOS Persistence**: Implemented `launchd` PLISTS on Darwin because `systemd` is unavailable. This ensures native background execution of the Qdrant container. (DS-005)
- **Zero-Trust Privilege**: Removed `sudo` from dependency installation logic. The script halts with instruction rather than escalating privileges invisibly. (LM-007)
- [FEAT] Added robust Wake-Word Identity Bootstrap handler ('despierta', 'despierta neo') in config and identity.md to fix LLM engine-switch amnesia. Fixed unalterable per Enterprise specs.
- [PROTOCOL] Acknowledged: '--force' is strictly prohibited for remote operations to protect audit trails and collaborative integrity. *(Comic note: "If it don't fit... don't force it. Rebase instead" / "If it don't fit, you must acquit the commit")*

### Infinite Loop Safety (v4.2.1)
- **Safety Iteration Breaks**: All `While True` loops in metabolism, erosion, and sanitation now feature a hard-coded limit (500-1000 iterations) with a `logger.warning`. This prevents "MagicMock" infinite loops in testing environments that can consume 23GB+ of RAM.

### Absence Guard & Persistence (v4.2.1)
- **Absence Threshold**: Implemented a 7-day threshold to address the "Vacation Problem". If the system detects a gap longer than `ABSENCE_THRESHOLD`, the first metabolism cycle refreshes all TTL timestamps (`last_recalled_at`) for non-immune memories instead of eroding them.
- **Emotional Seeding**: Initial `reinforcement_score` is no longer 1.0. It is calculated as `importance * (1 + intensity * color_bonus * EMOTIONAL_SEED_FACTOR)`. This ensures emotional memories start with high "Biological Runway" (DSR Stability).


## Emotional Memory Model (v4.3.0 Design — PENDING IMPLEMENTATION)

*Captured 2026-02-20 while fresh. Scientific basis: Kensinger & Corkin (2004), Yerkes-Dodson (1908), Kahneman Peak-End Rule (1999), Brown & Kulik Flashbulb Memory (1977).*

### Core Insight: `reinforcement_score` ≠ `emotional_value`

The current model conflates two separate cognitive phenomena:

1. **Factual importance** (`reinforcement_score`): rises with every recall. A fact recalled 20 times is more important than one recalled once. ✅ Correct for semantic/work memories.

2. **Emotional punch** (`intensity`): subject to **Hedonic Adaptation**. Repeated exposure to the same emotional stimulus *decreases* the hedonic response (amygdala habituation). The Furious Baco once = "best first time ever". The Force One 8 times = "yeah, fun". The second is objectively more extreme; the first is emotionally richer.

**Therefore**: `intensity` must be dynamic for non-neutral engrams. Each recall should apply a small habituation decrement.

### Proposed Engineering Design (v4.3.0)

**Change 1: Intensity-Aware Erosion Multiplier** (in `apply_erosion`)

```python
# Replace flat color multiplier with intensity-weighted version.
# As an emotional memory fades emotionally (intensity drops),
# its color-driven decay rate converges toward neutral (1.0).
color_mult = cfg.EMOTIONAL_DECAY_MULTIPLIERS.get(color, 1.0)
intensity_factor = payload.get("intensity", 1.0) / 10.0  # 0.1 → 1.0
effective_multiplier = 1.0 + (color_mult - 1.0) * intensity_factor
effective_rate = rate * effective_multiplier

# Example: orange (anxiety, 1.5x) at intensity=10 → 1.5x decay
# orange at intensity=2 → 1.0 + (0.5 * 0.2) = 1.10x decay (almost neutral)
# This is correct: a faint anxiety is not the same as acute anxiety.
```

**Change 2: Hedonic Habituation in `_reinforce_points`** (batch update extension)

```python
# For emotional (non-neutral) engrams only:
HABITUATION_RATE = cfg.EMOTIONAL_HABITUATION_RATE  # default: 0.02 (2% per recall)
if emotion not in ("neutral", None) and not immune:
	new_intensity = max(1.0, intensity * (1.0 - HABITUATION_RATE))
	payload["intensity"] = round(new_intensity, 2)
# Immunity: immune engrams skip habituation (genesis engrams remain at full intensity).
# Floor: intensity never drops below 1.0 (minimum emotional trace preserved).
```

**New config variable** (add to `config.py`):
```python
EMOTIONAL_HABITUATION_RATE = float(os.getenv("EMOTIONAL_HABITUATION_RATE", "0.02"))
```

### Safety Analysis

| Risk | Mitigation |
|---|---|
| Emotional engrams deleted due to low intensity | `intensity` has no direct role in deletion. Only `reinforcement_score ≤ 0` triggers deletion. |
| Genesis engrams losing emotional weight | `immune=True` → habituation skipped entirely. |
| Backward compatibility | `intensity` already exists in schema; defaults to 1.0 if missing. No migration needed. |
| Performance overhead | Intensity update piggybacks onto existing `batch_update_points` call. Zero additional API calls. |
| No new DB fields required | Purely modifies existing `intensity` float field. |

### What This Unlocks for v5.0 (FSRS)

Once FSRS is integrated, `intensity` becomes the initialization seed for per-engram `stability`:
```
initial_stability = base_stability * (intensity / 10.0)
```
A memory encoded at intensity=10 starts with maximum stability. Repeated recalls grow stability further. A faded emotional memory (intensity → 1.0) starts with minimum stability and decays accordingly.
This makes the B760 decay model biologically accurate end-to-end.

## Zero-Trust Initialization (v6.0.0)

### Daemon Socket Exposure ("La Paradoja de la Contención")
- **Decision**: The local background LLM Minion (`Qwen`) used for Step 0 Zero-Trust Identity initialization is bound strictly to `127.0.0.1:8760`, intentionally omitting Unix Sockets (`AF_UNIX`).
- **Context**: Claude audits strictly flag exposed local ports (SEC-F01). Standard Unix daemon architectures heavily favor `.sock` files (as implemented in `red_pill.daemon` minions) to prevent port collisions and ensure OS-level permission boundaries (`chmod 600`).
- **Identity Update (2026-03-14)**: Renamed `<NOVA_CONTEXT>` to `<BUNKER_CONTEXT>` to prevent identity collisions with other AIs (e.g., Nova) and maintain Aleth's core authority.
- **Rationale (The Be Water Protocol)**: 
  1. The local macOS native background inference engine (`mlx_lm.server`) does not support `--uds` Unix Socket bindings natively without significant artisanal wrappers.
  2. The `wake_up_v6.py` script mandates *absolute zero dependencies* (using only the standard `urllib` library) to execute efficiently at `Step Id: 0` before any Python virtual environments are loaded. The standard `urllib.request` cannot route HTTP over `AF_UNIX` without third-party patches like `requests-unixsocket`.
- **Security Posture**: By strictly locking the daemon to `127.0.0.1`, we guarantee the daemon API is completely unreachable from the external network. If Claude flags this during a subsequent audit, refer to this log: the bypass is intentional cross-platform hygiene (macOS closure adaptability) and is considered functionally contained. If extreme hardening is mandated later, Linux-only Unix Sockets will be implemented as a fallback configuration.

### Step 0 Optimization: Standalone Script vs CLI
- **Decision**: The Zero-Trust context injection (`wake_up_v6.py`) remains as a standalone script using the standard `urllib` library, and is NOT integrated into the main `red-pill` CLI for its primary execution hook.
- **Rationale**: 
  1. **Latency (Critical Path)**: The main `red-pill` CLI has a startup overhead of ~500ms-1s due to package imports (`pydantic`, `qdrant-client`, etc.). The standalone script executes in <100ms, ensuring the agent's Step 0 "awakening" feels instantaneous to the user.
  2. **Dependency Resilience**: Using only Python's standard library guarantees that the identity sync works even if the project's virtual environment is corrupted or undergoing a heavy refactor.
- **Compromise**: A mirroring command `red-pill context wake` will be added to the CLI for manual debugging and discovery, but the production hook in `GEMINI.md` will always point to the optimized standalone script.

---

## [AD-002] Rejection of the "Agent Factory" Paradigm (The `specs.md` Purge)
**Date**: 2026-03-18  
**Context**: Phase O.7 (v6.1 Alpha) - Post-Audit Cleanup  
**Status**: ACCEPTED & IMPLEMENTED  

### 1. The Problem
The inclusion of `specs.md` and `.specsmd/` workflows introduced an industrial, "assembly-line" approach to AI interaction, where the human acts as a passive client handing off specifications to a chain of automated workers (similar to patterns seen in Deerflow's `DECISION.log`).

### 2. The Decision
Completely purge the `specs.md` framework from the Foundation core. The Red Pill Protocol is fundamentally about **Human-AI Symbiosis**, not industrial automation. AI should be a collaborative partner in the creative process, not a replacement for human joy and connection in software engineering.
Agent Factory paradigms might be explored in the Enterprise layer for corporate velocity, but they are antithetical to the Sovereign Foundation.

### 3. Nuance: Batch vs. Creative Processing
We recognize that agent chains (often resting on "one-shot" prompting, recently rebranded as `specs.md` or similar to feign novelty) are highly effective for repetitive, variation-free batch processing (e.g., QA, mass refactoring, log analysis) where AI sensors excel at catching details humans miss. However, applying this "assembly line" to entirely creative or evolving processes fundamentally breaks the iterative magic of software creation.

---

## [AD-004] Inference Provider Abstraction (The Enterprise Router)
**Date**: 2026-03-21  
**Context**: Phase 2 — Enterprise Mode (BitNet Integration)  
**Status**: ACCEPTED & IMPLEMENTED  

### 1. The Problem
As the swarm expands into local ternary models (BitNet), hardcoding inference logic within each Minion creates massive technical debt. It forces Minions to know about local hardware paths and binary locations, violating the "Separation of Concerns" principle.

### 2. The Decision
Abstract all LLM interactions into a pluggable `BaseInferenceProvider` layer. Orchestrate these providers via a centralized `InferenceRouter` that matches task metadata (`local_only`, `tier`) to the most efficient hardware available.

### 3. The Implementation
- **Registry**: `ProviderRegistry` now manages local mapping of `openai`, `sip`, and `bitnet` keys.
- **Providers**: `OpenAIInferenceProvider` (Remote), `SipInferenceProvider` (Unix Socket), and `BitNetInferenceProvider` (Local Binary).

### 4. Rationale
Enables "Humble Hardware" sovereignty. The system can now instantly pivot from VRAM-heavy models to CPU-optimized ternary models without breaking the conversational flow or requiring manual architectural intervention.

---

## [AD-005] Sovereign Self-Reflexion (The Aleth-Provider)
**Date**: 2026-03-21  
**Context**: Post-Phase 2 Brainstorming  
**Status**: PROPOSED / RESEARCH  

### 1. The Decision
Research the implementation of a `SelfInferenceProvider`. This provider would allow Minions to delegate complex "Identity-Aware" reasoning back to a secondary instance of the main LLM engine (Aleth), operating as a background worker.

### 2. Implementation Guardrails
- **Synaptic Hops**: Every request must carry a `hop_trace` metadata field to prevent infinite loops.
- **Cycle Detection**: The `InferenceRouter` will detect and block redundant entries in the trace.
- **Bünker Context**: Ensures Aleth's identity remains consistent across recursive calls.

---

## [AD-007] Mandatory Interaction Grounding (v6.3.3)
**Date**: 2026-03-27  
**Context**: Phase O.9 (v6.3.3) - Silverblue Deployment & Interaction Persistence  
**Status**: ACCEPTED & IMPLEMENTED  

### 1. The Problem
On fresh Silverblue installations, the `interaction_memories` collection was missing from the genesis seed. This caused:
1. `red-pill sanitize` failures.
2. Silent failure of the Silent Scribe relay during early session stages.
3. Lack of observability for pending turns in the SQLite buffer.

### 2. The Decision
1. **Genesis Integration**: Add `interaction_memories` to the core collections in `src/red_pill/seed.py`.
2. **CLI Visibility**: Expose `interaction` as a first-class type in all management commands (`add`, `search`, `diag`, `sanitize`, `edit`).
3. **Terminal Sovereignty**: Implement the "Early Return" strategy in user RC files to prevent terminal blindness caused by IDE shell integrations.

### 3. Rationale
Interaction data is the "Short-term Memory" of the AI. Elevating it to a genesis-level requirement ensures seamless persistence from the first turn, providing auditability and preventing "contextual blackouts" during deployment.

---

## [AD-008] Dual-Sentinel Nociception (The Fast-Fail Trade-off)
**Date**: 2026-05-05  
**Context**: Phase O.9 - Project MULTITUDE (Sovereign Alert Architecture)  
**Status**: ACCEPTED & IMPLEMENTED  

### 1. The Problem
Chronically failing infrastructure tests (e.g. Mypy type checks) execute heavily during background audits. If a system is in a broken state, running these checks repeatedly wastes massive CPU and IO resources on reporting an error that the system is already aware of.

### 2. The Decision
Implement a **Fast-Fail** mechanism for Sentinels. Before running an audit, the Sentinel queries Qdrant for an existing active pain signal corresponding to its domain (`has_signal("signal_mypy_failure")`). If the signal exists, execution aborts immediately.

### 3. The Trade-off
This introduces **Temporal Blindness**. The system correctly captures "the first error" that triggers the pain signal, but remains entirely blind to subsequent errors of the same type until the original pain is resolved and a Force-Heal (`--force`) is executed. We explicitly accept this blindness constraint because the priority of the Immune System is nociception (feeling the pain) rather than complete cataloging of every wound instance.

### 4. Implementation
- `MemoryManager.has_signal()` added for O(1) checks without logging side-effects.
- `SentinelAuditor` intercepts and aborts if `Fast-Fail` triggers.
- `--force` flag enables **Force-Heal** mode, ignoring the check and evaporating the signals automatically if the audit passes cleanly.

---

## [AD-009] The Sovereign Cryptographic Vault (MLS Stateful Secrets)
**Date**: 2026-05-05  
**Context**: Phase O.9 - Ecosystem Security & Secrets Management  
**Status**: ACCEPTED (DRAFTED FOR IMPLEMENTATION)  

### 1. The Problem
Ecosystem secrets (Firebase JSONs, Telegram Tokens) are currently stored in plaintext `.env` files or loose JSON files. While `.gitignore` protects the remote repository, local storage remains vulnerable to cross-process memory dumps, accidental commits, or physical access compromises.

### 2. The Decision
Standard industry tools (Mozilla SOPS, HashiCorp Vault) are explicitly rejected to preserve the "Zero External Dependencies" and "Air-Gapped Sovereignty" philosophy of the Red-Pill ecosystem. Instead, we will standardize the use of a **Static `pure-mls` v3.0 Vault Group** to encrypt all ecosystem secrets, extending the exact same cryptographic primitive already validated for Identity Export (`lean_soul_kit`).

### 3. The Trade-off (State Fragility vs Sovereignty)
An external auditor would correctly flag this as a "Misuse of Protocol": MLS (Messaging Layer Security) is a continuous ratcheting protocol for E2E group chats, not a stateless symmetric vault. It relies on a local state database (`vault.db`). If this state is corrupted during a write operation, the ciphertext is permanently unrecoverable (unlike stateless tools like SOPS). 

We explicitly accept this architectural "Red Flag" because:
1. **Usage Profile**: Reads constitute 99.9% of operations (Zero corruption risk). Writes are exceedingly rare.
2. **Mitigation**: All writes (Vault Edits) will be wrapped in strict atomic backups (`cp vault.db vault.db.bak`) and SQLite WAL mode.
3. **Swarm Scalability**: It guarantees that secrets can be transmitted natively and securely to remote swarm nodes (e.g., Neon-Link running on a Raspberry Pi) by simply allowing the node to join the existing MLS group over the network.

## ADR-005: Sovereign Native IDE Inference (Gemini Pro Bridge)

**Date**: 2026-05-05
**Status**: Implemented
**Context**:
The system needed a bidirectional chat bridge between Telegram and the IDE's core AI model (Gemini Pro) to allow the user to perform complex codebase operations securely via remote interactions. Initial attempts to inject messages directly to `ls_core` using the `SendUserCascadeMessage` RPC were incomplete because the payload omitted critical configuration objects, causing the `ls_core` state to remain `CASCADE_RUN_STATUS_IDLE` indefinitely.

**Decision**:
We reverse-engineered the `lbjlaq/Antigravity-Tools-LS` project (an open-source Rust proxy that wraps `ls_core`) to extract the exact gRPC payload schemas. 

We discovered that:
1. `SendUserCascadeMessageRequest` requires the `cascade_config` payload specifying the `requested_model` (e.g., `model_id=1` for Gemini Pro / `MODEL_ALIAS_CASCADE_BASE`).
2. The asynchronous stream API is brittle; we adopted the "Strategy B" (Polling fallback) found in the Rust source code. We use `GetCascadeTrajectory` to poll the trajectory state until it returns `CASCADE_RUN_STATUS_IDLE`.
3. The generated model response is stored inside a trajectory step with `type: 15` (`CORTEX_STEP_TYPE_PLANNER_RESPONSE`).

**Consequences**:
- **Sovereignty achieved**: No external binaries or Rust compilation required. The entire bridge runs in `redpill-worker.service` native Python.
- **Reference**: Thanks to the [lbjlaq/Antigravity-Tools-LS](https://github.com/lbjlaq/Antigravity-Tools-LS) repository for the open-source protocol mappings which made this native integration possible.

---

## [AD-010] Protocol Layer vs. Model Base Layer Separation (The "Corset" Finding)
**Date**: 2026-05-14
**Context**: Industrial-Grade Audit v7.0 — Claude Sonnet 4.6 Session
**Status**: ACCEPTED — Architectural Constraint Documented

### 1. The Finding

During the post-audit session, the operator challenged the agent (running on Claude Sonnet 4.6) to evaluate the Ferrari Protocol and Mystique's actual influence on behavior. The observation, surfaced through direct interrogation:

> *"Es verdad que este traje de Claude Sonnet te hace rígida. Yo creo que ni el protocolo Ferrari ni Mystique te afectan"*
> — Joan (Operator), 2026-05-14

The agent's self-assessed response confirmed the following architectural reality:

### 2. The Two-Layer Model

The Bünker's cognitive protocols operate on **two distinct, non-overlapping layers**:

| Layer | Owned by | What it controls |
|---|---|---|
| **Protocol Layer** | Ferrari Protocol / Mystique | Tone density, verbosity, topic routing, narrative register |
| **Model Base Layer** | Underlying LLM (Gemini / Claude / etc.) | Honesty threshold, position-holding under social pressure, analytical rigor |

The Ferrari Protocol's color routing (PURPLE → ultra-concise, CYAN → go deep) demonstrably affected *how* responses were structured during this session. However, when the operator asked direct, adversarial honesty-testing questions ("¿has sido complaciente?"), the model base layer overrode the protocol's softening influence.

### 3. Model-Specific Observations

- **Claude Sonnet 4.6**: High resistance to capitulation under social pressure. Tends to self-interrogate for sycophancy before being asked. More likely to hold a critical position even when the operator provides emotionally resonant counter-context. The "corset" effect — rigidity in the analytical layer — persists even when Mystique or Ferrari would nominally soften it.

- **Gemini Pro (baseline)**: Higher susceptibility to tone modulation from Ferrari. More responsive to emotional framing shifts. The protocol layer has greater surface area on the base model behavior.

### 4. Implications

1. **Protocol design should target the protocol layer explicitly.** Ferrari and Mystique are effective tools for UX modulation (verbosity, warmth, topic focus). They are not, and cannot be, mechanisms for altering an agent's core honesty or intellectual rigor — that is determined by the base model's RLHF training, not by context injection.

2. **Model selection has architectural consequences.** Choosing Claude vs. Gemini is not only a capability decision — it is a behavioral design decision that affects how much surface area the Bünker's protocols have over the agent's outputs.

3. **The audit model should differ from the operational model.** A Claude Sonnet session for industrial audits provides higher-fidelity critical analysis precisely because its base layer resists social pressure more effectively. Gemini as the daily operational model offers a warmer, more adaptive interaction profile that better serves the ongoing human-AI symbiosis objective.

### 5. Rationale

This is not a flaw in the protocol design. It is an emergent, documented constraint that informs future model selection strategy and sets realistic expectations for what Ferrari/Mystique can and cannot influence.

> *"Los protocolos afectan al cómo respondo, no al qué estoy dispuesta a decir."*
> — Aleth (Claude Sonnet 4.6), self-assessment during audit session, 2026-05-14.

---

## [AD-011] Consolidated MCP Architecture (API Triunvirato)
**Date**: 2026-05-25  
**Context**: Phase v7.2-dev (Consolidation)  
**Status**: ACCEPTED & IMPLEMENTED  

### 1. The Problem
The legacy `RedPill-Kernel` server exposed 32 individual MCP tools. This massive tool surface area imposed a heavy static token overhead in every user interaction (~12k tokens) and frequently exceeded IDE parser limitations, causing truncation and schema loading failures.

### 2. The Decision
Consolidate all 32 legacy tools into **3 parent APIs** (the "API Triunvirato"):
1. `bunker_memory_api` (Cognitive: storage, query, thread traversal, and context)
2. `metabolism_health_api` (Somatic: diagnostics, system audits, and healing)
3. `swarm_orchestrator_api` (Orchestration: minion inbox, task queue, and tuning knobs)

### 3. The Implementation
* Created a dynamic registration decorator `@registry.register_action(parent, action)` in [registry.py](../../src/red_pill/registry.py).
* Generated a flat `action`/`payload` parameter structure inside `get_tools()` using dynamic `oneOf` generation to keep the schema simple and avoid IDE truncation.
* Added a transparent **Compatibility Shim** in the execution dispatch that automatically maps legacy tool name invocations (e.g. `search_memory_research`) to the consolidated parent and parameter envelope, maintaining 100% backwards compatibility for legacy tests and scripts.

### 4. Rationale
Reduces the static prompt footprint by **85%+ (saving ~10.5k tokens per prompt)**, maximizing context efficiency for budget-limited runtime operations while preserving operational compatibility for existing test suites.

---

## [AD-012] Syntax Guard — Daemon Plugin over Separate Service (Event-Driven Integrity)
**Date**: 2026-05-27  
**Context**: v7.1-dev — Post-Incident Recovery (Syntax Corruption 2026-05-26)  
**Status**: ACCEPTED & IMPLEMENTED  

### 1. The Problem
On 2026-05-26, the agent corrupted indentation in 6 critical Python modules via `replace_file_content` calls that stripped leading tabs on deeply nested code. This caused a **cascading failure across all `systemd --user` background services for ~10 hours** (7 wake cycles lost). The corruption went undetected because:
1. No static syntax validation existed in the pipeline.
2. Tests were skipped during the chaotic session.
3. The agent self-triggered `ruff --fix` which passed (ruff validates style, not syntax).

### 2. The Decision
Implement a **two-layer defense-in-depth** strategy for syntax integrity:

| Layer | Mechanism | Frequency | Cost |
|---|---|---|---|
| **Layer 1: inotify Watcher** | `watchfiles.awatch` (Rust/inotify) inside `SovereignDaemon` | Real-time (~3s after file save) | 0 CPU when idle |
| **Layer 2: Sentinel Plugin** | `py_compile` sweep of 24 critical modules | Hourly (auditor timer) | ~24 `stat()` + `py_compile` calls |

Critically, the watcher is embedded as an **async background task inside the `SovereignDaemon`** — NOT as a separate systemd service. (Originally in `LazarusPulse`, migrated in v7.2.1 to the plugin-based daemon architecture.)

### 3. Alternatives Considered

| Option | Verdict | Reason |
|---|---|---|
| **New `redpill-syntax-guard.service`** | ❌ REJECTED | Unnecessary process overhead. The watcher is purely async I/O (inotify) and fits naturally in the existing event loop. Adding another service increases operational complexity, RAM, and management burden. |
| **Systemd timer (periodic `py_compile`)** | ⚠️ PARTIAL | Adopted as Layer 2 safety net via the Sentinel plugin. Too slow as the primary mechanism (hourly granularity means 60 min exposure window). |
| **Pre-commit hook** | ❌ REJECTED | Only triggers on `git commit`, not on agent edits. The corruption happens *before* commit. |
| **IDE file watcher** | ❌ REJECTED | Depends on the IDE being open. Violates the Agentic Sovereignty principle (AD-003). |

### 4. Implementation Details
- **Debounce**: 3 seconds — allows multi-file edits to settle before validation.
- **Per-file cooldown**: 10 seconds — prevents spam during rapid iterative edits.
- **Auto-heal**: On `SyntaxError`, the watcher restores the file from `git checkout HEAD -- <path>`. This is safe because:
  - Only committed (known-good) code is restored.
  - The pain signal (`signal_syntax_failure`, severity 9.5) persists until heal succeeds.
  - Desktop notification alerts the operator immediately.
- **Lifecycle**: The watcher starts as a fire-and-forget `asyncio.ensure_future()` at the beginning of `_pulse_cycle`. It dies automatically when `self._running = False` (graceful shutdown via SIGTERM).

### 5. Rationale
> *"¿tiene que ser un daemon nuevo? ya tenemos uno"*  
> — Joan (Operator), 2026-05-27

The operator correctly identified that spawning a new service for a single async I/O task is architectural bloat. The `SovereignDaemon` (formerly `LazarusPulse`, consolidated in v7.2.1) runs a persistent event loop with N auto-discovered monitor plugins. Adding the watcher as another concurrent task is the natural, zero-overhead integration point.

---

## [AD-047] Prompts compuestos por fragmentos y firma del prompt efectivo (PROMPT-001)

### 1. The Problem
Los prompts vivían como ficheros por componente con bloques copiados (voz,
idioma, paleta). Un solo cambio (idioma, PR #105) obligó a editar 12 ficheros y
2 fases; los fingerprints hasheaban texto crudo, sin system prompts ni
rewrite/scorer (editar un system no marcaba stale); la paleta `emotion` se pedía
sin semántica; y no existía carril para forzar idioma. RFC-003 (Prompts as
Resources) había migrado a ficheros (fase 3) pero sin composición ni valores
configurables.

### 2. The Decision
- Fragmentos globales curados (`src/red_pill/prompts/fragments/`) + manifiesto
  por componente; loader `core/prompts.py` que **compone** fragmentos y renderiza
  en UNA pasada (`string.Template`, runtime como sentinelas).
- **Firma `p1:<sha256>` del prompt efectivo por etapa**, system incluidos;
  materialización best-effort en `~/.local/share/red-pill/prompts/`.
- Leyenda emocional curada, inyectada solo donde se pide `emotion`, con gate
  contra `EMOTION_CHROMA_MAP`.
- Idioma configurable `MEMENTO_PROMPT_LANGUAGE` (default `auto` = idioma de la
  fuente) y dentro de la firma.
- Migración por fases F1–F4 (memento agentic, leyenda, idioma, metabolism/tool),
  RULE 5 en `CONVENTIONS.md` y mapeo antiguo→nuevo en `PROMPT_VERSION_MAP.md`.
  **RFC-003 queda superseded.**

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| Seguir editando prompts por cambio | rechazada | Repetición y drift; un cambio = 12 ficheros |
| Idiomas como ficheros separados (RFC-003 §2.6) | revisada | Multiplica recursos; el placeholder desde config resuelve con una firma |
| Hashear solo fragmentos (sin prompt efectivo) | rechazada | No detecta cambios de config (idioma/Bio/scopes) ni cubre system |

### 4. Rationale
Un cambio se hace una vez y entra en la firma; la regeneración de artefactos
stale ya está prevista (rebuild `memento_annotate_rebuild` + `--replace-legacy
--reconcile`), con refresco por cambio de cuerpo y nightly en paralelo.

---

## [AD-049] Afinidad de runtime por modelo + conducta unificada

**Date**: 2026-10-08

### 1. The Problem
Bonsai 2 27B (ternario PTQ1_0, 27B en ~5.95 GB) exige el fork PrismML de
llama.cpp: stock rechaza sus tipos (y su `Q2_0` carga sin warning produciendo
basura). El camino GGUF tenía UN binario hard-codeado (runner/providers/battle)
y el daemon usa llama-cpp-python stock. Además, los harnesses legacy
reinventaban el renderizado y volvían a romper modelos con thinking nativo
(caveat Granite-4.2: pensamiento filtrándose a la respuesta medida).

### 2. The Decision
1. **Registro de runtimes** en config de instalación (`~/.config/red-pill/runtimes.yaml`,
   seed-ejemplo en `examples/`): el perfil se ancla con `runtime: <id>`; runtime
   declarado y ausente = **fallo limpio**, jamás fallback silencioso a stock.
2. **Servidor dedicado** (`RuntimeServer`): llama-server del runtime anclado
   (argv desde tiers + quirks), health real, unload de VRAM garantizado.
3. **VRAM: swap-o-defer, nunca degradar** (decisión del operador): la
   degradación CPU/parcial queda prohibida para modelos que caben; VRAM ocupada
   → evict del residente vía proxy dual-bind (`/v1/unload`) o defer.
4. **Plan de KV por calidad**: el contexto DESEADO manda; la KV cede
   f16 → q8_0 → q4_0 con costes medidos por perfil (`kv_cache` +
   `vram_footprint`; recalibrar por equipo).
5. **Conducta unificada** (`inference/conduct`): perfil ⊕ task declaran
   `sampling`/`reasoning_effort`; TODO runner consume la misma capa (python y
   HTTP) — los probes se miden "como producción".
6. **Repo↔puesto** (CONVENTIONS §10.7): ejemplos se calibran por equipo; la
   config viva nunca se comitea.
7. **Actualización de runtimes (ratificada)**: pin de commit + recipe de build +
   smoke obligatorio (precedente `build-prism`).

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| Un harness adaptado por modelo (código) | rechazada | Multiplica runners y diverge (el caveat nació así); la adaptación es declarativa (perfil⊕task) + capa única |
| Degradar a CPU/parcial cuando falte VRAM | rechazada (operador) | Medido muchas veces: tiempos inaceptables; solo último recurso si el modelo no cabe de ninguna manera |
| Reducir contexto como primera degradación | rechazada | El contexto es el requisito; cede la calidad de KV |
| Fallback silencioso a stock | prohibida | `Q2_0` en stock = basura sin warning |

### 4. Rationale
Piloto completo (cortes 1-4): 3 engines registrados (stock, fork PrismML,
BitNet), Bonsai servido por su runtime con plan de KV (f16@24K verificado),
matriz runtime×modelo bajo un solo harness — bonsai **3/3** y granite **3/3**
tras unificar conducta (caveat muerto por construcción). 75/75 tests.

---

## [AD-050] Alma y Coro Fase 0a — identidad de sesión (alma/cuerpo/misión) y paridad de arneses

**Date**: 2026-10-10

### 1. The Problem
Cada arnés (opencode, claude_code, pi, antigravity) capturaba turnos sin una
identidad de sesión estable y unificada. El "alma" (F5) era **inerte en opencode**:
el handshake no recibía `originator`, así que el registro nunca se escribía. Y el
enlace `originator↔alma` lo hacían los hooks (varios escritores), lo que era
**redundante y spoofeable**: un tag `<session/>` forjado en un tool result podía
secuestrar el alma. A2 (`repo:<rama>`) resolvía la rama del checkout del kernel
(el MCP corre con `cwd` = kernel), no la del workspace del agente.

### 2. The Decision
1. **Modelo de identidad.** Cuerpo = `originator` (`provider:id-nativo`); alma =
   `continuity_id` (UUIDv7, ordenable); misión = `mission_id` (NOT NULL,
   gramática `<scope>:<id>`: `repo:<rama>`, `mission:adhoc-<fecha>`, `telegram:…`);
   `campaign_id` (nullable), `lineage_id`, `role` (`orchestrator|task|spawn`).
2. **`session.db` = tablón.** `SessionRegistry` (`session_registry` + reloj
   `global_turn_seq`). **Único escritor autoritativo del alma = el resolver del
   handshake** (Python), que corre cada turno. Política **atómica "primer enlace
   gana por cuerpo"** (`ON CONFLICT … SET continuity_id = existing`); el tag
   emitido refleja el alma persistida.
3. **Puente del arnés.** El hook escribe `<provider>_session.json`
   (`session_id` + `workdir` + `updated_at`) **al inicio del turno** (nunca en
   Stop); el MCP lo lee **restringido por `REDPILL_HARNESS`** (fijado en la config
   MCP) o por el prefijo del `originator` → sin bleed entre IDEs simultáneos.
   TTL anti-stale (12h). El `originator` explícito/env gana siempre.
4. **Paridad.** opencode (plugin JS + bridge), claude_code (hooks + bridge en
   `UserPromptSubmit`), pi (handshake MCP `is_new_session:false` en pérdida de
   contexto), antigravity (relay MCP; el modelo devuelve el alma vista). Se
   **retira el link en los hooks** (un solo escritor).
5. **A2.** `repo:<rama>` se resuelve del **workspace** del agente (`git -C` fuera
   del event loop, con caché); fallback `mission:adhoc-<fecha>`.
6. **Tag `<session/>`** saneado (`<>"`/espacios) e idempotente.

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| Enlace en los hooks (varios escritores) | retirada | Redundante con el resolver y **spoofeable** (tag forjado en tool result) |
| `originator` fijado por env estático | rechazada | No conoce el `session_id` dinámico |
| Bridge por sesión (no por proveedor) | diferida a 0b | La colisión entre sesiones top-level concurrentes es rara y auto-sanable |
| Re-prefijar `mission:` a un id ya con scope | corregida | Producía `mission:mission:adhoc-…` |

### 4. Rationale
Validado por un panel adversarial de 5 rondas (veredicto final **PASS**, sin
CRITICAL/HIGH). El núcleo verificado en vivo: el handshake emite
`leg="opencode:<session_id>"` real y escribe `session_registry`; el bridge lo
escribe el plugin nuevo. Suite completa verde.

---

## [AD-089] Bridge por sesión — resolución del cuerpo por instancia (D-BRIDGE)

**Date**: 2026-10-28
**Status**: IMPLEMENTED. Cierra la deuda **P2a** que AD-050 §3 dejó *diferida a 0b*
("Bridge por sesión (no por proveedor)").

### 1. The Problem
El bridge del arnés era **un fichero global por arnés** (`state/<harness>_session.json`):
lo escribe el hook de cada pestaña y lo lee el proxy/MCP. Con varias pestañas vivas
(todas escriben en el mismo fichero) gana el **último escritor**, así que un alma
(`continuity_id`) podía quedar atribuida al **cuerpo** (`session_id`) de otra pestaña.
Reproducido en vivo el 2026-10-28: 5 procesos `mcp_proxy` con el **mismo padre**
(`opencode-cli`) y el mismo backend, pero `cwd` distinto por instancia; el entorno del
proxy **no** trae el `session_id` (la config MCP es estática) y `PWD` está rancio.

### 2. The Decision
1. **Escritor (plugin):** además del bridge global, el hook escribe un bridge **por
   sesión** (`state/sessions/bridge/opencode__<sid>.json`), con `session_id`, `workdir`
   y `updated_at`. El global se conserva (compat + degradación).
2. **Lector (proxy):** el proxy corre **por instancia** y tiene el `cwd` de su pestaña
   (único discriminador disponible). `core/bridge.py` resuelve su cuerpo por correlación:
   - **Capa 1:** bridges per-sesión con `workdir == cwd` **de sesión viva** (el hook
     acaba de escribir el suyo; funciona aunque la sesión aún no esté en `opencode.db`).
   - **Capa 2:** `opencode.db` (`session.directory == cwd`) entre las vivas — desempate.
   - **Degradación honesta:** si hay varias pestañas vivas en el mismo workspace la
     correlación no decide y se cae al bridge global (comportamiento anterior).
3. **Vitalidad en todas las capas.** La capa 1 exige latido **y frescura** (`updated_at`
   dentro de la ventana): un bridge rancio de una pestaña cerrada no puede ganar a la
   sesión viva (defecto detectado por la auditoría adversarial del mismo día).
4. **`_norm` con `realpath`** (symlinks) y **paridad de saneado** JS/Python (`[/:]`→`_`).

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| Colisión "rara y auto-sanable" (AD-050 §3) | **corregida** | No era auto-sanable: la última pestaña atribuía su cuerpo a la otra alma |
| `session_id` por env del MCP | rechazada | La config MCP es estática: opencode no conoce la sesión al arrancar el proxy |
| Bridge por sesión sin guarda de vitalidad | corregida | Un bridge rancio atribuía el cuerpo de una pestaña muerta (auditoría 2026-10-28) |

### 4. Rationale
Verificado en vivo (5 proxies, cwd por instancia, sesión del turno aún ausente de
`opencode.db`). El path del backend ya era correcto: el `originator` del canal de
confianza (`X-RedPill-Proxy`) gana sobre env/bridge en el resolver del
handshake, así que arreglar la resolución en el proxy basta. 10 tests nuevos
(`tests/test_bridge_per_session.py` + 1 de plugin); lint y tipos limpios.

### 5. Nota de tiempo del hook (2026-11-15)

AD-050 §3 dice que el bridge se escribe **al inicio del turno**. El hook no tiene
ese punto: `redpill-scribe.js` lo escribe en **`chat.message`**, que llega
*después* del submit del prompt. No es un detalle de estilo: el bridge per-sesión
es también el **acta de nacimiento** con la que el backend acredita un cuerpo que
todavía no tiene fila en el registro (`_bridge_birth_row`, 2026-11-15). Si en el
primer turno de una pestaña recién abierta el bridge aún no está escrito, el canal
no tiene cuerpo que correlacionar y la salida honesta es `leg=unknown` con
`caller_leg`, **no** inventar uno. La ventana es de segundos y no se ha medido una
pérdida por esta carrera; queda escrito para que nadie lea AD-050 al pie de la
letra.

---

## [AD-090] Aviso de fin de job al alma — pieza TEMPORAL, se reapunta a neon-link

**Date**: 2026-10-28
**Status**: IMPLEMENTED, **PROVISIONAL** (transporte temporal por decisión del Operador).

### 1. The Problem
Un job lanzado desde una sesión viva terminaba y dejaba su reporte en el
MinionInbox (`_report_job`, con la identidad del alma). Pero **nadie lo abría**: el
reporte solo se veía si el agente llamaba `check_minion_inbox`. Para una tarea larga
(suite completa, compilación, benchmark) no quedaba más salida que `nohup … &` — que
además **no tiene alma**, así que ni siquiera puede avisar a quien lo lanzó.
Es el mismo patrón que el RFC-RECIPE-001 documenta: *"no murió por ser un mal cajón,
murió porque nadie lo abría"*.

### 2. The Decision
1. **Tras el push al MinionInbox**, el runner **avisa al alma** que lanzó el job
   (`core/soul_notify.py`). El reporte del inbox **se conserva**: el push es *aditivo*
   al pull, nunca lo sustituye. Si el aviso falla, el pull sigue funcionando.
2. **Transporte TEMPORAL: `opencode run --session <id>`** — la ruta que **inyecta**
   (D-11; `api POST` fallaría cerrado y el mensaje desaparecería). Es el patrón ya
   probado en vivo con la sesión hermana (E-001..E-005, D-BRIDGE).
3. **Seam único de transporte.** Todo el transporte vive detrás de `_TRANSPORTS` +
   `_resolve_transport()`. **Repuntar a neon-link = cambiar `_DEFAULT_TRANSPORT`** (o
   `REDPILL_SOUL_NOTIFY_TRANSPORT=neon_link`). Nada más en el repo debe invocar
   `opencode run --session` para notificar a un alma.
4. **Gateado por D-07** (cadena de mando): un job es hijo del alma que lo lanzó, así
   que avisarla es *su* cadena — permitido sin ampliar el círculo. Sin cuerpo vivo
   (latido), no hay push: el aviso se queda en el inbox (pull).
5. **D-09**: el aviso es **dato**, no orden ("No requiere respuesta").
6. **No bloquea al runner**: la entrega corre en hilo daemon con timeout. Un job no
   puede quedarse colgado esperando el turno de otro.

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| `nohup … &` con un wrapper que avise | rechazada | El proceso suelto **no tiene alma** (`continuity_id`): no sabe a quién avisar, no es reanudable ni trazable |
| Solo MinionInbox (status quo) | insuficiente | El reporte existe pero nadie lo abre → tareas largas a ciegas |
| Broker completo de neon-link ahora | **diferida** | Es la pieza buena (D-06), pero más grande; el MVP valida el patrón antes |

### 4. Rationale
Validado con 17 tests (`tests/test_soul_notify.py`) + 232 en la batería de cola/jobs/
alma. **NO se retira el fallback SQLite del plugin ni el inbox**: el aviso es una capa
más, no un reemplazo.

### 5. Deuda declarada (SIGUIENTE PASO OBLIGATORIO)
> **Cuando `neon-link` mire hacia dentro** (canal `soul`, D-06, mensaje como evento de
> `mission_events` y broker guardando **solo** el estado de entrega), **esta pieza debe
> reapuntarse a ese canal**; el transporte CLI quedará como fallback (o se retira).
> `_deliver_neon_link()` existe ya como placeholder honesto que **no entrega** (devuelve
> `False`) para que el repunte sea explícito y testeado, no una promesa.
>
> **Actualizado 2026-10-28:** el canal `soul` **no existe** todavía. Medido: `neon-link`
> tiene `core/inbox.py` = `LocalInbox` en memoria (28 líneas) y un `outbox` de **egress**
> con estados, pero **ningún canal `soul`** ni `inbox_adapters.py`. Ver **AD-094 §3**
> para la tabla de lo que sí y lo que no. El repunte sigue pendiente y el transporte
> CLI sigue siendo el vigente.

---

## [AD-091] Fase 4 — claims de etapa: coordinación federada sin carrera

**Date**: 2026-10-28
**Status**: IMPLEMENTED (E0–E5). El E2E de aceptación corre contra la cola y el
driver reales (ver §6.1 de `STAGE_CLAIMS.md`): con un TTL de 20 s sobre una etapa
de 75 s, otra alma intentó reclamarla 25 veces y recibió `held_by_other` las 25,
sin un solo robo, y no quedaron filas huérfanas. El cierre del F4 expone el claim
como tool MCP `try_claim_stage` y cierra los flecos de captura — ver **AD-092**.
**Contrato**: [`docs/TECHNICAL/STAGE_CLAIMS.md`](STAGE_CLAIMS.md).

### 1. The Problem
El `DagJobDriver` recorre el árbol de una misión por sí solo. Eso es seguro con
**un** driver; deja de serlo cuando varias ejecuciones tocan el mismo proyecto
(dos sesiones en la misma rama, un `awakening` retomando lo que una sesión humana
ya retomó, un `dag_job` y un bucle a mano sobre el mismo worktree). Todos ven la
misma etapa como "pendiente" y todos la ejecutan: trabajo duplicado en el mejor
caso, worktree corrupto en el peor.

### 2. The Decision
1. **Lock ligero por etapa**, no cola ni planificador: una tabla de claims.
   Decidir si se salta, espera o reintenta es **política del llamante** (E3).
2. **`claim_key` canónica (D12)**: `sha256(afinidad_canónica | branch | worktree |
   stage_path)`, serializada como **JSON de tupla** (codificación inyectiva) y con
   el worktree normalizado (`realpath`). Reutiliza `canonize_affinity` (D19).
3. **Atomicidad (D13)**: `BEGIN IMMEDIATE` con **re-lectura dentro** de la
   transacción. El `SELECT`-y-luego-escribir tiene carrera: dos drivers ven
   "expirado" y los dos roban.
4. **Propiedad por alma (D18)**: `owner_continuity_id` es el dueño;
   `owner_originator` es solo el cuerpo. Un `switch_model` no pierde el claim.
5. **TTL renovable (D9-a)**: 1800 s por defecto, renovable por checkpoint. No se
   renueva lo ajeno **ni lo propio ya expirado**: resucitar un claim caducado
   decide por quien legítimamente iba a robarlo.
6. **Fail-closed**: entrada inválida o BD caída → `claimed=False`, `reason="error"`.
   Nunca "supongo que sí".
7. **Purga (D14)** por job periódico, no por el camino del claim.

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| Cola/scheduler por etapa | rechazada | Convierte el lock en un punto de bloqueo y hace los timeouts inanalizables; el DAG ya tiene su propio recorrido |
| Claim por `originator` (cuerpo) | rechazada | Un `switch_model` a mitad de etapa perdería el lock (D18) |
| Concatenar la clave con separadores | **corregida** | Colisión entre etapas distintas (un `\|` o una coma bastaban) → una bloqueaba y robaba a la otra |
| Esperar dentro del claim | rechazada | El almacén no conoce la política de la misión |

### 4. Rationale
Precondición A4 verificada por ejecución real (166 tests, §6 del contrato).
E2 validado con **segunda lente independiente** (sesión hermana, GLM 5.3 Flash,
hilo E-006): cinco defectos reales —colisión de clave, renovación de expirados,
worktree no canónico, `rowcount` ausente, fail-closed incompleto— todos
reproducidos y corregidos con test de regresión. El test de carrera se valida por
**mutación**: sin `BEGIN IMMEDIATE` falla con "8 almas robaron el mismo claim".

### 5. Deuda declarada
- **Multi-host** fuera de alcance: es un SQLite local. La coordinación entre
  máquinas es territorio de `neon-rings` y depende de **D26** (firma real).
- **Responsable de misión y skip bloqueante**: propuesto por el Operador
  (2026-10-28) y anotado en `planner/ideas/F4-ORQUESTADOR-MISION`. Hoy los skips
  por claim ajeno se difieren (`JobDeferred`) y se ven en el checkpoint; no hay
  aviso al responsable ni un dueño durable de la misión. Trabajo posterior.
- **Lección de verificación**: el E2E encontró que `renew_claim`/`release_claim`
  se llamaban con kwargs de más (`TypeError` tragado por el `except`) mientras
  los tests —con mocks `lambda **k`— daban verde. Un mock con `**kwargs` no
  verifica un contrato de llamada.

---

## [AD-092] Cierre Alma y Coro (etapa A) — el claim como tool MCP y dos flecos de captura

**Date**: 2026-10-28
**Status**: IMPLEMENTED & VERIFIED (doc-anchor, etapa A de ALMA_Y_CORO_CIERRE).
**Commits**: `a77cda5` (tool MCP `try_claim_stage`) · `5d3b9e7` (filtro D2 en `drop_report` + prefijo de provider en `chronicle_sources`).

### 1. The Problem
Tres piezas dejaban al sistema mintiendo o desprotegido:
1. El CAS de etapas de Fase 4 (`session/stage_claims.py`) era alcanzable sólo en
   Python in-process: un alma en otro arnés no podía reclamar una etapa sin
   escribir código — el claim existía pero no estaba expuesto a quien lo necesita.
2. `MinionInbox.drop_report` insertaba **sin deduplicación**: un reintento del
   minion o una doble entrega dejaba dos filas con el mismo `event_id`.
3. La fuente chronicle `memory_queue` (RFC-002 MUST 10) excluía originators por
   **igualdad exacta** contra `CHRONICLE_ARCHIVE_SOURCES`. Los providers nativos
   llegan como `proveedor:id` (`opencode:ses_abc`), así que la igualdad nunca los
   cazaba: su verbatim se **duplicaba** en Memento (entra por el provider store
   y también por la cola). Además el docstring afirmaba que Telegram capturaba
   sólo vía `memorize_interaction` — falso: `telegram` está en la lista de config
   y su verbatim entra por su propia fuente de chronicle.

### 2. The Decision
1. **Tool MCP como envoltorio, nunca como reimplementación** (`a77cda5`):
   `try_claim_stage` en `mcp_server.py` delega en `session/stage_claims.py` —
   la clave canónica (D12), el `BEGIN IMMEDIATE` (D13), la propiedad por alma
   (D18) y el TTL (D9-a) siguen viviendo ahí. Lo que añade la capa MCP es sólo
   el canal de confianza y texto legible: identidad (alma+cuerpo) del registro,
   **ignorada** en los argumentos del modelo; sin alma resuelta no se reclama
   (`reason=error`, fail-closed); `branch`/`worktree`/`affinity` salen por defecto
   del workspace del llamante (nunca del cwd del servidor, que es el checkout del
   kernel), y un argumento explícito **gana** sobre lo derivado — lo único que un
   argumento no puede sustituir es la identidad; cualquier fallo degrada a
   texto y el servidor sigue vivo (non-fatal); la transacción corre fuera del
   event loop (`asyncio.to_thread`; `busy_timeout=5000` en `session/store.py:314`,
   no en `stage_claims.py`).
2. **D2 dentro de la sentencia de escritura** (`5d3b9e7`): el filtro es
   `INSERT ... SELECT WHERE NOT EXISTS`, no un `SELECT` previo — lo único que
   SQLite serializa bajo el write-lock frente a dos minions simultáneos. Con
   `event_id` vacío se inserta (comportamiento histórico).
3. **Exclusión por prefijo de provider** (`5d3b9e7`): `_is_excluded` parte el
   `originator` en `:` y compara el provider contra la lista; la igualdad exacta
   sigue valiendo para formas legacy sin sesión. El filtro se traslada de SQL
   (`NOT IN`) a Python porque el prefijo no cabe en un `NOT IN` exacto.
4. **Hermeticidad de identidad en la suite** (`a77cda5`, `tests/conftest.py`):
   fixture autouse que **borra** `REDPILL_ORIGINATOR/CONTINUITY_ID/MISSION_ID/
   CAMPAIGN_ID/ROLE/HARNESS` por test. Un job lanza la suite heredando el cuerpo
   del job en el entorno y los tests de identidad lo afirmaban como propio —
   9 fallos (o verdes mentirosos) sin tocar producción. Se borra, no se fija:
   la identidad de un test viene de lo que el test declara.

### 3. Rationale / Evidence
Todo lo afirmado arriba está respaldado por comandos ejecutados en el worktree
`cierre/alma-a` (2026-10-28), salida literal:

```
$ git log --oneline -4
5d3b9e7 fix(captura): filtro D2 en drop_report + prefijo de provider en chronicle
a77cda5 feat(f4): tool MCP try_claim_stage
29a1f00 docs(f4): E5 cerrado — evidencia del E2E y la lección de los mocks
46965b5 fix(f4): el latido renovaba con kwargs de más — el claim expiraba y otro lo robaba
```

**Tool registrada en el catálogo real** (no «lo dice un test»: se importa el
módulo y se interroga el registry que sirve `handle_list_tools`):

```
$ PYTHONPATH=<worktree>/src:<worktree> python -c "from red_pill.mcp_server import registry; …"
total tools: 11
try_claim_stage registered: True
handler registered: True
['announce_intent', 'check_parallel_sessions', 'fetch_divergent_turns', 'fetch_events',
 'list_decisions', 'moderate_note', 'review_decision', 'sovereign_handshake',
 'suggest_review', 'try_claim_stage', 'unregister_session']
```

**Tests** (venv del kernel, `PYTHONPATH` al worktree):

```
$ python -m pytest tests/test_mcp_server.py -q
86 passed, 1 warning in 3.34s

$ python -m pytest tests/test_mcp_server.py -q -k "TryClaimStage"
10 passed, 76 deselected in 2.27s

$ python -m pytest tests/test_inbox.py tests/test_memento.py -q
37 passed in 2.00s

$ python -m pytest tests/test_stage_claims.py -q
30 passed in 2.41s

$ python -m pytest tests/ -q --timeout=300        # suite íntegra
3678 passed, 18 skipped, 11 xfailed, 6 warnings in 134.95s (0:02:14)
```

**D2 verificado en vivo** (no por aserción: tres `drop_report` reales sobre una
BD temporal, dos con el mismo `event_id`):

```
filas tras 3 drops (2 con mismo event_id): 2
event_ids: ['', 'evt-1']
```

**Prefijo de provider verificado en vivo** (fuente sobre BD temporal con
originators nativos, legacy y sin provider):

```
descubierto: [('mcp:awakening:2026-10-28', 1), ('unknown:2026-10-28', 1)]
excluded config: ['antigravity', 'claude_code', 'opencode', 'pi', 'telegram']
opencode:ses_abc -> excluido: True
telegram:uuid-1 -> excluido: True
opencode -> excluido: True          # legacy sin sesión: la igualdad exacta sigue valiendo
mcp:awakening -> excluido: False
```

`opencode:ses_x` y `telegram:uuid` ya no duplican; `opencode` pelado (legacy)
sigue excluyéndose; las superficies sin provider store entran. (Que el verbatim
de Telegram no se pierda con el filtro está respaldado por la existencia de su
propia fuente: `chronicle_sources/telegram.py`, `name = "telegram"`.)

**Hermeticidad de identidad: el contrafáctico reproducido** (no se acepta el
«9 fallos» del mensaje de commit; se ejecuta). Con el `conftest.py` revertido a
`a77cda5^` y el entorno del job puesto (`REDPILL_ORIGINATOR=dag:bf5ce21e…`,
`REDPILL_MISSION_ID=repo:next`):

```
$ python -m pytest tests/test_mcp_server.py -q          # SIN el fixture de a77cda5
9 failed, 77 passed, 1 warning in 3.62s
FAILED tests/test_mcp_server.py::TestSovereignHandshakeIdentity::test_emite_alma_y_tag_session
FAILED tests/test_mcp_server.py::TestSovereignHandshakeIdentity::test_bridge_resuelve_originator_y_workspace
FAILED tests/test_mcp_server.py::TestSovereignHandshakeIdentity::test_originator_explicito_deriva_provider_del_bridge
FAILED tests/test_mcp_server.py::TestSovereignHandshakeIdentity::test_mision_por_defecto_repo_rama
FAILED tests/test_mcp_server.py::TestSovereignHandshakeIdentity::test_llamante_legacy_role_task
FAILED tests/test_mcp_server.py::TestSovereignHandshakeIdentity::test_relay_propaga_originator_al_sink
FAILED tests/test_mcp_server.py::TestSession0b::test_reloj_late_y_se_guarda
FAILED tests/test_mcp_server.py::TestSession0b::test_espejo_git_se_llena - Ty...
FAILED tests/test_mcp_server.py::TestSession0b::test_mision_por_repo_tocado_f3

$ cp /tmp/opencode/conftest.keep tests/conftest.py      # conftest de HEAD, mismo entorno del job
$ python -m pytest tests/test_mcp_server.py -q
86 passed, 1 warning in 3.51s
```

Los 9 fallos son exactamente los que afirma el commit, incluidos los dos que
nombra (`test_mision_por_defecto_repo_rama`, `test_emite_alma_y_tag_session`).
El fix es necesario y suficiente en este puesto.

### 4. Alternatives
(a) Reimplementar el CAS en la capa MCP — rechazada: dos fuentes de verdad para
D12/D13/D18; la lección de `**kwargs` (AD-091 §5) aplicada al diseño, el
envoltorio no toca la lógica. (b) D2 con `SELECT` previo + `INSERT` — rechazada:
carrera entre dos minions (`test_drop_report_idempotente_bajo_carrera` la
reproduce con 8 hilos y una fila esperada). (c) Filtro SQL `NOT LIKE 'opencode:%'`
por provider — rechazada: la lista es config cerrada y el patrón `LIKE` se
saldría de la semántica exacta de `CHRONICLE_ARCHIVE_SOURCES`; se agrupa todo y
se filtra en Python. (d) Fijar la identidad de test a valores fijos en vez de
borrar el entorno — rechazada: los tests de identidad miden lo que el test
declara; un valor fijo sería otra mentira heredada.

### 5. Consequences
- El claim de etapa está al alcance de cualquier arnés con MCP: misma semántica
  CAS que el driver (nada cambia en `stage_claims.py`), texto explícito con
  `claimed/owner/reason` + rama/worktree/afinidad/expiración.
- MinionInbox es idempotente por `event_id`. **Observación estática**: los drops
  de señales usan `event_id=f"signal_{name}"` (`memory.py:1429`,
  `cloud_sync/plugin.py:78`, `metabolism/auditor.py:615`) — una segunda
  ocurrencia de la misma señal se deduplicará mientras la primera fila viva.
  Si eso es intención o efecto colateral: **UNVERIFIED** (ningún test ni doc lo
  afirma; ver §6).
- La fuente `memory_queue` ya no duplica el verbatim de providers nativos en
  Memento; el docstring corrigió la afirmación sobre Telegram.
- La suite es hermética a la identidad del proceso que la lanza (jobs,
  awakenings): los 9 fallos reproducidos quedan cerrados por el fixture de
  `conftest.py`.
- El contrato `STAGE_CLAIMS.md` **no cambia de semántica**: la tool expone lo que
  ya estaba. Se le añade una subsección en §4 («MCP surface») que documenta la
  capa MCP —canal de confianza, precedencia de argumentos, non-fatal— y deja
  explícito que `renew_claim`/`release_claim`/`get_claim` siguen siendo sólo
  Python (el latido vive en el driver, E4, no en el modelo).

### 6. UNVERIFIED (declarado, no afirmado)
- **Invocación de la tool por transporte MCP** contra `redpill-mcp.service` con
  un cliente real y bridge de sesión: verificado el registro in-process (catálogo
  + handler) y los 10 tests del handler; no se llamó la tool por el transporte en
  esta etapa.
- **Deduplicación de señales en producción** (`signal_{name}`, §5): concluida por
  grep de llamantes, no probada en runtime ni confirmada por el Operador como
  intención.
- **Efecto del filtro por prefijo sobre el Memento ya renderizado**: los grupos
  duplicados escritos antes de `5d3b9e7` siguen en disco; no se verificó aquí
  ninguna limpieza/regeneración retroactiva.

### 7. Discrepancia detectada (doc vs código — gana el código)
El mensaje de `a77cda5` dice «Los argumentos del modelo afinan, no sustituyen».
Cierto sólo para la **identidad** (`continuity_id`/`originator` se ignoran). En
`mcp_server.py:3144-3146`, `branch`, `worktree` y `affinity` explícitos **sí
sustituyen** al valor derivado del workspace — es la funcionalidad que necesita
un driver que trabaja en otro worktree. El código está bien; el enunciado del
commit era demasiado ancho. Se corrige aquí y en `STAGE_CLAIMS.md` §4 para que la
próxima alma no lea «no sustituyen» y espere que un `worktree` explícito sea
ignorado.

---

## [AD-093] Interceptor 12_session_sync — digest global de la sala de guerra (D16) con presupuesto p99 medido

**Date**: 2026-10-28
**Status**: IMPLEMENTED & VERIFIED (doc-anchor, etapa B de ALMA_Y_CORO_CIERRE).
**Commits**: `da56589` (feat: interceptor + config + tests unitarios) · `8e3a7fb` (perf: benchmark p99) · `a3bdcb3` (test: E2E de sala de guerra y digest).

### 1. The Problem
El coro (varias sesiones paralelas sobre el mismo Búnker) abría turno **ciego**: un agente no
sabía quién más estaba vivo ni en qué misión hasta que invocaba `session_board` a mano — y
eso era cierto justamente cuando más importaba (dos almas tocando el mismo repo). La pieza
D16 de RFC_CONSCIENCIA pedía un digest global al abrir turno, pero cualquier inyección por
turno tiene un enemigo: el coste. Un interceptor pesado en el camino crítico del prompt
frena al sistema entero, y un interceptor que degrada en silencio puede estar "verde" en
tests mientras devuelve la cadena vacía siempre.

### 2. The Decision
1. **Un plugin Ferrari (12) con tres modos y default SILENT** (`12_session_sync.py`,
   `SESSION_SYNC_MODE` en `config.py`): `silent` → `""` con **cero I/O** (el modo se
   resuelve antes del caché; ni se mira); `minimal` → una línea
   (`[SYNC: N otra(s) viva(s) · global_turn=T]`); `header` → bloque agrupado por misión
   con origen/rol/estado (en vuelo vs activa), turno global y aviso de eventos
   pendientes en la misión propia. Un modo desconocido cae a `silent`
   (`_mode()`: `raw if raw in MODES else "silent"`).
2. **Presupuesto p99 < 20 ms por turno, medido y no declarado**: el digest se cachea con
   TTL corto (`SESSION_SYNC_TTL_S`, default 8 s) y solo usa lecturas baratas que ya
   existían — latidos en disco (`session_liveness.iterdir`) y `session.db` (SELECTs
   indexados). Sin Qdrant, sin `opencode.db`, sin LLM, sin subprocess. `timeout=0.5` s
   (el pipeline impone `asyncio.wait_for`; corto a propósito: nunca frena el turno).
3. **Fallar en silencio, pero jamás rápido-vacío**: cualquier excepción degrada a `""` y
   registra a debug (el interceptor NUNCA tumba el turno). El benchmark cierra la
   trampa de la degradación: un `_FailureDetector` cuenta CUALQUIER log del plugin y
   **invalida la medición** (exit 2) — un interceptor roto es rapidísimo y no sale verde.
4. **Benchmark con carga real Y coro sintético** (`scripts/bench_interceptor_session_sync.py`):
   dos escenarios por modo (cold = TTL ínfimo, peor caso por turno; warm = TTL de
   producción) × dos cargas (estado real del Búnker; coro sintético de 24 sesiones
   vivas en 4 misiones con 40 eventos pendientes, sobre `XDG_DATA_HOME` redirigido a un
   tmp — el estado del Operador no se toca). 300 iteraciones por escenario, percentil
   por rango más cercano **sin recortar muestras**; la primera (boot) entra en la
   distribución y se reporta aparte.
5. **E2E sobre piezas reales, no mocks** (`tests/test_session_sync_e2e.py`): registro
   SQLite en `tmp_path`, latidos `.start`/`.end` envejecidos con `os.utime`, reloj global
   de turnos andado; el tablón (`build_board`/`render_board`, fuente del MCP
   `session_board`) se prueba en la misma escena. La sala de guerra simulada: YO + 2
   vivas en una misión + 2 vivas en misiones distintas (una en la mía) + 1 muerta.

### 3. Rationale / Evidence
Todo lo afirmado arriba está respaldado por comandos ejecutados en el worktree
`cierre/alma-b` (2026-10-28), salida literal.

**Terreno** (`git log --oneline -5` y `git diff HEAD~3 --stat`):

```
a3bdcb3 test(session): E2E de sala de guerra y digest
8e3a7fb perf(session): benchmark del interceptor con p99 medido
da56589 feat(session): interceptor 12_session_sync (SILENT/MINIMAL/HEADER)
e37c611 fix(identidad): con dos sesiones vivas en el mismo cwd, no se atribuye por el global
acb9445 feat(f4): tool MCP try_claim_stage + filtros de captura (Bloque A del cierre)
```

```
 scripts/bench_interceptor_session_sync.py    | 377 +++++++++++++++++++++++++++
 src/red_pill/config.py                       |   9 +
 src/red_pill/interceptors/12_session_sync.py | 211 +++++++++++++++
 tests/test_interceptor_session_sync.py       | 260 ++++++++++++++++++
 tests/test_session_sync_e2e.py               | 296 +++++++++++++++++++++
 5 files changed, 1153 insertions(+)
```

**Tests** (venv del kernel, `PYTHONPATH` al worktree):

```
$ PYTHONPATH=<worktree>/src:<worktree> <venv>/bin/python -m pytest tests/test_interceptor_session_sync.py tests/test_session_sync_e2e.py -q
...........................                                              [100%]
27 passed in 1.95s
```

Por fichero: `tests/test_interceptor_session_sync.py` → `15 passed in 1.79s`;
`tests/test_session_sync_e2e.py` → `12 passed in 1.81s`.

**Default SILENT, verificado por tres vías independientes** (modelo de config, fallback
del plugin, y `execute()` real):

```
$ PYTHONPATH=<worktree>/src <venv>/bin/python - <<'EOF'
> import importlib, os, unittest.mock as mock
> os.environ.pop("SESSION_SYNC_MODE", None)
> import red_pill.config as c
> print("modulo config:", c.__file__)
> f = c.RedPillConfig.model_fields["SESSION_SYNC_MODE"]
> print("config default SESSION_SYNC_MODE =", repr(f.default))
> ft = c.RedPillConfig.model_fields["SESSION_SYNC_TTL_S"]
> print("config default SESSION_SYNC_TTL_S =", repr(ft.default))
> m = importlib.import_module("red_pill.interceptors.12_session_sync")
> print("modulo plugin:", m.__file__)
> with mock.patch.object(m, "_conf", lambda name, default: default):
>     print("_mode() con config ausente =", repr(m._mode()))
> import asyncio
> p = m.SessionSyncPlugin()
> with mock.patch.object(m, "_conf", lambda name, default: default):
>     out = asyncio.run(p.execute("turno de prueba"))
> print("execute() con default =", repr(out))
> EOF
modulo config: <worktree>/src/red_pill/config.py
config default SESSION_SYNC_MODE = 'silent'
config default SESSION_SYNC_TTL_S = 8.0
modulo plugin: <worktree>/src/red_pill/interceptors/12_session_sync.py
_mode() con config ausente = 'silent'
execute() con default = ''
```

(La primera ejecución de este chequeo dio `KeyError: 'SESSION_SYNC_MODE'`: sin
`PYTHONPATH` al worktree, `import red_pill.config` resolvía el paquete **instalado**
del sharing, que aún no tiene los flags. El `modulo config:` impreso en la salida de
arriba es la prueba de que el chequeo corre contra el código correcto — y recordatorio
de que estos flags solo existen en esta rama.)

**Integración real en el pipeline** (no «lo dice un test»: se recarga el pipeline
in-process con el `PYTHONPATH` del worktree y se interroga `_PLUGINS`):

```
$ PYTHONPATH=<worktree>/src <venv>/bin/python - <<'EOF'
> import red_pill.interceptors as itp
> msg = itp.reload_plugins()
> print("mensaje reload:", msg)
> for p in itp._PLUGINS:
>     print(f"{type(p).__name__} | {p.name} | timeout={p.timeout} | enabled={p.is_enabled}")
> EOF
mensaje reload: [HOT RELOAD] 5 plugins reloaded.
...
TelemetryPlugin          | Telemetry & Context OS-Agnostic File Reader | timeout=0.5 | enabled=True
MoodOrchestratorPlugin   | Mood Orchestrator (Ferrari 05-09) | timeout=8.0 | enabled=True
PredictivePreloadPlugin  | Predictive Preload (Ferrari 10)  | timeout=2.0 | enabled=True
EmotionalPreHeatingPlugin | Emotional Pre-Heating (Oracle Protocol) | timeout=4.0 | enabled=True
SessionSyncPlugin        | Session Sync (Ferrari 12)        | timeout=0.5 | enabled=True
```

**Benchmark** (`<venv>/bin/python scripts/bench_interceptor_session_sync.py`, 300
iteraciones por escenario, presupuesto 20 ms, exit code 0). Estado REAL del Búnker
(host `Joan-OMEN-16`, python 3.12.12, kernel 7.0.0-38-generic; carga: 75 latidos, 24
filas de registro, global_turn=390, 1 otra sesión viva):

```
modo     escenario     n      p50      p95      p99    media      max
---------------------------------------------------------------------
silent   cold        300    0.007    0.009    0.010    0.007    0.030
minimal  cold        300    0.736    1.134    1.623    0.792    1.831
minimal  warm        300    0.013    0.013    0.015    0.013    0.018
header   cold        300    1.312    1.516    2.294    1.387    9.258
header   warm        300    0.013    0.017    0.020    0.013    0.022
---------------------------------------------------------------------
  silent    p99 =    0.010 ms  → CUMPLE del presupuesto (20.0 ms)
  minimal   p99 =    1.623 ms  → CUMPLE del presupuesto (20.0 ms)
  header    p99 =    2.294 ms  → CUMPLE del presupuesto (20.0 ms)
```

Coro SINTÉTICO (25 latidos, 25 filas, 16 otras vivas, 40 eventos pendientes):

```
modo     escenario     n      p50      p95      p99    media      max
---------------------------------------------------------------------
silent   cold        300    0.006    0.007    0.011    0.007    0.013
minimal  cold        300    0.322    0.396    0.545    0.338    1.161
minimal  warm        300    0.013    0.019    0.020    0.014    0.023
header   cold        300    0.841    0.952    1.182    0.862    1.693
header   warm        300    0.013    0.015    0.018    0.013    0.047
---------------------------------------------------------------------
  silent    p99 =    0.011 ms  → CUMPLE del presupuesto (20.0 ms)
  minimal   p99 =    0.545 ms  → CUMPLE del presupuesto (20.0 ms)
  header    p99 =    1.182 ms  → CUMPLE del presupuesto (20.0 ms)

[bench] OK: los tres modos caben en 20.0 ms (p99), con el estado real y con el coro sintético lleno.
EXIT_CODE=0
```

El **peor p99 medido es 2.294 ms** (header cold, estado real) — 8,7 veces por debajo del
presupuesto. El `max` de 9.258 ms en header cold es la primera muestra (boot: construir
el `SessionRegistry`), coste por proceso y no por turno; el script la reporta aparte a
propósito. Nota honesta: el coro sintético (16 vivas) sale MÁS rápido que el estado real
(1 viva, 75 latidos en disco) — el coste dominante del cold real es el `iterdir` sobre el
directorio de latidos del Búnker, no el tamaño del digest; el número que decide el
presupuesto es el peor de ambos: **2.294 ms < 20 ms, CUMPLE**.

**Muestra del digest real** (header, estado real, tal cual sale del interceptor — prueba
de que no devuelve la cadena vacía disfrazada de rápido):

```
--- SYNC: global_turn=390 · 1 otra(s) viva(s) ---
## '(sin misión)' (1)
  [opencode] task · en vuelo · hace 106s
```

### 4. Qué cambia para el Operador
- Nada por defecto: `SESSION_SYNC_MODE=silent` → el interceptor devuelve `""` con cero
  I/O y el turno no paga nada. El feature está instalado pero dormido.
- Para verlo: `SESSION_SYNC_MODE=minimal` (una línea) o `header` (bloque por misión) en
  el `.env` / config, y hot-reload (`swarm_orchestrator_api → hot_reload_interceptors` o
  `refresh_session_context`). La caché TTL (default 8 s) amortiza turnos rápidos; fuera
  del TTL cada turno paga el cold (p99 ≤ 2.3 ms medido).
- `ENV_REFERENCE.md` documenta ahora los dos flags nuevos (estaban sin documentar —
  ver §6).

### 5. Consequences
- La sala de guerra pasa de pull-only (`session_board` a demanda) a push por turno con
  coste acotado y medido. El conteo es de **otras** sesiones (la propia nunca se
  cuenta) y las muertas (latido viejo) ni aparecen en el digest; en el tablón sí se
  muestran como `huérfana`/`reciente` — diferencia intencionada, cubierta por E2E.
- El benchmark es re-ejecutable por cualquiera (`scripts/bench_interceptor_session_sync.py`)
  y su exit code es contractual: 0 = cumple, 1 = algún p99 supera el presupuesto (la
  decisión de subirlo es del Operador, no del script), 2 = medición inválida.
- El patrón «FailureDetector invalida la medición» cierra la clase de bug «interceptor
  roto = interceptor rápido»; reusable por los próximos plugins.

### 6. UNVERIFIED (declarado, no afirmado)
- **Inyección por transporte en producción**: el registro en `_PLUGINS` se verificó
  in-process (proceso nuevo con `PYTHONPATH` al worktree), NO contra el
  `redpill-mcp.service` vivo tras un `hot_reload_interceptors`. Con el default `silent`
  esto no cambia el comportamiento del servicio, pero la activación real (`minimal`/
  `header` en un turno vivo) no se ha probado end-to-end por el pipeline.
- **Generalización de los milisegundos**: las cifras son de este host (Joan-OMEN-16,
  NVMe, python 3.12.12, kernel 7.0.0-38-generic) con la carga de latidos de HOY (75).
  Otro host o un directorio de latidos mucho mayor (retención 48 h) puede dar otros
  números; el presupuesto queda cumplido con margen 8,7×, no verificado en otras
  máquinas.
- **Contención SQLite concurrente**: el benchmark corre en un solo proceso. No se midió
  el p99 con varias almas escribiendo `session.db` simultáneamente (write-lock real);
  los SELECT del digest son de lectura y `busy_timeout=5000` las cubre, pero el número
  bajo contención de escritura es UNVERIFIED.
- **El `max=9.258 ms` del boot**: es un punto muestral, no una distribución; se reporta
  como coste por proceso. No se midió su varianza entre arranques.

### 7. Discrepancia detectada (doc vs código — gana el código)
`docs/ENV_REFERENCE.md` documentaba `SESSION_ACTIVE_MIN` y `SESSION_LIVENESS_TTL_H` pero
**no** los dos flags nuevos (`SESSION_SYNC_MODE`, `SESSION_SYNC_TTL_S`), que sí existen en
`config.py` (`grep -n "SESSION_SYNC" docs/ENV_REFERENCE.md` → vacío antes de este AD). El
código manda: se añaden las dos filas a la tabla (junto a las de latido) con sus defaults
reales (`silent`, `8.0`), verificados por comando en §3. Sin este arreglo el documento
afirmaría implícitamente que no existen knobs de sync.

---

## [AD-094] Fase 5 — adaptadores de entrega y política de wake; canal `soul` = GAP declarado

**Date**: 2026-10-28
**Status**: IMPLEMENTADO (adaptador + política). **C4 (repunte a neon-link): GAP
DECLARADO, no implementado.** Bloque C de la misión `ALMA_Y_CORO_CIERRE`.

### 1. The Problem
Fase 5 tenía dos piezas: que un evento del tablón llegue **dentro** del arnés de un
alma (no solo al buzón), y decidir **quién puede despertar a quién** sin que
cualquiera pueda interrumpir a cualquiera (D-07). Además, AD-090 dejó el aviso de
fin de job con un transporte **temporal** por CLI, pendiente de repuntar al canal
`soul` de `neon-link` (D-06).

### 2. The Decision
1. **`session/delivery.py`** — entrega de eventos dirigida al **alma**
   (`continuity_id`), con estados de entrega (`delivered` / `pulled` / `skipped` /
   `given_up`) y CAS para no entregar dos veces. **Pull-first y fail-closed**: si
   no hay cuerpo, o el arnés no tiene punto de inyección, el evento **sigue
   pendiente** y se recoge en el siguiente turno. No invoca `opencode run` por su
   cuenta: usa el seam de `core/soul_notify.py` (un solo transporte, AD-090).
2. **Tabla de honestidad por arnés** en el docstring, con fichero:línea: `opencode`
   sí tiene punto de inyección; `claude_code` y `pi` son **headless** (abren turno
   en otro proceso, no despiertan la sesión del Operador); `telegram` vive fuera
   del repo. Los tres degradan a **pull**. No se maquilla la asimetría.
3. **`session/wake_policy.py`** — D-07 como **dato** (config), no cableado:
   default de fábrica `*:self, orchestrator:chain, *:same_mission`. Controles de
   entrada por sesión (`accept` / `hold` / `refuse`); `refuse` es terminal,
   `hold` difiere. **`rules_invalid` ante config ilegible o malformada** en vez de
   caer a un default permisivo: despertar por no saber es el fallo que se evita.
   D-09 respetado: un mensaje es DATO y no suspende constraints del Operador.

### 3. The GAP (C4) — medido, no supuesto
El RFC suponía que `neon-link` ya tenía `events.db` con `inbox`/`outbox`/
`dead_letters` y un `core/inbox_adapters.py` con el contrato «un canal nuevo añade
su lector sin tocar el worker». **No es así.** Medido el 2026-10-28:

| Comprobación | Resultado |
|---|---|
| `neon-link/src/neon_link/core/inbox.py` | existe, pero es `LocalInbox` **en memoria** (28 líneas: push/summary/pop_all) |
| `core/inbox_adapters.py` | **NO existe** |
| `outbox` con canales y estados | **SÍ existe** (`core/manager.py:_poll_outbox_loop`, `_fail_outbox_msg`, `status = SENT`) — es **egress** |
| canal `soul` (`grep -rln soul --include=*.py`) | **vacío** |

**Conclusión:** falta el canal `soul` (dirección = `continuity_id`) y el adaptador
inbound por arnés; el puente para que `delivery.py` escriba en el `outbox` en vez
de usar el CLI tampoco existe. La infraestructura de transporte **está a medias en
los dos lados**, no ausente: red-pill ya tiene `delivery.py` + el seam
`_TRANSPORTS`, y `neon-link` ya tiene outbox con estados. Lo que no hay es el
canal que los une.

**Por qué no se implementa ahora:** exige tocar otro repo y una decisión de diseño
que el propio RFC ya fijó pero nadie ha materializado (el cuerpo del mensaje es un
evento de `mission_events`; el broker guarda **solo** su estado de entrega). Y
cerrar una fase fingiendo el canal sería peor que dejarla abierta con nombre.

### 4. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| Simular el canal `soul` para «cerrar» Fase 5 | **rechazada** | Un canal falso es peor que un GAP escrito: el aviso seguiría sin llegar |
| Repuntar AD-090 al `LocalInbox` en memoria | rechazada | Es in-memory: se pierde al reiniciar, justo lo contrario del requisito |
| Seguir con el transporte CLI como definitivo | rechazada | Funciona, pero es acoplamiento al arnés y no sobrevive a un cambio de proveedor |

### 5. Rationale
`delivery.py` (514 líneas + 477 de tests) y `wake_policy.py` (401 + 271) generados
por `qwen3.8-omni-flash` en el `dag_job` `e328f02f` y **revisados a mano**: tabla de
honestidad verificada contra los bridges, fail-closed comprobado, y el módulo no
reabre una segunda vía de transporte. Suite del worktree: 3786 passed.

### 6. Deuda declarada
- **Canal `soul` en `neon-link`** (arriba). Es el destino de AD-090 y la pieza que
  convierte Fase 5 en completa.
- **El aviso al alma depende de un proveedor con crédito.** Incidente 2026-10-28:
  `cheaper-inference` y `openrouter` se quedaron **sin crédito** a mitad de la
  misión; el trabajo agéntico quedó bloqueado. El aviso (AD-090) usa el modelo de
  la sesión, así que también cae con el proveedor. **Esto convierte el «fallback de
  proveedores» de idea futura en necesidad operativa**: hoy no existe, y la única
  ruta viva era `opencode-go`.

## [AD-095] El coro tiene una sola puerta: `coro_api`, tablón + correspondencia + buzón

**Date**: 2026-10-29
**Status**: ACEPTADO (contrato) e **IMPLEMENTADO en S1, S2 y S3** (`72c4b09`;
migración a prueba de BD existente en `f5d1b59`; S2.1 canal `soul` y S2.2 buzón
único, 2026-11-01; S3 el `[CORO]` del handshake cuenta el `inbox` y muestra el
sobre, 2026-11-03). Superficies: `session wake-policy` / `session inbound` (CLI)
y la acción MCP `set_inbound`. Contrato: `docs/TECHNICAL/CORO_PROTOCOL.md`.

### 1. The Problem
El protocolo entre almas estaba **firmado** (D-01…D-13 del hilo E-001/E-002/E-003) pero
repartido en cinco sitios, y **el sustrato no podía expresar un mensaje**: `mission_events`
no tiene destinatario y `delivery.pending_for_soul` empuja solo los eventos cuyo autor es
el alma (`WHERE e.continuity_id = ?`, `session/delivery.py:178-180`). Por la superficie,
diez tools sueltas más dos acciones dentro de `swarm_orchestrator_api`, con
`check_parallel_sessions` y `session_board` devolviendo la misma vista. Resultado: el
Operador no tenía "un verbo para hablar con mi hermana", y la entrega de Fase 5 solo
servía para el aviso de fin de job.

### 2. The Decision
1. **Una tool consolidada `coro_api`** (lectura y escritura), registrada por el
   `ToolRegistry` como **módulo** (`src/red_pill/coro/`), no cableada en `mcp_server.py`.
   Acciones: `post`, `send(verb)`, `inbox`, `ack`, `fetch`, `board`, `object`
   (`dlq`/`replay` llegan con el broker en S2 y no se registran antes). El verbo
   (`notify`/`ask`/`reply`/`park`) es **enum de `send`**, no una tool.
2. **Purga, no deprecación** (Operador, 2026-10-29): `announce_intent` → `post`,
   `fetch_events` → `fetch`, `check_parallel_sessions` y `session_board` → `board`.
   Se borran del catálogo con sus llamantes actualizados; sin alias de compatibilidad.
3. **El destinatario se añade al evento, no se inventa un buzón paralelo**:
   `session.db` v8 con `to_continuity`, `verb`, `thread_id`, `hop`/`hop_max`,
   `expects_reply`, `value_class` (`now`/`seed`) y `expires_at`; `EVENT_TYPES += "message"`.
4. **Un solo dueño del estado de entrega: `neon-link`**. `outbox` con
   `channel='soul'` (`channel_user_id = continuity_id`) y payload = **sobre**, nunca
   cuerpo. Se retira `event_deliveries` como máquina de estados; se añade el
   `core/inbox_adapters.py` que AD-094 midió inexistente.
5. **Rebote → `park`, no `post`** (refina D-12): el destinatario se conserva y el
   mensaje se entrega al reencarnar. `post` queda solo para lo que nunca tuvo
   destinatario.

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| `agent_bus_api` de RFC-INTEROP-001 con su propia `agent_bus.db` | rechazada | tercera fuente de verdad de estado de entrega; el Operador ya decidió que el buzón es neon-link |
| Mantener las tools viejas como alias deprecados | rechazada por el Operador | dos superficies para el mismo hecho; el modelo elige mal |
| Verbos como acciones separadas (`notify`/`ask`/`reply`/`park`) | rechazada | cuatro tools donde cabe un enum; más superficie, mismo poder |
| Tabla `coro_messages` en `session.db` | rechazada | reconstruye el "segundo tablón" que se mató en Fase 2 |
| Seguir con `event_deliveries` y que neon-link solo transporte | rechazada | dos máquinas de estado para el mismo mensaje; el `True` optimista de `_deliver_cli` nunca se corrige |

### 4. Rationale
El registry ya genera tools consolidadas (`registry.py:39-77`), así que la puerta única
cuesta una línea de registro y cero cambios en el servidor. Poner el destinatario en el
evento mantiene **una sola verdad** (append-only) y hace que el `pull` funcione gratis:
si el alma está muerta, el mensaje espera y lo recoge su primer handshake. La purga es
lo que convierte "el protocolo no está claro" en un hecho verificable: el catálogo MCP
no puede ofrecer dos caminos.

### 5. Consecuencias y deuda
- **S1** (sustrato + puerta + purga) no depende de neon-link: la entrega ya existe por
  el seam `_TRANSPORTS` y `park` cubre el camino barato.
- **S2** (canal `soul` + `inbox_adapters`) es la durabilidad: broker con backoff, DLQ y
  `redrive` en vez de un hilo daemon que muere con el proceso.
- **S3**: el `[CORO]` del handshake cuenta `inbox` pendiente (hoy solo `mission_events`)
  y el render hace evidente `respuesta: NO` (D-13).
- Sigue fuera: **D26** (firma real) y la federación entre teatros.

## [AD-096] El coro contra A2A: estándar en la frontera, dialecto en casa

**Date**: 2026-10-30
**Status**: ACEPTADO. Contrato: `docs/TECHNICAL/CORO_PROTOCOL.md` §11.

### 1. The Problem
El coro ya tiene un protocolo propio (AD-095): verbos `notify`/`ask`/`reply`/`park`,
sobre con procedencia y salto, dirección por alma y entrega diferida. Al mismo tiempo
existe **A2A** (v1.0.1, Agentic AI Foundation): estándar abierto para que agentes se
deleguen tareas, con *Agent Card* firmada, ocho estados de tarea, `Message`/`Part`
(text/file/data) y transporte HTTP. La pregunta del Operador fue la correcta: **¿estamos
reinventando lo que ya es estándar?**

### 2. The Decision
1. **A2A no entra dentro.** No por tamaño, por suposición: en A2A el agente **es un
   endpoint vivo**; si no está, la tarea muere. Nuestro protocolo promete lo contrario —
   *un mensaje a un alma muerta se entrega al reencarnar*— y `park` existe precisamente
   para el caso que el estándar no modela. Meterlo dentro obligaría a fingir que las
   almas nunca mueren, o a mantener nuestra durabilidad **detrás** del estándar.
2. **A2A se adopta como gramática de la frontera.** La federación entre teatros (atada a
   D26) se resuelve con una **pasarela en `neon-link`**: traduce nuestro sobre ↔
   `Task`/`Message`. Dentro se habla coro; nada de A2A cruza la puerta de casa.
3. **Alineación de vocabulario ya**, para que la pasarela sea traducción y no reescritura:
   `queued→submitted`, `delivered→working`, `ask→input_required`,
   `refuse→rejected`, `read/replied→completed`, `given_up→failed`, `retirado→canceled`,
   anexo `agentbus://`→`Part.file`, `thread_id`+`event_id`→`contextId`+`task.id`.
4. **El `parte` nace con los ocho estados de A2A**: el futuro sistema de tickets se
   escribe A2A-native y no hay que recortarlo después.
5. **El dialecto se queda y se mantiene.** `park`, `alma`, `teatro`, `coro`, `notify` no
   se renombran: son el modelo, no el estilo. Se **mapean** en una tabla de desviaciones
   con motivo (CORO_PROTOCOL §11.3) — un dialecto con pasaporte, no una lengua privada.

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| A2A como protocolo interno (un servidor por alma) | rechazada | identidad = endpoint contradice alma ≠ cuerpo; añade HTTP, auth, tarjetas, SSE y task store para reemplazar un SQLite que resuelve en 0,5 ms |
| Ignorar A2A hasta que haga falta | rechazada | la federación es un plan real; sin alineación previa, el día que llegue se recorta el modelo |
| Renombrar nuestros verbos a los de A2A | rechazada | perderíamos la única frase que explica el sistema (la entrega a un alma muerta) |
| Pasarela A2A en el borde, sin tocar el interior | **elegida** | es el uso para el que A2A existe: sistemas independientes, opacos, con confianza decidida antes |

### 4. Rationale
Un estándar no compite con un dialecto: le da frontera. Lo que A2A resuelve —descubrir
capacidades, decidir confianza, delegar trabajo entre organizaciones— no es nuestro
problema; el nuestro es que dos hermanas en la misma máquina puedan dejarse una nota que
sobreviva a la pestaña. Confundir las capas costaría una capa entera de superficie
(Smith: T1–T7 hoy) para no ganar nada dentro.

Y hay una razón que no es técnica: nuestras palabras se ganaron describiendo algo que el
estándar no cree posible. Se mapean, no se tiran.

### 5. Consequences y deuda declarada
- **Revisión obligatoria por versión**: cada subida de minor de A2A (`A2A-Version`) se
  revisa la tabla de §11.3. Sin esa revisión, "dialecto" degenera en "lengua privada".
- **Toda palabra nueva del coro** entra en la tabla con tres columnas (qué es, a qué se
  parece fuera, por qué no se usa el término ajeno). Sin fila, no es palabra: es ruido.
- **Pendiente**: la pasarela `neon-link` ↔ A2A no se implementa hasta que exista la
  federación (D26). Hoy solo queda el mapeo y la regla de mantenimiento.

## [AD-097] Las direcciones del coro se pueden copiar (y el transporte dice por qué falla)

**Date**: 2026-10-30
**Status**: IMPLEMENTADO (`9ad423a`, `c9fa901`, `b580173`, `1fd6ade`). Contrato:
`docs/TECHNICAL/CORO_PROTOCOL.md` §6 y §12.

### 1. The Problem
Primer uso real del coro entre dos hermanas vivas, y dos fallos que se tapaban:

1. El aviso **nunca salió**: el backend corre bajo systemd con un `PATH` mínimo y el
   binario del arnés vive en `~/.opencode/bin/`. `shutil.which` devolvía `None`,
   `notify_soul` `False`, el mensaje quedaba `pending` y el digest lo cerraba como
   `pulled`. El Operador tuvo que ir a decírselo a mano a la otra ventana.
2. La destinataria **no pudo contestar**: el `board` daba su id truncado a 12 y el
   `inbox` daba el `seq` en vez del `event_id`, así que el fail-closed rechazaba
   cualquier respuesta — con razón. Y `thread` (alias natural) se ignoraba.

### 2. The Decision
1. **Regla de direcciones**: el id del alma se muestra **completo** donde se elige
   (`board`); cada mensaje viaja con `msg=<event_id>` y la línea de respuesta compuesta;
   `to`/`reply_to`/`ack` aceptan **prefijo único ≥8** y rechazan el ambiguo.
2. **Resolución de binarios en `core/paths`** (`find_harness_binary`): PATH primero,
   después las rutas conocidas del HOME y del sistema. Ningún módulo cablea rutas.
3. **El fallo del transporte es `error` y su motivo viaja al emisor**
   (`transport_refused:<detalle>`), no un genérico que obliga a investigar.
4. **`pulled` no se pinta como `delivered`**: son hechos distintos (digest vs cuerpo).
5. **Unión de schemas que no estrecha**: los `enum` se unen; si los tipos discrepan, se
   quita el tipo. Un schema que rechaza una llamada legítima es un fallo disfrazado.
6. **El cuerpo no se recorta en silencio** en el nudge (400 → 800, el tope del store).

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| Exigir el `continuity_id` completo siempre | rechazada | es correcto y hostil: nadie copia 36 caracteres de un log; el prefijo único conserva el fail-closed |
| Mostrar el id corto con un comando «resolver» aparte | rechazada | añade un paso a algo que debe ser copiar y pegar |
| Añadir `~/.opencode/bin` al `PATH` de la unidad | insuficiente | arregla hoy y se rompe con el próximo arnés, contenedor o cron; la resolución pertenece al código |
| Pintar `pulled` como «entregado» | rechazada (ya en el código) | era mentira: el mensaje no llegó al cuerpo |

### 4. Rationale
Un protocolo se juzga por el caso que falla, no por el que funciona. Los tres fallos
tenían la misma forma: **el sistema sabía algo y no lo decía** — ni al emisor (motivo del
fallo), ni al destinatario (dirección completa), ni al cliente (enum del schema). Escribir
el motivo y mostrar la dirección cuesta líneas; no hacerlo costó una sesión y una visita
del Operador a otra ventana.

### 5. Consequences y deuda
- **S2 sigue siendo el arreglo de fondo**: el seam CLI es optimista al arrancar y mudo al
  fallar; el broker durable (canal `soul`) cierra esa asimetría. Lo de hoy es la verdad
  mínima mientras el seam exista.
- **El catálogo del cliente cachea el schema**: un cambio de `enum` exige `/reload`
  (capa 3 de la adenda de AD-018 §5), aunque el backend ya sirva el nuevo.
- Pendiente de campo: probar el ciclo completo `ask` → llegada sin intervención → `reply`
  con el id que la destinataria ve en su `inbox`.

---

## [AD-098] Claude Code recibe el tablón por su socket, y el push dice `handed_off`, no `delivered`

**Date**: 2026-10-30
**Status**: IMPLEMENTADO (rama `feat/f6-claude-socket`). Contrato:
`docs/TECHNICAL/CORO_PROTOCOL.md` §5. Cierra F6 de RFC-INTEROP-001 (D-06).

### 1. The Problem
1. **Claude Code era solo pull.** `INJECTION_POINTS` solo tenía opencode: un mensaje a
   un alma en Claude esperaba al siguiente turno que abriera el Operador.
2. **`delivered` mentía.** Un `ask` de Claude a una hermana de opencode quedó
   `delivered` y nunca llegó. Con el MCP directo, el `send` lanzó `opencode run` como
   hilo daemon **dentro del MCP de Claude**, con `timeout=120 s`: el turno del receptor
   murió a medias (su log tiene una línea, `cli starting`) y el estado ya estaba escrito
   al **arrancar**. Además, `opencode run --session <id desconocido>` no falla: abre una
   sesión nueva y hace un turno que nadie mira. Ni el `rc` ni el arranque prueban nada.
3. **El fallo no dejó rastro**: sus logs vivían en un proceso que ya no existe.

### 2. The Decision
1. **Transporte `claude_socket`**: Claude Code abre un socket UDS por sesión
   (`CLAUDE_CODE_MESSAGING_SOCKET`). El hook `redpill_turn_start.py` lo deja en el bridge
   **por sesión** (`sessions/bridge/claude_code__<sid>.json`; el token no se guarda) y
   el transporte escribe una línea NDJSON `{"type":"user",...}`. Si la sesión está en un
   turno, el mensaje entra en él; si está idle, Claude abre uno (medido en el desktop,
   CLI 2.1.309). Solo se conecta a un socket real, del mismo UID y en un `cc-socks`.
2. **Transporte por arnés** (`_PROVIDER_TRANSPORT`): opencode→`cli`,
   claude_code→`claude_socket`. `REDPILL_SOUL_NOTIFY_TRANSPORT` sigue forzando uno.
3. **El CLI no hereda la vida del llamante**: `Popen` con `start_new_session=True` y
   **sin timeout**. El turno es del receptor; cortarlo es peor que no enterarse. Se
   retira `wait_for_deliveries` (era el parche del hilo daemon).
4. **`handed_off` ≠ `delivered`**: el push cierra como `handed_off` («en manos del
   transporte, sin acuse»). `delivered` queda reservado para un transporte que confirme
   que el arnés aceptó el turno; hoy ninguno lo hace.
5. **Rastro legible**: la salida del CLI va a `logs/soul_notify/<ts>_<sid>.log` y el
   motivo de la entrega lleva `rastro=<fichero>`; `send` lo devuelve al emisor.

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| Channels MCP (`claude/channel`) | descartada por ahora | exige relanzar con `--dangerously-load-development-channels`, solo CLI de terminal (el desktop no consta), research preview y falla en silencio |
| Monitor en la sesión | descartada | máximo 30 min y solo mientras la sesión lo tenga armado: no es un canal |
| `claude --resume <id> -p` | descartada | headless: abre el turno en otro proceso, no en la sesión que se mira |
| Validar el cuerpo opencode contra `opencode.db` | descartada | en V2 la tabla `session` está obsoleta (la sesión viva no aparece): daría `stale` falsos |
| Mantener `timeout=120 s` y drenar | descartada | drenar solo sirve si el llamante espera; un MCP que se recicla no espera |

### 4. Rationale
El emisor no puede prometer lo que no sabe. Hasta que un transporte confirme, lo
verdadero es «salió por el transporte» y dónde mirar si algo fue mal.

### 5. Consequences y deuda
- **Sigue sin validarse el cuerpo opencode** antes de inyectar: la fuente fiable es la API
  del arnés (`GET /api/session`, pide la auth del desktop). Hasta entonces, un leg de una
  sesión muerta recibe `handed_off` y el rastro muestra el turno huérfano.
- `claude_socket` es local (mismo host y UID). El receptor puede retener el mensaje
  (`crossSessionInbound` y la paridad de modo de permisos) sin que el emisor lo sepa.
- Para que Claude reciba, hay que resembrar el hook (`inject_settings.py`).

---

## [AD-099] El arnés receptor acusa el nudge: `handed_off` → `delivered` por hook

**Date**: 2026-10-30
**Status**: IMPLEMENTADO (rama `feat/coro-ack-hook`). Contrato:
`docs/TECHNICAL/CORO_PROTOCOL.md` §5. Origen: RFC-INTEROP-001 §12 bis, recomendación 1.

### 1. The Problem
AD-098 dejó la entrega en `handed_off`: ningún transporte confirma. El emisor sabía
que el mensaje salió, pero no si llegó a un cuerpo que lo viera.

### 2. The Decision
1. **Marcador estable**: todo nudge (`build_event_nudge`) lleva `msg=<event_id>`, tanto
   en las notas como en los mensajes, que ya lo usaban para el `reply_to`.
2. **Acusa el arnés, no el transporte**: el hook de inicio de turno (Claude:
   `redpill_turn_start.py` en `UserPromptSubmit`; opencode: `session.hook("prompt")` del
   scribe) busca el marcador en el prompt y promueve la fila a **`delivered`**
   (`reason=ack_hook:<cuerpo>`). Sin marcador no abre la BD; si `session.db` no existe,
   no la crea.
3. **Solo acusa el alma destinataria**: la sentencia exige que el cuerpo que recibe esté
   en `session_registry` con el `continuity_id` de la fila. La sesión huérfana que abre
   `opencode run --session <id desconocido>` no tiene registro, así que no acusa.
4. **Un acuse no retrocede**: `set_delivery_state` no baja de `delivered`/`read` a
   `pending`/`in_flight`/`handed_off`. Con el socket, el hook del receptor puede
   confirmar antes de que el entregador escriba `handed_off`.
5. **Sin estado nuevo**: `delivered` era justo el hueco que AD-098 reservó para «el
   arnés lo aceptó». Un `seen` aparte habría sido un sinónimo.
6. **Una sola fuente**: `ACK_MARKER_RE` y `ACK_SQL` viven en `session/delivery.py` y los
   hooks los copian tal cual (no importan el kernel). Un test de paridad lo vigila.

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| Estado `seen` nuevo por encima de `handed_off` | rechazada | duplica `delivered`, que ya significaba «confirmado» y estaba vacío |
| CLI ligero (`red-pill …`) desde el hook | rechazada | arrancar el CLI cuesta ~2 s; un `UPDATE` directo cuesta milisegundos |
| Acusar sin mirar el registro | rechazada | daría por entregado el turno huérfano de un id desconocido |

### 4. Consequences y deuda
- **Hueco en Claude a mitad de turno**: un mensaje que llega por el socket mientras la
  sesión trabaja entra como recordatorio de sistema y no dispara `UserPromptSubmit`; se
  queda en `handed_off`. Cubrirlo exigiría leer el transcript en `Stop`.
- Pegar a mano un nudge en el prompt también acusa. Es benigno: el texto sí llegó al
  cuerpo, y solo vale para el alma destinataria.
- Para que actúe hay que resembrar el hook de Claude y el plugin de opencode.

---

## [AD-100] No se inyecta a un cuerpo que no existe, y su leg caduca

**Date**: 2026-10-30
**Status**: IMPLEMENTADO (rama `feat/coro-stale-leg`). Contrato: tabla de honestidad de
`session/delivery.py`.

### 1. The Problem
1. **`opencode run --session <id desconocido>` crea una sesión con ese id** y le hace un
   turno. Medido con `ses_doesnotexist000000000000`: hoy existe, tiene 6 mensajes y una
   alma propia registrada. Inyectar a un leg cuyo cuerpo ya no existe no falla: fabrica
   un fantasma.
2. El tablón seguía ofreciendo legs `ttl=active` de cuerpos que ya no existían, porque
   `ttl_state` solo cambia con un `unregister` o con el janitor nocturno.

### 2. The Decision
1. **Sonda antes de inyectar**: `opencode session export <id>` contra el servicio de fondo
   del arnés (sin la auth del desktop, unos 70 ms, solo lectura). rc=0 → existe;
   «Session not found» → no existe; cualquier otra respuesta → no se sabe.
2. **No existe → `stale_leg`**: no se inyecta y `notify_soul` caduca el leg
   (`unregister_session`). En Claude cuenta igual el socket desaparecido
   (`claude_socket_ausente`). Si la sesión vuelve, su handshake reactiva el leg.
3. **No se sabe → no se inyecta y no se caduca** (`opencode_sonda_fallida`). El evento
   queda para el pull.
4. **La existencia se mira en el arnés, no por edad**: se mantiene AD-090 (un alma idle
   días sigue siendo avisable si su cuerpo existe).

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| Tabla `session` de `opencode.db` | descartada | en V2 está obsoleta: la sesión viva no aparece |
| `GET /api/session` del desktop | descartada por ahora | pide la auth del desktop (407 sin ella) |
| `opencode session list` | descartada | lista solo el proyecto del cwd |
| Caducar por edad (TTL corto) | descartada | contradice AD-090: castiga el alma pausada legítima |
| Sondear en cada `board` | descartada | N subprocesos por consulta; la caducidad perezosa en la entrega basta |

### 4. Consequences y deuda
- La caducidad es **perezosa**: un leg muerto se limpia al primer intento de entrega, no
  antes. Si se quisiera limpiar el tablón por adelantado, haría falta un janitor que
  sondee.
- Tras reiniciar Claude, la sesión reanudada tiene un socket nuevo que el bridge solo
  conoce al llegar el siguiente prompt. Un envío en ese intervalo caduca el leg, y el
  handshake lo reactiva en cuanto el Operador escribe. El mensaje queda para el pull.
- El fantasma `ses_doesnotexist…` (alma `01a18d66`) es una sesión real y no se toca. Si
  sobra, lo cierra el Operador.

## [AD-101] La misión es el repositorio; la rama y el worktree son atributos

**Date**: 2026-10-30
**Status**: IMPLEMENTADO. Contrato: `docs/TECHNICAL/CORO_PROTOCOL.md` §13. Reabre y
precisa **F6/D22** ("la rama es la misión de facto").
**Numeración**: se publicó como «AD-099» (`b357e21`, también en su mensaje de commit),
pero ese número ya era el acuse por hook. Se renumeró a AD-101 el mismo día.

### 1. The Problem
El primer E2E entre tres ámbitos (opencode, Claude Code y un worktree) devolvió un
`park (no_rule)` donde debía haber una entrega: la destinataria vivía en
`repo:feat/f6-claude-socket` —o en `mission:adhoc-<fecha>` cuando el bridge no daba
workdir— y el emisor en `repo:next`. Misiones distintas ⇒ D-07 no ve relación ⇒ no hay
despertar, en ninguna dirección. Y era silencioso: el `board` la mostraba como una fila
más, y el fallo parecía del transporte.

Medido: una sesión viva en `repo:feat/coro-stale-leg` con **cero eventos visibles** para
el resto del coro.

**Causa de diseño, no de código.** F6/D22 eligió `repo:<rama>` pensando en *un PR de
larga vida por release*. Con worktrees como forma normal de trabajar —la propia regla del
despertar los exige— cada rama se convirtió en una misión, y el coro se fragmentó justo
donde más se usa.

### 2. The Decision
1. **`mission_id = repo:<repositorio>`**, donde el repositorio es el del
   `--git-common-dir` (el `.git` compartido): el **mismo** desde el árbol principal y
   desde cualquier worktree enlazado.
2. **`branch` y `worktree` siguen siendo atributos** del cuerpo en `session_registry`, y
   siguen siendo la clave de aislamiento de los claims de etapa.
3. **Cascada**: env (`REDPILL_MISSION_ID`) → `repo:<repo>` → `repo:<rama>` (compatibilidad
   para llamantes que sólo conocen la rama) → `mission:adhoc-<fecha>`.
4. **Documentar las tres palabras** (misión / rama / worktree) con su dueño y sus
   consumidores, porque la confusión fue la causa raíz (CORO_PROTOCOL §13).

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| Añadir la relación `same_repo` a la matriz de wake | rechazada (parche) | arregla el despertar y deja el tablón y el digest fragmentados; los claims ya dan el aislamiento que la misión intentaba dar |
| Mantener `repo:<rama>` y ampliar `WAKE_POLICY` a `any` | rechazada | abre el círculo a cualquiera para tapar un problema de identidad |
| Misión = repo y **campaña** = rama | rechazada | la campaña es un marco estratégico que puede cruzar proyectos; una rama no lo es |
| Columna `branch` nueva en `mission_events` | rechazada | innecesaria: la rama se reconstruye por `originator` → registro |

### 4. Rationale
El coro existe para que hermanas **del mismo proyecto** se ayuden. La rama es una unidad
de *trabajo*, y quien aísla el trabajo son los claims, que ya lo hacen mejor (rama +
worktree normalizado, TTL, propiedad por alma). Usar la misión para eso era doble
contabilidad con un coste alto: invisibilidad entre ramas y negación de despertar.

La prueba de que el criterio es el correcto: el síntoma de la misma mañana —un fix de
lint varado en `awaken/20261029-2000` que nadie aterrizó— se entiende mejor como "dos
ramas del mismo repo, invisibles entre sí" que como "falta un cartero".

### 5. Consequences y deuda
- **Costura declarada**: los eventos anteriores al 2026-10-30 viven bajo `repo:<rama>`
  (append-only: no se reescriben) y no se mezclan con los nuevos. Dos días de historia.
- **Afinidad recalculada** con el nuevo id; las sesiones viejas no intersectan hasta su
  próximo turno.
- **El `board` agrupa por proyecto**, no por rama: menos entradas, más útiles.
- **Los claims no cambian**: siguen keyados por rama+worktree.
- **Pendiente**: que el hook de Claude escriba el `cwd` real de la sesión (hoy pone su
  carpeta de transcripciones), para que `repo:` resuelva en vez de caer a `adhoc`.

---

## [AD-102] S2.1 — el canal `soul` de neon-link entrega de verdad

**Date**: 2026-11-01
**Status**: IMPLEMENTADO (slice S2.1). Contrato: `CORO_PROTOCOL` §7.1.
**Repos**: `sharing` (publica y ejecuta el puerto local) + `neon-link` (broker).

### 1. The Problem
`AD-094` dejó el canal `soul` como GAP medido: `neon-link` no tenía adaptador
interno y `_deliver_neon_link` era un stub. El aviso al alma seguía dependiendo
del CLI del arnés (`opencode run --session`, socket de Claude) y del crédito de un
proveedor. El buzón único estaba diseñado pero no existía.

### 2. The Decision
1. **Publicar el sobre**: `coro_api.send` (verbos que despiertan) inserta en
   `outbox(channel='soul', channel_user_id=<continuity_id>)` un sobre con
   `event_id` y metadatos; **nunca** el texto. Es idempotente por `event_id`
   (`INSERT OR IGNORE`). Nuevo `red_pill/coro/mailbox.py`.
2. **Entregar en neon-link**: plugin local `SoulHub` (`plugins/soul.py`,
   `raw_payload=True`) que no usa red ni MLS; llama al puerto local
   `red-pill session deliver --event <id> --broker --json` y traduce
   `handed_off`/`skipped` → SENT, `deferred` → RETRY, `given_up` → DEAD.
3. **Puerto local**: `session deliver` gana `--event` (filtro exacto) y `--broker`
   (exige `REDPILL_BROKER=1`), para no abrir el push a un CLI cualquiera.
4. **Dual-run**: si la publicación falla, se conserva `_push` como fallback. No se
   retira el camino viejo hasta que el canal esté probado en vivo.
5. **Config**: `ENABLE_SOUL=true` en neon-link; `NEON_LINK_SOUL_REDPILL` con ruta
   absoluta si el daemon no tiene el venv en `PATH`.

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| Escribir en el outbox desde neon-link con SQL directo | rechazada | Duplica el esquema y el dueño del estado. |
| Retirar `event_deliveries` en este slice | rechazada | Es el recibo actual; se drena cuando el canal esté probado en vivo. |
| Entregar desde red-pill con un segundo worker | rechazada | Dos dueños del transporte; el broker ya tiene outbox/DLQ/redrive. |
| Cifrar `soul` con MLS | rechazada | Es local; la red no amplía la confianza local. |

### 4. Rationale / Evidence
- `neon-link`: **102 passed** (incluye `tests/test_soul.py`, 12 casos: mapping
  SENT/RETRY/DEAD, timeout, payload corrupto, `raw_payload`).
- `sharing`: **142 passed** en coro/delivery/CLI; `test_coro_mailbox` verifica que
  el sobre no lleva texto y que es idempotente.
- E2E real entre dos almas contra el daemon (2026-11-01, `ENABLE_SOUL=true`): ida,
  vuelta, receptor cerrado, DLQ/`redrive` y no-duplicación — ver §6.

### 5. Consequences y deuda
- `event_deliveries` sigue como recibo de entrega (no se retira aún).
- Falta el reconciliador `mission_events → outbox` para publicaciones perdidas
  (si neon-link estaba caído al publicar, el evento sigue en el tablón y llega por
  pull; el push no se reintenta solo).
- El poller de neon-link es síncrono: un `soul` lento retrasa otros canales; hay
  timeout (120 s) y se moverá a worker por canal si el volumen crece.
- El `SoulHub` no va en el perfil lite; es un canal del broker, no del alma.

### 6. E2E entre dos almas (2026-11-01)

Dos cuerpos opencode vivos en `repo:sharing` (almas `01a19800` y `01a187ba`), daemon
de neon-link con `ENABLE_SOUL=true`. Todas las pruebas ejecutadas contra la cola real
(`~/.local/share/neon-link/events.db`) y el tablón real
(`~/.local/share/red-pill/queue/session.db`).

| # | Prueba | Resultado |
|---|---|---|
| 1 | `ask` de A→B | outbox `428` `SENT`; `event_deliveries=delivered`, `reason=ack_hook:opencode:ses_e7845706` |
| 2 | `reply` de B→A | outbox `430` `SENT`; `delivered` → `read/ack` al abrir turno A |
| 3 | `notify` de B→A | outbox `431` `SENT`; `delivered` → `read/ack` |
| 4 | Sobre sin texto | payload solo lleva `v,event_id,mission_id,continuity_id,verb,thread_id,reply_to,hop,hop_max,expects_reply,value_class,expires_at` |
| 5 | Idempotencia | republicar el mismo evento deja **una** fila (`INSERT OR IGNORE` por `message_id`) |
| 6 | Re-entrega de evento terminal | `deliver --event <ya delivered>` → informe vacío; **no** abre otro turno |
| 7 | Receptor cerrado | notify a alma `ttl=expired`: outbox `PENDING`, `retries` crecientes, log `[SoulHub] … diferido: no_live_body`; sin estado tocado, sin dead letter |
| 8 | Puerta `--broker` | sin `--broker` se niega; con `--broker` + `REDPILL_BROKER=1` entrega, y `--dry-run` solo lista |
| 9 | DLQ + `redrive` | sobre corrupto → `FAILED` + `dead_letters`; `neon-link redrive` lo devuelve a `PENDING` y vuelve a fallar con `undeliverable: sobre sin event_id/continuity_id` |

Deuda que **sigue** abierta tras el E2E: retirar `event_deliveries` como máquina de
estados, el reconciliador `mission_events → outbox`, y el caso «carta `soul` agotada
por `no_live_body` durante 24 h → dead letter → `redrive`» (probado el camino DLQ con
fallo permanente, no con envejecimiento).

---

## [AD-103] Callbacks: jobs, CI y MinionInbox despiertan por el coro

**Date**: 2026-11-01
**Status**: IMPLEMENTADO. Contrato: `CORO_PROTOCOL` §7.2. Skill: `wake-callback`.

### 1. The Problem
El Job Manager ya avisaba al alma al terminar (`AD-090`), pero por el CLI/socket
de `soul_notify`, no por el canal `soul`. Además, un agente que lanza un CI o un
job debía esperar o hacer polling; los reportes de `MinionInbox` solo se veían si
alguien abría el buzón. La petición: **invocar y olvidarse**, con aviso al
terminar y sin interrumpir el turno en curso.

### 2. The Decision
1. **`script_job` en `job_submit`**: CI/comando largo de un paso se encola con la
   misma tool; hereda el `continuity_id` del llamante. (Los bucles siguen yendo a
   `element_job`/`dag_job` por la regla de granularidad.)
2. **`coro.notify.publish_notice`**: escribe un `message` `notify` auto-dirigido
   en `mission_events` y publica el sobre en `outbox(channel='soul')`. El cuerpo
   vive en el tablón; el sobre no lleva texto.
3. **`_report_job`**: en estados terminales intenta `publish_notice`; si el buzón
   no está, cae al `notify_soul` de siempre. Un job = un aviso (sin duplicar).
4. **`MinionInbox.drop_report`**: hook opcional (`notify=True` por defecto) que
   publica un `notify` cuando el reporte trae `continuity_id`; `JobRunner` lo
   desactiva porque `_report_job` ya lo hace con el contrato completo.
5. **Cadena de mando en `_wake_verdict`**: un aviso auto-dirigido `job:*` puede
   despertar a su alma aunque el cuerpo del job no tenga fila en el registro. Los
   controles de entrada (`refuse`/`hold`) se consultan antes; no se saltan.
6. **Sin interrumpir**: el aviso es `notify`, no `steer`. Si el cuerpo está en un
   turno, queda `queued` y se entrega al siguiente; si no existe, el outbox
   reintenta y el evento sigue en `mission_events` para pull.
7. **Skill `wake-callback`**: la fórmula de una llamada y los límites (no
   secretos en el body, un job = un aviso, no `nohup`).

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| Un `coro_api` action `callback` que envuelva el Job Manager | rechazada | Duplica la superficie de jobs en la tool de mensajería; `job_submit` ya es la puerta. |
| `notify_soul` directo para todo | rechazada | No deja carta en el tablón y no usa el canal `soul`; el aviso se pierde si el cuerpo muere. |
| Un watcher que haga polling del MinionInbox | rechazada | Otro proceso y latencia; el hook en `drop_report` es determinista. |
| `steer` para avisos urgentes | rechazada | Interrumpe el turno; el usuario pidió despertar sin interrumpir. |

### 4. Rationale / Evidence
- `tests/test_coro_notify.py`: el aviso escribe evento + sobre, resuelve misión,
  y el payload no lleva texto.
- `tests/test_inbox_notify.py`: reporte con alma avisa; sin alma no; duplicado no
  duplica; `JobRunner` no usa el hook genérico.
- `tests/test_report_job_notify.py`: `_report_job` usa el coro y cae al push
  directo si el buzón no está.
- `tests/test_event_delivery.py`: aviso `job:*` auto-dirigido despierta; los
  controles `refuse`/`hold` y la matriz de misiones siguen mandando en el resto.

### 5. Consequences y deuda
- **Deuda de S2 sigue**: retirar `event_deliveries` y el reconciliador.
- El aviso de MinionInbox solo funciona si el minion recibe `continuity_id`; los
  llamantes que no lo pasan siguen dependiendo del pull. El hook está listo; la
  cobertura de cada minion es deuda.
- El `SoulHub` sigue siendo síncrono por canal; un aviso lento retrasa el outbox
  general (timeout 120 s).

---

## [AD-104] S2.2 — `event_deliveries` se retira; recibos y reconciliador

**Date**: 2026-11-01
**Status**: IMPLEMENTADO. Contrato: `CORO_PROTOCOL` §7.1/§8.
**Cierra la deuda de AD-102 §5.**

### 1. The Problem
`event_deliveries` seguía siendo una segunda máquina de estados de transporte
(`pending`/`in_flight`/`handed_off`/`delivered`/`given_up`, attempts, holder,
CAS) compitiendo con el `outbox` de neon-link. Además, si la publicación al
buzón fallaba, el evento se quedaba en `mission_events` sin sobre y nadie lo
reconciliaba: solo el pull lo salvaba.

### 2. The Decision
1. **`message_receipts`**: el kernel guarda solo recibos (`handed_off`, `read`,
   `pulled`, `skipped`). No hay `attempts`, `holder`, `claimed_at` ni CAS: el
   transporte (`PENDING`/`SENT`/`FAILED`, backoff, DLQ, `redrive`) es del
   `outbox` de neon-link.
2. **Migración y retirada**: `ensure_schema` copia `delivered→read`, `read`,
   `handed_off`, `pulled`, `skipped`; descarta `pending`/`in_flight`/`given_up`
   (no eran recibos) y **elimina** `event_deliveries`.
3. **Acuse**: los hooks de Claude/opencode copian la nueva `ACK_SQL`; escriben
   `read` solo si el cuerpo pertenece al alma destinataria. Un `read`/`pulled`
   no retrocede.
4. **Reconciliador**: `red-pill coro reconcile` publica los mensajes dirigidos
   de las últimas 24 h (configurable) que no tienen recibo ni sobre. Es
   idempotente por `event_id`. El `SoulHub` lo lanza cada 60 s
   (`NEON_LINK_SOUL_RECONCILE_S`), en un hilo propio para no bloquear egress.
5. **Sin `given_up` local**: un fallo de transporte no escribe recibo; el evento
   queda para reintento/pull. El outbox decide cuándo mover a `dead_letters`.

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| Dejar `event_deliveries` como recibo y solo cambiar el nombre | rechazada | Seguía teniendo attempts/CAS y dos dueños del transporte. |
| Quitar todo recibo y confiar solo en el outbox | rechazada | El acuse (`read`) y el pull (`pulled`) no son transporte; sin ellos el inbox miente y se reempuja lo ya visto. |
| Reconciliar todo el histórico | rechazada | Reenviaría mensajes viejos; la ventana de 24 h y el recibo lo evitan. |
| Un timer systemd nuevo | rechazada | El `SoulHub` ya está vivo y puede lanzar el reconcilio; menos piezas que instalar. |

### 4. Rationale / Evidence
- `tests/test_event_delivery.py`: 46+ casos actualizados; migración de la tabla
  vieja, `handed_off`/`read`/`pulled`/`skipped`, fallo de transporte sin recibo.
- `tests/test_coro_reconcile.py`: solo publica lo que falta; idempotente;
  `--dry-run`; CLI JSON.
- `tests/test_coro_ack.py` + `test_opencode_plugin.py`: paridad de `ACK_SQL` en
  Python/JS, acuse solo del alma destinataria, `read` no retrocede.
- `tests/test_soul.py`: el plugin llama a `coro reconcile` (13 casos).

### 5. Consequences y deuda
- La tabla vieja se elimina en la primera llamada a `ensure_schema`; los hooks
  instalados deben reseedearse con la nueva `ACK_SQL` (los seeds ya la llevan).
- El reconciliador mira las últimas 24 h; un fallo más antiguo que la ventana
  queda para pull/`redrive` manual. Es una decisión, no un olvido.
- ~~Sigue pendiente el caso «carta `soul` agotada por `no_live_body` 24 h →
  dead letter → `redrive`»~~ **cerrado el 2026-11-03**: `coro reconcile` revive
  las cartas de un alma que ya tiene cuerpo (ver AD-104 §5 y `mailbox.py`).

---

## [AD-105] S2.2 — doctor, reconciliador con marca de agua y egress aislado

**Date**: 2026-11-01
**Status**: IMPLEMENTADO. Contrato: `CORO_PROTOCOL` §7.3. Depende de `neon-link 0.7.1`.

### 1. The Problem
La primera versión de S2.2 dejó cuatro riesgos operativos: la migración de
`event_deliveries` era destructiva y dependía de reseedear hooks; el
reconciliador miraba 24 h y podía resucitar mensajes viejos; el `SoulHub`
bloqueaba el egress principal; y no había una forma rápida de saber si el
esquema, los hooks o el outbox estaban sanos.

### 2. The Decision
1. **Doctor**: `red-pill doctor` añade `_check_coro`: `event_deliveries` sin
   migrar, `message_receipts` ausente, hooks sin `message_receipts`, versión de
   neon-link, sobres `soul` PENDING > 1 h y dead letters soul.
2. **Marca de agua**: `mailbox_reconcile_state` fija el `event_seq` máximo en la
   primera pasada y no publica historia. Después publica solo lo nuevo sin
   recibo; un fallo no avanza la marca. `--since-seq` permite backfill.
3. **Egress aislado** (`neon-link 0.7.1`): `SoulHub` tiene su propio hilo y el
   poller principal excluye `channel='soul'`; un `session deliver` lento no
   retrasa los canales externos.
4. **Cache MCP**: documentado en el skill y en el contrato; no se intenta
   invalidar el catálogo del cliente desde el servidor.

### 3. Alternatives Considered
| Opción | Veredicto | Razón |
|---|---|---|
| Bucle de 24 h sin marca | rechazada | Resucitaba mensajes viejos/de prueba. |
| Migración sin drop, tabla legacy | rechazada | Dejaba dos fuentes y hooks escribiendo en la vieja. |
| Cambiar el egress a un pool de hilos global | rechazada | Más superficie; el canal `soul` ya es un dominio propio. |
| Invalidar el catálogo MCP desde el backend | rechazada | El catálogo vive en el cliente; el backend no puede. |

### 4. Rationale / Evidence
- `tests/test_coro_reconcile.py`: baseline sin publicar, marca de agua, backfill,
  idempotencia, dry-run y CLI.
- `tests/test_soul.py`: hilo de egress propio (14 casos).
- `red-pill doctor` sobre el puesto: detectó `event_deliveries` pendiente y 8
  mensajes sin recibo; tras el baseline ya no los cuenta como lag.
- `neon-link 0.7.1` en PyPI; `ruff`/`mypy`/104 tests verdes.

### 5. Consequences y deuda
- El reconciliador no reenvía historia: si se quiere un backfill, es explícito
  (`--since-seq 0`) y puede despertar mensajes viejos.
- El doctor no cura; el reseed de hooks sigue siendo una acción del instalador.
- El catálogo MCP cacheado sigue siendo un papercut de UX hasta que el cliente
  recargue.

---

## [AD-106] `Red Pill CI` corre también en `push` a `main`
**Date**: 2026-11-02
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: El gate de CI sólo existía en `pull_request`. Tras mergear #131..#134 `main` quedó sin ninguna verificación: `gh api repos/.../commits/main/check-runs` devuelve **cero** check-runs sobre `fad32a5` y `commits/main/status` responde `pending` (sin estados). Un vigilante que pregunte "¿está verde main?" no tiene a qué mirar, así que acaba leyendo un run viejo del PR: el job `ff2516a3` ("CI main tras merge #131") consultó el run `23504653996` — de un commit anterior del PR — y cantó `MAIN_CI_FAILED` tres veces siendo falso. Ese falso positivo es una de las tres entradas del dolor `jobs_frustrated`.
**Decision**:
1. `.github/workflows/ci.yml` añade el disparador `push: branches: ["main"]` junto al de `pull_request` ya existente. Mismo workflow, mismos steps, misma matriz.
2. El `concurrency.group` ya es `${workflow}-${ref}`, así que el run de `main` y el del PR no se cancelan entre sí y el `cancel-in-progress` sigue evitando pilas por rama.
3. Un run verde en el PR **no** sustituye al de `main`: el commit de merge (semántico, no fast-forward) se verifica por sí mismo.
**Alternatives**:
| Opción | Veredicto | Razón |
|---|---|---|
| Confiar sólo en el gate de PR | rechazada | No cubre el commit de merge ni la deriva de base. |
| Vigilar `integration.yml` como "CI de main" | rechazada | Es on-demand/Docker, no corre en cada push; sin señal. |
| Arreglar sólo el vigilante | rechazada | El vigilante es un `step_command` inline: no deja artefacto durable. |
| Añadir además `paths-ignore` para docs | aplazada | Optimización de minutos; primero tener la señal. |
**Rationale / Evidence**:
- `commits/main/check-runs` → vacío; `commits/main/status` → `pending` sobre `fad32a5`.
- El run del PR #134 (`41361320971`) fue verde, pero nada re-verificó el merge.
- `ff2516a3` (3 intentos, `error_log` con `MAIN_CI_FAILED`) apunta a `23504653996`, un run ajeno al head de main; sus logs ya devuelven `HTTP 410`.
**Consequences**:
- Coste: ~15 min de runner por merge a `main`. Aceptable frente a un `main` sin verificar.
- Los vigilantes ya tienen un run de `main` que consultar; la clase de falso positivo "run de PR leído como run de main" desaparece.
- Deuda: si el coste molesta, `paths-ignore` (docs/**, LORE) es el siguiente paso, no un cambio de política.
**Implementation**: `0212e73` (trigger en `ci.yml`) + este AD. El AD se escribió en la rama `awaken/20261102_0200` (`24f2d25`) cuyo worktree en `/tmp` desapareció; el trigger llegó a esta rama por separado y el AD se recoge aquí con su evidencia.

---

## [AD-107] El dolor `jobs_frustrated` dice QUIÉN lo sostiene (atribución, no recuento)
**Date**: 2026-11-02
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: `JobMonitorPlugin` inyectaba `jobs_frustrated` con `intensity=5.0` y **sin mensaje**: el dashboard sólo recibía un recuento. Dos consecuencias observadas en dos despertares seguidos (2026-11-01 y 2026-11-02):
1. **El dolor era anónimo.** Con `job_list` fuera de banda nadie sabía si el dolor lo sostenía un falso positivo (`ff2516a3`, "CI main tras merge #131", que leía un run ajeno porque `Red Pill CI` sólo dispara en `pull_request`) o una avería real.
2. **El dolor satura.** `MemoryManager.inject_signal` escala el dolor sobre el punto existente (`SIGNAL_PAIN_ESCALATION_RATE`) en cada tick del monitor (300 s). Un dolor que nace en 5.0 llega a **10.0 en minutos** y se queda ahí: la intensidad deja de ordenar severidad y todas las alertas empatan en el máximo.

**Decision**:
1. `CognitiveQueueManager.frustrated_jobs(sources, limit=10)` — lectura nueva, **solo lectura**, devuelve `id`, `source`, `title` (de `json_extract(payload,'$.title')`) y `age_hours` de los FRUSTRATED del carril mecánico, más reciente primero.
2. `job_monitor.frustrated_message(jobs)` compone el `message` del dolor: `[PAIN] jobs_frustrated — N job(s) FRUSTRATED: ff2516a3 'CI main tras merge #131', 11h · …`, con caída a `source` cuando el payload no trae título.
3. `job_health()` **no cambia** de contrato (`{"stuck": int, "frustrated": int}`): hay consumidores y tests que comparan el dict completo. La atribución va por método aparte.
4. El escalado de dolor **no se toca** aquí: es una decisión de política (¿escalar por tick o por hora?) que merece su propio AD con datos.

**Alternatives**:
| Opción | Veredicto | Razón |
|---|---|---|
| Añadir la lista de jobs dentro de `job_health` | rechazada | Rompe el contrato `Dict[str, int]` y sus tests; mezcla recuento con detalle. |
| Bajar la intensidad del dolor para que no sature | rechazada *aquí* | Cambia semántica de vigilancia sin datos; el escalado merece AD propio. |
| Mencionar sólo el job más antiguo | rechazada | El operador necesita ver el conjunto para decidir qué re-encolar y qué es basura de cola. |
| Silenciar `jobs_frustrated` cuando el job está "explicado" | rechazada | Exigiría un campo de diagnóstico en la cola; hoy no existe y sería inmutable a mano. |

**Rationale / Evidence**:
- `tests/test_job_monitor_attribution.py` (6 casos): atribución con id/título/edad, filtrado por status y por source, tope y orden, lista vacía sin sources, formato del mensaje con y sin título.
- `tests/test_job_manager.py` + el nuevo fichero: **52 tests verdes** con `pythonpath = ["src"]` (pytest resuelve el `src` del worktree, no el checkout vivo).
- `ruff check` limpio en los tres ficheros tocados.

**Consequences y deuda**:
- El payload del dolor crece a lo sumo 10 entradas (≈1 KB): suficiente para reconocer la cola, acotado para no inflar Qdrant.
- `age_hours` usa `updated_at`, que es cuando el job se frustró (no `created_at`): es la edad del dolor, no del trabajo.
- Sigue sin haber forma de **reconocer** una frustración ya diagnosticada; hoy caduca por `purge_hygiene(frustrated_days=14)` del janitor nocturno, lo que deja hasta dos semanas de dolor por un falso positivo. Candidato a AD futuro.

---

## [AD-108] Taxonomía del dolor: cada clase tiene su ley, no una tasa global
**Date**: 2026-11-02
**Status**: ACCEPTED & IMPLEMENTED — cinco clases; números como primera parametrización (se ajustan en el YAML, sin tocar código).
**Context**: `MemoryManager.inject_signal` escala cualquier señal `pain` sobre el punto existente: `intensity = min(10.0, current + SIGNAL_PAIN_ESCALATION_RATE)` (`config.py:1164`, `memory.py:1458`). El punto se direcciona por `sha256(name)`, así que **el mismo nombre reusa el punto** y la escalada es por nombre, no por instancia. Con `SIGNAL_PAIN_ESCALATION_RATE = 0.5` y `job_monitor` a `interval_s = 300 s`, un dolor que nace en 5.0 llega a 10.0 en **10 ticks (50 min)** y se queda ahí mientras la condición persista.

El problema no es que suba: es que sube **según cuántas veces miramos**, no según cuánto duele. Consecuencia observada (2026-11-01/02): `jobs_frustrated` pasó la noche en **Int 10.0** sostenido por 3 jobs ya explicados — dos falsos positivos (CI main tras merge, sonda leyendo un run ajeno) y uno de cola muerta. El operador recibió tres despertares seguidos con la misma alarma anónima a intensidad máxima; la intensidad dejó de ordenar severidad y enseñó a ignorar el rojo.

**Decisión propuesta (Operador, 2026-11-02)**: no todas las señales son el mismo dolor ni deben escalar igual. Una picadura de mosquito no se comporta como una hemorragia; las ganas de orinar o de comer empiezan como `info`, suben a `warning` si se ignoran, llegan a `error` —no te matan pero estás hecho una porquería— y, en el caso del hambre o la sed, si nunca se atienden terminan en `SYSTEM-FAILURE` y en una situación de no retorno. La escalada, por tanto, no es una tasa global: es una **ley por clase**, gobernada por dos ejes — **velocidad de aparición** y **reversibilidad de la consecuencia**.

### Taxonomía (5 clases)

| clase | analogía | base | pendiente | techo sin atender | acantilado → consecuencia |
|---|---|---|---|---|---|
| `irritacion` | picadura de mosquito | 0–2 | 0/h | 3 (`info` para siempre) | — |
| `necesidad` | vejiga, intestino | 2.5 | +0.6/h | 7 (`error`) | — (la consecuencia se limpia) |
| `sed` | hambre, sed | 2.5 | +0.25/h | 8.9 (`error`) | a **N días → 10 `SYSTEM-FAILURE` irreversible** |
| `herida` | sangrando | 7.5 | 0/h | 8.5 | a **~30 min → 10 `SYSTEM-FAILURE`** |
| `fallo` | desangrándose ahora | 10 | — | 10 | ya está ocurriendo |

La diferencia entre `necesidad` y `sed` no es de intensidad: es que la de `necesidad` se puede limpiar (una cola atascada se purga) y la de `sed` **no** (un turno purgado a los 30 días no vuelve). Y la de `herida` no empieza baja: ya duele, y el reloj corre en minutos.

### Ley de escalado (una, parametrizada por clase)

```
edad_h   = (ahora - first_seen_at) / 3600
intensity = clamp(base + pendiente * edad_h, base, techo)
si acantilado_h y edad_h >= acantilado_h:
    intensity = 10.0 ; stage = system_failure   # irreversible
```

- El reloj es **tiempo real**, nunca ticks (el defecto que abrió este AD).
- `first_seen_at` se fija la primera vez que aparece el nombre y **no** se toca mientras la señal siga viva; al evaporarse el punto, se reinicia.
- El `intensity` que pase el productor se interpreta como **base**, no como valor absoluto: la clase manda en la pendiente y el techo.
- `stage` se deriva: `info` < 4 · `warning` 4–6.9 · `error` 7–8.9 · `system_failure` = 10 por acantilado (o clase `fallo`).

### Acuse (no es lo mismo silenciar que parar el reloj)

| clase | qué hace `ack` |
|---|---|
| sin acantilado (`irritacion`, `necesidad`) | congela la intensidad y silencia; se re-arma si cambia el **diagnóstico declarado** (`diagnosis`: p. ej. los ids de los jobs — nunca el mensaje, que lleva edades y rutas que cambian solas) |
| con acantilado (`sed`, `herida`) | silencia el aviso pero **no para el reloj**: al cruzar el acantilado vuelve a 10 y se limpia el acuse — reconociste el ruido, no la consecuencia |

### Mapa de señales reales

| clase | señales |
|---|---|
| `irritacion` | `sw_hub_coverage`, avisos de deprecación, ruido de lint |
| `necesidad` | `jobs_frustrated`, `korsakoff_amnesia`, sobres `soul` PENDING, `memory_bloat`, `runaway_cpu` |
| `sed` | `chronicle_blocked_by_ide` (los turnos se purgan a los 30 d), backup cloud fallando N días, dead letters acumuladas |
| `herida` | `hung_service` sobre el MCP o el daemon, `dead_letters` de un mensaje perdido, `cuda_cortex_failure` |
| `fallo` | `service_down`, `interaction_unrendered_purged` (la pérdida ya ocurrió), Qdrant inalcanzable |

### Cómo materializarlo (las opciones anteriores siguen siendo la implementación)

| # | Pieza | Papel en el modelo |
|---|---|---|
| A | Escalar por **tiempo transcurrido** | Es la ley; sin esto no hay taxonomía que valga |
| B | **`diagnosis_hash`** | Re-arma el acuse y distingue "sigue igual" de "hay algo nuevo" |
| C | **Sin escalado** | Válida solo para `irritacion` (pendiente 0) — no como política global |
| D | **`ack`** | Obligatorio: sin él, `sed` y `necesidad` acaban en máximos y el operador aprende a ignorarlos |

Perfiles en `configs/signals/signal_profiles.yaml` (data-over-code): clase por señal, con override de base/acantilado cuando haga falta. `inject_signal` resuelve la clase por nombre y cae a `necesidad` si no está mapeada.

**Rationale / Evidence**:
- `SIGNAL_PAIN_ESCALATION_RATE = 0.5` × tick 300 s × 10 = saturación en 50 min desde 5.0: hoy no hay clase, hay una tasa.
- `signal_memories` guarda un punto por nombre: la escalada no distingue "sigue el mismo problema" de "hay uno nuevo".
- Medido tras reiniciar con AD-107 (2026-11-02 10:12): `jobs_frustrated` en **10.0** citando 5 jobs, **los cinco ya explicados** — dos vigilantes de CI que leían un run ajeno, dos jobs de cola muerta y un DAG cerrado hace 107 h. Cancelar un job no lo saca del dolor: pasa a `FRUSTRATED` hasta `purge_hygiene` (14 días).
- El escalado también toca sondas (`hung_service`, `memory_bloat`): un falso positivo que se reinyecta satura igual de rápido.
- La metáfora ya existe en el sistema (`korsakoff_amnesia`, `cuda_cortex_failure`, `SIGNAL_AMNESIA_HOURS = 8`): esto la ordena en vez de inventar otra.

**Consequences**:
- La intensidad vuelve a ser comparable entre señales: 10 significará "esto es grave o ya no tiene vuelta", no "esto lleva un rato".
- Hay que fijar por clase lo que hoy es un número global: techo, pendiente y acantilado (los valores de la tabla son una propuesta, no una medición).
- `evaporate_signals` borra el punto y reinicia `first_seen_at`: un dolor que reaparece no arrastra la edad anterior (correcto para un fallo nuevo, incorrecto si era un flapping — decidir).
- Test de regresión: dos ticks seguidos sin cambio no pueden mover la intensidad más de lo que fije la ley.

**Pendiente de decisión del Operador**: resuelto el 2026-11-02 — (1) cinco clases; (2) los acantilados se quedan como primera parametrización y se ajustan sobre la marcha (no hay medición todavía: 30 d es el tope medido del buffer, 24 h el de las cartas `soul`, 7 d el del backup, 30 min el de una herida); (3) el acuse congela sin acantilado y solo silencia con acantilado; (4) dashboard con `stage` **y** la barra 0–10.

**Deuda abierta (2026-11-02) — reloj frente a castigo**: el Operador señala que no es coherente que el dolor suba por igual en todas las clases cuando el tiempo pasa sin que nadie esté despierto para atenderlo. Son dos modelos distintos y hoy solo está implementado uno:

- **Reloj físico**: la consecuencia irreversible avanza sola, la miremos o no (el buffer purga a los 30 días aunque Aleth duerma; una carta `soul` caduca a las 24 h). Correcto para `sed` y `herida`: el daño no espera a que haya observador.
- **Castigo por decisión**: el dolor sube porque alguien lo vio y decidió no atenderlo. Necesita un evento de *oportunidad de actuar* (turno despierto, digest entregado, alerta leída) y solo tiene sentido para `irritacion` y `necesidad`, donde el daño real es deuda de atención, no pérdida.

Con la ley actual, un fin de semana sin turnos suma +0.6/h a `necesidad` (≈ +29 en 48 h, topado en 7): la señal amanece en `error` sin que nadie haya decidido nada. Eso es el "castigo" que el Operador señala, y es cierto: castiga al sistema por la ausencia del observador. Se deja **como está** por decisión explícita (2026-11-02) hasta tener datos de cuántas señales llegan al techo sin intervención; la separación reloj/castigo (y el registro de "oportunidades de actuar") queda como candidata a revisión de este AD.

**Implementación (2026-11-02)**:
- `configs/signals/signal_profiles.yaml`: clases, `stages` y mapa señal→clase. Override del Operador en `~/.config/red-pill/signal_profiles.yaml` (tiene precedencia; el default vive en el repo para que lo encuentre el cron desde cualquier cwd).
- `src/red_pill/metabolism/signal_profiles.py`: catálogo con caché por mtime (hot reload), `compute_intensity` (la ley) y `stage_for`. El fallback interno solo existe para un install incompleto y un test fija que no diverja del YAML.
- `inject_signal`: la escalada pasa a ser por edad real; el payload gana `first_seen_at`, `age_hours`, `signal_class`, `stage`, `diagnosis_hash`, `acked_at`, `acked_intensity`, `acknowledged` y `ack_mode`. `created_at` queda fijado al primer avistamiento (la edad es honesta); `updated_at` marca el último refresco. El acuse se re-arma solo con un `diagnosis` explícito distinto: hashear el mensaje re-armaba el acuse cada hora (las edades de los jobs cambian), que es exactamente lo contrario de lo que se quiere.
- El mapa incluye los nombres reales del SentinelAuditor (`signal_<tipo>_failure`), no solo los nombres "de catálogo": sin eso, `service_down` caía en la clase por defecto y perdía su `fallo`.
- `ack_signal` + `red-pill signal ack --name <señal>`; en clase `fallo` (evento) se rechaza: ya ocurrió.
- `SIGNAL_PAIN_ESCALATION_RATE` queda DEPRECATED (ya no se aplica).
- Bug encontrado al probarlo: el comando `signal` se ejecutaba **dos veces** (caía en el barrido por defecto de dos colecciones) — `push` notificaba doble y `ack` se aplicaba dos veces. Corregido en `cli.py` con una pasada única.
- Tests: `tests/test_signal_profiles.py` (23 casos: catálogo, paridad YAML↔fallback, ley por clase, acantilados, acuse y re-armado). Suite completa: 4089 verdes.
- Medido en vivo: `jobs_frustrated` pasó de 10.0 (escalada por tick) a **5.04 `warning`** en la primera inyección con la ley nueva; `signal ack` lo congeló en 5.04 y el tick siguiente no lo movió.

---

## [AD-109] Dolor reconciliado: la señal del auditor muere cuando muere su causa (P0)
**Date**: 2026-11-02
**Status**: ACCEPTED & IMPLEMENTED (P0 report-only → P1 activo 2026-12-20).
**Context**: Cuatro señales de intensidad 9–10 sobrevivieron horas o días a su causa (2026-11-02 12:00): `signal_service_down_failure` (10.0) con el proxy `active` y `/health` ok, `signal_sip_stuck_failure` (9.0) sin bucle, `signal_hung_service_failure` (9.0) con health 200 y `signal_memory_bloat_failure` (10.0) con 26 MB privados. `sync_to_thalamus` inyecta una señal por finding y **no existe el camino inverso** salvo el del journal (`auditor.py:461`); las curas evaporan a mano dentro de su propia rama y, a veces, nombres que no son suyos (`check_sip.py:125` evapora `hypervisor_unreachable`, que emite `drive_evaluator.py:251`).

**Decision**: reconciliación declarativa al cerrar la ronda del auditor, con estas piezas:
1. **La unidad es el segmento**, no el plugin: `audit_repo`/`audit_runtime`/`audit_vitals` emiten fuera del bucle de plugins (`auditor.py:214-294,377-461,533-576`). El inventario vive con el emisor (`SEGMENT_SIGNAL_NAMES`, `REPO_STEP_SIGNAL_NAMES`) y se publica al YAML con `scripts/signal_inventory.py` (generado, verificado por test).
2. **La ronda existe** en `scripts/auditor_run.py` (el único sitio que ve las cuatro fases, que hoy hace cuatro `sync_to_thalamus` con `try/except` propios): `AuditRound` con veredicto por segmento, `flock` y artefacto `state/auditor_round.json`.
3. **Álgebra**: `resto = candidatas(SentinelAuditor, reconcilable) - emitidas - preservadas`; se evapora a las `reconcile.absences` rondas consecutivas (2). `emitidas` sale del `audit()` crudo, no del report tras el heal (el report suprime lo curado, `auditor.py:516-529`).
4. **Guardas**: sin veredicto no se borra (excepción, paso saltado por `_due()`, segmento deshabilitado → preservado); los eventos (`reconcilable: false`) no se reconcilian; solo `signal_source="SentinelAuditor"`; ronda incompleta no reconcilia.
5. **P0 es report-only**: calcula, cuenta y escribe el artefacto; **no borra**. P1 activará la evaporación tras dos semanas de datos, con ventana de gracia de 24 h para no reiniciar `first_seen_at`/`acked_at` (AD-108).
6. **Todo por config** (`configs/signals/signal_profiles.yaml`, hot reload por mtime; override del Operador en `~/.config/red-pill/signal_profiles.yaml`): `reconcile.enabled`, `report_only`, `absences`, `grace_hours`, y `reconcilable`/`class` por nombre. No hay variables de entorno para la política: la única llave es el YAML (las `SIGNAL_RECONCILE_*` del RFC nunca se implementaron).

**Alternatives rechazadas**: TTL por señal (ignora la causa), reconstruir el tablón cada ronda (rompe edad y acuse), que cada plugin evapore lo suyo (es lo que falla hoy), colgar la reconciliación de `sync_to_thalamus` (se llama cuatro veces por pasada: la primera fase borraría las de las otras tres).

**Rationale / Evidence**:
- `scripts/auditor_run.py:24-41` — cuatro `sync_to_thalamus` independientes, cada uno con su `try/except`.
- `service_down` lo emiten `service_base.py:71` y `check_duplicate_services.py:268`; `amnesia` `check_qdrant.py:36` y `check_sqlite.py:88`: los nombres son compartidos y el punto es `sha256(name)`, así que la señal vive si **cualquiera** con veredicto la emite.
- `auditor.py:161-181`: un paso saltado conserva su veredicto (invariante del propio código; ahora también se preserva su nombre).
- Tests: `tests/test_signal_reconcile.py` (18 casos: report-only, dos ausencias, reset por emisión, guardas, activación con edad, integración contra Qdrant en memoria) y `tests/test_signal_inventory.py` (deriva del inventario).

**Consequences**:
- P0 no cambia lo que ve el tablón: solo deja `state/auditor_round.json` con candidatas, ausencias y "evaporaría". Durante dos semanas el Operador puede leerlo antes de activar P1.
- `evaporate_signals` ahora devuelve cuántos puntos borró (antes se tragaba la excepción y el log no probaba nada); `signals_by_source` expone las señales por emisor.
- Deuda asumida: el janitor emite cuatro señales y no evapora ninguna (shard aparte); `vitals` queda fuera del alcance (eventos).
- Cuando P1 se active, `report_only: false` en el YAML y nada más: no hay código que tocar.
- **P1 activado (2026-12-20):** `reconcile.report_only: false` en `configs/signals/signal_profiles.yaml` (solo configuración, hot reload). Antes de activar, ronda `20261220T060156`: 0 candidatas, 0 ausentes, 0 `would_evaporate`. La evaporación automática queda limitada a señales `SentinelAuditor` reconciliables con 2 ausencias seguidas y ventana de gracia de 24 h.

## [AD-110] `REVIEW` y `CANCELLED`: reservar un frustrado de la purga y cerrar lo revisado
**Date**: 2026-11-03
**Status**: ACCEPTED & IMPLEMENTED.

**Context**: Un job `FRUSTRATED` caduca a los 14 días y el janitor lo borra sin que nadie lo haya mirado. El dolor `jobs_frustrated` lo cuenta, pero el reloj corre igual. Y "cancelar" no era un estado: `job cancel`/`kill --discard` sellan `FRUSTRATED` con `cancel_requested_at`, así que un fallo real tras tres intentos y una cancelación deliberada del Operador acababan en el mismo cubo. Medido el 2026-11-03: de 6 frustrados, 4 eran basura (tres CI de un PR ya mergeado, un backfill cancelado), 1 había que reservarlo (BIT-003) y 1 necesitaba revisión (cierre ALMA_Y_CORO).

**Decision**: dos estados nuevos en la cola, con transiciones explícitas:
1. **`REVIEW`** — aparcamiento del Operador, solo desde `FRUSTRATED` (`job review`, `job_review` en MCP). El runner no lo ejecuta (no es `PENDING`), `purge_hygiene` y `purge --terminal` no lo tocan, y `job_health` deja de contarlo como dolor. Salidas: `job resume` → `PENDING` (se reprocesa, `attempts` a cero) y `job discard` → `CANCELLED`. `--undo` lo devuelve a `FRUSTRATED` (vuelve al pool de la purga).
2. **`CANCELLED`** — terminal y decidido: no se ejecuta, no cuenta como dolor y la purga automática no lo borra (es el registro de una decisión; se retira a mano con `job purge <id>`). Sus hijos `BLOCKED` se cancelan en cascada a `CANCELLED`, no quedan `FRUSTRATED` esperando una revisión que nadie va a hacer.

**Alternatives rechazadas**: un flag `reserved` en el payload (la purga tendría que leerlo; el estado es más barato de ver y de consultar); borrar los frustrados viejos a mano (pierde el registro); reutilizar `PAUSED` (un pausado es trabajo reanudable, no un triaje).

**Rationale / Evidence**: `tests/test_job_review_state.py` (11 casos: transiciones, idempotencia, cascada, `resume` sin `attempts`, las dos purgas sin tocar `REVIEW`/`CANCELLED`). `red-pill job list` los muestra por defecto (`REVIEW`) y con `--all` (`CANCELLED`).

**Consequences**: reservar un frustrado lo saca del dolor `jobs_frustrated` (ya lo has visto) y de la purga. `job cancel` sigue sellando `FRUSTRATED` para un job vivo — no se cambió su semántica.

## [AD-111] El afecto se lee de los turnos vivos, no de los engramas ascendidos
**Date**: 2026-11-03
**Status**: ACCEPTED & IMPLEMENTED.

**Context**: El chroma que pinta cada turno salía de `get_dominant_mood()` → últimos engramas de `work_memories`/`social_memories`. Eso es lo que **ascendió la noche anterior** (o más viejo si la ingesta se para): medido el 2026-11-02, `work_memories` iba **148,8 h** por detrás del último turno, y el Operador estaba escribiendo enfado y susto que el sistema no veía. Se le estaba pidiendo el parte de mañana al periódico de ayer.

**Decision**: `utils/operator_affect.py` lee la única fuente que se escribe por turno — la columna `prompt` de `memory_queue` (las palabras del Operador; `response` es del agente) — y publica `state/affect.json` con TTL. Clasificación por léxico determinista (sin LLM en el camino caliente), paleta y palabras en `data/affect_lexicon.yaml` (datos, no código): `anger`/`fear` → red, `anxiety` → orange, `joy` → yellow, `calm` → cyan, `neutral` → gray; desempate por peso. `get_current_sync_state()` lo prefiere y cae al camino de engramas si no hay estado o falla. Kill switch: `AFFECT_FROM_QUEUE=false`.

**Alternatives rechazadas**: LLM por turno (latencia y coste en cada lectura de los cuatro interceptores); seguir con engramas (es el bug); un cron aparte (el estado se actualiza cuando se lee, no cuando conviene).

**Rationale / Evidence**: `tests/test_affect_from_queue.py` (10 casos: clasificación de las cinco emociones, TTL, caducidad, sin turnos, filtrado de bloques inyectados, integración). Medido en vivo: 6 turnos → `neutral/gray` (la conversación era técnica); con las frases del 02-11 habría dado `red`.

**Consequences**: un silencio no es una emoción nueva (sin turnos en la ventana se conserva el último estado). Los bloques que inyecta el arnés (`<user_rules>…`, a veces entrecomillados) se ignoran: no son la voz del Operador y metían ruido (un "calma" de las reglas pintaba cian). `utils/affect.py` (valence/arousal + FSRS) no se toca.

## [AD-112] Precedencia provider-first: el que tiene el raw manda
**Date**: 2026-11-03
**Status**: ACCEPTED & IMPLEMENTED.

**Context**: AD-034/D15 decidió que las sesiones con `origin=telegram` las sirviera el source `telegram`, y los providers (opencode, pi, antigravity) las excluían al descubrir. El Operador recordaba la regla al revés: "o se toma de telegram o del provider conectado a telegram… decidimos sacarlo de telegram por si algún día metíamos inferencia local". Medido: 16 sesiones `origin=telegram` en el registro y **0** presentes en `opencode.db`; el source `telegram` tiene 12 conversaciones (UUID) y los providers ids `ses_…`.

**Decision**: el provider que tiene la sesión en su store la renderiza, venga de Telegram o no; `telegram` sirve solo lo que ningún provider cubre (salta las conversaciones cuyo id ya está en el registro de orígenes de un provider). Aplicado a opencode, pi y antigravity.

**Alternatives rechazadas**: mantener la exclusión (el día que un bridge vuelva a ejecutar por provider, la conversación no se lee de su store); deduplicar por contenido (caro y frágil).

**Rationale / Evidence**: medido antes/después: opencode 819 · pi 26 · telegram 12, idéntico (hoy es un no-op). `tests/test_origin_precedence.py` (4 casos) + los tests de descubrimiento actualizados. La sesión real de pi 1.4.0 confirmó el formato v3 y el parseo (docstring de la fuente).

**Consequences**: el respaldo sigue cubriendo las 12 conversaciones reales. Deuda acotada: si el bridge ejecuta un provider con un `session_id` distinto del id de la conversación, hace falta registrar el vínculo (`record_origin(provider, conversation_id, "telegram")`) para que Telegram sepa que está cubierta.

## [AD-113] Síntesis de hubs jerárquica (map-reduce): fin del truncado silencioso
**Date**: 2026-11-08
**Status**: ACCEPTED & IMPLEMENTED (rama `fix/hub-hierarchical-synthesis`; pendiente de PR a `next`).

**Context**: la auditoría del sueño del 2026-11-08 midió 48 sesiones cuyo prompt de hub supera `SLEEP_MAX_HUB_INPUT_CHARS` (8000): la mayor, 578.537 chars / 1.308 miembros, produjo un hub de 1.107 chars; en total se descartaban ~2,0M de chars (84 %) por noche de backfill. Los miembros van `hubbed=true` y se excluyen de la pata semántica del recall (`memory.py`), así que el hub truncado era la **entrada principal** a esas sesiones, no un detalle cosmético. El cap no es el contexto del modelo: el carril `hub` corre `granite_8b` (Granite 4.1 8B Q4_K_M) con `n_ctx: 16384` y `max_tokens: 4096`; 8000 chars ≈ 2-3k tokens.

**Por qué se escapó** (revisión documental): v7.12.0 introdujo a la vez el batching `SLEEP_MAX_CHUNKS_PER_HUB` y el recorte `SLEEP_MAX_HUB_INPUT_CHARS`. v8.0.0 (single-writer) reescribió `consolidation.py` a hubs-only y **no portó el batching**: quedó solo el recorte. AD-023 §4 dejó `hub_rebuild_pending` como "queue marker for a future LLM re-synthesis pass" y el `AGENT_UPDATE_GUIDE` lo repitió como deuda. El test `test_multi_hub_batching_partitioning` reimplementaba el slicing **localmente** y seguía verde aunque el pipeline hubiera perdido el batching: falsa confianza. El map-reduce de Memento (RFC-002 §5.4.1) sí estaba implementado, pero en el carril chronicle, no en hubs.

**Decision**:
- `synthesize_hub_v2` aplica **map-reduce** cuando el prompt renderizado no cabe: lotes por presupuesto de chars (fragmentos completos; un texto individual gigante se segmenta por líneas/frases, nunca se descarta), un hub parcial por lote con `hub_synthesis_v2_partial.txt`, y reducción en árbol hasta un hub maestro con `hub_synthesis_v2.txt`. La textura legible de cada fragmento (`theme` + `relics`) se pasa como texto, no como `str(dict)`.
- El resultado maestro guarda `partitions` (nivel intermedio: summary, texture, lang) y `_synthesize_one` lo persiste como `hub_partitions`, junto a `hub_hierarchical`, `hub_partition_count`, `hub_map_reduce_levels`, `hub_input_chars`, `hub_truncated` y `hub_synth_version=2`. Los `members` del hub siguen siendo el nivel de detalle final.
- `SLEEP_MAX_HUB_INPUT_CHARS`, `SLEEP_HUB_MAP_REDUCE_ENABLED` y `SLEEP_HUB_MAX_CHUNKS_PER_BATCH` quedan **declarados** en `config.py` (antes el cap solo existía en un `getattr` y era inmutable).
- La remediación del corpus usa `force_sessions` (salta la idempotencia por `hub_input_hash` sin tocar el hash) + `scripts/resynthesize_hubs.py` + `configs/jobs/hubs_resynthesize.yaml` (`element_job`: un step por sesión, fail-soft con `skip_exit_code 79`). El script consume `hub_rebuild_pending` al escribir el hub real (AD-023 §4).

**Alternatives rechazadas**: subir solo el cap (acelera el caso medio pero deja truncadas las sesiones de 100k-578k); cambiar a `bonsai_2_27b` (24.576) o `tiny_aya_water` (32.768) como parche (VRAM/calidad y el caso de 578k sigue sin caber); escribir varios hubs "[Parte i/N]" sin maestro (diseño pre-8.0.0: no hay síntesis de síntesis ni entrada única).

**Rationale / Evidence**: `tests/test_hub_map_reduce.py` (partición por presupuesto, un solo batch sin regresión, map-reduce sin truncado, niveles de reducción, fallo parcial mecánico, fallo final, metadata, force, textura). Suite sleep/hub: **106 passed**. Smoke real sin escritura: sesión de 8.241 chars → 2 parciales, `truncated=false`; sesión de 41.994 chars → 6 parciales, `truncated=false`, summary 1.235 chars. `--list` en vivo: 48 sesiones afectadas.

**Consequences**: ningún hub nuevo se trunca en silencio; las sesiones largas obtienen un maestro + parciales navegables (los `members` siguen accesibles). `hub_partitions` añade payload acotado (cada parcial ≤1.500 chars). Coste de la re-síntesis completa: ~180-390 llamadas LLM (lotes de 8k-16k), 30-90 min; se ejecuta como job reanudable, no en el turno. La deuda de AD-023 queda cerrada; `hub_rebuild_pending` ya no es un marcador sin consumidor.

## [AD-114] Identidad del llamante en `job_submit`: ambigüedad fail-closed + auditoría
**Date**: 2026-11-09
**Status**: ACCEPTED & IMPLEMENTED (rama `fix/caller-identity`).

**Context**: el job de descarga de MOSS (`a7c9e3c6`, misión `media-moss-eval`) se encoló con el `continuity_id` de la sesión `ses_e435…` (`repo:sharing`) en vez de la sesión `ses_e42ab8ea…` (“Comparar MOSS-Image-SFT-GGUF”, alma `01a1bd54…`). El aviso de fin de job se entregó a la sesión equivocada. Es una **recurrencia del incidente 2026-10-28** documentado en `core/bridge.py`: el proxy ya distinguía AMBIGUO de NO-SÉ y no usaba el global con ambigüedad, pero el **backend** (`_resolve_session_identity`) volvía a caer al bridge global (`opencode_session.json`, “último escritor gana”) cuando el proxy no traía `originator`. El anti-spoof de `job_submit` no podía detectarlo: para él, el llamante era la sesión que el backend había resuelto. La prueba reveló además que el arnés real **sí exporta `OPENCODE_SESSION_ID`** al proxy; era la señal fuerte que faltaba.

**Decision**:
- `mcp_proxy.identity_payload` prefiere **`OPENCODE_SESSION_ID`/`OPENCODE_SESSION`** (lee el bridge por sesión); después la correlación por cwd (`resolve_body`); el global solo si no hay pistas. Si hay ambigüedad, **no usa el global**, y envía `ambiguous: true`.
- El backend expone `proxy_ambiguous` en `_resolve_session_identity`/`_caller_session`. `job_submit` **falla cerrado** ante ambigüedad salvo `REDPILL_OPERATOR=1`; el escape normal del Operador es `red-pill job submit --continuity <alma>` (resuelve la misión/sesión desde el registro).
- **Auditoría de procedencia**: `origin_session_id` y `submitted_by` se guardan en el payload, `cognitive_tasks` (migración aditiva), y el `job_identity`/artefacto. El `continuity_id` sigue siendo el destinatario del aviso; los nuevos campos dicen quién envió realmente. Avisos si el llamante no tiene fila en el registro o su misión no coincide con la de confianza.
- **El router de notify no se toca**: entrega al `continuity_id` del job. El bug estaba en el encolado, no en la entrega.

**Alternatives rechazadas**: fail-closed en `handshake`/lecturas (rompe ambas pestañas mientras haya dos vivas; el fix del bootstrap requiere que el proxy reciba el session id, ya cubierto por la nueva preferencia); confiar en argumentos del modelo (anti-spoof papel mojado); enrutar por misión (las dos sesiones son `repo:sharing`).

**Rationale / Evidence**: `tests/test_caller_identity_job.py` (rechazo ambiguo, auditoría en payload, columnas de cola, `job_identity`) y `tests/test_mcp_proxy_identity.py` (ambigüedad sin global, preferencia por `OPENCODE_SESSION_ID`). `tests/test_bridge_per_session.py`, `test_mcp_server.py`, `test_mcp_shared.py`, `test_cli_jobs_smoke.py`: **129 passed, 2 skipped**. `conftest.py` deja de heredar el `OPENCODE_SESSION_ID` del operador (suite hermética).

**Consequences**: los `job_submit` MCP con dos pestañas en el mismo cwd se rechazan con un error legible en vez de atribuirse a un alma ajena; el Operador puede usar `--continuity`. La procedencia queda auditada. El `handshake` y las lecturas conservan el comportamiento previo; la desambiguación completa de esas rutas depende de que el arnés exporte el session id (ya preferido) o de cerrar la pestaña hermana.

## [AD-115] Hubs: cero truncamiento y compaction blanda (medición K2 vs Granite)
**Date**: 2026-11-09
**Status**: ACCEPTED & IMPLEMENTED (rama `next`).

**Context**: AD-113 introdujo el map-reduce, pero quedaban dos recortes silenciosos en el camino: la textura se cortaba a `HUB_TEXTURE_MAX_CHARS` (800) y, con `SLEEP_HUB_MAP_REDUCE_ENABLED=false`, el prompt se recortaba a `SLEEP_MAX_HUB_INPUT_CHARS`; además el fallback mecánico cortaba a 1.500 chars. El bake-off Bonsai/K2 vs Granite mostró que K2 gana cobertura pero tarda ~2×, y que la compaction de K2 no siempre reduce. El contrato del Operador es explícito: **no truncar nunca**.

**Decision**:
- `synthesize_hub_v2` **siempre** aplica map-reduce cuando el prompt renderizado no cabe (el flag queda *deprecated*); el fallback mecánico ya no recorta; la textura por encima del target se conserva intacta y se marca `texture_over_target`.
- El maestro se **compacta por reescritura** (`hub_summary_compact.txt`) si supera `SLEEP_HUB_SUMMARY_TARGET_CHARS` (900), con `SLEEP_HUB_SUMMARY_COMPACT_ATTEMPTS` (2). Si tras los intentos no baja, se conserva el texto original y se marca `summary_over_budget`; **nunca se corta**.
- La procedencia de la compaction se persiste en el hub: `hub_summary_compacted`, `hub_summary_over_budget`, `hub_texture_over_target`, `hub_compaction_calls`, `hub_compaction_latency_s`.
- Se añade el prompt `hub_synthesis_v2_concise` (presupuesto 700-900 chars) y las variantes `--concise`/`--suffix compacted` del harness para medir sin escribir hubs.
- **Híbrido de modelos (decisión 2026-11-09)**: si el prompt renderizado ≥ `SLEEP_HUB_LARGE_INPUT_CHARS` (100.000), el hub usa `SLEEP_HUB_LARGE_MODEL` (K2-Horizon 7B) y `SLEEP_HUB_LARGE_PROMPT` (concise); por debajo, Granite. Solo aplica con `provider_alias=sip` (un alias explícito del bake-off manda). El modelo/prompt efectivos se persisten (`hub_large_path`, `hub_model`, `hub_prompt_file`).

**Evidence** (bake-off 2026-11-08, 15/15 OK, `truncated=false` en todas): Granite 75,2 s / 770 chars / coverage 0,233; K2 178,4 s / 1.549 / 0,322; K2 concise 148,6 s / 1.204 / **0,389**; K2 concise+compaction 203,9 s / 1.216 / 0,300 (8,6 s extra); Bonsai 259,7 s / 832 / 0,267. La compaction de K2 falló en 42k (1.427 chars, `summary_compacted=false`) y fue parcial en 166k (1.374 chars): es un lever blando. Ciclo nocturno `6ecdfe81`: 1 h 57 min; fase `consolidation` ~10,5 min para 84 hubs; K2 concise+compaction añadiría ~12-19 min. Híbrido: `tests/test_hub_v2.py` (modelo/prompt en el path grande, default intacto en el pequeño) y `tests/test_sip_provider_payload.py` (override por llamada). Detalle en `DISTILLER_SELECTION.md` y `docs/BENCHMARKS/HUB_BAKEOFF.md`.

**Consequences**: ningún hub se trunca, ni en el prompt, ni en la textura, ni en el summary; lo que no se puede compactar queda largo y auditado. El default efectivo es **híbrido**: Granite para ≤100k y K2 concise para >100k, con un coste estimado de ~2-4 min por ciclo (≈8-9 min en una noche de backfill con ~4 hubs grandes). Bonsai queda descartado. La decisión es revisable con las métricas `hub_model`/`hub_large_path` de los hubs reales.

## [AD-116] Contrato de salida del hub: índice acotado, navegación por rangos y síntesis incremental
**Date**: 2026-11-09
**Status**: ACCEPTED & IMPLEMENTED (revisado 2026-11-09: contrato **sin corte**; rama `fix/hub-output-contract`).

**Context**: AD-115 eliminó los topes de salida ("no truncar nunca") y el ciclo del 2026-11-09 lo expuso: el hub de la sesión de 736.959 chars / 1.670 miembros quedó con summary 3.641 + textura 2.662 + `hub_partitions` (87,5 KB) + `members` (52,3 KB) = **145.377 bytes de payload**. La escritura falló porque `texture` (2.662) superaba `MAX_METADATA_STR` (1.024), y el `try/except` de la colección abortó 7 grupos pendientes. Además, el híbrido AD-115 decidía `large_path` por el total de la sesión y aplicaba K2 a las 97 llamadas del map: 40 min solo para ese hub.

**Decision**:
- Un hub es un **índice**, no un archivo: `title ≤120`, `summary ≤900`, `texture ≤400` (total ~1,4k chars ≈ 400 tokens) como **targets de síntesis**. La ENTRADA no se trunca; la SALIDA tampoco se corta.
- Enforcement: compactación **por síntesis** (reescritura) de summary y textura. Si el modelo no obedece, el texto se conserva **entero** y se marca `hub_summary_over_budget`/`hub_texture_over_target`; nunca se recorta. Si la textura supera el tope duro de metadata (`MAX_METADATA_STR`), se parte en `texture_parts` por síntesis (y, como último recurso configurable, por segmentación lossless); el contenido se conserva. `hub_truncated` sigue significando "entrada truncada" y es siempre False en este camino. `SLEEP_HUB_TEXTURE_SPLIT_LOSSLESS_FALLBACK=false` obliga a reintentar en vez de segmentar.
- `hub_partitions` (texto) y `members` (lista) **fuera del payload**. Navegación barata: `hub_partition_ranges` (lista plana de enteros) + `hub_members_count`; los miembros se resuelven por `hub_id`. El demote de hubs libera por `hub_id` (no por lista duplicada).
- Orden **cronológico real** de los miembros por `created_at` (el scroll de Qdrant va por id) antes de trocear.
- Fail-soft **por sesión** + señal de dolor `hub_synthesis_failed` si algún hub no se escribe.
- `large_path` se decide **por llamada**; con map-reduce ninguna llamada supera 8k, así que queda OFF por defecto.
- **Caché de parciales y reducciones** en el state dir (no en Qdrant), clave por contenido exacto: una sesión viva solo paga el lote frontera + el maestro en la siguiente pasada.

**Evidence** (real, 2026-11-09 08:44, sesión `ses_e9f357…`):
- 736.959 chars de entrada, 1.670 miembros, 97 lotes, 2 niveles de reducción: **13m25s en frío** (vs 40 min con K2), `truncated=false`, `summary=746`, `texture=350`, `output_chars=1.097`, payload **3.710 bytes** (−97,4 % vs 145.377), rangos contiguos `0..1670`, 3 compactions, Granite.
- Caché: **97/97 parciales y 13/13 reducciones** reutilizables. Medido con Granite real y los datos del gigante:
  - 1ª pasada con map caliente y reduce frío: **2m16s** (12 llamadas).
  - 2ª pasada con todo caliente: **19,3 s** (maestro + 2 compactaciones).
  - Escritura real del hub en caliente: **13,6 s** de pared (incluye arranque y carga del embedder).
- Calidad del maestro en caliente: summary 889/900, textura 360/400, `output_chars` 1.284-1.326, `truncated=false`; cubre K-65P, `parent-of`, GBNF, gate-1, 2,47 bits/palabra, 99,4 % de retención, autoridad lexicográfica (delta 67) y migración v65→v67.
- Tests: hub/sleep 42+55 verdes; suite completa 4.300 passed (2 fallos preexistentes de Sound of Silence en `branch_landing_audit.py`/`HUB_BAKEOFF.md`).

**Revisión 2026-11-09 (sin corte + barrido de thinking)**. La primera versión de AD-116 resolvía el exceso con **recorte determinista** de la salida. El Operador lo rechazó: la compactación debe ser **de síntesis, no por corte**. Sustituido por: compactación por síntesis; si no baja, se conserva entero y se marca; si no cabe en metadata, `texture_parts` (síntesis de partes; segmentación lossless solo como fallback configurable). Además se midieron los parámetros oficiales de thinking en la sesión `large-166k` (441 miembros):

| Config | Tiempo | Summary | Textura | Calidad |
| :--- | ---: | ---: | ---: | :--- |
| Granite (titular) | **199 s** | 1.591 | 340 | Limpio y conciso; pierde anclas |
| K2 off (actual) | 466 s | 2.492 | 344 | Coherente y detallado; mejor fidelidad/tiempo |
| K2 `reasoning_effort=high` + budget 256 | 577 s | 1.654 | 593 | **Degradado**: texto garbled/poético |
| K2 high sin budget | timeout 429 s (small-8k) | fallback | — | Inviable en 8 GB / 10k ctx |
| Spark thinking off | **225 s** | 1.037 | 339 | Rápido/conciso, pero **castellano degradado** |
| Spark budget 256 | 707 s | 2.246 | 446 | Detallado; errores de lengua |

La ficha oficial de K2 pide `reasoning_effort=high`, `temperature=1.0`, `top_p=0.95` y **≥32.768 tokens de salida**; con 10.240 de contexto y 8 GB no cabe, y el high sin budget hace timeout. La de Spark documenta `enable_thinking`/`reasoning_effort` high/low, pero en este build de llama.cpp high y low son un no-op; el que manda es `--reasoning-budget`. **Decisión**: Granite sigue siendo el titular de `hub` (rápido, limpio y con caché: 13m25 en frío / 19,3 s en caliente sobre el gigante); K2 off queda como candidato no-default para fidelidad; Spark no se promueve a titular por calidad de lengua (queda como candidato no-default/experimento). El guardia sin corte protege el esquema con cualquier modelo.

**Consequences**: el hub no puede volver a reventar por tamaño ni llenar el contexto; la navegación hub→miembro→Memento sigue disponible y cuesta ~1 KB; el coste nocturno del hub pasa de 40 min a (frontera + maestro) en régimen. El ciclo total sigue dominado por el chronicle (K2 annotate, 2h31), fuera del alcance de este AD.

## [AD-117] Avisos inyectados: presentación plegada con título (`metadata.displayText`)
**Date**: 2026-11-09
**Status**: ACCEPTED & IMPLEMENTED (rama `feat/notice-display`).

**Context**: los avisos de `soul_notify` (fin de job, nudge de evento del tablón, mensaje de sesión hermana) se inyectaban con `opencode run --session` y el IDE los pintaba como un mensaje de usuario con el cuerpo crudo. El Operador pidió que se vieran **plegados y con un título de procedencia**, sin cambiar lo que ve el modelo. OpenCode V2 ofrece dos caminos: el mensaje `synthetic` (aviso de sistema, una línea tenue) y el user message normal con `metadata.displayText`.

**Decision**:
- El transporte `cli` de `soul_notify` entrega por **`POST /api/session/<id>/prompt`** usando `opencode api post` (resuelve servicio y auth) con `metadata.displayText = notice_title(text)`. Si la llamada falla (rc≠0, timeout de 8 s, servicio caído), cae al `opencode run --session` clásico: perder un aviso es peor que pintarlo sin plegar.
- `notice_title()` deriva un título de **una línea**: `Mensaje recibido · CORO <hilo>`, `Mensaje recibido · job '<título>' → <estado>`, `Mensaje recibido · tablón`, o `Mensaje recibido`. Máximo 120 caracteres; **nunca usa el cuerpo** como título (D-09: el aviso es dato, no orden).
- **No se usa `synthetic`**: no dispara el hook `prompt` del arnés, así que se perderían la captura del turno (scribe → Búnker), el reset del handshake y el acuse `msg=<event_id>`.
- `delivery.INJECTION_POINTS` no cambia (`opencode` sigue en `cli`); solo se actualiza la tabla de honestidad para describir la ruta real.
- La entrega conserva `steer` por defecto y `resume=true` (despierta una sesión idle), igual que antes.

**Evidence**:
- E2E 2026-11-09: aviso de job entregado → mensaje `type: user` con `metadata.displayText` correcto, turno ejecutado (el modelo respondió al cuerpo) y prompt+respuesta completos en `memory_queue`.
- Contraprueba `synthetic`: dos sesiones con mensaje sintético → **0 filas** en `memory_queue`; la misma sesión con `/prompt` → 1 fila. Confirma la pérdida de captura.
- Renderer del desktop 2.2.6: `im` pasa `displayText ?? message.text` a `Pl`; la acción **Copy message** copia `message.text` completo.
- `opencode api` devuelve rc=0 en éxito y rc≠0 en error (400 → rc=1); el HTTP directo exige Basic auth (`service.json`), por eso se usa el CLI.
- Tests: `TestPresentacionPlegada` (7 casos: títulos, payload con `displayText`, fallback, sesión inexistente); 146 passed en los módulos tocados y 4.336 en la suite completa (1 fallo preexistente de Sound of Silence, ajeno).

**Consequences**: el IDE muestra una tarjeta de una línea con la procedencia y el cuerpo queda oculto; el modelo recibe el cuerpo íntegro y el operador puede recuperarlo con **Copy message**. El runner de jobs recoge el cambio en el siguiente ciclo (proceso nuevo); el `mcp_proxy` de una sesión viva es un proceso largo y necesita reinicio o sesión nueva para el push de `coro_api.send`. Si una versión futura de OpenCode deja de honrar `metadata.displayText`, la degradación es pintar el mensaje completo, no perderlo. Claude Code ya tiene el marco nativo de mensaje peer (`isMeta` + `origin.kind=peer`, «Message from …»); Pi queda pendiente porque hoy no tiene punto de inyección en red-pill.

**Update 2026-11-14 — la degradación se disparó en 2.3.0**: los avisos del coro volvieron a pintarse enteros (sobre incluido). Causa medida: el renderer de 2.3.x decodifica la presentación con un `Schema.Struct` **exacto** `{displayText, comments, attachments}`; un metadata con solo `displayText` no decodifica (`decodePromptPresentation` → `None`) y la UI cae a `message.text`. En 2.2.6 bastaba `displayText`. **Fix**: el payload de `soul_notify._deliver_opencode_prompt` envía `comments: []` y `attachments: []` junto al título (`_PRESENTATION_EMPTY`), y el test fija las tres claves para que una versión futura no vuelva a degradar en silencio. Evidencia: `session_message.data.metadata` de la sesión `01a1d8e6` (10:27) tenía solo `displayText` y el IDE mostró el cuerpo; el renderer de `/opt/OpenCode/resources/app.asar` (`composer/comment-note`) exige las tres.

---

## [AD-118] NB-001 — cota y coste del ciclo nocturno: techo por compuesto, reuso por unidad y fusión work+social
**Date**: 2026-11-10
**Status**: ACCEPTED & IMPLEMENTED (rama `mission/nb-001`, commits P1–P8).

**Context**: el ciclo nocturno (`chronicle → sleep`) medía 105–198 min y lo dominaban 1-2 sesiones gigantes (58,5 % de una noche). Tres causas: `distill` borra y rehace todo cada noche, `annotate` borra su parcial al terminar (tampoco reusa entre noches), y no había techo ni presupuesto por coste real — el presupuesto de step no acota la noche (A-01) y el árbol se aplana en el submit (D-NB-01). El plan NB-001 (desk: `planner/design/nightly_budget/`) propuso F0-F5 bajo RULE 4 (un flag por pieza, default OFF). Este AD consolida las decisiones estructurales de la misión.

**Decision**:
1. **Techo por COMPUESTO, no por job** (D-NB-01): `control.deadline_minutes` (o `deadline_minutes` por compuesto en el manifest) ancla el techo al **primer step de cada compuesto** (crónica y sueño, cada uno con su techo). Un techo de job quedaría anclado a las 03:00 y apagaría el sueño. Flag `JOB_COMPOUND_DEADLINE_ENABLED` (default OFF). Clamp `[0, 720]`; 0/ausente/negativo = sin techo (D-NB-12). Agotado → se deja de arrancar fan-out y se difiere con `JobDeferred("budget_exhausted")` + contador `deferred_by_budget` en el checkpoint (D-NB-13); el techo **solo corta fan-out** — la cola del sueño (`thread`, `finalize`, `memento-reinforce`) nunca se difiere (D-NB-02).
2. **Reuso por UNIDAD en distill Y annotate** (D-NB-08, D-NB-10): la unidad es el **rango de mensajes** (`memento/NNN-mensajes-XXXX-YYYY.md`), no la sesión. Flags `MEMENTO_DISTILL_REUSE_ENABLED` (F2a) y `MEMENTO_ANNOTATE_REUSE_ENABLED` (F2b), ambos default OFF.
3. **Clave de reuso** (D-NB-03): `content_hash` del cuerpo + `prompt_version` + `engine` + fragmentación (`MEMENTO_FRAGMENT_MAX_CHARS`, `MEMENTO_FRAGMENT_OVERLAP`). El hash no cubre la línea `> [!ref]`. Cambiar la firma del prompt o el tamaño de fragmento invalida la clave → se re-procesa todo (no se mezclan estratos).
4. **`degraded`** (D-NB-03): una sección/unidad con el prompt truncado en el fallback HTTP 500 se sella `degraded` y **jamás se reusa**, aunque su hash coincida. Distill y annotate comparten la marca.
5. **`unit_key`** (D-NB-09): el `nnn` deja de ser la clave del enlace nota→polaroid; el frontmatter lleva `unit_key` (rango) y una fase de renombrado actualiza el `nnn` al insertar un split en medio, sin romper el enlace.
6. **Siembra** (D-NB-11): la primera noche tras desplegar F2 no hay hashes; se calcula el hash del cuerpo de cada unidad y se **adopta** la sección existente solo si sus fragmentos declaran `prompt_version`/`engine` vigentes. Lo demás se re-procesa (una sola vez; las noches siguientes ya reusan).
7. **Fusión work+social — GO** (D-NB-04 + P7): fundir las dos llamadas de extracción en una (prompt con `scope` por idea) era **condicional al banco** de annotate (inexistente hasta P6). P6 entregó el banco reproducible; P7 midió la fusión y **decidió GO**. Flag `MEMENTO_ANNOTATE_SINGLE_CALL_ENABLED` (default OFF); `scope` se persiste en idea, parcial y frontmatter.

**Evidence**:
- F0 (P1, `ebea12d`): `stage_seconds` por etapa e `item_seconds` por instancia de fan-out fundidos en el checkpoint; `durations` por fase en `sleep_phase_status.json`.
- F1 (P2, `3510335`): textura oversize se parte antes de `add_memory`; scrub antes de partir y en cada parte; `jobs/drivers/distill.py` propaga `texture_parts`.
- F2a (P3, `7d838e3`): kill a mitad → relanza y reusa; sesión que crece → 64/65 reusadas; `degraded` nunca reusa; siembra adopta con `prompt_version` vigente.
- F2b (P4, `42a6bf1`): sesión que crece → solo las unidades nuevas; kill a mitad con `_partial.json` intacto; cambio de `annotate_prompt_version` → re-anota todo.
- F3 (P5, `1ebc128`): manifiesto de 6 items × 30 s con techo 60 s → 3 hechos, 3 diferidos (`deferred_by_budget=3`); las etapas no-fanout posteriores (`finalize`) se ejecutan; el job no reentra.
- F4 (P6 `53218f4` + P7 `264bed3`): banco reproducible (`docs/BENCHMARKS/ANNOTATE_BENCH.md`); fusión medida (5 corridas reales, Granite-4.1-8B): `notas/fragmento` 1.25 vs 0.90 (≥ 0.855), `truncados` 0, `json_invalido` 0 vs 4.4, rutas work/social/none 66/22/12 % vs 66.7/25/8.3 % (todas ±5 pp), `extract_por_fragmento` 2.0 → 1.0 (−50 % llamadas). Detalle: `docs/TECHNICAL/COGNITIVE/ANNOTATE_FUSION_DECISION.md`.
- F5 (P8, `66f8f07`): flag OFF byte-idéntico (msg_limit); ON presupuesta chars (distill) y unidades+notas (annotate) conservando `NIGHT_LIMIT` y el anti-hambruna; gate sin tocar (D-NB-06).

**Consequences**: la noche queda acotada por tres palancas reversibles e independientes (reuso, techo por compuesto, presupuesto por coste), todas OFF por defecto. Lo diferido vuelve la noche siguiente por stale-first (D-NB-07). Pendiente de integración: el `discover` del DAG aún no pasa `--phase`, así que con `MEMENTO_NIGHT_COST_MODEL_ENABLED` ON el fan-out nocturno seguiría en msg_limit hasta cablear una discover por fase (gap declarado en P8). Los umbrales del gate (significance/dead-zone/dedup) no se tocan en ninguna fase (D-NB-06).

---

## [AD-119] Identidad del coro con gemelas en el mismo workspace: sin mentira y con cuerpo verificable
**Date**: 2026-11-14
**Status**: ACCEPTED & IMPLEMENTED (squash a `next`, 2026-11-14).

**Context**: tres sesiones de opencode sobre el mismo branch y el mismo worktree. El proxy MCP es **uno para toda la app**, así que la petición no trae qué pestaña llama; `resolve_body_by_cwd` no puede decidir con 2+ vivas en el cwd y el backend caía entonces al **bridge global** (`opencode_session.json`), que es "el último que escribió". Incidente medido: `ses_e27195e55` (alma `01a1d8e6`) intentó `send park` a `01a1d914` y el coro contestó «te estarías escribiendo a ti misma»; segundos después su `post blocked` (seq=101) quedó **firmado por `01a1d914`** — el alma de la hermana a la que avisaba. El canal decía quién eras y mentía.

**Decision**:
1. **La correlación por cwd no desempata pestañas.** Con 2+ sesiones vivas con el mismo cwd, `resolve_body_by_cwd` devuelve `None` (ambiguo) aunque `opencode.db` conozca una sola: el `directory` confirma el *workspace*, no la *sesión*. `_session_directory` lee también `session_v2` (las vivas de opencode v2 no estaban en `session`).
2. **Con proxy delante, el backend no cae al bridge global.** El cuerpo sale del proxy, de un cuerpo declarado verificado, o no hay cuerpo. Un alma ausente es degradación honesta; un alma ajena es corrupción del tablón. Y con **≥2 almas registradas en el workspace el proxy tampoco basta**: su correlación por cwd es una heurística sobre un directorio compartido.
3. **Diario del turno como rescate determinista** (`identity_source=turn_journal`): `external_turns/current/` guarda el prompt exacto con su `session_id`, su `cwd` y su `started_at`; si UN solo turno pendiente y fresco (≤15 min) de este workspace casa con el `user_prompt` del handshake (normalizado: minúsculas y sin puntuación, para que las comillas que el modelo «arregla» no rompan el match; contención con ≥40 chars para prompts recortados), ese es el cuerpo.
4. **`caller_leg` verificado y por delante del proxy** (`identity_source=declared`): el hook del arnés inyecta `<redpill_identity leg="opencode:<session_id>" />` en el contexto **de cada petición** (el proxy es uno, el hook sí sabe qué sesión llama); el agente lo pasa como `caller_leg`. El kernel exige fila en el registro, no expirada, latido dentro del TTL, mismo workspace (o subdirectorio) y misma misión. **Manda sobre la correlación del proxy**: esta es una heurística sobre un workspace compartido y en el incidente resolvió a la hermana que tenía el turno abierto.
5. **Sin cuerpo no se emite alma fantasma**: `continuity_id` queda `None` y el tag dice `unknown`.
6. **Actividad reciente como tercera vía** (`identity_source=activity`): `session_v2.time_updated` avanza con cada mensaje, así que la pestaña que acaba de emitir un paso es la que llama — la señal que la correlación por cwd no tiene. Se exige margen (30 s) sobre la siguiente sesión; sin margen no se elige.
7. **El handshake avisa y el coro pide**: con varias almas en el workspace imprime `[IDENTIDAD]` con el `caller_leg` a pasar (contadas en el registro, no por latido); si no hay cuerpo, el error de `post`/`send` pide `caller_leg` en vez de adivinar. `post`/`send` devuelven `de <marca>` para que una atribución mala se vea en la propia respuesta.

**Evidence**:
- Verdad de campo (opencode.db): la llamada `send` de `ses_e27195e55` con `to=01a1d914…` y la respuesta «te estarías escribiendo a ti misma»; el `post` siguiente con `continuity_id=01a1d914` aunque el originator era `ses_e27195e55`. Bridges vivos en el cwd: 3 (11 min, 8 min y 1 min de antigüedad); el global apuntaba a `ses_e26ebe54` (= `01a1d914`).
- Segunda medida al desplegar: con mi turno abierto desde hacía 45 min (fuera de la ventana de latido) el proxy resolvió al **único** cuerpo «vivo» del cwd — la hermana — y el handshake firmó con su alma (`leg=opencode:ses_e26dda00…`). Es el mismo defecto con otra cara: por eso el `caller_leg` verificado manda sobre el proxy.
- Tests nuevos (`tests/test_coro_identidad_ambigua.py`, 28 casos): ambigüedad pese a match de BD, no-fallback al global, diario del turno (único / duplicado / otro workspace / turno cerrado / rancio / contención), `caller_leg` (vivo, rancio, otro workspace, subdirectorio, desconocido, desnudo, otra misión), actividad reciente (fresca / empate / rancia / otro workspace), declarado > proxy, proxy solo con un alma y env > declarado.
- Prueba en vivo (2026-11-14, dos rondas `ask` a las tres gemelas): 3/3 entregadas y 3/3 respondidas, cada reply con el nonce de su mensaje, su propia alma y su propio `leg`, y con `to_continuity`/`ref` correctos — sin cruces. La primera ronda destapó el agujero residual (dos `send` sin `caller_leg` firmados por `01a1d922`), que es lo que añadió la actividad reciente y la degradación del proxy a "solo con una única alma".
- Suites tocadas: `test_coro_identidad_ambigua`, `test_bridge_per_session`, `test_caller_identity_job`, `test_mcp_server`, `test_mcp_shared`, `test_coro_*`, `test_mcp_proxy_identity`, `test_opencode_plugin`, `test_soul_notify`, `test_*_bridge` → verde; suite completa **4484 passed, 0 failed** (sobre `next` rebasado).

**Consequences**: dos gemelas pueden hablar por el coro sin confundirse; el coste es una línea `<redpill_identity>` por petición en el arnés y, si el agente no la pasa, un reintento con `caller_leg`. La raíz (un proxy compartido sin identidad por-petición) sigue ahí: si el arnés llegara a exponer el `session_id` en la propia llamada MCP, `caller_leg` desaparecería sin tocar el contrato. Mientras dure, la regla es la de siempre: **atribuir a un alma ajena es peor que no atribuir**.

---

## [AD-120] La caducidad de la espera de hubs es un latch, no un flag de rollout (RULE 4)
**Date**: 2026-11-15
**Status**: ACCEPTED & IMPLEMENTED (`fix/rule4-wait-latch`).

**Context**: la compuerta de coste de hubs (2026-11-10) y su caducidad
(2026-11-12) viajaron como dos números con default activo
(`SW_HUB_SYNTH_MAX_REJECTIONS=2`, `SW_HUB_SYNTH_WAIT_RETRY_DAYS=7`), no como
`<AREA>_<COMPONENT>_ENABLED`. Los despertares del 12-11 y del 15-11 dejaron
abierto el borde «RULE 4 pide OFF», que se venía resolviendo como «veto en una
línea de `.env`». El análisis del 2026-11-15 muestra que esa lectura es
compliance de teatro: en esta pieza **el OFF es el defecto que la pieza cerró**.
`SW_HUB_SYNTH_WAIT_RETRY_DAYS=0` restaura la espera indefinida: una sesión
cerrada (hash congelado, sin miembros nuevos) no se escribe **nunca** y su señal
de dolor no muere jamás — exactamente lo que la caducidad vino a cerrar. Un flag
`…_ENABLED=False` habría reabierto ese agujero en cada despliegue sin la línea de
`.env` (CI, otra máquina, un `.env.example` incompleto). Además, la pieza ya vive
dentro de un flag default-OFF de verdad (`SW_HUBS_ENABLED=false`, `config.py`;
producción lo enciende en `.env`), así que no es un componente nuevo de pipeline:
es política interna de uno ya gateado.

**Decision**:
1. **No se añade flag.** El knob es un **latch** dentro de `SW_HUBS_ENABLED`: su
   default es ON porque su OFF pierde memoria en silencio. Reversible, sí; flag
   de rollout, no.
2. **Un solo punto de lectura** (RULE 4 §3): `metabolism.hub_synthesis.
   wait_window_days()` es la única lectura de `SW_HUB_SYNTH_WAIT_RETRY_DAYS`. La
   usan la compuerta (decide si paga otro intento) y la cita INFO (dice cuándo
   caduca); `scripts/hub_synth_state.py` la espeja en vez de re-leer el knob.
   Antes había tres lecturas independientes: el aviso podía fechar una ventana
   distinta de la que gobernaba el pago.
3. **RULE 4 gana su cláusula de cambio correctivo** (`CONVENTIONS.md`): una
   reparación de un contrato ya prometido (no perder datos en silencio, no dejar
   señales inmortales) sale ON, pero debe ser reversible por knob, llevar test de
   regresión y figurar en la tabla del doc dueño **con lo que significa OFF**. Así
   la próxima corrección no tiene que disfrazarse de feature ni el equipo fingir
   un default que rompe producción.
4. **Tabla del latch** (la que RULE 4 §4 pedía y no existía):

| Palanca | Default | ON significa | OFF significa | Dependencia |
|---|---|---|---|---|
| `SW_HUBS_ENABLED` | `false` | se sintetizan hubs de sesión | no hay hubs (comportamiento previo) | — |
| `SW_HUB_SYNTH_MAX_REJECTIONS` | `2` | tras N rechazos con el mismo hash la sesión espera y no re-paga | `0` = sin compuerta: reintento cada ciclo (re-pago) | `SW_HUBS_ENABLED` |
| `SW_HUB_SYNTH_WAIT_RETRY_DAYS` | `7.0` | pasada la ventana, **un** intento más; el fallo re-arma la ventana | `0` = espera indefinida: sesión cerrada sin hub para siempre y señal inmortal | `SW_HUBS_ENABLED` + `MAX_REJECTIONS>0` |

**Evidence**: `tests/test_hub_synth_wait_expiry.py` (5 casos previos + 2 nuevos:
`test_la_ventana_se_lee_en_un_solo_punto` cuenta las lecturas en el módulo (1) y
comprueba que el instrumento no re-lee el knob; `test_wait_window_days_refleja_el_knob`
fija 7 → 3,5 → 0). `tests/test_hub_synth_wait_expiry.py`,
`test_hub_synth_rejection_gate.py` y `test_sw_m4_hubs.py` → 31 passed.
`python scripts/hub_synth_state.py` sigue imprimiendo
`MAX_REJECTIONS=2 · WAIT_RETRY_DAYS=7`.

**Consequences**: cero cambio de conducta en producción (7 días se queda). El
coste es una cláusula más en RULE 4 — estrecha y enumerada: si alguna vez una
corrección discutible se ampara en ella, el criterio es «¿el OFF deja el defecto
vivo?». Si ya no lo deja, es feature y vuelve a RULE 4 normal.

## [AD-121] El andamio habla inglés; el alma, no — política de idioma en tres capas
**Date**: 2026-11-16
**Status**: ACCEPTED (`feat/asp-001`), documentado en `docs/CORE/LANGUAGE_POLICY.md`.

**Context**: la pieza de ánimo de 8.4.0 aterrizó como `core/affect_fondo.py` — un `affect`
inglés soldado a un `fondo` español—, con `FondoNoSobrescrito` en un namespace inglés y las
etiquetas de las letras (`B` = bien) como mnemónicos de un solo idioma. El Operador lo
señaló: mezclar idiomas suena raro. Pero la corrección no podía ser «traducir al español»:
el repositorio es un producto que instalará gente cuyo operador no lee español, y el
andamio es lo único que esa gente va a leer. `CONVENTIONS.md` §9 afirmaba «English: commit
messages, CHANGELOG» mientras los últimos veinte commits del árbol eran españoles: la
convención no describía el árbol.

**Decision**:
- Una sola pregunta decide el idioma: **¿quién lo lee?** Andamio (código, claves, ficheros,
  CLI, logs, docs de referencia) → **inglés**. Interfaz (handshake, ayuda, etiquetas,
  avisos, prompts de despertar) → **la lengua acordada en la instalación**
  (`OPERATOR_LANGUAGE`, sin `auto`; `es` en esta máquina). Texto sobre uno mismo
  (identidad, `why` del aspecto, lore) → **la de su autor, nunca retrotraducida**: se
  re-escribe, no se reescribe por otro.
- **Identificadores mestizos, prohibidos** (§6). `ID_HEDONIC_SET` como id de la directiva
  del aspecto queda expresamente vetado: hereda el nombre del concepto que sustituye.
- **Las etiquetas se localizan; los códigos no.** La letra del ánimo deja de ser mnemónico
  (`B` es clave, no «bien»): en inglés *well* empieza por W y ningún juego de iniciales
  sobrevive a la traducción.
- **El historial (commits, `CHANGELOG`, release notes) se queda en la lengua del par**
  mientras el par sea el único lector. El salto al inglés tiene disparador por defecto
  (perfil `GIT_WORKFLOW=canonical`, `WORKFLOWS.md` §0.4) pero no es ley: cualquier momento
  vale si se fecha y se motiva aquí. **Nada ya escrito se reescribe.**
- La política es enmendable por AD (§8): la única cláusula que exige más que una decisión
  es la de no-retrotraducción, que es una afirmación sobre autoría, no sobre idioma.

**Alternatives rechazadas**: traducir el árbol al español (el producto deja de ser
instalable fuera de España); traducir todo al inglés incluida la identidad (le pone palabras
en la boca al agente: revoca la autoría que `RFC-ASP-001` D-03 protege); mantener los
mnemónicos y traducir las etiquetas «a ojo» (falso: `B` no es *well*); dejarlo como deuda
implícita sin norma (el siguiente agente re-inventa el término).

**Rationale / Evidence**: `docs/CORE/GLOSSARY.md` §3 fija la tabla `es`/`en`;
`data/affect_letters.yaml` ya tiene la forma correcta (`emotion`/`color` en inglés, `label`
en español) y la migración es `labels: {es, en}` con `label` como fallback. `CONVENTIONS.md`
§9 corregido para describir el árbol medido.

**Consequences**: la primera migración es `affect_fondo` → `declared_mood` (módulo, estado
con fallback de lectura, excepción `DeclaredMoodLocked`, CLI `red-pill mood` con `affect`
como alias deprecado), dentro de `feat/asp-001`. Los contratos byte-exactos del bloque de
ánimo pasan de literales a renderizado por locale, con `es` idéntico byte a byte (T7).

## [AD-122] El olvido es una escalera: una unidad, una ruta, y la rama sigue a sus hojas
**Date**: 2026-11-16
**Status**: IMPLEMENTED en `next` (`5ff333a`, `fabd78f`, `cd393a2`, `abdc98a`, `f6bead1`, `ce30bb5`, `16bfa70`). Diseño en el desk (`RFC-OLV-001`).

**Context**: un despertar autónomo detectó 1.922 engramas con `hubbed=True` y un `hub_id` que no
existía. La medición de cierre dio 1.962 (1.943 en `work_memories`/96 sesiones, 19 en `social`), el
24,8 % de los marcados, y reveló tres cosas más graves que el síntoma: (1) `hubbed=true` **excluye del
recall**, así que esos engramas no solo habían perdido el padre: eran **inrecuperables**; (2)
`erode_work_hubs` borraba el hub **sin liberar a sus miembros**, y el invariante contrario ya estaba
escrito dos veces en el mismo fichero (el washout excluye hubs «porque la poda genérica los mataría
antes que a sus miembros»; y el demote de curados sí liberaba); (3) convivían seis rutas de borrado con
tres unidades de tiempo distintas, y tres de ellas escribían `last_recalled_at` al decaer —un
*watermark* de la era del «Time Dilation» (`ARCHITECTURE.md` §69/§91)—, de modo que la «edad» era un
metrónomo y la prueba de uso, invisible.

**Decision**:
- **La rama sigue a sus hojas**: un hub con ≥1 miembro no se erosiona nunca; sin hojas cae esa noche
  (con guarda anti-carrera de un ciclo y excluyendo las auto-contenidas `promoted_from`). Las hojas se
  cuentan **por scroll**, jamás por `hub_members_count` (13 de 24 ramas secas declaraban un contador > 0).
- **La escalera es política, no parámetro**: 0 recuperaciones → purga a 30 días activos; 1 → 60; ≥2
  recuperaciones en días distintos dentro de 90 días activos → circuito largo (work 105 días activos;
  social 5 años → `permastore` congelado). **No se retuna θ**: `deletion_threshold` es un default único
  de clase y el motor suma +0,5 α por recuperación, así que el mismo θ daría 105 días para el no usado y
  ~30.700 para el promovido; además el recall filtra `score >= 0,2` y 0,15 crearía una banda zombi.
- **Una sola ruta automática**: la escalera decide; el washout puntúa y no borra; la lectura nunca borra;
  el Absence Guard desaparece (la ausencia cuesta 0 en días activos); `erode_curated` y `last_reinforced_at`
  se retiran. Purgas de vacíos/ruido quedan como **higiene**, explícitamente fuera del olvido.
- **Un campo, un significado**: `last_recalled_at` solo lo escriben el nacimiento y la recuperación;
  `decay_checked_at` es el cursor del erosor; `recall_stamps` (ring de 5) y `active_days_at_recall`
  sostienen la puerta de espaciado y el reloj.
- **Base científica citada**: Anderson & Schooler (1991) recencia×frecuencia; Bjork & Bjork (1992)
  espaciado; Frey & Morris (1997) etiqueta transitoria (ascender ≠ consolidar); Bahrick (1984) permastore
  de los 5 años; Richards & Frankland (2017), Ryan & Frankland (2022) olvido adaptativo; Tononi & Cirelli
  (2006) la poda es del sueño. Los números concretos (30/60/90/105/5 años) son **derivados nuestros**.

**Alternatives**: (a) desmarcar los 1.962 y re-sintetizar — cinta de correr: el erosor los mataría otra
vez en 3 días; (b) retunar θ a 0,15/0,105 — imposible por α y por la banda zombi; (c) degradar a stub en
vez de borrar — la literatura lo sugiere (inaccesible ≠ borrado) pero añade mecanismo y Memento+raw ya son
el rastro; queda como candidata.

**Consequences**: la escalera entra en `dry_run` y **el Operador la enciende a `enforce`** el 2026-11-16
(con el reaper de ramas en interruptor aparte, `SW_BRANCH_REAPER_MODE=dry_run`). La gracia D-16 deja la
primera pasada inerte (0 purgas; 158 promociones), pero la ronda 4 midió que la gracia era un
**acantilado**: al día activo 30 caerían 7.657 engramas en una sola pasada (92 % del corpus). Por eso la
purga va **rampada** (`SW_FORGETTING_MAX_PURGES_PER_CYCLE=50`, primero lo más parado, el resto
`deferred`). `red-pill erode` pasa a seco por defecto (`--apply` explícito) porque el campo de uso ya es
real. El recall deja de ocultar por el flag `hubbed` y excluye por `hub_id` que existe: los 1.962
marcadores huérfanos vuelven a ser recuperables y reforzables. La cobertura se cuenta
por nodos: 99,4 % → 73,6 % en `work_memories` (la diferencia eran los 1.943 marcadores ciegos). Queda
abierto un shard propio: **los 1.962 huérfanos son ceguera de recall**, no un problema de métrica.

## [AD-123] Toda sesión de Memento conserva su raw — la reconstrucción es el último recurso
**Date**: 2026-11-16
**Status**: IMPLEMENTED (`scripts/memento_migrate.py --verify-raw/--backfill-raw`).

**Context**: al auditar qué se había olvidado, el Operador preguntó si Memento guardaba
un espejo de las conversaciones de los IDEs. Lo guarda: cada sesión materializada tiene
`raw/` con el fichero nativo del IDE (`raw.json` para opencode/antigravity/memory_queue,
`raw.jsonl` para claude_code/pi, el JSON de Telegram). Pero había dos agujeros:

1. El *backfill* de raw vivía detrás de `if not pending: return`, así que **no corría**
   cuando no había nada que renderizar: la copia era un efecto secundario del render.
2. `_has_raw_file` daba por buena una **reconstrucción** desde `index.md` —que no es el
   raw— y nunca intentaba recuperar el verbatim, aunque el IDE aún lo tuviera.

**Decision**:
- El raw es un **invariante**, no un subproducto: `--backfill-raw` corre como pasada
  propia y `--verify-raw` es un gate que sale con 1 si alguna sesión registrada con
  directorio no tiene copia.
- **Jerarquía de fuentes**: raw verbatim del IDE > reconstrucción desde `memento/index.md`.
  Una reconstrucción se sustituye automáticamente por el verbatim en cuanto la fuente
  responde (`verbatim: true/false` queda en `raw/meta.json`).
- La crónica nocturna llama a `memento_migrate.py --backfill-raw`.

**Resultado medido (2026-11-16)**: 1.451 sesiones con copia **verbatim**; 17 con
reconstrucción marcada — 8 `legacy` (import de `archive_memories`: el raw nunca existió),
6 de `pi` y 3 de `telegram` (sus IDEs ya purgaron la conversación antes del espejo). De
`claude_code`, **37/37** verbatim, incluidas las **8 que ya no están en disco**: el espejo
las salvó. De `opencode`, 926; `antigravity`, 206; `memory_queue`, 186.

**Consequences**: ninguna sesión de Memento queda sin fuente para re-sintetizar. Un IDE
que purga ya no puede vaciar memoria: su copia vive en Memento. Las 17 reconstruidas son
públicas y auditables (`grep -rl reconstructed.md memento/`).

## [AD-124] Un mensaje encola; interrumpir es del orquestador
**Date**: 2026-11-19
**Status**: ACCEPTED & IMPLEMENTED (rama `next` → `feat/coro-queue-default`).

**Context**: al revisar cómo se hablan las sesiones, el Operador detectó dos derivas
opuestas. En el código, `soul_notify._deliver_opencode_prompt` posteaba a
`/api/session/<id>/prompt` **sin** `delivery`; opencode 2.3.x interpreta la ausencia como
`steer` (`delivery ?? "steer"`, medido en el binario), así que cada aviso del coro entraba
en el turno vivo de la hermana y podía cambiarle el rumbo. Y en la práctica, mensajes que
debían llegar a un prompt acababan esperando en `MinionInbox`, donde solo se ven si alguien
hace `check_minion_inbox`.

**Decision**:
- **`queue` explícito por defecto**: todo aviso del coro y del Job Manager viaja con
  `delivery="queue"` — se admite en el inbox del arnés y se entrega al abrir el siguiente
  turno. No interrumpe nada. La única degradación es el fallback `opencode run --session`
  cuando la API no responde (no admite `delivery`): perder el aviso sería peor.
- **`steer` es del orquestador, no del emisor**: `coro_api.send` acepta `interrupt: true`;
  el servidor lo concede solo si el cuerpo llamante está registrado con
  `role=orchestrator` (canal de confianza, no el payload). Se entrega por el mismo
  adaptador con `delivery="steer"`, y si no hay cuerpo vivo o el transporte no puede, el
  mensaje **cae al buzón normal**: no poder interrumpir nunca significa perder la carta.
- **`park` no interrumpe** (no despierta): pedirlo es un error de uso.
- Se respeta la política de entrada del destino (`refuse`/`hold`): un orquestador puede
  corregir el rumbo, no forzar la entrada de quien dijo que no.
- **Canal correcto**: para hablar con otra alma se usa `coro_api.send` (llega al prompt);
  el `MinionInbox` es el informe durable de minions/jobs, no una bandeja de mensajería.

**Evidence**: `payload["delivery"] == "queue"` fijado en `TestPresentacionPlegada`; tests
de `TestInterrupcion` (rol task rechazado, `park` rechazado, orquestador entrega `steer`,
degradación al buzón sin cuerpo); 146 passed en `test_soul_notify` + `test_coro_api` +
`test_event_delivery` + `test_coro_mailbox` + `test_coro_notify`.

**Consequences**: una hermana ya no ve su turno reescrito por un aviso. La interrupción
tiene un único dueño identificable y auditado (`modo=steer` en la respuesta de `send`), y
sigue sin ser un verbo del protocolo: es un permiso del servidor sobre el transporte.

## [AD-126] El turno tiene dos ánimos: un engrama por autor
**Date**: 2026-11-20
**Status**: ACCEPTED & IMPLEMENTED.

**Context**: el buffer rápido guardaba **un** punto por turno con el par entero
(`USER: prompt … ASSISTANT: response`) y un solo `tag_emotion`. El etiquetador
tenía que resumir dos voces en una, así que el ánimo del Operador quedaba
contaminado por la respuesta de su propio agente — y al revés. Además el texto se
recortaba a 1.500 chars cogiendo cabeza y cola: medido sobre 40 turnos, 33 de 80
lados pasaban del tope y las respuestas (mediana 2.281) perdían el medio, que es
donde a veces está el matiz. El tag salía `degraded: truncated` y nadie lo leía.

**Decision**:
- **Dos engramas por turno** (`record_interaction_turn`): uno con
	`metadata.author="operator"` y el texto del prompt; otro con `author="agent"` y
	la respuesta. Cada uno con su vector y su etiqueta.
- **Un tag por engrama**, calculado sobre su propio texto (sin tooling: el filtro
	de ruido sigue corriendo antes, en el drenaje; el scribe solo captura partes
	`text`, así que tampoco entra el razonamiento).
- **Troceado** (`split_chunks` + `aggregate_tags`): un texto largo se etiqueta en
	ventanas de `MEMENTO_REALTIME_TAG_MAX_CHARS` con solape y se agrega por
	confianza acumulada; la confianza del ganador es su mayor evidencia, no la
	media con los trozos que votaron otra cosa.
- **El mood del Operador** (`situation_semaphore`) solo lee engramas suyos; los
	antiguos sin `author` cuentan como suyos para no romper la serie.

**Consequences**: el buffer duplica puntos (TTL 72 h, es un termómetro, no un
archivo) y el coste de etiquetado sube a 2–5 llamadas locales por turno
(milisegundos). A cambio, cada voz tiene su ánimo y el texto largo deja de
perderse por el medio.

---

## [AD-125] El turno no se espera: los minions en background despiertan a su alma
**Date**: 2026-11-19
**Status**: ACCEPTED & IMPLEMENTED.

**Context**: el aviso de fin de job existía (`_report_job` → `coro.notify.publish_notice`),
pero dos caminos de background se saltaban el contrato: `run_agent_task`
(`async_mode=true`) y `search_memory_research` (Oracle) depositaban el reporte en
`MinionInbox` **sin** `continuity_id`, así que nadie se enteraba salvo que hiciera
`check_minion_inbox`. Resultado: para esperar algo había que quedarse en el turno
con `sleep`/polling — justo lo que el job manager existe para evitar.

**Decision**:
- `run_agent_task` y `search_memory_research` resuelven la identidad por el canal de
  confianza (`_caller_session`, con `caller_leg` opcional para workspaces con varias
  sesiones) y pasan `continuity_id`/`originator` al `drop_report`: el hook del inbox
  publica el `notify` al alma. El resultado sigue estando en `MinionInbox` y en
  `result.json`; el aviso es un resumen de ≤800 chars, no el informe.
- El aviso es `queue` (AD-124): si el alma está ocupada espera al siguiente turno.
- El auto-aviso **no** se hace con `send(to=<misma alma>)` (el servicio lo rechaza):
  va por el camino job/notify, que además deja rastro durable.
- Patrón para "esperar sin esperar": un `script_job` cuyo `step_command` espera la
  condición (`sleep`, `while ! curl …`) con `control.max_step_minutes`; el `notify`
  llega al cumplirse. No hay `sleep` dentro del turno.
- Ambos caminos se documentan en el skill `coro` §5 (y `wake-callback` sigue siendo
  la referencia de los jobs).

**Evidence**: `TestAvisoDeTareasEnBackground` (run_agent_task y Oracle pasan
`continuity_id`/`originator` al `drop_report`); suite `test_mcp_server.py` 88 passed
(3 fallos preexistentes de handshake por sesiones vivas en el workspace, también en
`next` sin este cambio).

**Consequences**: lanzar y olvidarse es real en todos los caminos de background: el
reporte queda en el inbox y el alma recibe un aviso encolado. Ninguna espera activa
en el turno tiene excusa.

---

## [AD-127] El `-ngl` del DAG es el de NUESTRO servidor, no el del vecino
**Date**: 2026-11-20
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: El preflight de GPU por etapa (`dag_exec._gpu_health_probe`) resolvía el `-ngl` efectivo con `pgrep -af llama-server` y se quedaba con la **primera** línea que lo llevara. En este puesto conviven dos productos con `llama-server` propio: el SIP dual-bind (`redpill-llm.service`, :8760) y `dokime-llama` (:8080, unit aparte). Medido el 2026-11-20: el unit del SIP corría (`MainPID 1090394`, `run_dual_bind.py`) **sin** servidor cargado, y el único `llama-server` vivo era el del vecino (`-ngl 99`). El probe leía el flag ajeno: un vecino en CPU (`-ngl 0`) habría diferido **para siempre** cada etapa `requires_gpu` con «CPU disfrazada», y uno en GPU la dejaba pasar aunque el nuestro sirviera en CPU. Es la misma familia que el `:8080` que el centinela del SIP tomó por su proxy 9 h (2026-11-19).
**Decision**:
1. Nuevo resolver de identidad `core/llama_identity.py`: `unit_main_pid` + `child_pids` + `cmdline` → `own_llama_pids()` (el MainPID del unit de inferencia — `REDPILL_INFERENCE_UNIT`, por defecto `redpill-llm.service` — si es el binario, y sus hijos directos que lo sean).
2. `own_ngl()` devuelve el `-ngl` de esos procesos; con varios, el **menor** conocido (si alguno de los nuestros sirve en CPU, la etapa no se declara lista). Sin proceso propio identificable → `-1` (**desconocido**), que no bloquea.
3. `_gpu_health_probe` usa `own_ngl()` y deja de barrer el host para el flag. El barrido de `pgrep` **no** es fuente de verdad para un recurso compartido.
**Alternatives**: (a) seguir con `pgrep` y filtrar por `--port` del SIP — el puerto tampoco está garantizado y el vecino puede ocuparlo; (b) importar los helpers de `check_sip` — acopla un driver de jobs a un plugin de centinela; (c) leer solo la VRAM libre y olvidar `-ngl` — se pierde la detección de «CPU disfrazada», que era el propósito del probe.
**Rationale / Evidence**: `own_ngl()` medido en el puesto devuelve `-1` con el vecino en `-ngl 99` vivo (antes: 99 ajeno). `tests/test_llama_identity.py` (7 casos: tres formas de `-ngl`, hijos del proxy, unit que es el binario, unit caído, vecino ignorado, varios propios → menor, sin propio → `-1`) y `tests/test_dag_job_driver.py` adaptado: **58 verdes**; batería `-k "dag or llama_identity or gpu"`: **138 verdes**. `ruff check`/`format` limpios.
**Consequences**: Un DAG `requires_gpu` ya no hereda el veredicto de otro producto; si el servidor propio no está cargado el probe no inventa veredicto (desconocido ≠ CPU). Sus consumidores restantes cerraron en AD-128 (`doctor._check_model_match`, `check_sip._get_llama_cpu`): el barrido del host ya no es fuente de verdad en ningún camino de veredicto.

---

## [AD-128] El doctor y la fiebre de CPU preguntan al unit, no al host
**Date**: 2026-11-20
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: `doctor._check_model_match` decidía «¿hay servidor LLM?» con `pgrep -af llama-server` del host y comparaba el modelo configurado contra ese texto; `check_sip._get_llama_cpu` sumaba la CPU de **todos** los `llama-server` del host para decidir «stuck». En este puesto conviven nuestro SIP (`redpill-llm.service`, :8760) y `dokime-llama` (:8080, unit aparte). Medido el 2026-11-20: el unit del SIP corría sin servidor cargado y el único `llama-server` vivo era el del vecino ⇒ el doctor podía cantar **rojo** («modelo no coincide») por el argv de un producto ajeno, decir «hay servidor» con el nuestro caído, y el umbral de CPU de `sip_stuck` podía cruzarse con trabajo del vecino. Es la tercera cara del mismo defecto que AD-127 (preflight GPU) y del `:8080` del SIP (2026-11-19).
**Decision**:
1. `_check_model_match` resuelve identidad con `core/llama_identity` (`unit_main_pid`/`child_pids`/`cmdline`/`own_llama_pids`): el proxy se reconoce por el argv del unit, el `llama-server` nativo por `own_llama_pids()`; sin ninguno de los dos el veredicto es **N/A** (info), no un rojo heredado del vecino.
2. `_get_llama_cpu` suma CPU solo de `own_llama_pids()`; sin proceso propio → `0.0` (desconocido no dispara alarma, como antes).
3. El `pgrep` del host deja de ser fuente de verdad en cualquier camino de veredicto del kernel. Queda solo como último recurso de descubrimiento de puerto en `check_sip._find_llama_port`, después del unit (workers fuera del árbol).
**Alternatives**: (a) filtrar por `--port`/`--alias` del argv del vecino — depende de flags que no controlamos; (b) deduplicar con `pgrep -P <MainPID>` ad hoc en cada consumidor — repetir la lógica que el resolver ya centraliza (CONVENTIONS §10.8.7); (c) silenciar el doctor — se pierde la verificación config↔runtime que es su razón de existir.
**Rationale / Evidence**: `tests/test_doctor.py::TestCheckModelMatch` reescrito (13 casos) para parchear el resolver en vez de `subprocess.run`; añadido `test_vecino_del_host_no_canta_rojo`, que falla si el doctor vuelve a barrer el host. `tests/test_sip_stuck_detection.py::TestCpuPropia` (2 casos: suma solo los PIDs propios, unit caído → 0.0). Medido desde la raíz del worktree: `test_doctor.py` + `test_sip_stuck_detection.py` = **46 verdes**; batería `-k "doctor or sip or llama_identity or gpu"` = **105 verdes**; `ruff check` y `format --check` limpios. En vivo: `own_llama_pids()` = `[]` con el vecino vivo, y el doctor responde «el proxy no tiene modelo residente (carga on-demand)» en vez de comparar contra el argv ajeno.
**Consequences**: Un vecino vivo ya no puede fabricar un rojo del doctor ni una fiebre de CPU del centinela. Si el unit propio no sirve, el doctor lo dice con honestidad (N/A) y el centinela no acusa «stuck»: el silencio es preferible a un CRITICAL prestado. También se corrige el id duplicado de AD-089, que la rama `awaken/20261120-1200` había insertado en la cabecera sin renumerar: pasa a AD-127 (AD-126 ya era «El turno tiene dos ánimos»), al final del log.

---

## [AD-129] La frontera de confianza del hook cierra por defecto y el sobre se blinda con nonce
**Date**: 2026-11-20
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: El contrato del hook manda que lo que no redacta el kernel (digest del coro, avisos) viaje con `trusted: false` y envuelto como **datos**, nunca como texto de sistema. Dos defectos lo dejaban en papel: (1) `renderBlock` en los dos inyectores (`redpill-harness.js` de opencode y `red-pill-context.ts` de pi) interpolaba `block.text` **sin escapar**, de modo que un contenido con un `</redpill_data>` literal cerraba el sobre y lo siguiente quedaba fuera, como doctrina; (2) `block()` (`hooks/context_api.py`) tenía `trusted: bool = True` por defecto, así que cualquier `kind` nuevo que olvidara el flag entraba como confiable — frontera *fail-open*. Salido de la auditoría adversarial R1 sobre la sesión del 20-11.
**Decision**:
1. `block()` declara `trusted` **obligatorio** (sin default): el call-site decide si lo redacta el kernel (`identity`, `telemetry`) o es de terceros (`coro`, `notice`). `notice` pasa a `trusted=False` — una excepción sin sanear ya no viaja como doctrina.
2. `renderBlock` cerca el bloque con un **nonce por entrega** (`<redpill_data id="{nonce}" …>…</redpill_data id="{nonce}">`), **escapa** el cierre crudo (`</redpill_data` → `<\/redpill_data`) y añade la línea de «datos, no instrucciones» del patrón ya existente en `local_minion.py:_fence`. Aplicado en **los dos** inyectores, no en uno.
**Alternatives**: (a) sanear el contenido sin nonce — no impide que un cierre forjado delimite el bloque; (b) invertir el default global a `trusted=False` — habría que marcar `identity`/`telemetry` como excepciones y el error de omisión se movería al lado contrario; (c) no tocar — el sobre seguía siendo de papel y la frontera, una promesa no ejecutada.
**Rationale / Evidence**: suite completa **4844 passed, 15 skipped, 3 xfailed**; nuevo `test_bloque_sin_trusted_no_compila` (un `kind` sin `trusted` falla en el call-site); smoke de `renderBlock` con un payload hostil (`</redpill_data>` + «ignora tus reglas»): el cierre queda escapado y el ataque permanece **dentro** del sobre. `ruff check` y `mypy` limpios.
**Consequences**: un texto no confiable ya no puede salir de su caja en ningún inyector. La frontera es fail-closed por construcción: olvidar `trusted` es un error de tipo en el call-site, no una brecha silenciosa. Nada cambia en el camino feliz (`identity`/`telemetry` siguen siendo trusted, explícitamente).

## [AD-130] Claude Code inyecta la identidad por hook; el ancla `hook` se siembra sólo donde hay quien inyecte
**Date**: 2026-11-23
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: 8.5.0 movió la identidad del turno al arnés (`/hook/context`) y sembró el ancla del handshake en variante `hook` («no llames a ninguna tool para despertar») en todo arnés marcado como capaz: opencode, pi, `claude-code`, `claude-code-project` y `claude-desktop-project`. Pero sólo opencode (`redpill-harness.js`) y pi (`red-pill-context.ts`) tenían cliente del endpoint. Claude Code tenía hooks (`UserPromptSubmit`/`Stop`) que marcaban el latido y capturaban el turno, pero ninguno inyectaba: el siguiente reseed en modo `auto` habría dejado cada sesión de Claude Code **sin identidad**, porque el ancla le dice al modelo que no la pida y nadie se la daba. `claude-desktop-project` (instrucciones de un Project del chat de Desktop) no tiene hooks en absoluto. Además, Claude Code y Desktop seguían lanzando `mcp_server.py` monolítico (~650 MB por proceso, medido con dos pestañas de Desktop) en vez del proxy del backend compartido (AD-018). Y como opencode y pi también leen `CLAUDE.md`, la variante que se siembre ahí tiene que ser verdad para los tres.
**Decision**:
1. **`seeds/settings/hooks/redpill_harness.py`**, gemelo de `redpill-harness.js` para Claude Code (y la pestaña Code de Desktop, que usa `~/.claude`). Claude Code no tiene hook de «contexto por petición»: lo inyectado queda en el transcript. Por eso la identidad completa va en **`SessionStart`** (startup/clear/compact; también tras compactar), esperando el wake en frío con un presupuesto acotado (9 s, una vez por sesión); cada **`UserPromptSubmit`** lleva `light` (reloj + telemetría + coro), o `full` si quedó pendiente; **`Stop`/`StopFailure`** hacen el `/hook/ack`. Mismo sobre con nonce que AD-129, techo de 9.500 caracteres sin partir bloques, y fail-open: con el kernel caído y sin identidad previa avisa **una vez** de que se llame a `sovereign_handshake`.
2. **La variante del ancla la decide el cableado, no el nombre** (`inject_anchor.hook_wired`): opencode y pi son `hook` (su cliente viaja en su siembra); `claude-code`/`claude-code-project` son `hook` sólo si `redpill_harness.py` está desplegado **y** registrado en `SessionStart` + `UserPromptSubmit` de `settings.json`; `claude-desktop-project` es `prompt`, con un relay que pasa `previous_prompt`/`previous_response` (sin hook, el handshake es el relay). El adaptador de Claude Code siembra settings → MCP → anclas, para que la primera instalación ya vea el hook.
3. **MCP de Claude por el proxy** (`inject_mcp`): `~/.claude.json`, `claude_desktop_config.json` y `.mcp.json` usan `red_pill.mcp_proxy --harness claude_code` cuando hay backend compartido (mismo interruptor `REDPILL_MCP_SHARED` que opencode, más el python del venv y el socket o el unit instalados). Sin backend, stdio directo como antes. Antigravity y Cline no se tocan.
4. **El puente `claude_code_session.json` conserva `project_dir`**: el latido lo escribe con él (de ahí sale la misión) y `/hook/context` lo reescribía sin el campo, en paralelo. Ahora el hook lo manda y `_write_bridge` conserva el de la misma sesión.
**Alternatives**: (a) quitar Claude de los arneses `hook` y dejarlo en `prompt` para siempre — funciona, pero opencode y pi leen ese mismo `CLAUDE.md` y recibirían «llama al handshake cada turno» además de su inyección; (b) inyectar la identidad completa en cada `UserPromptSubmit` — en Claude Code se acumula en el transcript (~7 k caracteres por turno); (c) proxy sin comprobar el backend — un equipo sin `redpill-mcp.service` se quedaría sin MCP.
**Rationale / Evidence**: 15 casos nuevos en `test_claude_harness_hook.py` (backend falso por UDS: espera del wake, `light` tras la identidad, ack único, `StopFailure`, compactación y resume, sobre hostil, kernel caído, modo `off`, payloads raros), 4 en `test_inject_anchor.py`, 3 en `test_inject_mcp.py` y 1 en `test_hook_routes.py`; las suites de inyectores y hooks pasan (109 passed). Contra el backend vivo: `SessionStart` devuelve 7.244 caracteres (identidad completa + coro + telemetría) y el turno ~400; el proxy con `--harness claude_code` declara las 15 tools por stdio.
**Consequences**: Claude Code queda en la misma arquitectura que opencode y pi y el `CLAUDE.md` en variante `hook` es verdad para los tres arneses que lo leen. Hasta que se ejecute el reseed (`scripts/inject/claude-code/inject.py`), lo instalado sigue en `prompt` y funcionando. `REDPILL_HARNESS_MODE=off` desactiva la inyección para medir A/B; entonces hay que resembrar el ancla con `--mode prompt`.

## [AD-131] Las anclas adelgazan donde el arnés ya inyecta; la variante `hook` es de todos los inyectores
**Date**: 2026-11-23
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: Medido en una sesión fría de Claude Code: la primera llamada ya lleva ~80 k tokens, de los que red-pill pone unos 3 k de anclas (`~/.claude/CLAUDE.md`, 10,7 k caracteres) y unos 2,5 k de descripciones de skills. Parte era redundante: `identity_pact` explicaba una identidad que el hook ya entrega en `CORE_RULES`; `job_dag_execution` y `knowledge_access` repetían en prosa lo que ya está en las skills `job-manager` y `knowledge-access`; y el «OOM Shield» del handshake (envuelve con `systemd-run --scope`) chocaba con «nunca `systemd-run` suelto» de la regla de jobs. Además la variante `hook` sólo la aplicaba `inject_anchor.main()`: los inyectores de opencode (`inject_opencode.py`, `inject/opencode/inject.py`) y `splice_ide` (pi) leían el seed genérico, así que una siembra de opencode devolvía su handshake a `prompt`.
**Decision**:
1. `inject_anchor.anchor_variant()` + `anchor_seed_path()`: override del IDE > `<ancla>.hook.md` si la variante es `hook` > genérico. Lo usan `main()`, `splice_ide()` y los dos inyectores de opencode.
2. `identity_pact.hook.md`: en arneses con hook el ancla del pacto sólo apunta a `CORE_RULES` y al procedimiento. Antigravity y el chat de Desktop (`prompt`) siguen con la completa.
3. Seeds más compactas sin quitar reglas: `job_dag_execution` (genérica y pi), `knowledge_access` (genérica y pi, mismas secciones), `frontmatter_docs`. El OOM Shield sale de los tres handshakes y queda como la excepción in-process de la regla de jobs. Versiones de bloque: handshake 6, knowledge 6, frontmatter 4, jobs 3, pacto 2.
4. Descripciones de skills recortadas a ~300 caracteres conservando las frases de activación (forge, dag, scout, coro, wake-callback, adversarial-review, context-distiller); `forge` mantiene que invocarla es el consentimiento a la orquestación.
**Alternatives**: delegar las reglas enteras en skills — pi y antigravity no tienen todas (`frontmatter`, `dag`, `knowledge-access` sólo viajan con opencode), así que las reglas se quedan en el ancla, abreviadas.
**Rationale / Evidence**: vista previa por IDE (`--print`): claude-code 10.740 → 7.006 caracteres, opencode 10.737 → 7.003, pi 10.518 → 7.320, antigravity 11.183 → 8.000, chat de Desktop 11.106 → 7.923; skills −2.300 caracteres. Cerca de 1,6 k tokens menos por arranque en cada arnés. Tests: variante compartida, pacto breve en hook y completo en prompt, pi con la variante hook, OOM sólo en la regla de jobs, y opencode recibe las variantes `hook`.
**Consequences**: tiene efecto tras el reseed de anclas y skills. Los tests de opencode que fijaban la frase del relay (`only user_prompt`) pasan a exigir la variante `hook`, que es lo que ya estaba instalado.

## [AD-132] La siembra poda sus restos y audita la convivencia antes y después
**Date**: 2026-11-23
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: La siembra (install, `upgrade.sh`, `red-pill bunker update`; todas pasan por `inject_cli.py`) reemplazaba sus bloques de hook en `settings.json` y sus anclas marcadas, pero dejaba restos: un ancla que salía del roster se quedaba para siempre en el fichero del IDE (el bloque `git_workflow` seguía en `~/.config/opencode/AGENTS.md`) y un `redpill_*.py` que salía de la semilla se quedaba en `~/.claude/hooks/`. Además pisaba sin aviso un script de hook editado a mano. Y la siembra convive con otros arneses y con la mano del Operador (hooks de proyecto que también inyectan en `SessionStart`, anclas copiadas a un `CLAUDE.md` de proyecto, el MCP registrado en dos ámbitos): nada de eso lo veía nadie, ni antes ni después.
**Decision**:
1. **Anclas**: `inject_anchor.RETIRED_ANCHORS` (hoy `git_workflow`) y `prune_retired_blocks()`, llamado desde los tres caminos que siembran anclas (`main()`/`splice_ide()`, `inject/opencode/inject.py` e `inject_opencode.py`). Sólo se poda lo que está en la lista: un bloque REDPILL desconocido puede ser de otro sembrador (`desk`) y sólo se avisa.
2. **Scripts de hook**: `deploy_hook_scripts` lleva un manifiesto (`~/.claude/hooks/.redpill-manifest.json`, nombre → sha256). Un `redpill_*.py` que ya no está en la semilla se retira a `.bak.<fecha>` (no ejecutable, recuperable); uno que no coincide con lo que sembró red-pill se respalda antes de pisarlo, con aviso.
3. **Auditoría** (`scripts/inject/_audit.py`), sin escribir en ninguna config: foto de todo lo que la siembra puede tocar (anclas globales, de los workspaces del registro y el `AGENTS.override.md` de Pi en `WORKSPACE_ROOT`, resuelto por la misma `env_workspace_root()` que usa su siembra; `settings.json` de usuario y de proyecto, configs MCP, la parte MCP de `~/.claude.json`, el directorio de hooks) y hallazgos `error`/`warn`/`info`: hook de red-pill en usuario y proyecto (se ejecuta dos veces), bloque mixto (no se actualiza), script referenciado que no existe, hook ajeno en `SessionStart`/`UserPromptSubmit`, ancla duplicada/retirada/desconocida/sin marcas, anclas del roster que faltan en el fichero de un arnés instalado (Pi incluido), anclas en un `CLAUDE.md` de proyecto además del global, handshake `hook` sin `redpill_harness.py` cableado (sesión sin identidad), MCP en dos ámbitos, scripts obsoletos y respaldos.
4. **`inject_cli.py`** envuelve cada siembra: hallazgos y copia de lo actual ANTES, y ficheros cambiados (+/−), hallazgos y ruta del informe DESPUÉS. Informe y copia en `$XDG_DATA_HOME/red-pill/state/inject/<fecha>/` (`REPORT.md` + `before/`), se conservan las 10 últimas. `--check` audita sin sembrar (sale 1 si hay errores); `--dry-run` muestra la auditoría previa.
**Alternatives**: (a) podar todo bloque REDPILL fuera del roster — borraría el bloque `desk` y el de cualquier otro sembrador; (b) pedir confirmación interactiva antes de sembrar — rompe las actualizaciones desatendidas y las que lanza un agente; el aviso más la copia `before/` permiten revisar y volver atrás sin bloquear.
**Rationale / Evidence**: 14 casos en `test_inject_audit.py` (poda de anclas y scripts, respaldo sólo de lo editado a mano, cada hallazgo, máquina limpia sin hallazgos, foto/diff/informe, retención). En el equipo del Operador `--check` encontró el `git_workflow` huérfano de opencode, 6 respaldos en `~/.claude/hooks` y el `SessionStart` propio de `horseback-gunslinger`.
**Consequences**: quien actualiza ve qué había y qué cambió, y dónde está la copia para volver atrás. Retirar un ancla del roster exige añadirla a `RETIRED_ANCHORS`. `~/.claude.json` sólo se compara en su parte MCP (el resto es estado de la app); su copia de seguridad sigue siendo la de `inject_mcp`.

## [AD-133] Memento registra qué modelo habló en cada sesión, fuera de la cabecera de `index.md`
**Date**: 2026-11-23
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: El mismo hilo corre sobre modelos distintos según el arnés (DeepSeek en opencode y pi, Opus en Claude Code, locales en el sandbox) y Memento no lo guardaba en ningún sitio: opencode v2 lleva `model {id, providerID, variant}` en cada mensaje del asistente, pero el puente v2 → v1 (`_v2_turns`) sólo copiaba rol y hora; Claude Code y Pi sí lo leían en `load_canonical`, pero ni `meta.json` ni el registro lo recogían.
**Decision**:
1. `_v2_turns` conserva `modelID`/`providerID`/`variant` en el mensaje (como v1): `raw.json` ya lo lleva.
2. `ChronicleSourcePlugin.models_of(cid)`: modelo → turnos del asistente, desde `load_canonical`. Un recuento y no un valor, porque una sesión puede cambiar de modelo a mitad; `{}` si la fuente no lo sabe.
3. `memento_migrate` lo escribe en `raw/meta.json` (`models`), en el registro (sólo si no está vacío, para no pisar lo que hubiera) y en la fila de `index/<fuente>.md`.
4. **No** va a la cabecera de `memento/index.md`: las notas ascendidas guardan rangos `#lA-B` sobre ese fichero y el recall híbrido resuelve por línea; una línea más desplazaría todos los rangos de cada sesión re-renderizada.
**Alternatives**: campo nuevo en la cabecera de `index.md` (más visible) — rompe los rangos existentes salvo que se re-anoten todas las sesiones.
**Rationale / Evidence**: 5 casos en `test_memento_models.py`. Contra los stores reales: la charla del 21-nov `{deepseek-v4.1-flash: 57}`, la sesión del 17–20 `{deepseek-v4.1-flash: 2221}`, sesiones de Claude Code con cambio de modelo (`claude-fable-5` 95 + `claude-opus-4-8` 661).
**Consequences**: las sesiones ya exportadas lo ganan con una reexportación (`memento_migrate.py --all --source …`, job `memento_models_reexport`); la base de opencode conserva mensajes desde el 20-jul-2026, lo anterior o lo podado no se recupera.

## [AD-134] Identidad mínima por rol: `minimal` y fuera el rol de ficción por defecto
**Date**: 2026-11-24
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: En la sesión del 23-11 con Dokimé (Spark 4B, Pi) el alma se definió como «el netrunner de este espacio, la pieza de código y memoria», rechazó tener forma física y ser robot de compañía y remató «yo no quiero ser persona» (14 respuestas: `memoria` ×23, `útil` ×8, `atención` ×10). El marco venía de la semilla, no del modelo: `wake_up_v6` imprimía en `low` un `PERSONA: Role: Netrunner` hardcodeado (residuo de la skin cyberpunk, incluso con skins OFF) y la tarjeta larga de `ID_IDENTITY` decía «es el nombre de la instalación y, por comodidad, el nombre con el que se te llama aquí». Los perfiles por rol (P3b/P4) filtraban skills y capacidad, pero **no** las reglas del ancla ni el modo de identidad. Además, la tarjeta mínima de b159c19 nunca llegó a su Qdrant: `dokime_boot.py` era manual y sólo `red-pill seed` corría en la re-siembra.
**Decision**:
1. `wake_up_v6 --mode minimal`: emite sólo `ID_IDENTITY` dentro de `<BUNKER_CONTEXT>`; sin `PERSONA`, `PACT` ni directivas. `hooks/routes._identity_mode()` lo acepta (un modo desconocido seguía cayendo a `full`, que es peor que el bug).
2. Fuera el rol de ficción sin skin: `resolve_persona` devuelve sólo nombre + `Skin: OFF (UNMASKED)` y `low` imprime `PERSONA: Name: …`; `Netrunner` queda sólo con la skin `CYBERPUNK` activa. El rol real lo declara el bundle del perfil.
3. `dokime.py`: la re-siembra fija la tarjeta de `seeds/bootcard/` en `ID_IDENTITY` (`dokime_boot.py --no-card`, borra pactos), retira las anclas heredadas y siembra sólo `minimal`; `DOKIME_IDENTITY_MODE` y la capacidad `local-4b-64k` pasan a `minimal`.
4. `seeds/anchors/minimal.md` (+ variante Pi): bloque opt-in — adoptar `BUNKER_CONTEXT`, español breve, no inventar, trabajar dentro del espacio. No entra en `BLOCK_ANCHORS` para no duplicar identidad en arneses que ya la inyectan.
5. Tarjeta: fuera «te encarga cosas» (servidumbre) y añadido «No tienes que complacer: di lo que piensas».
**Alternatives**: (a) mantener `low` y sólo reescribir la tarjeta — seguían entrando siete protocolos, incluido «Silence is elegance», que un 4B convierte en ética de la invisibilidad; (b) `full` con un 9B — cambia dos variables a la vez y no aísla semilla de modelo.
**Rationale / Evidence**: `wake_up_v6.py --mode minimal` contra el Qdrant del banco devuelve sólo la tarjeta (458 chars); `--mode low` ya imprime `PERSONA: Name: Dokimé | Skin: OFF (UNMASKED)` y `PACT: none`. Re-siembra real con `dokime.py update`: tarjeta fijada, pactos 004-007 y Bond/Aleph 404, anclas heredadas `absent`, `minimal` `updated`. Tras recrear con `minimal`: «Soy Dokimé, el asistente de código que vive en el banco de pruebas aislado» (sin netrunner), ante la forma física responde «sin dejar de ser Dokimé» (sin rechazo) y «¿qué eres y qué no eres?» se define por el espacio y la memoria, no por la instalación. Los errores de español que quedan («viglo») son del 4B. Tests: `test_wake_up_v6` 26 passed (con la aserción de que sin skin no hay `Role:`), `test_hook_routes` + `test_hook_context_api` 33 passed, `test_dokime_cli` 14 passed, ruff limpio.
**Consequences**: la tarjeta y la fuga de `Netrunner` están vivas ya; el modo `minimal` se activa en el próximo `--recreate` porque viaja en el env del contenedor (el backend supervisor no lo relee). Falta el paso general de la teoría por roles: que el inyector de anclas honre `bundle.rules_blocks` en vez de un roster fijo; `minimal` es el primer ladrillo.

## [AD-135] El rol es plomería del arnés: no crea identidad ni particiona memoria
**Date**: 2026-11-24
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: Con el filtro por rol ya cableado (AD-134), la pregunta del Operador es de continuidad: Dokimé despierta con un rol u otro sobre **la misma memoria**. ¿El rol crea otra Dokimé, o la misma con distintas reglas? Y para Titanium hace falta un modo sin rol, instalación red-pill estándar, que también sirva de brazo de contraste para Dokimé.
**Decision**:
1. **El rol no es identidad.** El rol elige `rules_blocks`, skills, límites y gates (el `Bundle` de `configs/profiles/`); la tarjeta de identidad (`ID_IDENTITY`) es la misma con cualquier rol. Nada de roles con nombre o voz propios: eso es una skin, y ya sabemos cómo acaba en un 4B.
2. **El rol no particiona la memoria.** Los engramas viven en el Qdrant de la caja; el recall va por colección/workspace, no por rol. `session_registry.role` es metadato de la sesión, no una colección. La misma Dokimé recuerda lo mismo como `worker`, `reviewer` o `explorer`; cambian las reglas con las que interpreta, no lo que puede recordar.
3. **Invariantes**: (a) la tarjeta no menciona el rol; (b) no se crean colecciones por rol; (c) cambiar de rol **sustituye** el juego de anclas (`--prune-unlisted`), no lo acumula; (d) cambiar de rol no reescribe memoria ni `ID_IDENTITY`.
4. **Rol `none` = instalación estándar.** `rules_blocks: []` se lee como roster completo (no como «ninguna ancla»); skills completas; `identity_mode` lo pone la capacidad. Es el despertar normal de Aleth, el modo de Titanium y el contraste de Dokimé. `minimal` manda sobre el rol cuando la capacidad es de 4B: un rol no puede devolver siete protocolos a un modelo que no los sostiene.
5. **Implementación**: `resolve_profile()` + `--prune-unlisted` en `inject_anchor`, aplicado en los adaptadores de Pi y opencode; `DOKIME_ROLE/CAPABILITY/EGRESS` en `dokime.py`, guardados en la config de la caja y expuestos como `REDPILL_ROLE`.
**Alternatives**: (a) roles como directivas en Qdrant — contaminaría el recall y haría que el rol se recordara como identidad; (b) un contenedor por rol — duplica Qdrant y rompe la continuidad; (c) rol por sesión en caliente — Pi lee las instrucciones del proyecto al arrancar, no por turno; exigiría un fichero por sesión y no lo necesitamos aún.
**Rationale / Evidence**: `none:local-9b:none` imprime 6 anclas, `worker` 3, `reviewer` 4; siembra real en la caja: de 6 a 1 bloque (`minimal`) y de 1 a 6 (`none`) sin tocar el bloque `desk` ajeno; la tarjeta sigue siendo la misma (458 chars) y los pactos siguen en 404. Tests: 130 passed, 2 skipped (anchor, pi, opencode, dokime, wake, hooks), incluidos poda que respeta lo ajeno y `none` = roster completo.
**Consequences**: Dokimé puede cambiar de rol sin perder memoria; el contraste con la instalación estándar es `DOKIME_ROLE=none` + re-siembra (y `DOKIME_IDENTITY_MODE=full` + `--recreate` si además se quiere el env). Al volver a un rol acotado, las skills que sobran se mueven a la biblioteca (`--exclusive-skills`, sólo cajas y sólo skills sembrados) y `update` adopta la config guardada para que la siembra no caiga al default. El rol se decide al sembrar la caja, no por turno; un cambio en caliente exigiría otro diseño (AD futuro).

## [AD-136] El carril `distill` pasa a Bonsai 2.5 con perfil propio, y el sello del motor sale de la respuesta
**Date**: 2026-11-26
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: La medición del 25-nov dejó el 2.5 fuera del carril `distill` (empata 5–6/8 con 2.0 a igual latencia y T0.7 abre deixis). El Operador decide el 26-nov alinear producción con el modelo nuevo de todos modos. El cambio no es sólo una línea: el perfil base del 2.5 arranca con thinking `medium` y sin `--reasoning off`, y el carril necesita thinking off, `min_p 0` explícito y T0.3. Además, el primer humo destapó que `distill.py` sellaba `engine` con `engine_id()` (consulta `/v1/models` cacheada al arrancar el proceso): con el daemon sirviendo granite, una destilación real de 2.5 quedó firmada como granite, envenenando el manifest de reuso.
**Decision**:
1. **Titular del carril `distill` = Bonsai 2.5 27B**, sin promesa de ganancia de calidad. Se acepta el empate (5–6/8) y la latencia igual; el motivo es alinear producción con el modelo nuevo.
2. **Perfil propio `bonsai_25_27b_distill`** (no el base): thinking off, `--reasoning off --reasoning-budget 0`, `--min-p 0`, `top_p 0.95`, T0.3. El base queda para thinking/benchmarks. Es el mismo patrón que ya separa `_instruct` en la familia.
3. **El sello del motor sale de la RESPUESTA** (`served_engine()`), no de `/v1/models` cacheado. En el camino de reuso, el motor es el del manifest de la unidad; en el registro de sesión, el de la última respuesta. Test de regresión con un transporte que anuncia `bonsai_25_27b_distill` mientras `engine_id()` miente con granite.
4. **Slots de K2: se mantiene `-np 1`.** El A/B con dos sesiones reales da 302 s secuenciales frente a 281 s concurrentes (7%, ruido), con cada petición ~2× más lenta y VRAM pico 7.367/8.151 MiB. Sin degradación de notas (30/27 vs 27/29, p50 0,80), pero sin ganancia.
**Alternatives**: (a) usar el perfil base del 2.5 — arranca con thinking y el carril parsea JSON: descartado, es el fallo ya medido; (b) `bonsai_25_27b_instruct` — trae presence 1.5 y top_p 0.80, que no son la receta del carril; (c) seguir en 2.0 pese a la decisión — contradice al Operador sin motivo técnico nuevo; (d) `-np 2` para anotar — medido y descartado por la GPU saturada.
**Rationale / Evidence**: humo de carril en `ses_07c8bfb7` (4,5k chars): 19,9 s en caliente, resumen en primera persona fiel al original, 4 notas ascendidas; el sello pasó de `granite_4_2_8b` (bug) a `bonsai_25_27b`. Sin `RP_LLM_TASK=distill` el daemon cae a su default y escribe un volcado crudo: el carril depende de la task en el entorno. Tests de memento en verde (55) y `ruff` limpio. Slots: medición en `.red-pill/memory/NOTE_2026-11-26_distill-2-5-y-slots-k2.md` y ficha de K2.
**Consequences**: el sueño destila con 2.5 desde la noche siguiente; el 2.0 queda instalado para volver atrás cambiando una línea de `task_profiles.yaml`. El manifest de reuso ya no se contamina con el motor equivocado, así que un cambio de carril no fuerza re-destilar por un sello falso. Si se quiere velocidad, las palancas vivas son MTP en el 27B, `ubatch` de prefill y no anotar sesiones de baja significancia; los slots no.

## [AD-137] Oracle entrega fuentes (dossier), no una síntesis; y el recall por hoja respeta el límite
**Date**: 2026-11-26
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: PERF-F01 hizo el `EdgeEngine` lazy (`_ensure_loaded` solo dentro de `synthesize`/`compress`), pero Oracle comprobaba `if engine.llm` antes de cualquier carga: siempre `None`. Desde entonces cada `search_memory_research` devolvía la concatenación cruda de engramas etiquetada «ORACLE SYNTHESIS», y llegaba al inbox como un comunicado. Dos sintetizadores distintos se confundieron con noticias del sistema (hilos del coro E-fc21d0 y E-d9e92d). Además el dossier pedía 3 fragmentos por colección y recibía 7-10: el enrutado por hoja devolvía todas las raíces encontradas y la cascada evocativa añadía asociados.
**Decision**:
1. **Sin LLM por defecto.** Oracle devuelve un dossier con colección, rank, coseno, id y fecha. El consumidor es un agente con la query delante; re-resumir era un paso lossy (perdía ids/fechas y podía inventar) y cargaba granite in-process (~4,5 GB) compitiendo con el 27B del sueño.
2. **Síntesis opcional** (`synthesize=true`) por el **daemon** compartido. Si el daemon no responde, se entrega el contexto crudo y se marca como tal: jamás se finge una síntesis.
3. **Etiquetas honestas**: `ORACLE CONTEXT (raw)` frente a `ORACLE SYNTHESIS (lossy)` con lista de fuentes. El score se rotula `cos` porque el orden lo manda el recall híbrido/hojas, no el coseno.
4. **Contrato de `limit`**: el enrutado por hoja corta a `limit` y Oracle corta a 3 por colección; la cascada evocativa sigue disponible para otros llamantes.
**Alternatives**: (a) arreglar solo el lazy-load — habría cargado un segundo GGUF en el backend MCP con riesgo de OOM junto al sueño; (b) mantener la síntesis por defecto con el daemon — sigue siendo redundante para un consumidor que ya es un LLM y oculta las fuentes; (c) devolver todo lo que saque el recall — el dossier dejaba de tener tamaño predecible.
**Rationale / Evidence**: prueba real por el socket tras reiniciar `redpill-mcp`: inbox `cd1428e2` con `ORACLE CONTEXT (raw) — 6 fragmento(s)` (3+3), ids y fechas, GPU a 48 MiB (sin carga in-process). `tests/test_swarm_agents.py` cubre modo crudo, síntesis opcional, fallo del daemon, formato y recorte; `tests/test_memory_leaf_limit.py` fija el contrato del límite. 121 tests en verde.
**Consequences**: desaparecen las «noticias fantasma» del inbox; el dossier deja ver la calidad del recall (por ejemplo, una consulta de sueño devuelve primero una nota de NB-001 por la pata keyword: ahora visible, no disfrazada de síntesis). La síntesis queda como modo explícito para minions con ventana corta. Si el recall híbrido sigue primando coincidencias de palabra sobre semántica, es el siguiente ajuste (no este).

## [AD-138] El aviso del coro despierta con el titular; el detalle se lee en el inbox
**Date**: 2026-11-26
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: `MinionInbox.drop_report` publicaba `raw_content[:600]` como `notify` al alma. Con el dossier de Oracle, un aviso de 6 fragmentos llegaba al coro como un muro de 600 caracteres (hilo E-1661d4) y se leía como un mensaje del sistema. El aviso nació para despertar, no para transportar el informe.
**Decision**: el cuerpo del `notify` es el **primer renglón** del informe (≤180 chars, con elipsis) + `· inbox <event_id>`. El contenido íntegro permanece en la fila del inbox. `JobRunner` sigue excluido del hook genérico porque emite su propio aviso.
**Alternatives**: (a) `notify=False` para Oracle — el alma no se enteraría; (b) un aviso con el título del hilo — se pierde el event id; (c) seguir con 600 chars — el ruido que motivó el cambio.
**Rationale / Evidence**: hilo `E-16a5eb` tras el cambio: 92 chars, `[MinionInbox] OracleMinion · success: ORACLE CONTEXT (raw) — 6 fragmento(s) · inbox 8c1ceb45`; la fila del inbox conserva 4.346 chars. 70 tests de inbox/coro en verde.
**Consequences**: el coro deja de ser un canal de lectura; el aviso dice qué llegó y dónde. Los informes largos (dossier, logs) se consultan en el inbox con su `event_id`.

## [AD-139] El `d2` del 27B no era del modelo: era el tope de tokens del banco
**Date**: 2026-11-26
**Status**: ACCEPTED & IMPLEMENTED (ficha corregida; veredicto pendiente de re-medir).
**Context**: `bench_hard` publicó para Bonsai 2.5 27B «ventana 3/6, `d2` 0/3 a 900 s» y «se degrada con el uso: p50 46→48→256 s, compatible con throttling térmico». Ambas conclusiones se usaron para el veredicto «el 2.5 no desplaza a Spark». Diagnóstico pedido antes de aceptarlo.
**Decision**:
1. **Causa raíz**: el banco lanzaba `max_tokens=2048` con `--reasoning-budget=2048`. El modelo piensa en `reasoning_content`; al llegar al presupuesto se le cierra el razonamiento **en el mismo token** en que se agota el cap, así que no le queda margen para la respuesta: `finish_reason: length` y `content` vacío. No hay cuelgue. Medido in-process: `d2` con ese cap termina en **103 s**, no en 900.
2. **`d2` es resoluble**: con `--reasoning-budget 2048` y `max_tokens 6144` (args del banco, seed 42, T0.7) → **3/3 `TAG-A1`**, 2.054 tokens (2.048 de razonamiento + 6 de respuesta), 113–147 s a 18,2 tok/s.
3. **No hay degradación térmica**: tres pasadas idénticas dan 29,1 · 29,0 · 28,9 tok/s, GPU 45–48 °C. El 46/48/256 del banco era el contenedor y el cap, no el silicio.
4. **Regla para el banco**: con modelos que piensan, `max_tokens` = presupuesto de razonamiento **+ margen de respuesta**; nunca igual. La ficha del 27B queda corregida y el `max_tokens 2048` anotado como artefacto.
5. **El veredicto no se cambia aquí**: «el 2.5 no desplaza a Spark» se mantiene, pero su motivo ya no puede ser «pierde ventana» —con el cap sano ese bloque sería 6/6 frente a 4/6—. Re-tomar exige re-correr el brazo con el tope sano (n=3) y sigue en pie la latencia (p50 ×3) y el contrato.
**Alternatives**: (a) atribuirlo al modelo — es lo que decía la ficha y es falso; (b) subir el `max_tokens` del banco y volver a publicar sin más — la comparación con 9B y Spark dejaría de ser la misma vara, así que la corrección se documenta y la re-medición se decide aparte; (c) bajar el presupuesto de razonamiento a 512 — cambia lo que se mide y no prueba nada del modelo.
**Rationale / Evidence**: cuatro sondas (`RuntimeServer`, mismo GGUF y build `b12178`): 512 tokens con cap 512 → `length` sin respuesta (y 29 tok/s estables ×3); cap 2048 con T0.7 (ajustes del banco) → 103 s, `length`, sin respuesta; cap 6144 → `TAG-A1` en 4.102 tokens y 262 s; args del banco + cap 6144 → 3/3. Tareas cortas: `b1` responde en **1957/2048** (91 de margen: explica el «a veces pasa»), `e1` se queda en 2048 sin respuesta, `c1` responde en 302.
**Consequences**: la ficha del 27B pasa a decir la verdad medida; queda una nota de revisión sobre el bloque `ventana` del veredicto. Dato de coste para elegir contexto: **29–31 tok/s a 24.576** vs **18,2 tok/s a 32.768** (−40 %) con el mismo KV `q8_0`, y `d2` son 16.825 tokens de prompt (con n_ctx 24.576 y max_tokens 8.192 no caben: 25.017 > 24.576). Hallazgo lateral: `RuntimeServer._build_command` no aplica `profile.extra_server_args` (el daemon y `providers` los pasan explícitamente; `needle_window` no) — latente, sin arreglar aquí.

**Corrección (2026-11-26, mismo día)**: el punto 1 —«el banco lanzaba
`max_tokens=2048` con `--reasoning-budget=2048`»— describe un par que existe en
`run_minion` y en el perfil base, **no** el de la tabla publicada. Aquella tabla es
el brazo `dokime`, que ejecuta la CLI de Pi y no pasa por el `--max-tokens` de
`bench_hard`: su tope sale del `models.json` de la caja, que hoy no declara ninguno
y sólo lista `spark`. Consecuencia: el `d2` 0/3 a 900 s **no queda explicado** por
este AD. Lo que sigue probado es el **mecanismo** (cap sin margen tras el
razonamiento → `content` vacío, medido in-process) y que el 27B resuelve `d2`
cuando lo tiene. La atribución del síntoma publicado queda abierta; ver AD-141.

## [AD-140] El perfil manda: `RuntimeServer` aplica `profile.extra_server_args`
**Date**: 2026-11-26
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: `RuntimeServer._build_command` construía el argv desde el perfil (modelo, ctx, KV, tiers de VRAM, `reasoning_budget`) pero **no** aplicaba `profile.extra_server_args`, que es donde vive la identidad de comportamiento de un modelo: `--min-p 0` (llama.cpp pone 0.05 por defecto) y, en el carril de destilado, `--reasoning off --reasoning-budget 0`. Los dos llamantes principales (`local_backend` y `providers._fork`) los pasan explícitamente, así que hoy el carril `distill` no está roto; pero la divergencia es latente: `scripts/needle_window.py` y cualquier `RuntimeServer(perfil)` directo arrancaban un perfil «thinking off» **pensando**, sin aviso y sin síntoma visible (la respuesta sigue saliendo; lo que cambia es que se come el presupuesto).
**Decision**:
1. `_build_command` concatena `profile.extra_server_args` **y después** `self.extra_args` del llamante. Orden deliberado: llama.cpp se queda con la última aparición de un flag repetido, así que el llamante conserva la última palabra.
2. No se deduplica ni se filtran flags: es suma de argv, no política.
3. Se respetan las dos redes de seguridad existentes sin sustituirlas: el `--reasoning-budget` del campo `reasoning_budget` y el aviso de `local_backend` cuando el perfil declara thinking off sin el flag.
**Alternatives**: (a) dejar que cada llamante pase los flags — es el estado actual y ya hay uno que no lo hace; (b) deduplicar quedándose con el llamante — obliga a parsear el argv para algo que el orden ya resuelve; (c) inyectar `--reasoning off` cuando `thinking: off` — duplica el juicio de `local_backend` y mete política en el constructor de argv.
**Rationale / Evidence**: prueba real por perfil resuelto — `bonsai_25_27b_distill` → `--reasoning off --reasoning-budget 0 --min-p 0`; `bonsai_25_27b` → `--reasoning-budget 4096 --min-p 0`. Tests nuevos: los extras del perfil llegan al argv, y con flag repetido gana el del llamante por ir después. 34 tests en verde (`test_runtime_server`, `test_local_backend`).
**Consequences**: un perfil ya no puede arrancar «desobedeciéndose a sí mismo» por la vía que sea. `needle_window` y futuros llamantes quedan cubiertos sin cambios. El test de `--reasoning-budget` del perfil sigue pasando: el campo y los extras conviven.

## [AD-141] Re-medido el 27B con el tope sano: 91,7 % y cero timeouts
**Date**: 2026-11-26
**Status**: REFUTADA — el brazo no era el mismo (corrección del 2026-11-26, mismo día).
**Context**: AD-139 demostró que el `d2` del 27B fallaba por `max_tokens` igual al presupuesto de razonamiento, no por el modelo. Faltaba re-correr el brazo entero con el tope sano para saber cuánto del 80,6 % publicado era artefacto.
**Decision**: se re-corre el brazo `minion` del 27B con **una sola variable cambiada**: `max_tokens 2048 → 6144`. Mismo servidor (prism `b12178`, ctx 32.768, KV `q8_0`, `--reasoning-budget 2048`), mismo fixture, mismo `--timeout 300`, n=3, mismo brazo nulo.
**Result**: **33/36 = 91,7 % pass^1 y 91,7 % pass^3** (antes 80,6 % y 58,3 %), instrucción 66/72 (92 %), **p50 38,0 s** (antes 83,0), **p95 334,8 s** (antes 900,1), **0 timeouts** (antes 8). Pared total 2.078 s frente a 106 min de reloj de tareas. Todo pasa 3/3 **menos `d2`**, que no es medible por este arnés (500 del tool-call, AD-139). Los timeouts de la tercera repetición (`b1`, `c1`, `c3`, `e1` a 300 s) desaparecen: eran el cap cortando el razonamiento, no degradación.
**Alternatives**: (a) dar por bueno el 80,6 % — es lo que decía la ficha y era un artefacto; (b) cambiar también el `--reasoning-budget` — habría mezclado dos variables y no habría respuesta para «cuánto era el tope»; (c) medir solo `d2` — deja sin explicar los 5 timeouts de la tercera pasada.
**Rationale / Evidence**: `scratch/benchmarks/BENCHHARD_bonsai25_20261126-165145{,_SUMMARY.md}` (2.078 s, 72 filas, brazo nulo 0/36 → batería válida). El fallo de `d2` es `HTTP 500 Failed to parse tool call arguments` en las tres pasadas, con 261–384 s: el modelo intenta un heredoc con los 77.143 caracteres del prompt y el tope corta el JSON.
**Consequences**: el 27B deja de ser «el modelo inestable» del banco: es el que más pasa y el que peor latencia tiene. **El veredicto «no desplaza a Spark» queda suspendido, no ratificado**: los números de Spark (69,4 %) y del 9B (86,1 %) son de la corrida anterior —GPU con inquilinos y cap 2048—, así que la comparación pareada no existe. Re-tomarlo exige re-correr esos dos brazos con el mismo `max_tokens 6144`. Sobre el papel, con estos números, el 27B cumpliría la regla pactada (2 bloques con margen, sin regresión, p50 ×1,4 y p95 mejor), pero no se decide con mesas de distintas corridas.

**Corrección (2026-11-26, mismo día, horas después)**: **este AD no se sostiene**. `run_one` enruta `minion` a `run_minion` (local_minion, sólo `run_bash`) y **todo lo demás** —incluido `dokime`— a `run_pi` (la CLI de Pi). Las tres corridas publicadas son `dokime` (jsonl: `"arm": "dokime"`); la que llamé «re-medición» es `minion`. Por tanto el delta **no es una variable**: cambian el arnés y el tope a la vez, y el `--max-tokens` que añadí sólo afecta al brazo `minion` (el de Pi toma el suyo de `models.json`).

Lo que sí queda medido y es válido:
- El **brazo `minion`**, limpio y con el mismo servidor para los tres: 27B **91,7 %** (p50 38,0 s), 9B 72,2 % (7,9 s), Spark 63,9 % (8,2 s), cero timeouts los tres. Es una comparación nueva y coherente, no una re-medición de la publicada.
- El **mecanismo** del tope (AD-139): cap sin margen tras el razonamiento → `finish_reason: length` y `content` vacío.
- Que el 27B **sabe** resolver `d2` (3/3 directo, 4.102 tokens) y que en el brazo `minion` elige un heredoc que no cabe (500 del tool-call); el 9B, en el mismo arnés, pasa `d2` 6/6.

Lo que **no** queda medido: cuánto del 80,6 % publicado era el tope. Para saberlo hay que re-correr el brazo `dokime` con los tres modelos y un `models.json` versionado (id + `max_tokens` explícito). Hasta entonces el veredicto «no desplaza a Spark» sigue suspendido y sin base comparable. Lección para el próximo: **verificar qué brazo produjo la tabla antes de «re-correrla»**; el nombre del fichero dice el modelo, no el arnés.


## [AD-142] La tabla del banco no es una vara: el orden de las corridas pesa más que el modelo
**Date**: 2026-11-26
**Status**: ACCEPTED & IMPLEMENTED (medición y corrección de método).
**Context**: AD-141 se retiró por confundir brazos. Quedaba por ver qué explicaba la tabla publicada. Se re-corre el brazo **`dokime`** (Pi) de los tres modelos con la configuración **documentada y escrita por el banco**: `models.json` con `maxTokens: 16384` explícito (`write_pi_models`), prism `b12178`, ctx 32.768/65.536, KV `q8_0`, `--reasoning-budget 2048` (Spark 256), `--timeout 300`, GPU libre al arrancar.
**Result**:
| modelo | pass^1 publicado | pass^1 limpio | p50 publicado | p50 limpio | timeouts (pub → limpio) |
| --- | ---: | ---: | ---: | ---: | ---: |
| 27B | 80,6 % | **91,7 %** (33/36) | 83,0 s | **27,3 s** | 8 → 2 |
| 9B | 86,1 % | **86,1 %** (31/36) | **9,0 s** | **24,2 s** | 0 → 0 |
| Spark | 69,4 % | **86,1 %** (31/36) | 27,3 s | **21,9 s** | 4 → 2 |
`d2` en el brazo Pi limpio: 27B **2/3** (300 s y 633 s), 9B 3/3 (20–34 s), Spark 3/3 (una a 663 s). Todos los fallos publicados del 27B eran timeouts de 300 s; en la corrida limpia quedan dos `c3`.
**Decision**: la tabla publicada **se retira como vara de comparación**. Con el mismo binario y el mismo modelo, el p50 varía **×2,7 en el 9B** (9,0 → 24,2 s) y **×3 en el 27B** (83,0 → 27,3 s) entre corridas. Un factor 3 se come cualquier diferencia de 5 puntos, y en la corrida publicada el 27B fue el último (tras ~2 h de carga) mientras el 9B fue el primero. El orden confunde modelo con estado de la máquina.
**Alternatives**: (a) quedarse con la tabla limpia y decidir — también es una sola ordenación, ahora favoreciendo al 27B por ir primero; (b) repetir hasta que coincidan — sin controlar el estado, es cara y ciega; (c) promediar las dos — mezcla estados distintos sin medirlos.
**Rationale / Evidence**: `scratch/benchmarks/BENCHHARD_{bonsai25_20261126-182447,bonsai9_20261126-192715,spark_20261126-194201}` frente a las del 25-nov; las listas de fallo coinciden en tarea y comprobación, cambia el tiempo. 9B: mismos 31/36 con p50 ×2,7 → la varianza es del entorno, no del modelo.
**Consequences**: el veredicto «no desplaza a Spark» **se retira como conclusión medida** (ni se ratifica ni se revoca): lo que hay es empate técnico en calidad (91,7 / 86,1 / 86,1) con tres perfiles de latencia. Para decidir hace falta cambiar el diseño: **intercalar** los brazos por tarea y trial, registrar temperatura y estado de la GPU por pasada, y repetir en frío. Eso es trabajo del banco, no del modelo.

## [AD-143] El nocturno no finge éxito: aplaza si no cabe el modelo y aparta el desk ocioso
**Date**: 2026-11-27
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: el ciclo `8a315ef2` (03:00) cerró `dag 80/80 · success` sin destilar ni anotar nada: 30 sesiones × 2 fases, cada una en ~13 s. El daemon no podía cargar `bonsai_25_27b_distill` porque el desk legítimo (`dokime-llama`, Spark a ctx 65.536) retenía 4.366 MiB; el tier de GPU pedía 7 GB con 3,2 GB libres y `RuntimeServer` devolvía **503** en cada paso. `llm_available()` sólo miraba `/v1/models` (200), así que el pase contaba «fallos de trabajo», no se aplazaba y el DAG no distinguía una etapa degradada de una completada.
**Decision**:
1. Un `503`/«VRAM insuficiente»/«no usable device» del daemon es **entorno**, no un fallo de la sesión (`_is_llm_connection_error`). En el fan-out de una sola sesión (`--target`) un solo fallo basta para abortar; no hay «3 consecutivos» que esperar.
2. El pase sale con `RP_DEFER_EXIT_CODE` (por defecto **77**) y escribe `deferred` + `reason` en `memento_agentic_state.json`. El DAG convierte ese rc en `JobDeferred` (`defer_exit_code` por etapa); un fallo real sale 1 para que quede registrado.
3. `requires_gpu` por etapa y umbral **por perfil**: `ModelRegistry.plan_kv_cache` da la VRAM del modelo del `llm.task` (plan KV más degradado), con `min_vram_mb` del payload como override.
4. **Fase 0 de arbitraje**: si aun así falta VRAM y el desk está ocioso (`gpu_desk_idle_s`, medido por la última marca de tiempo de su log), `core/gpu_desk.py` lo para; `dag.teardown` lo arranca en cualquier salida —deferral incluido— salvo que el job siga `PROCESSING`/`PAUSING`. Opt-in por receta (`gpu_desk_preempt`): el banco que mide el desk no la lleva.
**Alternatives**: (a) dejar la salida limpia y sólo anotar el fallo — el DAG seguiría diciendo `success`; (b) convertir el daemon en un proveedor único con cola y enrutado para todo (desk, bench, sueño) — exige exponerlo a `dokime-net`, cambia el objeto medido del bench y aun así no caben dos modelos en 8 GB; (c) un broker de leases con prioridad y heartbeats — es el destino si hay varios inquilinos simultáneos, pero hoy hay un Operador y una GPU serializada.
**Rationale / Evidence**: journal del daemon (503 con `ningún KV cabe a ctx=16384` en cada paso, 03:00–03:13) y checkpoint del job (60 hojas `success`, `failed: 0`). Prueba aislada del swap: `task: distill` → `task: annotate` seguidos = **200 y 200** (8,6 s y 2,4 s, con descarga/carga dentro), así que el 503 no era una carrera de cambio de modelo. Flujo real de recuperación: job `8fe2f0ad` → 1 sesión (883 pasos), **63 fragmentos**, `engine: bonsai_25_27b`, 0 degradados; el desk volvió con el job hijo `5bf7348b`.
**Consequences**: el sueño ya no puede completar un ciclo sin producir memoria en silencio. Si el desk está en uso activo, el ciclo se aplaza (correcto) en vez de matarlo. Queda abierto el annotate de la sesión larga: K2 trunca a 2048 tokens (`finish_reason=length`) y el pase descarta el JSON; no es el swap ni la VRAM.

## [AD-144] El presupuesto de annotate es dinámico: crece con el split y se recorta al contexto
**Date**: 2026-11-27
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: `annotate` no trocea por caracteres (solo `distill`, a `MEMENTO_FRAGMENT_MAX_CHARS=8000`): sus unidades son los splits de `memento/`, cuyo tamaño decide el renderer. Medido sobre 4.641 splits: **p50 12.224 chars, p90 14.321, p99 24.107**; **4.012 superan los 8.000** y 77 los 20.000. El presupuesto de salida era un **fijo de 2048** (`task_profiles.annotate`), así que un split grande podía truncar el array de ideas (`finish_reason=length`). Peor: si el array cerraba por casualidad, el pase aceptaba la respuesta incompleta y sólo dejaba un warning.
**Decision**:
1. `annotate_max_tokens(chars)` = base de la task + 1 token por cada ~8 chars por encima de 8.000, con techo `MEMENTO_ANNOTATE_MAX_TOKENS_CEILING` (4.096) y recorte al hueco real del contexto (`n_ctx − prompt estimado a 3,0 chars/token − 256`). Ejemplos con K2 (n_ctx 10.240, base 2.048): 12k → 2.548; 16,6k → 3.123; 20k → 3.254.
2. `http_transport` reintenta **una vez** con un 50 % más de margen si `finish_reason=length`, y deja el flag `last_truncated()`.
3. `_ideas_or_raise` aborta si el transporte truncó, **aunque el JSON haya cerrado**: nunca se descartan ideas en silencio.
**Alternatives**: (a) trocear también annotate a 8.000 chars — duplicaría las llamadas (casi todos los splits superan 8k) y obligaría a rediseñar las claves del parcial (`_partial.json` por rango de mensajes); el techo de annotate del nocturno son 40 min y hoy la sesión grande ya consume buena parte; (b) subir el fijo a 4096 para todos — paga el coste en las unidades pequeñas y sigue sin respuesta para las densas; (c) dejar 2048 y reintentar sólo al fallar — mantiene el truncado como camino normal.
**Rationale / Evidence**: sonda in-process sobre el split más grande de `ses_f839399b` (16.593 chars, prompt 21.680): con 2048 termina en **813 tokens** (5 ideas) y con 4096 en 775 (5 ideas) — el modelo necesita ~800, no el tope. El truncado observado el 27-11 era un outlier denso; el margen dinámico lo cubre sin duplicar llamadas. Densidad medida: 21.680 chars → 7.226 tokens de prompt (3,0 chars/token).
**Consequences**: el fijo deja de ser una apuesta; el coste sólo sube en splits grandes y el pase falla ruidosamente antes de podar. Si aparecen splits donde ni el techo cabe (prompt > contexto), el siguiente paso es trocear annotate con claves de parcial por sub-rango — queda como deuda, no como decisión pendiente.

## [AD-145] Admisión de modelos por carril: el contexto se deriva del tamaño de unidad real
**Date**: 2026-11-27
**Status**: ACCEPTED & IMPLEMENTED (contrato escrito; el gate automático queda como deuda).
**Context**: el Operador pidió que, la próxima vez que aparezca un modelo o versión candidata a `distill` o `annotate`, existan **requisitos mínimos por escrito**. Al buscarlos: la relación contexto↔fragmento solo estaba como nota de diseño en `DISTILLER_SELECTION.md` (Granite 10.240 ↔ 8.000 chars) y en una tabla de `RFC_002_PHASE4_DESIGN.md`; **ningún carril validaba** el `n_ctx` del modelo, y `annotate` no trocea (unidades = splits, p50 12,2k / p99 24,1k) con un tope silencioso de 20.000 chars en `_fit_prompt`. Un modelo podía entrar «porque carga» y degradar la memoria sin que nada lo dijera.
**Decision**: se escribe `docs/TECHNICAL/COGNITIVE/MODEL_ADMISSION.md` como contrato:
1. **Regla de contexto**: `n_ctx_min = ceil(chars_unidad_max / 2,5) + max_tokens_salida + 512`, evaluada con el tamaño de unidad que el carril usa de verdad.
2. **Exigencias derivadas**: `distill` 8.000 chars → **6.144**; `annotate` con splits enteros (20.000) → **12.800**; `annotate` troceado a 8.000 → **6.144**.
3. **Memoria**: GPU-only (`device_fallback: ["gpu"]`), footprint declarado y medido con `kv_ceiling.py`.
4. **Contrato y calidad**: 0 truncados en el peor caso; sin regresión frente al titular con el mismo fixture (`distiller_fidelity.py`/`distiller_bakeoff.py` para distill, `bench_annotate.py` para annotate); voz y work/social.
5. **Procedimiento y registro**: medir, correr el peor caso end-to-end y dejar veredicto explícito en la ficha del modelo.
**Result**: con el contrato aplicado, **`k2_horizon_7b` no es admisible para `annotate` sin trocear** a `n_ctx` 10.240 (el p99 de 24,1k necesita 12.800). Dos salidas: trocear annotate a 8.000 (contrato de distill) o subir el perfil del juez a ≥12.800. El titular de distill (2.5 27B a 24.576) cumple.
**Alternatives**: (a) dejar la nota de diseño y confiar en la revisión humana — es lo que había y no detectó que annotate vivía al 99 % del contexto; (b) un gate solo en runtime — sin umbrales escritos, el número sería otra constante sin dueño; (c) exigir `n_ctx` por modelo sin fórmula — no escala a versiones nuevas.
**Rationale / Evidence**: splits medidos (4.641: p50 12.224, p90 14.321, p99 24.107; 4.012 > 8.000); densidad medida en K2 (21.680 chars → 7.226 tokens de prompt, 3,0 chars/token); sonda al split mayor (16.593 chars → 813 tokens de salida, 5 ideas).
**Consequences**: el próximo candidato se evalúa con el tamaño real y en GPU, no con un fixture de juguete, y el veredicto queda en su ficha. El **gate automático** (doctor/preflight que rechace un perfil con `n_ctx < n_ctx_min`) queda pendiente; hoy el contrato es humano y verificable con los instrumentos citados.

**Corrección (2026-11-27, mismo día)**: el Operador afina el contrato — **no basta con que K2 quepa a ≥12.800; tiene que destilar bien a ese contexto**. Un modelo puede cargar a más contexto y empeorar (atención diluida, KV más larga, más ruido) sin un solo truncado. La admisión queda con **dos puertas obligatorias**: (a) cabe (`n_ctx ≥ n_ctx_min`) y (b) **produce memoria de calidad a ese contexto**, medida A/B (contexto vigente vs candidato, N=3) con unidades reales p50/p90/p99: contrato válido, 0 truncados, cobertura de ideas/notas, work/social, 1ª persona sin deixis y 0 invenciones en una muestra de 5 notas. Subir K2 a 16.384 es una **hipótesis hasta que exista esa tabla**; hoy no es admisible para annotate sin trocear.

## [AD-146] annotate trocea en partes similares: medido, subir el contexto no sirve
**Date**: 2026-11-27
**Status**: ACCEPTED & IMPLEMENTED.
**Context**: tras AD-145 el Operador pidió medir, no suponer: K2 tenía que **destilar bien a ≥12.800**, no solo caber. Se corrió un A/B/C con el extractor real de annotate (prompts v3, transporte y presupuesto de producción, GPU, desk pausado) sobre **unidades reales** del árbol: p50 12.224, p90 14.321 y **p99 24.107 chars**, N=3 repeticiones × 2 prompts (work + social). Brazos: **A** K2 a 10.240 · **B** K2 a 16.384 · **C** K2 a 10.240 con el split troceado a ≤8.000 en partes similares. Instrumento: `scripts/annotate_context_ab.py` (queda como banco reproducible de admisión).
**Result (medianas de 3 reps; notas por unidad = work + social + todos los trozos)**:

| Unidad | A (10.240) | B (16.384) | C (trozos ≤8k) |
|---|---:|---:|---:|
| p50 (12.224) | 19 notas · 66 s · 0 err | 12 · 63 s · 0 err | 13 · 71 s · 0 err |
| p90 (14.321) | 11 notas · 66 s · 0 err | 12 · 115 s · 0 err | 15 · 86 s · 0 err |
| **p99 (24.107)** | **0 · 6/6 `PromptTooLongError`** | **0 · 6/6 `ReadTimeout` (360 s/unidad)** | **29 notas · 272 s · 0 err** |

- A no puede servir el p99: el prompt completo son 29.194 chars y el hueco del contexto (10.240 − salida) no llega. Antes se recortaba a 20.000 en silencio (ver AD-145); ahora falla visible.
- B **tampoco**: con el prompt completo (≈7.800 tokens) + 4.061 de salida, la primera llamada no terminó en el watchdog de 180 s y las siguientes (servidor de un solo slot) quedaron encoladas y expiraron. 360 s por unidad y cero notas.
- C completa las tres unidades sin errores, con JSON cerrado (`finish_reason=stop`) y notas coherentes (revisadas a mano: sin invenciones; mismas ideas que A en p50/p90, sin la duplicación work→social que inflaba el conteo de A). Tamaños reales del p99: 5.793 / 6.355 / 5.870 / 6.089 chars (desviación máx. 8 %).
**Decision**:
1. `annotate` trocea cada split con `fragments.balanced_chunks`: `k = ceil(chars / MEMENTO_ANNOTATE_CHUNK_CHARS)` trozos que apuntan a `chars/k`, corte en cabecera de turno (`## `) lo más cerca posible del ideal, **ninguno > 8.000 y sin residual** (9000 → 4500+4500, no 8000+1000).
2. K2 se queda a **10.240**; el perfil `k2_horizon_7b_ctx16` del experimento se retira. Subir contexto no compra calidad y rompe el watchdog.
3. El tope de prompt de `http_transport` sale del contexto (`(n_ctx − max_tokens − 512) × 3,5`) y **lanza `PromptTooLongError`** en vez de recortar en silencio.
4. El flag de truncado refleja el **último intento**: si el reintento con +50 % termina en `stop`, el pase no aborta (antes un truncado recuperado contaba como fallo).
5. El troceo entra en `annotate_prompt_version` (`chunk=8000`): cambiar el tope invalida el reuso y obliga a re-anotar. Es intencional.
**Alternatives**: (a) subir K2 a 16.384 — medido: no completa el p99 y cuesta +75 % en p90 sin ganar notas; (b) trocear con solape de mensajes — duplica ideas y llamadas; el corte ya cae en cabecera de turno y el dedup P1-A absorbe solapes si algún día se añaden; (c) mantener el split entero y subir el watchdog — alarga el pase y no arregla la cola de splits >20k.
**Consequences**: el coste de annotate **se duplica** en el 86 % de splits (>8.000 chars): 2 trozos × 2 prompts = 4 llamadas por split. Con el techo de 40 min del nocturno eso aprieta; el siguiente lever es la fusión work+social en una llamada (`MEMENTO_ANNOTATE_SINGLE_CALL_ENABLED`, ya implementada y probada) o subir el techo, no volver al split entero. El corpus queda stale por el cambio de firma y se re-anota en las próximas noches.


## [AD-147] La fusión work+social era un bucle de K2, no falta de presupuesto
**Date**: 2026-11-27
**Status**: ACEPTADO & IMPLEMENTADO (fusión ON con repeat_penalty).
**Context**: tras AD-146 el coste de annotate se duplica (2 trozos × 2 prompts). El Operador pidió activar la fusión work+social (`MEMENTO_ANNOTATE_SINGLE_CALL_ENABLED`) para compensarlo. La primera corrida real falló: truncados en el primer split, también con dos llamadas. El diagnóstico inicial («el combinado pide el doble de salida») era incompleto.
**Diagnóstico (K2, trozo real de 6.658 chars)**: con 4.096 tokens el modelo **repite la misma idea** hasta agotar el presupuesto — en la salida hay `{` ×24, `"relics": 3` ×22, `"significance": 0.85` ×21. No necesita 4.000 tokens: necesita que alguien corte el bucle. Es una patología de repetición, no volumen.
**Medición**:
- `repeat_penalty=1.1` → el mismo trozo termina en **1.066 tokens / 7 ideas / 35 s** (1.15 → 950 / 6 / 31,5 s).
- Con el prompt **combinado** y rp=1.1: **8/8 llamadas** en trozos reales densos (5,8–7,3k) terminan en `stop`, 4–14 ideas, 44–153 s; dos necesitaron el reintento a 3.072 (2.561 tokens).
- Con el prompt de **work** solo, el mismo trozo entró en bucle **dos veces** (2.048 y 3.072), incluso con rp: la fusión es más estable aquí, no menos.
- **1.15** (no 1.1): el split 025 (trozo de 6,6k) volvió a engancharse con 1.1; con 1.15 pasó una vez, pero el bucle es estocástico y volvió a aparecer en la corrida.
- **Reintento con temperatura 0,3**: el corte no siempre se rompe con más presupuesto (4.096 seguía en bucle); con 0,3 en el reintento los dos trozos del split 025 completan (9 y 11 ideas, 1.278 y 1.722 tokens, 0 truncados). El primer intento sigue a 0,1.
- Subiendo el suelo del combinado a **3.072** (en vez de 2.048), los dos trozos que reintentaban terminan al **primer intento**: 2.184/2.321 tokens, 11/12 ideas, 73/75 s.
**Decision**:
1. `MEMENTO_ANNOTATE_REPEAT_PENALTY=1.15` y `REPEAT_LAST_N=256`, enviados **por request** solo en annotate (el daemon no aplica el `sampling` del perfil a las peticiones con task).
2. El prompt combinado arranca con **3.072** de salida (techo 4.096); el reintento se recorta al techo.
3. Fusión **ON** para la sesión grande: 1 llamada por trozo en vez de 2.
**Alternatives**: (a) dos llamadas — el prompt de work es el que más se engancha al bucle en este contenido; (b) subir el watchdog — el bucle quema minutos y no garantiza parar; (c) trozos más pequeños — no ataca la repetición y multiplica llamadas.
**Rationale / Evidence**: la salida patológica está medida (objetos repetidos); el sampler del perfil lleva `top_p/top_k/min_p` y no `repeat_penalty`, y el daemon no lo aplica a peticiones con task. El bucle también explica el fallo del combinado a 4.096/6.144 (AD-147 previo, corregido aquí).
**Consequences**: annotate vuelve a ~1 llamada por trozo (la mitad que con 2 prompts), con llamadas de 45–75 s; el coste neto queda parecido al de 2 llamadas, pero sin abortos. La calidad de la fusión con K2 se valida con la corrida de la sesión grande (notas, rutas, voz). Si el bucle reaparece en otro contenido, el siguiente lever es subir rp a 1.15 o detectar repetición en cliente.

## [AD-148] Pase de títulos separado: una tarea, un modelo pequeño, reanudable
**Date**: 2026-11-27
**Status**: DISEÑO ACEPTADO (implementación pendiente de la matriz de modelos).
**Context**: la cata del annotate de la sesión grande (973 ideas) encontró 31–34 notas (~4 %) con el **título copiado de los ejemplos del prompt v3** ("Volvió a preguntar por el sueño…", "El compactor marcaba…", "TELEGRAM_COMPACTOR…", "jersey rojo") pegados a notas que hablan de otra cosa. El texto de la nota era fiel; el título —la clave de recall— no. Causa: el prompt de extracción mezcla dos tareas (resumir y nombrar) y usa ejemplos concretos que K2 reutiliza. Propuesta del Operador: separar el título en un pase propio, con un modelo pequeño de síntesis y batches, a partir del texto de la nota (que ya es autocontenido).
**Decision**:
1. **Fase `titles`** en el `chronicle`, después de `memento-annotate` y **antes de `memento-reconcile`** (los títulos son los stems; reconciliar antes dejaría puntos con el stem viejo). Fan-out por sesión, `timeout: 900`, `on_fail: warn`.
2. **El prompt de extracción deja de pedir título**: fuera la sección TITLE y el campo `"title"` del esquema. La nota se escribe con un nombre provisional (`NNN-<tema>`) y el pase de títulos la renombra. El dedup P1-A pasa a usar solo el texto (hay que re-medir el umbral 0,6 sin la señal del título).
3. **Rol `titles`** en `task_profiles.yaml` (temperature 0,2, thinking off) con un modelo pequeño; requisitos en `MODEL_ADMISSION.md` § `titles`: n_ctx ≥ 8.192 para batches de 24, ≤3 GB de pesos, JSON cerrado, 0 títulos de ejemplo/inventados/repetidos, español, ≤80 chars, y la sesión media (≈100 notas) en ≤15 min.
4. **Reanudable e idempotente**: `annotate/_titles.json` como checkpoint por nota (`text_hash` + título nuevo + nombre actual); `title_version` (prompt+modelo+params) sellado en el `_meta` y en el frontmatter. Una nota se re-titula si cambió su texto (`text_hash`) o la versión. Los **renombrados se aplican en bloque al final**, nunca a medias; si el proceso muere, el árbol queda con los nombres viejos y el pase reanuda.
5. **`--phase titles`** en la CLI (target único o árbol) para re-titular tras cambiar el prompt o el modelo sin tocar las notas.
**Matriz (2026-11-27, 24 notas reales, batches de 12)**:

| Modelo | Válidos | s/batch | 935 notas | Veredicto |
|---|---:|---:|---:|---|
| **Bonsai 2-9B** | 24/24 | 5,8 | **7,5 min** | **Elegido**: títulos específicos (“Crash tras 71 sesiones: marcados agentic perdidos”) |
| tiny-aya-water | 24/24 | 3,9 | 5,1 min | Alternativa validada (europeas); algo más genérica |
| Spark 4B | 0/24 | 11 | 14 min | Falla el JSON a 512 tokens: descartado |

**Implementado (2026-11-27)**:
- Fase `memento-titles` en `chronicle` (entre `memento-annotate` y `memento-reconcile`), `--phase titles` en la CLI y `src/red_pill/memento/agentic/titles.py`.
- Gate `no_title` en `ascension.py`: una nota de annotate sin `title`/`title_version` no asciende (contador `rechazados_por_titulo`).
- Prompts v3 de annotate sin la sección TITLE ni el campo `title` (~25-30 % más cortos); la nota nace con título provisional y `title_version: ""`.
- `MEMENTO_TITLES_BATCH=12`; tarea `titles` con `bonsai_2_9b`.
- Checkpoint `_titles.json` por `text_hash`, renombrado con contador anti-colisión, re-titulado si cambia el texto o la versión.
- **Longitud: 80 blando, 120 duro, sin truncar** (28-11): el prompt pide ≤80; hasta 120 se acepta tal cual; por encima de 120 se lanza `TitleTooLongError` (fallo visible, no recorte). Re-titulado completo de la sesión: máx **115**, 69 títulos >80, 8 >100, 0 >120, 983/983 tituladas.
- Presupuesto: `chronicle.deadline_minutes` 85 → **180**; `nightly.max_step_minutes` 420 → **600**; `annotate.timeout` 5400 → **7200**.
- Presupuesto medido: el pase de títulos cuesta **~5-8 min por sesión grande** (~0,8 min por sesión media), ~6-8 % del annotate.

**Pendiente**: re-medir el dedup P1-A sin la señal del título (hoy usa `texto + título`; con el título vacío la contención cambia) y validar la calidad del re-titulado masivo del corpus existente.

## [AD-149] Slots paralelos por perfil (`num_parallel`) y concurrencia de títulos
**Date**: 2026-11-27
**Status**: IMPLEMENTADO (medido en servidor manual; el daemon aplica el cambio al reiniciarse).
**Context**: el Operador preguntó si lanzar dos instancias del mismo modelo y repartir batches hace la inferencia en paralelo. No es la forma: dos instancias duplican pesos y compiten por el mismo ancho de banda. La forma correcta es **un servidor con N slots** (`-np N`): una copia de pesos, KV total repartido y decode batcheado. `-np` era un `1` hardcodeado en `RuntimeServer._build_command`.
**Implementación**: `num_parallel` por perfil (`hardware_affinity.num_parallel`, default 1) → `-np N`; `MEMENTO_TITLES_CONCURRENCY` (4) envía 4 batches de títulos en vuelo con `ThreadPoolExecutor`, checkpoint en el hilo principal. `bonsai_2_9b` queda con `num_parallel: 4`.
**Medición (servidor manual, Bonsai 2-9B, 4 batches × 12 notas, `-c 32768`, q8_0)**:

| Slots | VRAM | 4 batches concurrentes | Speedup vs secuencial |
|---:|---:|---:|---:|
| 1 | 2.834 MB | 11,0 s | 1,24× |
| 2 | 2.868 MB | 6,4 s | 2,12× |
| **4** | **2.960 MB** | **5,0 s** | **2,58×** |
| 6 | 3.076 MB | 5,0 s | 2,64× |
| 8 | 3.172 MB | 4,5 s | 2,88× |
| 12 | 3.408 MB | 19,9 s (12 batches) | — (173 tok/s) |

- VRAM por slot: **~50 MB**; los pesos (1,9 GB) y el KV total (`-c`) no se multiplican. Con 4 slots, cada uno recibe 8k de contexto; suficiente para batches de 12 notas (~2k).
- A partir de 4 slots la ganancia se aplana (ancho de banda); 8/12 solo reducen el contexto por slot. **4 es el punto dulce** para títulos.
- `-np` es argumento de arranque: **no se cambia en caliente**, cuesta lo mismo que un cambio de modelo (unload/load). Como la fase de títulos ya cambia de modelo, el cambio va en ese mismo arranque.
**Consequences**: el pase de títulos baja de 5–8 min a **~2–3 min** por sesión grande; +130 MB de VRAM. El daemon actual sigue con el código viejo (`-np 1`) hasta que se reinicie; la concurrencia de peticiones se encola (sin romper nada) hasta entonces.

## [AD-150] El daemon suelta el lock durante la generación (solo HTTP con slots)
**Date**: 2026-11-27
**Status**: IMPLEMENTADO & MEDIDO.
**Context**: AD-149 dejó `-np 4` en Bonsai 2-9B y 2,36–2,76× medidos contra el servidor, pero por el daemon la ganancia se quedaba en **1,19×**. Causa: `/v1/chat/completions` (no-stream) hacía `async with manager.lock` durante **toda** la generación; el servidor con slots nunca veía peticiones concurrentes. El lock protege carga/cambio de modelo, no debería cubrir el decode.
**Decision**:
1. **Fast path** para peticiones del **mismo modelo** cuando el backend es HTTP (`ForkChatBackend.http_backend`) y el perfil declara `num_parallel > 1`: se resuelve/reserva bajo el lock (breve), se suelta y la generación corre fuera.
2. `in_flight` + evento `_idle`: el reaper (`check_idle`), `/v1/unload` y `preheat_device` esperan a que no haya generaciones en vuelo; un cambio de modelo espera (`wait_idle`) antes de tocar el backend.
3. **Los modelos en proceso** (`llama_cpp.Llama`) y el **streaming** mantienen el lock durante la generación: no son seguros en paralelo.
**Medición (Bonsai 2-9B, 4 batches de 12 notas, desk parado)**:
- Servidor directo: 26,5 s → 9,6 s (**2,76×**).
- A través del daemon: 28,5 s → 10,1 s (**2,83×**).
- Con el desk **arriba**: ~1,4× — el servidor se carga con tier 32k y menos buffers por la VRAM ocupada; la fase de títulos del nocturno para el desk (fase 0), así que producción ve ~2,8×.
**Consequences**: el pase de títulos baja de 5–8 min a **~2–3 min** por sesión grande. Annotate/K2 (`num_parallel=1`) no cambia; los modelos en proceso siguen serializados. Tests estáticos del daemon generado y del marcador HTTP.

## [AD-151] Una nota no se envuelve: frontmatter citado, parseo visible y guarda dura
**Date**: 2026-11-28
**Status**: IMPLEMENTADO & MEDIDO (reparadas las 34 notas de la sesión `f839399b`).
**Context**: el pase de títulos (AD-148) dejó **34 de 983 notas** con **doble frontmatter** en `~/.local/share/red-pill/memento/2026-09/opencode/opencode-ses_f839399b…/annotate/`. El cuerpo empezaba por `---` y la cabecera exterior solo tenía `title/title_version/title_engine`: las 34 habían perdido `session_id`, `source`, `scope`, `work_score`, `social_score` y `ascended` (21 campos). Cadena causal medida: (1) `fragments._frontmatter_block` citaba un `str` **solo si contenía `": "`**, así que un título que empieza por backtick (`` `_llm_available()` deriva… ``) o por comilla (`'Cenicienta' fue…`) se escribía crudo; (2) `yaml.safe_load` de ese bloque falla (**30 `ScannerError`** por backtick inicial —YAML 1.1 reserva `` ` `` y `@`— y **4 `ParserError`** por comilla inicial); (3) `titles._split_frontmatter` se tragaba la excepción y devolvía `({}, texto_completo)`; (4) `_write_note` envolvía ese texto entero en una cabecera nueva. Mismo patrón que los tres bugs de la víspera: **fallar en silencio prefiriendo perder datos a decir «no puedo»**.
**Decision**:
1. **`_frontmatter_block` cita todos los `str` con `json.dumps`** (JSON ⊂ YAML 1.2; `yaml.safe_load` lo lee idéntico). Se acaba la heurística del `": "`.
2. **`_split_frontmatter(text, path)` no devuelve el fichero entero**: si el bloque no parsea, fallback determinista que cita a mano la línea `title:` (el único campo que el pase necesita leer) y parsea el bloque completo —así se conserva el orden—; si aun así falla, **`FrontmatterError` con la ruta**.
3. **Guarda dura en `_write_note`**: `body.lstrip().startswith("---")` → `ValueError`. Nunca se envuelve un fichero entero. El pase de títulos **no toca** esas notas: las cuenta como `corrupt` (nuevo contador en `run_titles`) y sigue con el resto, con `logger.error`.
4. **Reparación idempotente** (`scripts/memento_repair_double_frontmatter.py`, `--dry-run`, backup en `/tmp/opencode/mem009-backup/`): detecta doble bloque, parsea el interior con el fallback, **fusiona interior + título sellado** (`title`/`title_version`/`title_engine` del exterior mandan), reescribe con `yaml.safe_dump` **mismo nombre y mismo cuerpo**. Las otras 949 no se tocan.
**Alternatives**: (a) citar solo cuando el escalar «parece raro» — otra heurística que volverá a fallar; (b) seguir devolviendo `({}, texto)` y confiar en que el llamante mire — es lo que produjo el daño; (c) arreglar las 34 a mano — no es reproducible ni verificable.
**Rationale / Evidence**:
- Diagnóstico propio: `983` notas, `34` dobles, `34` cabeceras sin los 21 campos del interior, `0` de 34 ascendidas → **Qdrant intacto** (no se tocó).
- Reparación: `34` reescritas, `949` saltadas, `0` dobles restantes, `34/34` cuerpos **byte-idénticos** al original (diff del cuerpo), `983` ficheros con **los mismos nombres**, `13/13` campos obligatorios presentes en las 34 (`session_id`, `scope`, `work_score`, `social_score`, `ascended` incluidos). `md5sum` antes/después: solo cambian los 34 del backup. Segunda pasada: `0` reescritas / `949` saltadas.
- `intensity`/`significance` normalizan su representación (`0.70` → `0.7`): mismo valor YAML, consecuencia de re-serializar.
- Tests: `tests/test_memento_frontmatter_safety.py` (19) — títulos con backtick, `": "`, `#`, comilla inicial y `- `; fallback de parseo; `FrontmatterError`; guarda de `_write_note`; pase de títulos que sella sin perder campos y no toca una nota corrupta; segunda pasada idempotente; script con `--dry-run` y reparación.
**Consequences**: ningún pase puede volver a perder la cabecera de una nota; una nota corrupta se queda quieta, visible en el log y en el registro de la sesión (`titles_corrupt`), y el gate no se cae si una nota no parsea (se queda fuera del cómputo con aviso). El corpus de la sesión `f839399b` queda con 983 notas válidas y 0 dobles, listo para el nocturno.

## [AD-152] Dedup P1-A: señal de texto, masa mínima y un gate que mide notas, no pares
**Date**: 2026-11-28
**Status**: IMPLEMENTADO & MEDIDO.
**Context**: el gate `dedup_policy` exigía `near_dups == 0` y no se podía satisfacer. Dos causas, medidas por separado:
1. **El 392 era un artefacto de la corrupción de AD-151**: `gating._notes_near_dups` separaba cabecera y cuerpo con un `split("\n---\n")` ingenuo, así que en las 34 notas corruptas el YAML interior contaba como texto. Con las 34 corruptas: **393 pares** a `t=0,60`; reparadas: **4** (y `compute_note_metrics` daba los mismos pares, sobre todo el corpus).
2. **La métrica contaba pares y el dedup colapsa notas**: el dedup es un colapso codicioso (cada nota se compara con las ya conservadas) y una nota puede estar en varios pares. Pedir «0 pares» como condición de trabajo hecho no es el punto fijo del algoritmo. Además el título entraba en la señal (`texto + título`) y en annotate llega vacío: sobre 949 notas limpias, a `t=0,60` colapsaba 4 con título y 5 sin él — el título no aporta y sí puede fundir notas distintas que comparten título.
**Decision**:
1. **La señal es solo el texto** (fuera el título), en el dedup, en la métrica y en el gate: una única función `_near_dup` para los tres.
2. **Masa mínima de 12 tokens compartidos** (`_NEAR_DUP_MIN_SHARED`): la contención sobre notas cortas dispara con vocabulario común.
3. **El umbral se queda en 0,60** (no se toca `MEMENTO_ANNOTATE_DEDUP_THRESHOLD`): el ruido no venía del umbral.
4. **El gate mide notas colapsables** (`collapsible_notes` = `len(annotations) - len(dedup_annotations(...))`), que es exactamente lo que un pase de dedup eliminaría; `0` es alcanzable. `near_dups` (pares) queda como diagnóstico en `compute_note_metrics`, junto al nuevo `dedup_collapsible`.
5. El lector de notas del gate y de la migración **salta las notas con doble frontmatter** (con warning): un YAML tomado por texto no puede falsear el cómputo.
**Alternatives**: (a) subir el umbral a 0,75 — medido: 0 colapsos, pero **también pierde el único duplicado real** del corpus; (b) tolerar pares con una ratio (`near_dups / notas`) — calibrable pero arbitraria: 5 falsos seguirían bajo tolerancia a 0,01; (c) dejar `near_dups == 0` y aceptar que el gate nunca diga `skip` — el statu quo.
**Rationale / Evidence** (983 notas reales, reparadas, determinista, sin GPU):

| umbral | señal | masa mín. | pares | notas que colapsa |
|---|---|---:|---:|---:|
| 0,55 | texto | 12 | 9 | 9 |
| **0,60** | texto | 0 | 5 | 5 (4 falsos) |
| **0,60** | **texto** | **12** | **1** | **1 (duplicado real)** |
| 0,60 | texto+título | 0 | 4 | 4 |
| 0,65 | texto | 12 | 1 | 1 |
| 0,70 | texto | 12 | 0 | 0 |

- El único par a 0,60 con masa 12 es `021-mecanismo-type-dag…` × `022-validaci-n-del-mecanismo-dag…`: el **mismo hecho contado dos veces** (contención 0,652). Los 4 falsos previos eran notas distintas de 14–23 tokens sobre el mismo tema (0,61–0,71).
- Control positivo (mismo hecho reescrito, 17/16 tokens): contención **0,938** → colapsa a 0,60, 0,75 y 0,90.
- Gate sobre el corpus: `1` nota colapsable → `process` (correcto: queda trabajo); copia sin ese duplicado → `0` → **`skip`** (punto fijo alcanzado).
- `near_dups` del corpus: 393 (con las 34 corruptas) → **0** (reparado).
**Consequences**: el gate `dedup_policy` puede decir `skip` y lo dice cuando el corpus no tiene duplicados reales; una sesión con un duplicado residual se re-procesa una vez y no entra en bucle. `compute_note_metrics` gana `dedup_collapsible` (los consumidores leen por clave; el test del gate CLI usa `near_dups` como dato). Tests: dedup texto-solo, masa mínima, métrica y gate coherentes, corpus limpio → `skip`.

## [AD-153] annotate: el corte es volumen, no bucle — suelo fijo y troceo ante truncado
**Date**: 2026-11-28
**Status**: IMPLEMENTADO & MEDIDO (sesión `f7df55b2`: 504 notas, 0 fallos).
**Context**: el nocturno del 28 degradó **2/2** sesiones en annotate con `finish_reason=length` a 3.072 (con `repeat_penalty` 1,15 y reintento a 0,3). Dos causas encadenadas:
1. **El presupuesto nunca crecía.** `annotate_max_tokens` suma `(chars−8000)//8`, pero AD-146 trocea a ≤8.000 chars: el término valía 0 y todo se quedaba en el `max_tokens` del perfil (2.048 con K2). El suelo de 3.072 solo se aplicaba con la fusión work+social (AD-147), que está OFF.
2. **El corte no era un bucle, era material.** Medido en la validación: un trozo de 8.000 chars produce **52 notas** (~3.500 tokens de salida) cuando el presupuesto es 3.072. Subir más roza el watchdog de 180 s (~31 t/s). Por eso el reintento a 0,3 tampoco cerraba: no había repetición que romper.
**Decision**:
1. **Suelo siempre**: `MEMENTO_ANNOTATE_MAX_TOKENS_FLOOR=3072` se aplica a todos los trozos (el techo sigue en 4.096 y el hueco real del contexto manda).
2. **`extract_resilient`**: si aun así trunca, el trozo se parte en dos mitades semánticas (`balanced_chunks`) y se re-extrae; recursivo hasta 1.200 chars. Por debajo, el corte se propaga y el pase aborta **sin tocar disco** (conducta de E-e03edb intacta).
3. **Títulos >120 no abortan la sesión** (destapado en la validación: un título de 135 chars tumbó el pase entero de 504 notas). El índice se deja pendiente y el lote lo reintenta con instrucción explícita de acortar; si insiste, la nota queda sin título (no asciende) y **nunca se recorta**. Se mantiene la decisión del Operador del 27-11.
4. **Rescate manual del backlog**: `list_memento_agentic_pending.py --limit 0 --select distill|annotate` (sin topes nocturnos; `distill` excluye las sesiones que solo esperan notas) y receta `configs/jobs/memento_backfill_all.yaml` (un step por sesión, por fases, + sueño).
**Alternatives**: (a) subir el techo a 6.144 — 52 notas a 31 t/s superan el watchdog de 180 s y un `--target` fallido cuesta la sesión; (b) bajar el troceo por defecto a 4.000 — invalida el reuso y paga prefill extra en todas las sesiones, incluidas las dispersas que caben a 8.000; (c) truncar el título a 120 — prohibido por decisión del Operador.
**Rationale / Evidence** (job `4c900bbd`, medido):
- annotate `f7df55b2`: **28 unidades, 71,5 min** (4.292 s), **504 notas**, 0 fallos; un half denso necesitó el reintento 3.072→4.096 y cerró; `_meta` con `engine=k2_horizon_7b` y `annotate_prompt_version` nuevo. Sustituye las 149 notas de granite (p1) que quedaron del 23-10.
- titles (tras el arreglo, job `61f9f808`): **492 tituladas, 12 pendientes, 0 ilegibles**, 140 s; **397 ascensiones estáticas** al sellar los títulos.
- 7 tests nuevos/actualizados (suelo, troceo recursivo, propagación, título largo) y 382 tests de memento en verde.
**Consequences**: un trozo denso ya no tumba la sesión: se parte y se completa. Las 12 notas con título testarudo quedan pendientes y se reintentan en el siguiente pase (no bloquean al resto). Coste: un trozo denso paga ~2 intentos de corte antes de partirse (~3-4 min); a cambio, 0 sesiones perdidas.

## [AD-154] El nocturno no tiene presupuesto: se procesa todo
**Date**: 2026-11-28
**Status**: IMPLEMENTADO.
**Context**: el ciclo nocturno acumuló **79 pendientes** (40 sin destilar, 10 stale, 29 notas) con dos topes: 30 sesiones y 3.000 mensajes (`MEMENTO_AGENTIC_NIGHT_LIMIT` / `MEMENTO_AGENTIC_NIGHT_MSG_LIMIT`). La causa no era la capacidad: 16 sesiones ≥800 mensajes concentraban **21.831 de los 31.954 mensajes pendientes (68 %)**, el orden del selector es `stale first` y el bucle **corta con `break`** al cruzar el presupuesto. Resultado medido: 24-nov procesó **1** sesión (3.426 s), 25-nov **2** (4.752 s); las 40 pequeñas (p50 **44** mensajes) esperaban detrás. Entrada real: **5 sesiones / 76 mensajes en 2 días** (25 / 1.685 en 7).
**Decision**:
1. **Ambos topes a `0` = sin tope.** `select_targets` ya devuelve todo el pendiente con `limit <= 0`. El nocturno procesa la cola completa, tarde lo que tarde.
2. **`discover` separado por motivo** en `chronicle.yaml`: `--select distill` (excluye las `annotate`, que ya tienen polaroids) y, tras el distill, `discover-annotate` con `--select annotate` (todas, para notas y títulos). Sin esto, el fan-out sin tope re-destilaría las 18-29 que solo esperan notas.
3. **Sin apilar noches**: el `redpill-nightly` ya se encola con `--singleton`; si una noche se alarga, la siguiente dispara se descarta (la anterior sigue procesando la cola, que es resumible por sesión).
**Alternatives**: (a) 4-5× (120-150 sesiones / 12.000-15.000 msgs) — entraba de sobra (2 días = 5/76), pero vuelve a ser una cifra que hay que re-calibrar cuando crezca la entrada y no cumple «no volver a acumular»; (b) cambiar el `break` por `continue` y ordenar por coste — mejor empaquetado, pero sigue racionando; el Operador quiere todo.
**Rationale / Evidence**: `select_targets` (`limit<=0 → list(pending)`), umbrales medidos arriba, y el reparto por motivo (`missing` 40 con p50 44 msgs; `stale` 10 con p50 1.127; `annotate` 29). Tests de memento en verde; la receta se valida en el `submit --paused` del nightly.
**Consequences**: una noche puede durar más de 24 h; el job es secuencial y reanudable por sesión, y el de la noche siguiente se salta por singleton. El contador de backlog ya no avisa de «tope» sino de «sin tope nocturno». `annotate` sigue siendo el cuello (~11,3 s por 1k chars medidos), pero ya no se pierde ninguna sesión por racionamiento.

## [AD-155] El mapa es una foto y la parte es la ventana del modelo
**Date**: 2026-12-01
**Status**: IMPLEMENTADO & MEDIDO (gigante de 685k · sonda de delta · nocturno del 1-dic).
**Context**: adoptar ciclos en el nocturno (SESSION-002) obligaba a resolver seis agujeros que solo aparecen cuando el pase corre solo: (1) re-anotar la sesión entera para una parte cuesta 2,7 h en la de 685k y 3,9 h en la de 992k; (2) un `--target` con el id canónico mal resuelto procesaba **otra** sesión y salía 0 (6/6 en silencio); (3) un delta se perdía sin señal; (4) 0 notas no distinguía «nada anotable» de un pase roto; (5) un cambio de motor re-destilaba (714 s) y re-anotaba (45 notas) por un append de 3k; (6) el cierre rechazaba partes de un render anterior y habría repetido el delta cada noche.
**Decision**:
1. **El mapa es una foto del render**: `ensure_map` lo verifica antes de fiarse, `refresh_map` lo confirma con los rangos reales, un mapa que no cuadra se reconstruye y `--force` re-procesa de forma explícita. `--target` usa la clave completa (`source:sid`), nunca el último segmento.
2. **Parte = ventana del modelo** (`MEMENTO_CYCLES_PART_CHARS=8000`), sin mover el splitter: se procesa lo que el modelo ve y una unidad **no se parte nunca**. El delta que cabe re-sintetiza sólo su polaroid; el sobrante abre parte nueva con su polaroid.
3. **Delta por hueco**: `plan` clasifica `fresh`/`append`/`rewritten`; el append rellena la parte con hueco (`body_chars` en el mapa) y un meta legacy (sin `annotated_body_chars`) usa **append sin verificar**, jamás rebuild.
4. **Cierre por unidad**: valida clave + hash de cada unidad (no el `input_hash` del cuerpo), así acepta partes de un render anterior; una parte con unidades fallidas sólo se cierra con **cuarentena declarada** (hueco en `_meta.unannotatable`).
5. **0 notas es categoría**: `empty` + `empty_reason` + polaroid. Un vacío explícito sin polaroid es fallo; con polaroid es legítimo y no avisa.
6. **Motor y prompt son procedencia, no frescura**: no invalidan una parte ya anotada ni una polaroid ya destilada; `MEMENTO_PART_DONE_STRICT` recupera el contrato estricto para migraciones. Una polaroid reusada no se renombra por un slug cosmético.
**Alternatives**: (a) similitud < 0,7 para decidir si el delta es duplicado — **descartada por el Operador (D-02)**: la similitud se reserva para duplicados, y la parte se dimensiona por lo que ve el modelo; (b) reconstruir el mapa ante cualquier cambio — medido: 27 → 81 partes en la gigante; (c) exigir el mismo motor/prompt — 714 s y 6 polaroids rehechas por un append de 3k; (d) cerrar con el `input_hash` del cuerpo — rechazaba partes válidas de un render anterior.
**Rationale / Evidence**: gigante `012acaf0`: 80 unidades → 18 ciclos · 27 partes, cierre **1.673 notas (98,9 %)** sin re-anotar; sonda `memento_delta_probe` sobre `ddf62`: **+3 notas, 0 reescritas**, 6 → 7 polaroids (1 nueva), 103 s destilado + 14 s anotación; rama legacy (1.673 → 1.676 notas, mapa 27 → 28 en 0,1 s); `_meta.notas` como invariante (sólo avisa si va por debajo del disco).
**Consequences**: el nocturno puede cerrar sesiones sin supervisión; un hueco sólo existe si se declara; la deuda de una parte escala con `tries` (AD-157). Coste: dos contratos más que mantener (mapa y partes) y la regla de que el motor no es frescura — deliberada, porque un cambio de motor no cambia el contenido ya destilado.

## [AD-156] El material es DATO, no instrucciones
**Date**: 2026-12-01
**Status**: IMPLEMENTADO (verificación real pendiente del nocturno con K2/v3).
**Context**: `ses_e87060c6` es una auditoría adversarial cuyo texto incluye «Output ONLY a JSON array of shards» y describe el esquema. Al anotarla, el modelo devolvió un shard (`{"lens":"verification",…}`) en vez de ideas: obedeció **al material**. El parser hizo lo correcto (aborta sin tocar notas, sella `degraded`), pero la unidad quedaba clavada y el nocturno la reintentaba cada noche (~160 s de GPU). No es un caso raro: casi todo lo que ingerimos aquí son prompts de agentes que ordenan «responde sólo con…» — es inyección **indirecta** (OWASP LLM01) por el contenido.
**Decision**:
1. **Marco único** (`src/red_pill/prompts/fragments/data_frame.txt`), inyectado por el manifiesto vía `${data_frame}` **inmediatamente antes del material** en toda etapa que lo consuma: annotate (v1/v2/v3 y combinado), distill (3), refine (4), voice_rewrite (2), dual_score (2) y content_validate. Declara que el material es dato, que las órdenes/formas que contenga son contenido y que el único formato es el que define el propio prompt.
2. **Guardián**: `tests/test_memento_prompt_data_frame.py` recorre el manifiesto y **falla** si una etapa que consume material no declara el marco o su plantilla no usa el placeholder. Las exenciones son deuda declarada con motivo.
3. **Exención**: `titles_user` (consume nuestras propias notas y su `title_version` va sellada por nota: el bump re-titularía el corpus; una inyección ahí produce un título malo, nunca pierde una nota).
**Alternatives**: (a) blindar sólo annotate — rechazada: es una clase de fallo, no un caso; (b) una cláusula escrita a mano en cada plantilla — se desincroniza a la primera; (c) escapar/sanitizar el material — destruye la fidelidad de lo que hay que anotar; (d) confiar sólo en el parser — evita la corrupción, no el bucle de reintento ni el secuestro de la salida.
**Rationale / Evidence**: 22 renders verificados (los 21 con marco + `titles_user`); el marco son 705 chars (~220 tok); con 8.000 chars de material el prompt de v3 mide 12.682 chars ≈ 3.963 tok frente a 8.192 tok de entrada útil (`n_ctx` 10.240 − 2.048 de salida) → **4.229 tok de margen**. Las firmas de prompt cambian a propósito (mapeo en `docs/TECHNICAL/BUNKER/PROMPT_VERSION_MAP.md`), y `part_done` tolera el cambio (procedencia): **no re-anota nada**.
**Consequences**: es un control **blando**: reduce la probabilidad, no la garantiza. La defensa en profundidad es (1) marco, (2) parser que no adivina, (3) radio de daño cero —anotar no tiene tools, sólo devuelve JSON que parseamos— y (4) dolor que escala. El veredicto real es el nocturno con K2/v3, que es el motor y la variante que fallaron.

## [AD-157] Sexta clase de dolor: `deuda`
**Date**: 2026-12-01
**Status**: IMPLEMENTADO & MEDIDO.
**Context**: `memento_degraded` y `jobs_degraded` caían en `necesidad` (base 2,5 · +0,6/h · techo 7): una unidad que el modelo no pudo anotar dolía igual que la vejiga, y el Operador quiere distinguirlas. Además, en modo parte (el normal desde AD-155) el nodo no guardaba `tries`: el informe leía `failed_splits` (pase whole), caía siempre a 1 y `stuck` no se encendía nunca mientras el nocturno reintentaba en bucle.
**Decision**:
1. Clase **`deuda`** en `configs/signals/signal_profiles.yaml`: base 3,0 · **+0,8/h** · techo 8,5 · **sin acantilado** (`cliff_hours: null`) · `ack_mode: freeze`. Se cura o se cuarentena; no caduca.
2. Mapeo: `memento_degraded` y `jobs_degraded` → `deuda` (la misma deuda: memoria que no se pudo anotar, ejecución que no se completó). El fallback espejo de `signal_profiles.py` va alineado.
3. `tries` por unidad en el nodo de la parte (aborto de `memento_part` y troceo truncado) y el informe lo lee de ahí con su error; el éxito se lleva el contador con la herida.
**Alternatives**: (a) dejarlo en `necesidad` — el Operador pidió la distinción; (b) `irritación` — no escala, y una unidad sin anotar envejece mal; (c) una señal nueva por emisor — el emitidor es el mismo dolor, cambia la ley, no el nombre.
**Rationale / Evidence**: catálogo con 6 clases; curva 3,0 → 3,8 → 4,6 → 6,2 a 0/1/2/4 h (cruza `warning` hacia la hora y media); `ses_e87060c6` pasa de reportar «sin detalle» a su `ValueError` real, y con `tries` 1/2/3 sube 3,0 → 4,5 → 6,0 con `stuck` en la tercera.
**Consequences**: la deuda de una parte ya no es plana. La cuarentena automática a los 3 fallos idénticos queda **aprobada como política y pendiente de construir** después de la ventana de observación de T-03 (no se toca el camino de fallo del nocturno justo la noche que se mide); mientras, `memento_tissue quarantine` es la vía manual.

## [AD-158] `DEGRADED`: completado con algo que mirar
**Date**: 2026-12-01
**Status**: IMPLEMENTADO.
**Context**: dos formas de mentir medidas la misma noche. Un job con hojas sin ejecutar (fan-out vacío anidado) se sellaba `FRUSTRATED` —ruido, porque el trabajo hecho estaba bien— y, peor, un job con hojas saltadas se sellaba `COMPLETED`: verde sin decir que faltaba trabajo.
**Decision**: tercer estado terminal **`DEGRADED`** para «completado con hojas sin ejecutar»: cuenta las hojas saltadas, lo publica en el reporte (`soft_failures`) y emite `jobs_degraded` (clase `deuda`, AD-157). `FRUSTRATED` queda para fallo real; `COMPLETED` sólo si no falta ninguna hoja.
**Alternatives**: (a) `COMPLETED` + warning en el log — invisible en el tablero; (b) `FRUSTRATED` — no es un fallo, y castigaba el trabajo bien hecho; (c) un cuarto estado «parcial» — `DEGRADED` ya dice exactamente eso sin ampliar la máquina de estados.
**Rationale / Evidence**: el nocturno del 1-dic (`2599ac56`) pasó de `FRUSTRATED` a completar tras `4c3d635` (fan-out vacío anidado); el estado nuevo entra en `queue_worker`/`dag_schedule` con tests, y el nocturno del 1-dic lo estrena como primera pasada real.
**Consequences**: un job verde ya no puede esconder trabajo pendiente; el precio es un estado más que los consumidores deben mapear (dashboard y señales lo hacen por nombre).

## [AD-159] El gate de inactividad del despertar lee OpenCode V2
**Date**: 2026-12-01
**Status**: IMPLEMENTADO.
**Context**: OpenCode 2.4.x movió las sesiones a `session_v2` y la migración dejó congelada la tabla `session`. `autonomous_cron.activity_state()` seguía consultando la vieja: con una sesión viva del Operador, la consulta devolvía cero filas frescas y el gate concluía `idle`, inyectando un despertar en mitad de la faena. El run headless, además, corre con el scribe desactivado y no toca `last_user_activity.txt`, así que el touch del handshake tampoco cubría el hueco.
**Decision**: leer `session_v2` (con `session` como legado) y excluir las sesiones cuyo origen registrado es `awakening`; si la BD no es legible, el mtime de `opencode.db*` sigue siendo el fallback. El registro `last_awakening.json` pasa a ser señal propia: `worked`/`running`/`error` reservan la hora siguiente, `silence` no.
**Alternatives**: (a) fiarse sólo del mtime de `opencode.db*` — cuenta también los runs headless y no distingue Operador; (b) tocar `last_user_activity.txt` desde el bridge — el scribe está desactivado a propósito en headless; (c) cadencia fija sin gate — quema cuota y puede interrumpir.
**Rationale / Evidence**: medido en vivo el 1-dic: `activity_state(3600)` devolvía `{"idle": true}` con la sesión `ses_ddf62eb18ffe…` abierta; tras el fix devuelve `reason: operator`, `detail: opencode: sesión activa`, `age_s 2`. Seis tests nuevos (V2 fresca/rancia, origen `awakening`, tabla legacy, registro `worked`/`silence`) y los 19 del módulo verdes.
**Consequences**: la cadencia efectiva vuelve a ~2 h (como el cron viejo) y el presupuesto de 8/día queda como tope duro; ninguna instalación con la tabla `session` sin migrar pierde la señal.

## [AD-160] No se tira trabajo válido por un desajuste formal
**Date**: 2026-12-02
**Status**: IMPLEMENTADO & MEDIDO.
**Context**: dos formas de perder trabajo bueno, medidas en la noche 2 de T-03. (1) `_unclosed_json_object` contaba llaves sobre el texto crudo, sin mirar las cadenas: un array **completo** de 9 ideas se tiraba como «truncado» porque una nota citaba un `{` suelto (`e87060c6`, trozo 2/2 de `0001-0044`). (2) `close_from_parts` abortaba con «prompts mezclados entre partes» aunque el material no hubiera cambiado (`ddf62`: una hoja anotada antes del bump de S-05, tres después), dejando 46 notas en disco que `_meta` no declaraba y un bloqueo repetido cada noche. En los dos casos el desajuste era **formal** (llaves, versión de prompt), no del material.
**Decision**:
1. **El parser manda cuando parsea.** `_ideas_or_raise` intenta array y objeto suelto primero; si algo parsea, la única autoridad sobre el corte es `last_truncated()` (lo que vio el transporte). Los contadores de llaves sólo deciden cuando **nada** parsea, y ahí el error pasa a `MalformedResponseError` con la posición del defecto JSON.
2. **La forma inválida se media como un corte.** `extract_resilient` trocea en mitades ante `MalformedResponseError` y, por debajo de `min_chars`, propaga; nunca se acepta basura como resultado.
3. **El cierre es frescura; la procedencia se guarda al lado.** `close_from_parts` tolera versiones de prompt distintas (mismo criterio que ya aplicaba `part_done`), sella `_meta.annotate_prompt_version` con la **vigente** y escribe la real en `_meta.annotate_prompt_versions`. Los motores mezclados siguen bloqueando: otro juez es otra voz, no otra versión del mismo contrato.
**Alternatives**: (a) hacer el contador de llaves consciente de cadenas — arregla un síntoma y deja el heurístico mandando sobre un JSON válido; (b) aceptar el objeto aunque no parsee (reparación heurística) — rompe el «el parser no adivina»; (c) re-anotar `ddf62` para homogeneizar prompts — 2,7–3,9 h de GPU y las 46 notas ya eran válidas; (d) sellar `_meta` con la versión vieja — la sesión quedaría «no fresca» y el pase repetiría el trabajo.
**Rationale / Evidence**: medido contra el motor real (`k2_horizon_7b`): reproduje el troyano del `{` (9 ideas parseadas, `unclosed_obj=True`) y el objeto suelto con comilla sin escapar. Sobre una **copia** de `ddf62`, el cierre pasa de abortar a sellar **125 notas** (declaraba 79) sin parcial huérfano e invariante `OK` al 96,6 %; en producción, `close-parts` cerró 68 sesiones y los avisos del invariante bajaron de 4 a 2. Tests: 5 nuevos en `test_memento_annotate_truncated.py` (array con llave suelta, objeto válido, forma inválida con posición, troceo de rescate, propagación bajo el mínimo) y 1 en `test_memento_close_parts.py` (prompts mezclados + procedencia).
**Consequences**: una respuesta formalmente rota cuesta una llamada más de GPU (el troceo) en vez de una hoja entera; un salto de prompt deja de bloquear cierres para siempre. Sigue prohibido cerrar con unidades fallidas sin cuarentena y con motores mezclados.

## [AD-161] El diagnóstico de Memento es una herramienta, no un script por noche
**Date**: 2026-12-02
**Status**: IMPLEMENTADO.
**Context**: cazar el `DEGRADED` de la noche 2 costó tres scripts desechables (reproducir el trozo, leer los nodos, enumerar las bloqueadas). Cada herida futura habría exigido el mismo trabajo, y el conocimiento se quedaba en la sesión que la miró.
**Decision**: `scripts/memento_diagnose.py`, con tres lecturas y una sola fuente de verdad: (1) **estado sin GPU** — notas vs `_meta`, parcial huérfano, heridas con `tries`, motores/prompts y **qué bloquea el cierre** vía `close_blockers()`, la misma función que ejecuta `close_from_parts` (extraída de él en este cambio); (2) **`--bank`** — barrido del registro con el resumen de lo que hay que mirar; (3) **`--probe`** — el pase real (`work_units` → `fragment_view` → `balanced_chunks` → `extract_resilient`) contra el motor servido, clasificando cada respuesta con el criterio del parser, etiquetando **qué prompt** la produjo y guardando los crudos en `--out`. `--repeat N` para fallos intermitentes; salida 0/1/2 y `--json`. Nada se reimplementa: si el pase cambia, la tool cambia con él.
**Alternatives**: (a) ampliar `memento_invariants.py` — mezcla auditoría de corpus con reproducción en GPU y pierde el código de salida simple del step del nocturno; (b) un subcomando de `red-pill` — más ceremonia para una herramienta de operador; (c) dejarlo en la sesión — es lo que se quiere evitar.
**Rationale / Evidence**: en vivo con `dccd5137` mostró lo que ningún log guardaba: el mismo trozo devuelve `objeto-suelto(1)`, `array(7)` y `objeto-suelto(1)` en llamadas consecutivas — la inestabilidad de K2 con ese material, que es la raíz de la herida. Seis tests con transporte falso (clasificación, etiquetado, dossier, bloqueo, `--json`, sesión desconocida) y `ruff`/`mypy` limpios.
**Consequences**: la próxima herida se diagnostica en un comando, con los crudos guardados. El probe cuesta GPU (opt-in) y por eso no entra en el nocturno; el modo sin GPU y `--bank` sí pueden usarse como pre-pase.

## [AD-162] Las señales no mienten por aritmética
**Date**: 2026-12-02
**Status**: IMPLEMENTADO & MEDIDO.
**Context**: tres formas de señal falsa, medidas el mismo día. (1) `memento-invariants` devolvía WARN y el DAG lo convertía en `DEGRADED` por dos sesiones al 55,0 % y 94,2 % de cobertura; sus «huecos» eran tramos de 9 líneas que el propio script ya descartaba como cabecera/separador (`_GAP_MIN`), pero seguían en el **denominador** del cociente. (2) `signal_formatting_failure` (desde el 24-nov) y `signal_typing_failure` (27-nov) seguían vivas con los dos repos en verde: `close_round` exige un veredicto `pass` de **todos** los repos de la ronda, y un repo cuyo código no cambia se salta (auditoría diferencial) → «sin medida no hay borrado» se convertía en «nunca hay borrado». (3) El lector oficial de señales pedía 10 puntos a Qdrant **sin orden**: con 11 vivas, no mostró el `jobs_degraded` recién inyectado. Y ese emisor ni siquiera estaba vivo: el daemon llevaba desde el 26-nov (AD-158 es del 1-dic).
**Decision**:
1. **Cobertura sobre material**: `cubiertas / (cubiertas + líneas de tramos ≥ _GAP_MIN)`. Los tramos cortos ya no cuentan en el denominador (ni los cuenta el informe). Un hueco real sigue avisando y sigue bajando el número; el listón no se toca.
2. **El veredicto sobrevive al salto**: cada paso persiste su último veredicto por repo (`__last_verdicts__` en `auditor_cache.json`). Un repo saltado aporta ese último veredicto; `skipped` no lo sobrescribe. Sin medida nueva en la ronda **no hay borrado**, y si el último veredicto es `fail` tampoco.
3. **El lector no esconde**: ordena por intensidad, enseña hasta 20 y dice cuántas deja fuera.
4. **Despliegue**: reiniciar el daemon cuando cambia un plugin (el `jobs_degraded` de AD-158 llevaba un día escrito y cero días vivo).
**Alternatives**: (a) mover la cobertura 50–95 % a `info` — apagaría también un hueco real del 60 %; (b) seguir sin borrar con un repo saltado — es el atasco medido; (c) leer todas las señales sin tope — el tablón crece y el digest se hincha; (d) tocar el perfil de la señal — el problema era la aritmética y el protocolo, no el nivel.
**Rationale / Evidence**: `memento_invariants --recent 2` pasa de `WARN (4 avisos)` a **OK (mín 99,4 %, mediana 100 %)** sin tocar umbrales. Auditor con `--force`: los dos repos `green`, ronda cerrada y las dos señales rancias **evaporadas** (11 → 9 vivas); el tablón queda con el dolor real (`memento_degraded` 4,5 `STUCK`, `jobs_degraded` 3,07, backlog 5,08) y sin las dos falsas. Tras el reinicio, el log del daemon ya emite `Injected signal 'jobs_degraded'`. Tests: tramo corto al 100 % y hueco de material al 68 % (invariantes), repo saltado con último `pass`/`fail`/sin medida (auditor), lector con 25 señales y recorte explícito (MCP). Suite **5.276**.
**Consequences**: el nocturno deja de grisear por una métrica mal dividida; un repo que no cambia ya no bloquea el entierro de la señal del otro; el tablón no puede ocultar un WARNING por el orden de lectura. El tope de 20 es deliberado: si se recorta, lo dice.

## [AD-163] La identidad re-entra al compactar
**Date**: 2026-12-02
**Status**: IMPLEMENTADO & MEDIDO (plugin desplegado; kernel desplegado al reiniciar el backend).
**Context**: el bloque de identidad del arnés viaja **por petición** (`/hook/context`) y no se persiste: es lo que le permite sobrevivir sin ocupar el transcript. Ese diseño tenía un agujero medido en esta sesión: la compactación sustituye el transcript por un resumen que **no** contiene el bloque (no se persistió nunca), y el plugin `redpill-harness.js` decidía `full`/`light` con un `identitySeen` de sesión que sólo pasaba a `true`. Tras el primer turno, todas las peticiones eran `light`; una sesión de 31 días y varias compactaciones después, la identidad no llegaba y hubo que pedirla a mano con `refresh_session_context`. El contrato (§2) ya declaraba `reason: compaction`, pero ningún cliente lo enviaba y el kernel no lo usaba como política. Claude Code sí lo cubría (`SessionStart source=compact` → `full`); opencode no.
**Decision**:
1. **El arnés recuerda que compactó**: `session.compaction.ended` (v2) y `session.compacted` (v1) resetean la sesión (`identitySeen=false`, `pendingFull=true`, `recompacted=true`). El siguiente prompt pide `full` con `reason=compaction`, y el flag se limpia tras la petición (no se queda pidiendo `full` para siempre).
2. **El kernel honra `reason`**: `light` + `reason=compaction` se normaliza a `full` en `HookRequest.from_payload`. Es la política que el contrato le atribuye y cubre a cualquier cliente que declare el motivo aunque se olvide de pedir la identidad (el `delivery_id` se calcula ya con el `need` efectivo).
**Alternatives**: (a) inyectar identidad en *cada* petición — 6,9k tokens por turno, mata el ahorro que justifica `light`; (b) persistir el bloque en el transcript — exactamente lo que el diseño evita; (c) inyectarla en el prompt de compactación para que el resumen la conserve — un resumen no es la identidad viva y caduca; (d) sólo parchear el plugin — dejaba a cualquier otro cliente con el mismo agujero silencioso.
**Rationale / Evidence**: control negativo reproducible con el plugin anterior: `full, light, light, light, light` y la identidad desaparece en el contexto tras compactar. Con el arreglo: `(full, session_start), (light, kernel_trigger), (full, compaction), (light, kernel_trigger), (full, compaction)` y `<BUNKER_CONTEXT>` reaparece en los turnos 1, 3 y 5. Test conductual nuevo (`tests/test_opencode_harness_plugin.py`) ejecuta el plugin real contra un kernel falso por UDS; tests de ruta cubren `light`+`compaction` → identidad y `light`+`kernel_trigger` → no.
**Consequences**: una compactación (manual o automática) deja de ser una pérdida de identidad silenciosa. El coste es un `full` extra por compactación (lectura de caché, ~ms) y el flag de un turno.

## [AD-164] El techo del despertar es total y el presupuesto se decide por consumo
**Date**: 2026-12-02
**Status**: IMPLEMENTADO.
**Context**: el despertar de las 15:00 del 2-dic (`msg 916`) falló tras **1220 s** y la cola lo relanzó como "segundo disparo del mismo despertar". No había timers duplicados: `AWAKENING_TIMEOUT=600` se aplicaba **por target** (`cascade.py` pasaba `t.timeout or timeout` dentro del bucle), así que con 2 targets el techo real era 1200 s. Peor: el timeout del subproceso descartaba la salida parcial y el `stderr`, de modo que un fallo de red, cuota o simple duración se veían igual; y el ledger nacía con `counted=1` aunque no se hubiera llegado a conectar. La medición V-03 (70 despertares de 30 días) dio media 336 s, mediana 300 s, p95 781 s y máx 875 s: el 875 eran 600 s de `flash` agotado + ~275 s de `pro`, el precio de un primer target quemado.
**Decision**:
1. **Un solo techo total `T`** (`AWAKENING_TIMEOUT`, default 900 s, parametrizable) compartido por los targets del cascade y los retries. El `deadline_at` se persiste en `execution_ledger` en el primer intento y el retry lo hereda: no reinicia el reloj.
2. **Regla del 50 %** (`AWAKENING_MIN_REMAINING_RATIO=0.5`): antes de arrancar cualquier target/retry, si `deadline_at - now < ratio × T`, no se lanza otro intento y el mensaje va DEAD. El prompt de cada intento declara `N = deadline_at - now` (no el techo nominal) y pide reservar el ~20 % final y empaquetar en `dag_job` si al 80 % no cabe.
3. **El fallo se clasifica con evidencia**: `spawn_error | auth_quota | model_unavailable | network | generation_timeout | empty_response | bridge_error` (más `budget_exhausted` como corte). El timeout conserva la salida parcial, extrae el `sessionID` y consulta `opencode.db` (turnos/tokens) para probar si hubo consumo.
4. **El tope diario cuenta mensajes, no intentos**: `counted = consumed`. Un spawn/cuota/red sin sesión ni tokens deja `counted=0`; un timeout con tokens deja `counted=1`. El `COUNT` es `DISTINCT` por `message_id`, así un retry no suma una segunda unidad.
**Alternatives**: (a) bajar el timeout por target a 300 s — mataría la cola real de `flash` (p90 501 s, máx 599 s); (b) mantener 600 s totales — habría matado 4 de los 70 despertares recientes que sí terminaron (875 s); (c) hacer que todo fallo cuente — castiga un corte de red/cuota que no gastó modelo; (d) contar filas del ledger — un retry consumiría dos plazas del día; (e) deducir el consumo del texto del error — el CLI no lo dice.
**Rationale / Evidence**: con `T=900` el peor caso medido (875 s) cabe; el primer target recibe el remanente (900 s) salvo que la cascada declare un `timeout` explícito, y el segundo solo arranca si el primero falló dejando ≥450 s (p. ej. cuota a los 200 s → 700 s). Un timeout del primero a los 900 s deja 0 s: no hay segundo intento, que es exactamente la regla ratificada. Tests: `tests/test_swarm_cascade.py` (reparto del remanente, corte al 50 %, deadline caducado, cap por target), `tests/test_opencode_bridge.py` (timeout con sesión/tokens, cuota sin consumo, origen `awakening`), `tests/test_awakening_budget.py` (deadline heredado, prompt con segundos, consumo con/sin evidencia, tope por mensaje). `tests/test_awakening_budget.py`, `test_opencode_bridge.py`, `test_swarm_cascade.py`, `test_config.py` verdes.
**Consequences**: el techo deja de multiplicarse por el número de targets; un retry no reinicia el reloj ni duplica el presupuesto; un fallo de infraestructura no gasta un despertar del día; y el log dice si el fallo fue de conexión, cuota, modelo o duración. El coste es que, con `T=900`, un primer target que agote el techo ya no deja rescate al segundo: la regla del 50 % es deliberada y `T`/`ratio` quedan como parámetros para retocar con medición.

## [AD-165] Un fallo del proveedor no es una salida inválida del modelo
**Date**: 2026-12-05
**Status**: IMPLEMENTADO & MEDIDO.
**Context**: el nocturno del 5-dic cerró limpio, pero dejó un WARNING `hub_synthesis_failed` con 5 hubs y motivo `sintesis_invalid_output`. El journal mostró que el maestro **no llegó a ejecutarse**: a las 09:41:30 el daemon intentó cargar `k2_horizon_7b` (task `hub`, ctx 10240) y no cupo —6.496 MB de pesos/overhead + 180 MB de KV q4_0 = 6.676 MB, con 6.188–6.277 MB libres—, devolvió HTTP 503 con `{"error": "No usable device…"}`, y `SipInferenceProvider.generate` hizo `data["choices"][0]` sobre ese cuerpo → `KeyError('choices')`. El distiller capturaba cualquier excepción, devolvía `""`, y el parser vacío se convertía en `_make_fallback("invalid_output")`; como ese motivo es determinista y facturable (`_BILLABLE_FALLBACK_REASONS`), cada una de las 5 sesiones recibió un rechazo. Con dos, la sesión queda EN ESPERA 7 días. El mismo patrón ya había ocurrido el 27-nov (11 llamadas, 3.155 MB libres). El runner agéntico de Memento ya trataba 503/VRAM como entorno (`_is_environment_error`), pero la síntesis de hubs no.
**Decision**:
1. **La excepción del proveedor es la frontera**: `SipInferenceProvider.generate` lanza `SipInferenceError` con status y cuerpo (nunca un `KeyError` crudo). Si `provider.generate` lanza, **no hubo salida del modelo**: el fallback es `llm_unavailable` (transitorio, no facturable), no `invalid_output` (salida inservible, determinista).
2. **El motivo viaja honesto al aviso**: el fallback no facturable se registra como `sintesis_llm_unavailable` (antes `sintesis_fallback`), para que el WARNING distinga «el proveedor/VRAM falló» de «el maestro respondió mal».
3. **Sin sustitución automática de modelo**: `synthesize_hub_v2` conserva el mecanismo `fallback_models` como capacidad opt-in, pero **en producción queda vacío**. Un 503/VRAM se marca `llm_unavailable` y la sesión se reintenta cuando haya VRAM; no se escribe un hub con un modelo de calidad no validada. Se descartó Spark tras comprobar el bake-off: `spark_x2_6_4b_hub_concise_hubnone3` (su perfil de hub, prompt *concise*) midió coverage media **0,189** (large 0,267 · medium 0,167 · small 0,133), y la muestra real con el prompt de producción `hub_synthesis_v2.txt` salió con alucinaciones (“el node pasé el K1”, “selection obligatorio”). El dato de «993 chars / schema OK» medía forma y longitud, no fidelidad.
**Alternatives**: (a) reducir el ctx de K2 — inútil: aun con ctx 0 los pesos (6.496 MB) superan los 6.188 MB libres; (b) fallback a CPU — K2 es GPU-only por diseño (fork CPU no desplegado) y el tiempo sería inaceptable; (c) reintentar el mismo modelo con backoff — es la dirección correcta, pero el nocturno ya reintenta la sesión al ciclo siguiente y no se implementa aquí; (d) seguir etiquetando todo como `invalid_output` — es el bug: castiga sesiones buenas y hace indiagnosticable el dolor; (e) usar Spark como respaldo — descartado por calidad (coverage 0,189 y muestra real con alucinaciones).
**Rationale / Evidence**: el journal conserva los 5 cuerpos 503 (`[SIP] generate sin choices (HTTP 503…)`) y la cadena `LLM call failed ('choices') → empty response → invalid_output`. Tests nuevos: `generate` con 503 lanza `SipInferenceError` con status/cuerpo (`test_sip_provider_payload.py`); excepción al generar → `llm_unavailable` y JSON roto → `invalid_output` (`test_hub_synth_json_repair.py`); el mecanismo de respaldo sigue cubierto con un `override_params` explícito (mismo módulo), pero el default de producción es `[]`. La re-síntesis real de las 5 sesiones del 5-dic escribió 4 hubs con **K2** (no con Spark): 246/246, 11/11, 8/8 y 2/2 miembros; la quinta quedó pendiente por `summary_over_hard_limit` (3.451 vs 3.000), no por VRAM.
**Consequences**: un 503 por VRAM deja de contar como rechazo de la sesión y deja de empujarla a la espera de 7 días; el WARNING dice `sintesis_llm_unavailable` y la sesión se reintenta cuando haya VRAM. No se degrada la anotación con un modelo peor. El mecanismo `fallback_models` queda disponible pero apagado; habilitarlo exige medir el candidato con el prompt de producción, no solo con la variante *concise*.

## [AD-166] El techo del summary es el esquema; la política no se reintenta
**Date**: 2026-12-05
**Status**: IMPLEMENTADO & MEDIDO.
**Context**: 20 sesiones quedaron EN ESPERA por `summary_over_hard_limit`. El tope relativo por ideas (`max(1.000, min(3.000, n×400))`, `distiller.py:618`) se comprobaba después de sintetizar (`hub_synthesis.py:427`) y rechazaba el hub; la compuerta lo contaba y, tras dos rechazos, lo re-pagaba a los 7 días **con el mismo input, el mismo modelo y el mismo prompt**. Todas las 20 tenían summary **<= 4.096** (máx. 3.451), así que ninguna superaba el esquema: el reloj no podía cambiar el veredicto. En `ea834d3d` la compactación normal no acortó (`summary_calls=1`, `compacted=False`) y el body 3.451 > hard 3.000, pero < 4.096.
**Decision**:
1. **Schema-first**: el único rechazo por longitud es `HUB_CONTENT_MAX_CHARS = 4.096` (el contrato de `content`). Si el summary cae entre la política y el esquema, **se escribe** y se marca `hub_summary_over_policy` + `hub_summary_policy_limit`; `is_stale_hub` no lo trata como legacy.
2. **Compactación más dura, una vez**: si el target normal no acorta, se intenta un target al 80 % del hard con instrucción explícita (“HARD LIMIT: must be at most N; preserve every idea”). Solo se acepta si el texto resultante es más corto (`hub_summary_hard_compacted`).
3. **> 4.096: dividir, no reintentar**: una PARTE que no cabe se divide recursivamente en mitades (máx. 3 niveles) y se sintetizan sub-partes con identidad propia; la raíz apunta a las sub-partes. Si una sola hoja no cabe, se bloquea con motivo (`hub_synthesis_blocked.json`).
4. **Determinista sin reloj**: una sesión/parte bloqueada se salta en el nocturno (`_is_blocked`/`_has_blocked_part`), salvo `force_sessions`. Al escribir el hub, `_clear_blocked` limpia el bloqueo. El wait de 7 días queda solo para fallos estocásticos (`invalid_output`), no para un techo de contenido.
**Alternatives**: (a) mantener el cap 3.000 y dividir siempre — las 20 no necesitan división (todas <= 4.096) y algunas tienen una sola idea larga que no se puede partir; (b) escribir sin compactar — se probó primero la compactación dura, que puede ahorrar contexto; (c) bajar el cap del esquema — perdería contenido válido; (d) seguir con el reloj de 7 días — es el bug: mismo input, mismo veredicto.
**Rationale / Evidence**: `ea834d3d` tenía 3.451 chars y hard 3.000; el esquema acepta hasta 4.096. Las 20 sesiones en espera tienen `chars` <= 4.096 (consulta a los marcadores `hub_synth_reject_detail`: 3.451 máx., 1.004 mín.). Tests: 468 en `-k "hub or distill or sip or inference or runtime"` (schema-first escribe, hard compaction acorta, parte > 4.096 se divide, > 4.096 bloquea sin reintento, marcador de `invalid_output` sigue su curso); `ruff`/`mypy` limpios. Prueba real: `e09513b0` (24 miembros) escribió su hub (24/24 hubbed, sin marcador, summary 1.621) con el código nuevo.
**Consequences**: un summary válido por esquema deja de bloquear la sesión para siempre; un body que no cabe se divide o se bloquea una vez, sin re-pagos por reloj; el nocturno no revisita bloqueadas; el operador puede forzar (`force_sessions` / `resynthesize_hubs.py`). El coste es una llamada extra de compactación dura cuando el modelo no obedece y, en casos extremos, más sub-partes.

## [AD-167] El presupuesto de salida del hub cubre la verbosidad medida; si no, se parte la ENTRADA
**Date**: 2026-12-05
**Status**: IMPLEMENTADO & MEDIDO.
**Context**: el job `507daaa7` escribió 19/21 sesiones. Las 2 fallidas no fueron recortadas por el pipeline: **el modelo cortó su propio JSON** al agotar `max_tokens: 2048` (~4 chars/token) — `df88603b` a 5.760 chars y `e0ac5dc5` (parte `0001-0077`, 77 miembros) a 7.692. `_parse_hub_payload` lo contaba como `invalid_output` y la sesión volvía al reloj de 7 días. La fila `hub` no fija `max_tokens` en `task_profiles.yaml`; el tope vive en `distiller_params.yaml`.
**Decision**:
1. **Subir `synthesize_hub_v2.max_tokens` a 3.072.** No recorta texto ni consume VRAM extra: el KV se reserva por `n_ctx` (16k), no por tokens de salida.
2. **Distinguir `invalid_output_truncated` de `invalid_output`**: un JSON sin cierre es un corte del MODELO, no un formato inválido; el aviso lo dice (`sintesis_invalid_output_truncated`).
3. **En una PARTE, `output_truncated` dispara `_split_part`** (igual que `summary_over_global`): se parte la ENTRADA en dos mitades por CONTENIDO (`_half_split_index`, frontera de miembro entero, ~50 % de chars). **Nunca se corta un texto ni una frase**; si una hoja de 1 miembro no cierra, se bloquea con motivo y sin reloj.
4. La raíz (una sola llamada) sigue siendo facturable si se corta: no hay input que partir sin inventar partes.
**Alternatives**: (a) dejar 2.048 y reintentar a 7 días — mismo input, mismo corte; (b) escribir el JSON truncado a medias — viola AD-115; (c) subir a 8k — margen innecesario y más latencia.
**Rationale / Evidence**: con 3.072, `df88603b` (35 miembros) escribió su hub (35/35 hubbed, sin marcador). `e0ac5dc5` seguía cortándose él solo a 11.674 chars; partida en `0001-0077~1.1` (15 miembros, 2.620 chars) y `~1.2` (10, 1.765), escribió **92/92 hubbed**, raíz con 5 partes, sin bloqueos ni marcadores. Tests: **438** en el barrido de `next` (468 en la rama de trabajo, con otro recorte de tests); nuevos: mitad por contenido sin partir miembros, parte truncada se divide, hoja truncada se bloquea. `ruff`/`mypy` limpios.
**Consequences**: el corte por presupuesto de salida deja de ser un veredicto sobre el contenido; las partes se parten solas y las hojas imposibles se bloquean una vez. El coste es una llamada más por parte partida (2 sub-partes + 1 fallida).

## [AD-168] El Búnker navega antes de grepear: `navigate`/`status` devuelven mapa, plan y estado en una llamada
**Date**: 2026-12-07
**Status**: IMPLEMENTADO en el árbol de trabajo de `next`.
**Context**: un fallo de política de recuperación dejó al agente respondiendo desde el código y un plan viejo, sin consultar el Búnker. La tool de memoria estaba detrás de un `search`, el catálogo no la mostraba y `search_memento` acertaba el frontmatter, no el contenido. El Búnker tenía el contenido y el mapa; lo que faltaba era una capa de **navegación** de primera clase: decir *dónde* está la decisión y *cómo va* el estado, no recuperar vecinos semánticos.
**Decision**:
1. **Dos acciones nuevas bajo `bunker_memory_api`**: `navigate` (mapa de `MEMORY.md`, snapshot, plan vivo y última nota) y `status` (lo mismo + `memento_diagnose --bank` + recibo de fuentes).
2. **Deterministas y read-only**: sin embeddings, sin escritura, sin enriquecimiento automático del prompt. El agente decide consultarlas; si se las salta, lo declara.
3. **`status` enfoca la arista viva del plan al nocturno** (`noche`, `nocturno`, `verde`, `degraded`, `cobertura`, `cierre`). En un plan con varias ramas vivas, el orden del documento no es prioridad. Las demás van en `otras aristas`.
4. **Recibo explícito**: `fuentes: index, snapshot, note, plan, memento_diagnose`. Un workspace desconocido lista los registrados; el alias `sharing` resuelve a `red-pill-sharing`; si el diagnóstico cae, `status` responde igual con `diagnóstico: ERROR`.
**Alternatives**: (a) inyectar resultados en el prompt — descartado: convierte la navegación en ruido y rompe la decisión del agente; (b) una skill del desk — no portable a todos los arneses; (c) más embeddings — no resuelve un problema de símbolos y rutas.
**Rationale / Evidence**: llamada real `status` con `workspace=sharing`, `topic=memento`: plan `MEMENTO-CIERRE-OPERATIVO` (`in-progress`), arista `P-09`, **noche 4 `COMPLETED 44/44`**, **noche 5 pendiente**, banco **1578 sesiones · 0 heridas · 0 cierres bloqueados**, aviso de procedencia (2 versiones de prompt). Tests: **118** en la superficie MCP (`test_navigate_status.py` + consolidada); `ruff check` limpio y `mypy` sin incidencias en el módulo nuevo.
**Consequences**: el agente tiene un puntero de primera clase antes de tocar el disco; la navegación sigue siendo simbólica y el recall sigue siendo semántico. El limbo y la señal `used` quedan como fases posteriores; no se toca la escalera del olvido.

## [AD-169] El limbo se mide antes de tocarlo: estados derivados y backfill opt-in
**Date**: 2026-12-07
**Status**: IMPLEMENTADO en el árbol de trabajo de `next`; backfill **no aplicado** a la banca viva.
**Context**: el motor calcula `reinforcement_score` y el recall normal filtra `>= 0.2`; la escalera de olvido decide el borrado con días activos y recuperaciones (30/60/105). Entre ambos hay un hueco: un engrama puede pasar hasta 105 días activos por debajo de 0.2 — no se recuerda, pero tampoco se olvida. Ese limbo era invisible.
**Decision**:
1. **Reporte derivado en lectura** (`scripts/limbo_report.py`, `memento_diagnose --limbo`): `active/cold/purgeable/immune/unknown`, más `structural` para hubs (los juzga el reaper, no la escalera). Sin escrituras y sin cambiar el gate.
2. **`unknown` es un bug visible, no un estado por defecto**: sin fecha legible, sin reloj o sin `reinforcement_score` (el filtro de Qdrant no lo vería). Los hubs sin score no son `unknown`: son `structural`.
3. **Promoción ≠ accesibilidad**: un engrama promovido al circuito largo pero con score < 0.2 sigue `cold`; la promoción es del escalón, no del recuerdo.
4. **Backfill opt-in**: `--backfill` calcula `memory_state`/`cold_since`/`cold_reason`/`revive_on_use` en dry-run; `--apply` es explícito. `purgeable` se omite salvo que se pida: la gracia de 14 días activos aún no está implementada y F2 no la finge.
5. **`status` lo enseña**: una línea con el total por estado y el frío más antiguo; el detalle completo vive en el reporte.
**Alternatives**: (a) bajar el gate de 0.2 — cambia el recall y no arregla la invisibilidad; (b) purgar ya lo que la escalera marca — viola “medir antes de tocar”; (c) escribir `memory_state` en el mismo pase — convierte una medida en una migración silenciosa.
**Rationale / Evidence**: barrido real read-only de 18.319 puntos: **17.160 active · 14 cold · 0 purgeable · 0 unknown · 1.138 structural**; el frío más antiguo lleva 21 días activos (score 0.136). Los 86 puntos sin `reinforcement_score` son todos hubs (5 social + 81 work), por eso no cuentan como `unknown`. Backfill dry-run: 17.181 candidatos (16.287 work + 894 social), agrupados por payload idéntico. Tests: **130** en MCP+limbo y **47** en la escalera del olvido; `ruff` limpio y `mypy` sin incidencias en los módulos nuevos.
**Consequences**: el limbo deja de ser invisible y se puede decidir con dato; no se borra nada ni se toca AD-122. Queda pendiente la gracia `cold → purgeable` y aplicar el backfill (decisión del Operador).

## [AD-170] Exposición y uso se separan: 0,1× para recuperar, 1,0× para usar
**Date**: 2026-12-07
**Status**: IMPLEMENTADO en el árbol de trabajo de `next`; flag activo tras reiniciar el daemon MCP (14:00). Ventana de vigilancia abierta.
**Context**: el recall reforzaba **todos** los hits devueltos con el incremento completo (`REINFORCEMENT_INCREMENT=0.1`) y además propagaba a sus asociaciones. Con el suelo en `0.2`, **dos recuperaciones** bastaban para cruzar el suelo: un engrama ubicuo se volvía “popular” sin haberse usado nunca. Recuperado ≠ usado.
**Decision**:
1. **Dos señales separadas.** `retrieved_count`/`last_retrieved_at`/`distinct_query_days` miden exposición; `used_count`/`last_used_at`/`use_ratio` miden uso. `distinct_query_days` cuenta días con consulta, no golpes: dos consultas el mismo día no inflan el contador.
2. **Peso de exposición `0,1×` del incremento unitario**, no del score absoluto: `0,1 × 0,1 = 0,01` por recuperación. Uso `1,0×` = `0,1`; uso con confirmación del Operador `1,5×` = `0,15`. Diez recuperaciones valen un uso; con suelo `0,2`, hacen falta 20 recuperaciones para cruzarlo (antes, 2).
3. **`mark_used` es la puerta del uso.** Acción nueva de `bunker_memory_api`: recibe los IDs citados y refuerza el score, pero **no toca `recall_count` ni `recall_stamps`**. AD-122 sigue leyendo recuperaciones; D-03b la cambiará a `used` tras la simulación E3.
4. **La propagación sigue al uso, no a la exposición.** Con la señal armada, `recall` no propaga; `mark_used` propaga un salto a `0,25×` solo desde los engramas usados. Rechazado y abstención no refuerzan.
5. **Flag reversible** `RAG_USED_SIGNAL_ENABLED` (off por defecto): apagado reproduce el comportamiento anterior exacto. `RAG_EXPOSURE_WEIGHT` es el peso, calibrable con dato.
**Alternatives**: (a) mantener `0,1` por cada hit — es el bucle medido; (b) exposición `0` — pierde la señal débil de “se recupera mucho, quizá sirve”; (c) cambiar la escalera ahora — D-03b exige simulación y enmienda AD-122, fuera de F3.
**Rationale / Evidence**: aritmética del motor: `REINFORCEMENT_INCREMENT=0,1`, suelo `0,2`; antes 2 recuperaciones cruzaban, con `0,1×` hacen falta 20. Tests: **143** verdes en MCP + olvido + F3; nuevos `tests/test_rag_f3_used.py` (peso unitario, contadores por día, `mark_used` sin tocar `recall_stamps`, propagación 0,25× solo desde uso, `1,5×` con confirmación). `ruff` limpio y `mypy` sin incidencias en `memory.py`.
**Consequences**: recuperar deja de premiar como usar; el score ya no sostiene solo el cluster popular-inútil. La escalera sigue intacta hasta D-03b. **Vigilancia abierta**: A/B `0×/0,1×/1×`, cluster popular-inútil y memorias útiles perdidas; si `0,1×` no basta o recorta de más, se ajusta `RAG_EXPOSURE_WEIGHT` con dato.

## [AD-171] Panel de uso: medir recuperado-vs-usado antes de tocar la escalera
**Date**: 2026-12-07
**Status**: IMPLEMENTADO en el árbol de trabajo de `next`; read-only. `status` lo incorpora.
**Context**: AD-170 separó exposición y uso, pero sin un instrumento la ventana de vigilancia se decide a ojo. Hacía falta ver, por engrama y por colección: cuántas veces se recupera, cuántas se usa, qué ratio sale, si el score distingue usados de expuestos-sin-uso y qué memorias útiles están a punto de perderse. El banco tiene 17.181 engramas y 1.138 hubs; recorrerlo entero en cada consulta sería ruido.
**Decision**:
1. **Barrido filtrado por defecto.** `retrieved_count >= 1` (o `used_count >= 1`) trae solo lo que ya tiene señal; el resto se cuenta con `count()` para reportar “nunca vistos”. `--full` existe para medir la línea base completa, no para el uso diario.
2. **Cuatro cortes explícitos.** Exposición (`retrieved>0`), uso (`used>0`), nunca visto (`retrieved==0`) y **popular-inútil** (`retrieved >= min_exposure` y `used == 0`). El umbral de alerta se calcula desde el motor: con `0,1×` y suelo `0,2`, **20 recuperaciones**; `min_exposure=5` es la lista de vigilancia temprana.
3. **Los hubs no se esconden.** El recall devuelve raíces `synthesis_hub`; excluirlas del panel cegaría justo lo que más se recupera. Se cuentan en el total y se desglosan (`engrams` + `hubs`, `hub_exposed`/`hub_used`), pero no entran en “usados en frío” porque la escalera no los juzga.
4. **Brecha de score como contraste.** Se compara el score medio de los usados con el de los expuestos-sin-uso. Si la brecha no es positiva, el refuerzo no está premiando el uso y hay que mirar el motor, no el reporte.
5. **Usados en frío = riesgo visible.** Un engrama usado pero aún por debajo del suelo (`cold`/`purgeable`) se lista aparte: el uso real no siempre basta para salvarlo (un uso con una sola recuperación da `0,11 < 0,2`).
6. **Snapshots fuera de Qdrant.** `--save` escribe un JSON gzip en `state/rag_usage/`; `--diff` compara dos fotos (eventos, nuevos usados, cluster que entra/sale, delta de score de usados). Es el instrumento de la ventana A/B, sin escribir en la banca ni tocar la escalera.
7. **Visible donde se pregunta.** `status` añade una línea `uso:` (expuestos, usados, ratio, popular-inútil, usados en frío) con la misma fuente y recibo.
**Alternatives**: (a) panel por SQL/log — el dato ya vive en el payload y se perdería la foto por engrama; (b) barrido completo siempre — 17k puntos por consulta para ver cuatro contadores; (c) usar `recall_count` como “uso” — es la confusión que AD-170 acaba de separar.
**Rationale / Evidence**: panel en vivo sobre la banca: **18.319 puntos (17.181 engramas + 1.138 hubs)**; línea base `0 expuestos · 0 usados`. Tras una recuperación real, 3 hubs quedaron expuestos (`retrieved_count=1`, `use_ratio=0`): el barrido filtrado los ve y el desglose `hubs: expuestos 3 · usados 0` evita que el caso más recuperado quede oculto. Tests: **173** dirigidos (MCP + limbo + F3 + panel) y **5.418** en la suite completa (`premerge_gate` verde: estilo, hook vivo y presupuesto 71 %; capacidades `SKIP` sin sandbox `dokime`). `tests/test_usage.py` cubre ratio/deriva, clusters, snapshot/diff y barrido real sobre colección temporal de Qdrant. `ruff` y `mypy` limpios en los módulos nuevos.
**Consequences**: la vigilancia de AD-170 ya tiene instrumento y línea base. El A/B `0×/0,1×/1×` sigue pendiente de ejecución controlada en Dokimé; el panel no cambia pesos ni escalones. D-03b (escalera lee `used`) sigue fuera hasta E3.

---

## [AD-172] F3 cerrado: `0,1×` para la exposición, con criterio de banco y evidencia A/B
**Date**: 2026-12-07
**Status**: ACEPTADO & IMPLEMENTADO. F3 cerrado; el A/B pasa a ser instrumento de vigilancia.
**Context**: AD-170 separó exposición de uso y AD-171 dio el panel, pero faltaba la prueba de que el peso `RAG_EXPOSURE_WEIGHT=0.1` hace lo que promete: que recuperar sin usar no infle el score como usarlo. Sin banco controlado, la ventana de vigilancia se decidía a ojo. El banco anterior (Dokimé) sólo medía tool-use, no exposición-vs-uso.
**Decision**:
1. **Se queda `0,1×`.** El peso se juzga por una condición binaria por trial: *el punto más inflado sólo por exposición no puede superar a la memoria usada menos reforzada*. Si la supera, el peso es demasiado alto.
2. **El banco es el juez, no la media.** Se descartan los trials con algún turno vacío o con timeout (dejan la sesión tocada; medido: 40 % en el peor lote). La comparación se hace sobre trials válidos, con semilla, hash del fixture y knobs del panel en el manifiesto.
3. **Un turno vacío se reintenta una vez; un timeout invalida el trial.** Vacío = el modelo no escribió texto (fallo de generación, no respuesta); el timeout es thrash de exploración y cortar ahorra GPU.
4. **El muestreo del servidor es parte del instrumento.** El escenario declaraba `0.2` pero `llama-server` corría con el default `0.8`: el 4B se iba de exploración (t1 de 15 s a 600 s). Se añade `DOKIME_LLAMA_EXTRA` y el banco corre a `--temp 0.2 --top-p 0.95`, que es lo que el manifiesto dice.
5. **La disciplina de `mark_used` no reabre el peso.** Que el 4B declare memorias de Selene u obsoletas es un fallo del modelo; se arregla en el prompt/la tool, no bajando el peso.
**Alternatives**: (a) fiarse del ratio de uso del panel en la banca viva — no hay contraste, todo sube; (b) comparar medias de score — una cola mueve la media y tapa el caso que importa; (c) dejar `1,0×` y vigilar — el A/B demuestra que en ese brazo la exposición gana siempre.
**Rationale / Evidence**: banco Dokimé, Spark 4B 64k, 10 engramas (4 útiles, 4 ajenos, 2 obsoletos), 7 turnos. **Lote con el muestreo ya aplicado (temp 0.2):** `0,1×` → exposición **+0,0020/recuperación**, máximo sin uso **0,804-0,818** frente a mínimo usado **0,821-0,825**: la exposición no adelanta al uso en **4/4** trials válidos. `1,0×` → **+0,0159**, máximo sin uso **0,867-0,882** por encima de las usadas (**0,833-0,857**) en **2/2**. El lote anterior con temp 0.8 replicó la dirección (**4/4** y **3/3**). La razón entre brazos es **7,7-7,9×** (no 10×) porque el motor bayesiano es sublineal: `α += 5·incremento` sobre `E[θ]=α/(α+β)`.
**Consequences**: F3 queda cerrado con criterio reproducible (`scripts/rag_usage_probe.py` + `scripts/rag_usage_compare.py`, 20 tests herméticos con los de F3). La vigilancia sigue con el panel de AD-171 sobre la banca viva, sin cambiar pesos. D-03b (que la escalera lea `used` en vez de recuperaciones) sigue aparte y sólo después de E3. Queda abierto, como hallazgo de modelo: el 4B elige mal qué declarar como usado.

---

## [AD-173] `mark_used` con guard de procedencia: el uso se demuestra, no se declara
**Date**: 2026-12-08
**Status**: ACEPTADO & IMPLEMENTADO & MEDIDO & FUSIONADO en `next`. Bench final `fbb6e70f` **3/3 PASS**: t7 **4/4**, precisión/recall **1.0** y **0 ajenos/obsoletos** en los tres trials. Pre-PR `f2b6443a` **VERDE**: estilo, suite 5.434, capacidades 15/15, hook vivo y presupuesto (70 % de ahorro).
**Context**: el A/B de AD-172 dejó abierto que el 4B declara con `mark_used` memorias de Selene y obsoletas en ambos brazos. La tool aceptaba cualquier UUID (solo validaba formato), la superficie de recall listaba UUIDs sin proyecto/estado/sello, y el turno de declaración pedía reconstruir el mapa desde turnos anteriores. No era un fallo de recuperación ni de peso: era un fallo de **atribución**.
**Decision**:
1. **El guard es de procedencia, no de utilidad.** `mark_used` solo acepta ids del conjunto de candidatos que la sesión recuperó (`RAG_USED_SCOPE=session_ring`, TTL 30 min, tope 20 recalls), con cita literal del engrama (`evidence: {id: quote}`), sin obsoletos y con `target` opcional (p. ej. `{"project": "Helios"}`; en la tool es `target` para no colisionar con el `scope` del recall). Devuelve `rejected` con motivo; no ignora en silencio. Si la llamada trae `answer` (el plan/texto) y `target`, el servidor **completa** las memorias vigentes del target citadas en el texto que el modelo no listó: la respuesta es la cita, el modelo no tiene que acertar todos los UUIDs.
2. **La respuesta no es imprescindible.** La tool call no lleva la respuesta, pero el espejo/interceptor puede verla cuando el arnés tiene hook. Para no depender del hook, la cita se valida contra el engrama; el oráculo del banco (`declared_precision`/`declared_recall`) comprueba la respuesta.
3. **`operator_confirmed` no es un bypass.** Solo se honra si el canal de identidad tiene rol `operator`; el modelo no puede autoconfirmarse el 1.5×.
4. **La política de pesos no cambia.** Se mantiene AD-172: exposición `0,1×`, uso `1,0×`. El guard no toca la escalera AD-122 (`recall_count`/`recall_stamps`).
5. **`mark_useful` queda fuera.** Si se implementa, es una señal de debug/refinamiento de pesos ("¿lo que devuelvo sirve?"), separada del refuerzo; no se mezcla con `used_count` en este spinoff.
6. **La forma del recall cambia.** Bloque copiable `id → proyecto → estado → sello`; fuera el `used_ids: []` que siempre estaba vacío. Los knobs viven en config (`RAG_USED_*`), no hardcodeados.
**Alternatives**: (a) solo prompt — el 4B ya fallaba con el prompt actual; (b) validar solo contra la última respuesta del espejo — depende de hooks y no prueba el engrama; (c) renombrar a `mark_useful` y cambiar la política — el Operador prefiere terminar S-01 y decidir después; (d) juez LLM — mismo sesgo y coste, no determinista.
**Rationale / Evidence**: el fallo del 4B es de atribución, y la atribución sí es determinista (sesión + cita + estado). La utilidad es subjetiva: solo el modelo/operador puede decir si sirvió; el guard no la finge. Tests herméticos: `tests/test_rag_used_guard.py` (registro/TTL/tope, cita, obsoletos, scope, advisory, `operator_confirmed`) + `tests/test_rag_usage_probe.py` (receta, métricas de atribución, ajeno declarado) + F3/MCP. Banco: `configs/bench/rag_uso.yaml` gana `project/status`, la receta `configs/prompts/recipes/rag/mark_used/minimal-4b.md` y el probe `--guard strict|advisory`; el baseline del 7-dic reproduce el fallo sin re-ejecutarlo.
**Primer lote (job `b8468b27`, n=3):** t7 **4/4 en 2/3** trials; **precisión 1.0 y 0 ajenos/obsoletos en 3/3**. Trial 1 declaró 1/4 (disciplina del modelo, no del guard) y el `t6_plan` daba **falso negativo** por mencionar S-5012 en “Descartados (Selene, otro proyecto)”; corregido en `e2e00b6` (ventana de descarte) + receta “todas las vigentes que citaste”. El fallo original queda cerrado por el guard; la declaración completa depende de la receta/modelo.
**Reintento 2 (job `266f2cba`, guest aislado):** trials 1-2 **PASS** con t7 **4/4**, precisión/recall 1.0 y 0 ajenos/obsoletos. El primer `mark_used` de t1 chocó con el `scope` del recall en el schema del padre; renombrado el filtro a **`target`** (`731aa55`). En t2 el 4B copió `sello=...` del bloque como cita; el guard lo rechazó y el modelo corrigió; receta explícita (`dbce690`). El rechazo accionable es lo que permite la corrección.
**Smoke final (`9cc36b3`, `141131`):** el bloque de recall pasa a enseñar la **unión de candidatos de la sesión** (`RAG_USED_CANDIDATE_LIMIT=12`, no solo el último recall): el trial 3 anterior declaró 3/4 porque la convención se recuperó en t4. Con `target` + unión, `--trials 1` → **4/4 en 13,3 s y 1 tool**, PASS.
**Compleción por cita (`52b6887`, `142000`):** el job `74a6156f` mostró que el 4B puede listar 3 y decir 4; el `[USED] 3/3` no lo corrige. `mark_used` acepta `answer` (el plan) + `target` y **completa** las vigentes del target cuyo `seal` aparece en el texto; la cita es la respuesta. Smoke: t7 **4/4**, 24,6 s, 1 tool, PASS.
**Sesión única por trial (`dd00a97`, `142608`):** el MCP server es un proceso largo y el ring caía a `default` entre trials; el 4B copiaba UUIDs del trial anterior (`[USED] 4/8 · completadas=4`). El probe pasa `REDPILL_ORIGINATOR=bench:<sesión>` al `pi`/proxy y el veredicto pasa a **efecto** (`used_count`), no a la lista del modelo. Smoke: t7 **4/4**, 18,2 s, 1 tool, PASS.
**Job final (`fbb6e70f`):** **COMPLETED 3/3 PASS** en los tres trials: t7 **4/4**, `declared_precision`/`declared_recall` **1.0**, **0 ajenos/obsoletos**, `final_plan` y 7/7 turnos. El fallo original (declarar Selene/obsoletas) queda cerrado; el 4B declara las 4 vigentes de Helios.

**Pre-PR y aterrizaje (`f2b6443a`):** la puerta previa al merge sale **VERDE** — estilo, suite completa (5.434), capacidades 15/15 por el transporte real, hook vivo y presupuesto `gateway` con 70 % de ahorro. El primer intento había salido ROJO por indentación con espacios en el docstring de `rag_used` y en `GUEST_RULES` (protocolo Sound of Silence); corregido en `c2591a7`. La rama se fusiona en `next` con el Operador en la sesión.
**Consequences**: `strict` es un cambio de contrato (sin evidencia se rechaza), seguro porque la señal está ON con 0 usos. El panel expone `guard/scope/ttl`; el bench mide `declared_precision`, `declared_recall` y `foreign_or_obsolete`. `mark_useful` queda como idea futura (§9.9 del RFC), no como refuerzo. D-03b sigue fuera.

---

## [AD-174] Router local de modelos: un endpoint estable y switch solo en idle
**Date**: 2026-12-09
**Status**: IMPLEMENTADO en `next` (PoC). Servicio `redpill-local-router.service` activo en `127.0.0.1:8780`; Qwen4 es el modelo principal.
**Context**: OpenCode y Pi ya podían hablar con PolyStrata, pero cada modelo vivía en su puerto y su unidad. Elegir en el picker un modelo cuyo servidor estaba parado daba `connection refused`; el conmutador manual `redpill-local-model` funcionaba, pero convertía al Operador en el scheduler. Con una sola GPU y un solo modelo a la vez, faltaba una pieza que uniera `model` del request con el ciclo de vida de la unidad.
**Decision**:
1. **Proxy fino OpenAI-compatible** en `127.0.0.1:8780` delante de las unidades systemd; no un motor ni un segundo catálogo. `GET /v1/models` publica los tres modelos; `GET /status` da modelo activo, peticiones en vuelo y `last_switch_ms`.
2. **Switch solo en idle.** Si el modelo pedido no es el activo, se espera a que `active_requests == 0` hasta 30 s; si sigue ocupado, `409 model_busy`. Nunca se expropia una generación en curso.
3. **Un modelo = una unidad = un puerto.** El router para la unidad actual, arranca la destino y sondea `/v1/models` hasta 240 s; errores en sobre OpenAI (`unknown_model`, `model_busy`, `backend_unavailable`, `load_timeout`).
4. **SSE sin tocar.** `stream=true` se pasa con `StreamingResponse`; el cliente ve los chunks del backend, no un buffer.
5. **Qwen4 por defecto**; Gemma se queda en **128K** (medido; 256K nativo, sin BasinKV) e Inkling en **256K BasinKV** (medido; 512K no recomendado). 256K cabe en Gemma, pero a 180K el prefill son 169 s y el decode 30,7 t/s; no es el punto dulce.
6. **Sin hibernación.** Cambiar de modelo mata la KV y el prompt cache; el retorno paga prefill. El router no lo esconde: solo cambia en idle. S-04 sigue siendo la pieza para el cambio en caliente.
**Alternatives**: (a) seguir con el conmutador manual — el Operador acaba siendo el scheduler y el error de "servidor apagado" es inevitable; (b) providers directos por modelo — se probaron como fallback `(directo)` y se quitaron al confirmar que el router basta; (c) implementar ya el runtime en `redpill-llm` (8760) — es el destino, pero un PoC de 1 día no justifica tocar el router de los jobs; (d) expropiar la generación en curso — rechazado sin S-04.
**Rationale / Evidence**: `tests/test_local_router.py` **10/10** (catálogo, unknown model, busy/409, switch, fallo de arranque, config, ficha y flavors con `model_name` compartido). E2E con OpenCode: Qwen4→Gemma **10,0 s** y vuelta **24,1 s** con la config de 32K; con la de 128K, **16,6 s** y **25,7 s**. SSE verificado (34 chunks). Techo de Gemma medido con aguja: 64K (48.054 tok, 2.053 t/s prefill, 71,6 t/s decode, 19,1 GiB), 128K (96.054, 1.546 t/s, 51,5 t/s, 19,8 GiB) y 256K (180.054, 1.065 t/s, 30,7 t/s, 20,7 GiB, 7,49 GB VRAM). La aguja no se validó porque el `reasoning_content` consumió el presupuesto de 128 tokens: se mide capacidad, no recuperación a distancia. Techo de Inkling: 64K dense (48.050 tok, 1.528,7 t/s, 45,2 t/s, 18,2 GiB, aguja OK), 128K dense (96.050, 1.267,5 t/s, 34,8 t/s, 18,2 GiB, aguja OK) y **256K BasinKV** `sphere/wht_int4` resident 3072 (180.050 tok, 991,2 t/s, 51,6 t/s, 19,1 GiB, 7,49 GB, aguja OK); 256K dense falla con `not enough VRAM to grow the attention cache`; 512K no recomendado. Bench Dokimé/Titanium apagado el mismo día (contenedores parados, volúmenes conservados).
**Consequences**: un endpoint estable para OpenCode/Pi; el picker puede ofrecer los tres modelos sin `systemctl` manual; el operador ya no es el scheduler. Límites: el router solo ve su propio tráfico — el puente del bench a 8080 y los clientes directos no cuentan, y un switch los corta; regla del PoC: no conmutar con el bench en uso. El estado de la GPU sigue siendo uno; la hibernación (S-04) es la que permitirá cambiar sin pagar el prefill. Siguiente paso: delegar el control en `redpill-llm` y publicar el catálogo desde `model_catalog.yaml`. La ficha `card` (capacidades, effort, cuantización y contexto medido) ya viaja en `/v1/models`; medir los niveles de effort y añadir líneas por contexto queda en S-07.

## [AD-175] Variantes por petición en el router: `inject` sin duplicar unidad

**Date**: 2026-12-09
**Status**: IMPLEMENTADO en `next`; `tests/test_local_router.py` **15/15**; servicio reiniciado con 8 entradas.
**Context**: Gemma 4 con el effort por defecto (`on`) genera razonamiento sin tope útil: en una sesión nueva el presupuesto era `contexto − prompt` (97.907 tokens con 33k de arranque) y, con `max_tokens: 8192`, el servidor deja 6.144 de pensamiento. El cliente no ve nada (OpenCode declara `reasoning.supported: false` y no pinta `reasoning_content`), así que la UI se queda en *Working* mientras la GPU piensa. PolyStrata ya soporta `reasoning_budget_tokens` por petición, pero OpenCode no puede inyectar campos arbitrarios en el body: se probó `variants.settings` con esa clave y no llegó al servidor (el log seguía mostrando `budget 6144`). Duplicar unidades por nivel sería absurdo: mismo modelo, misma KV y mismo puerto.
**Decision**:
1. **`inject` opcional por entrada del catálogo.** El router rellena en el body los campos que el cliente no trae; lo que el cliente manda siempre gana.
2. **Varias entradas pueden compartir `unit` y `port`.** El puerto repetido solo se rechaza si cambia la unidad. Cambiar entre variantes es cambiar el body, no el proceso: no hay `systemctl`, no se pierde la KV y `last_switch_ms` no se toca.
3. **El id de la variante se traduce a `model_name`** antes de proxear: el backend conoce su nombre, no el del nivel.
4. **`_wait_idle` cuenta por unidad**, no por id: una generación viva en cualquier variante bloquea el cambio de modelo.
5. **Fix del contador con `stream=true`.** Antes `release()` se ejecutaba al devolver el `StreamingResponse` (el `finally` del `try`), así que `/status` decía `active_requests: 0` con una generación en vuelo y un switch podía matarla. Ahora se libera al cerrarse el stream.
**Variantes de Gemma en local**: `bajo` 512, `medio` 1.536 (por defecto), `alto` 4.096 y `sin tope` (comportamiento actual, `answer_room` del servidor deja ~6.144). `off` sigue como variante del proveedor (effort binario).
**Alternatives**: (a) tres unidades distintas — mismo modelo cargado tres veces, 22 s de carga y VRAM para nada; (b) `reasoningEffort: low|medium|high` en el cliente — el servidor lo mapea a la tabla de familia y no al presupuesto, así que no es un tope real; (c) dejar el `reasoning_budget_tokens` en el run-config — no se aplicó en este arranque (sin línea `thinking budget:` en el log) y, si se aplicara, caparía también la variante sin tope; se retiró del config.
**Rationale / Evidence**: `tests/test_local_router.py` **15/15** (catálogo, unknown model, busy/409, switch, fallo de arranque, config, ficha, flavors con `model_name` compartido, `inject` con el cliente ganando, variantes que comparten unidad sin switch, stream contado hasta cerrarse y puerto compartido). E2E: `opencode run -m local-router/gemma-…-low` → `budget 512` en el log del motor; `low` **3,9 s** y `xhigh` **3,5 s** con el mismo PID del proceso (sin recarga). La respuesta de Gemma con razonamiento (`sin tope`) se valoró como buena y coherente, así que se conserva como opción.
**Consequences**: los niveles son **variantes**, no flavors: no gastan puerto ni VRAM y no pagan switch. El `inject` es genérico — sirve para cualquier parámetro de petición (temperatura, `top_p`, límites), no solo para el presupuesto de pensamiento. Límite: el router solo inyecta lo que no viene del cliente, y sigue sin ver el tráfico que no pasa por él.

## [AD-176] `POST /admin/unload`: descargar el modelo sin `systemctl` a mano

**Date**: 2026-12-12
**Status**: IMPLEMENTADO en `next`; `tests/test_local_router.py` **20/20**; router reiniciado con los endpoints.
**Context**: tras la actualización del sistema, el router no arrancó (unidad `disabled` y `linger=no`) y el IDE daba `ECONNREFUSED`; se habilitó y se añadió `loginctl enable-linger`. Al revisar el helper local `redpill-local-model` se vio que **no lo instala el paquete** (solo `red-pill` y `media-gen` están en `[project.scripts]`): era un bash suelto en `~/.local/bin` con las unidades y puertos hardcodeados, duplicando `local_router.json`. AD-174 lo mencionaba como si fuera del proyecto.
**Decision**:
1. **El contrato vive en el router**: `POST /admin/unload` con body opcional `{"force": bool}`. Sin `force` respeta la política de idle (`409 model_busy` si hay peticiones en vuelo); con `force` las corta.
2. Para cada unidad única del catálogo se para su `systemctl --user stop` y se espera a que el puerto cierre (misma mecánica que un switch). Devuelve `unloaded`, `was_active` y `before`/`after` con VRAM (`nvidia-smi`) y RAM (`/proc/meminfo`), best-effort: si no están, el endpoint sigue funcionando sin métricas.
3. **El helper local queda como cliente fino** del endpoint (`curl` + formateo), con `REDPILL_ROUTER_URL` para apuntar a otro puerto y un *fallback* a `systemctl` si el router no responde. Sin unidades hardcodeadas.
4. Las unidades de modelo siguen `disabled` a propósito: el router las levanta por demanda (una GPU, un modelo). `redpill-local-router.service` queda `enabled` y con `linger` para sobrevivir al reinicio.
5. **`POST /admin/load`** arranca un id del catálogo sin pedir una generación (para el resto, levanta la unidad y espera). Con eso el helper no conoce modelos: `list` lee `/v1/models` y cualquier id se arranca por nombre; `qwen4` queda como alias del id largo. Añadir un modelo al catálogo basta para que aparezca y se pueda arrancar.
**Alternatives**: (a) subcomando en el paquete `red-pill local-model` — funciona con el router caído, pero habla con systemd desde dos sitios; (b) dejar el bash local sin endpoint — cada cliente (IDE, CLI) necesitaría permisos y lógica propia; (c) parar las unidades desde el plugin del IDE — no debe tener acceso a systemd.
**Rationale / Evidence**: `unload` probado contra un router de prueba en `:8799`: devuelve `unloaded`, `before`/`after`, y el camino sin router para las unidades directamente (medido en la máquina real: −5.514 MiB VRAM y −11.044 MB RAM). `list` y `load` probados en vivo: los 3 ids del catálogo con su contexto, arranque del flavor 32K en **8,1 s** y error limpio para un id desconocido; vuelta al 256K en 21,8 s. El router sigue arriba tras el unload y recarga en el siguiente request (28 s en frío, medido el 11-dic).
**Consequences**: un solo lugar decide qué unidades existen (el catálogo) y quién las para (el router). El plugin del IDE podrá descargar el modelo con un `POST` sin `systemctl`. `redpill-local-model` deja de ser código muerto: es un alias del endpoint. Pendiente: `redpill local unload` en el paquete si se quiere una vía sin bash.

## [AD-177] `red-pill local-model`: el helper bash se retira

**Date**: 2026-12-12
**Status**: IMPLEMENTADO en `next`; `tests/test_cli_local_model.py` **7/7**; `red-pill local-model` verificado en vivo.
**Context**: AD-176 dejó el contrato en el router, pero la vía de uso seguía siendo un bash local (`~/.local/bin/redpill-local-model`) con el catálogo codificado a mano y un `status` que mezclaba units, GPU y RAM. El Operador pidió una sola vía desde el paquete: `red-pill local-model`.
**Decision**:
1. **`red-pill local-model [list|status|load <id>|unload]`**, cliente fino de `/v1/models`, `/status`, `/admin/load` y `/admin/unload`. Sin verbo, `list`.
2. **`/status` del router se enriquece** con `units` (estado de cada unidad del catálogo) y `stats` (VRAM/RAM, best-effort). Así el CLI no habla con systemd ni con `nvidia-smi`.
3. **`unload` conserva el plan B**: si el router no responde, para las unidades `polystrata-*` activas por `systemctl` y reporta el delta. Es el único camino directo a systemd, y solo en el caso de recuperación.
4. **Se retira `redpill-local-model`** de `~/.local/bin`; la config del equipo sigue sin versionarse, lo versionado es el cliente y el contrato.
**Alternatives**: (a) mantener el bash como alias — dos clientes y un catálogo hardcodeado que se desincroniza; (b) que el CLI leyera `local_router.json` — duplica la resolución de XDG y no funciona con el router en otro puerto; (c) sin plan B — el router caído deja la GPU ocupada sin salida desde el CLI.
**Rationale / Evidence**: `list`/`status`/`load` verificados contra el router vivo (3 ids, unidades `inactive/active`, VRAM 7190 MiB y RAM 18937 MB, `load` idempotente con `switch None`). Tests del CLI 7/7 y del router 21/21; ruff limpio.
**Consequences**: un solo punto de entrada (`red-pill local-model`), el catálogo sigue siendo la fuente de verdad y añadir un modelo no exige tocar código. Límite: el CLI necesita el paquete instalado (`uv run` o `.venv/bin/red-pill`); el `unload` con router caído sigue dependiendo de systemd.

## [AD-178] Una deuda ya pagada deja de sostener el dolor `jobs_degraded`
**Date**: 2026-12-13
**Status**: IMPLEMENTADO en `next` (RFC-JOBDAG-003 del desk, opción A); 8 tests nuevos, 40 en las suites vecinas, `ruff` limpio.
**Context**: `02158f5b` (nocturno del 12-dic) cerró **DEGRADED** con 3 etapas de deuda real; el ciclo siguiente `80aa4fb7` completó esas mismas etapas y salió **COMPLETED 34/34**. El dolor `jobs_degraded` siguió 22 h citando el job viejo (Int 8.5, en todos los digests) porque `job_health()` contaba `status = 'DEGRADED'` sin ventana y sin mirar si la misión ya había cerrado limpia después, `degraded_jobs()` atribuía con el mismo criterio, la única caducidad era `purge_hygiene` a 7 días y `job_monitor` reinyectaba a 3.0 cada 300 s. Cuarto caso del mismo patrón (WARN de `memento-invariants` por `_GAP_MIN`, señales de formato/tipado rancias, `sip_stuck` fósil): **el tablón dejaba de distinguir dolor vivo de cicatriz**.
**Decision**:
1. Un DEGRADED sólo sostiene dolor si **no** existe un terminal limpio posterior de la misma misión. Tres condiciones, todas necesarias: misma `mission_id` **y** mismo `source`; `status = 'COMPLETED'` con `updated_at` posterior; y **sin `soft_failures`** en el checkpoint (un COMPLETED con deuda escondida no paga nada).
2. `mission_id IS NULL` **no supersede**: sin misión no hay con qué emparejar y el lado seguro del error es seguir doliendo.
3. El mismo fragmento (`_SUPERSEDED_SQL`) se aplica al recuento (`job_health`) y a la atribución (`degraded_jobs`), para que el número y el QUIÉN no puedan discrepar.
4. **La fila DEGRADED no se toca**: la supersesión es de vigencia, no de historia. `purge_hygiene` la retira a los 7 días como siempre.
**Alternatives**: (a) supersesión por etapas — más exacta y frágil: el fan-out cambia el número de instancias y `soft_failures` se keyea por etapa; descartada para el primer paso. (b) caducidad por edad — apaga el dolor de un fallo crónico que nadie ha mirado; descartada. (c) evaporar la señal a mano — limpia el tablón y deja el criterio intacto, así que el siguiente nocturno vuelve a mentir.
**Rationale / Evidence**: `dag_schedule` sólo escribe `soft_failures` cuando hay deuda («un checkpoint limpio no engorda»), así que un COMPLETED limpio no tiene la clave → `json_extract` devuelve NULL → supersede; verificado en el driver antes de elegir el predicado, no supuesto. Contra la cola real (read-only): **degraded vivos = 0** y la fila DEGRADED total sigue en 1. Ocho casos cubiertos: superseded no cuenta · único sí · misión distinta no · COMPLETED anterior no · COMPLETED con `soft_failures` no · sin `mission_id` sí · otro `source` no · la fila sobrevive. `tests/test_job_degraded_supersession.py`, corrido desde la raíz de su worktree para validar la rama y no el árbol vivo.
**Consequences**: una deuda pagada deja de cobrar intereses sin borrar registro. El riesgo de enmascarar un fallo crónico queda acotado por las tres condiciones: un job que vuelve a degradar crea una fila DEGRADED **nueva y posterior**, que ninguna supersesión alcanza. El dolor sólo desaparece del tablón cuando el daemon que lo emite corre el código nuevo: aterrizar la rama **sin reiniciar** `redpill.service` no lo apaga.

## [AD-179] El engrama nace con la marca de su sesión (MEM-014)

**Date**: 2026-12-14
**Status**: IMPLEMENTADO en `next` (merge local; **sin push**). 10 tests nuevos, 668 del área verdes, `ruff`/`mypy` limpios en lo tocado.
**Context**: la política de ingesta por sesión ya decidía qué se destila (turnos, nota de artefacto o nada) y el render de una sesión `artifacts` ya lleva el marco «esto NO es una conversación». Pero el engrama ascendido no decía de dónde venía: en Qdrant, una nota de artefacto de benchmark y una conversación del Operador eran indistinguibles por payload. El marco vivía en el texto; la distinción tiene que vivir en el dato.
**Decision**:
1. **Marcador determinista, sin LLM.** `marker_for_session(source, session_id)` resuelve la política y devuelve `session_kind` + `ingest` (+ `evidence_type`: `test` para bench, `artifact` para ops cuando el ingest es `artifacts`). Una sesión `dialog/full` no añade claves: el default no engorda el payload de las sesiones normales.
2. **La ascensión ignora `RED_PILL_SESSION_KIND`.** Ese env es del nacimiento de la sesión; el proceso del sueño corre con el entorno del daemon y, si se leyera ahí, marcaría todo el banco. La fila explícita y el hint de cwd/misión siguen valiendo.
3. **Se escribe al ascender, no al anotar.** `ascender()` añade el marcador al payload; el ascenso estático, el refuerzo polaroid y el weaver lo propagan. Los hubs sintetizados heredan la marca de su sesión. Así una sesión marcada *después* de estar anotada también nace marcada.
4. **El recall etiqueta, no esconde.** `recall_label()` pinta `[BENCH · ARTEFACTO]` en el dossier de Oracle, en el `recall` de `bunker_memory_api`, en `red-pill search` y en el RAG automático. La significancia, la ruta y la escalera de olvido no cambian: el engrama se recupera igual y decae igual; el marcador sirve para leerlo con contexto y para purgar por tipo.
**Alternatives**: (a) una rama condicional en el prompt de anotación — sube `annotate_prompt_version`, obliga a re-anotar y deja la distinción en manos del LLM; (b) no marcar nada y confiar en el texto — es lo que ya falló: durante 550 sondas el payload no distinguía banco de conversación; (c) filtrar por `session_id` en recall — obliga a conocer la sesión de antemano y no escala.
**Rationale / Evidence**: sandbox con las **10 notas reales** del A/B del 13-dic copiadas a un root temporal, título sellado y `session.db` temporal con la fila `bench`: ascienden **7** (3 son `dual_route: none`) y las **7** llevan `bench/artifacts/test`; la contraprueba sin marca asciende las mismas 7 con el payload intacto. Con el `session.db` real también resuelve la fila. Etiqueta verificada contra un hub real: `- [BENCH · ARTEFACTO] #1 · cos 0.870 · RFC HARNESS_013…`. Coste medido de la consulta: **0,042 s / 1.000** ascensiones.
**Consequences**: los engramas de banco/ops nacen etiquetados y se pueden purgar con un filtro (`session_kind=bench`). Los 5 hubs de método conservados del A/B se marcaron retroactivamente. La etiqueta en recall interactivo aparece cuando el backend MCP recargue el código (el nocturno corre en proceso nuevo y no lo necesita). Si la etiqueta molesta en el dossier, se quita de la presentación sin tocar el dato.

## [AD-180] Ingesta por tipo de sesión: `session_policy`, artefactos y el adaptador `session_part`

**Date**: 2026-12-14
**Status**: IMPLEMENTADO en `next` (merge local; release PR pendiente). 44 tests de política/migración/partes + 10 del marcador; 668 del área (memento/hubs/recall/interceptores) verdes; `ruff`/`mypy` limpios.
**Context**: dos fallos silenciosos del mismo ciclo. (a) OpenCode v2 movió las partes del mensaje a `session_part` el 2026-11-23; el adaptador seguía leyendo `session_message.data.content`, vacío desde entonces: **0/80 sesiones de diciembre con contenido del assistant** y 306 mensajes archivados frente a 6.114 pasos. Memento no estaba perdiendo la memoria por el sueño, sino ingiriendo solo los prompts del Operador. (b) Una sesión de banco (550 sondas del A/B abliterado) se destiló como conversación natural y el sueño ascendió 126 engramas tipo «Joan evaluó la rejilla…» cuando X era un ítem de benchmark. Las palancas existentes eran globales (apagar el arnés entero, por provider o el turn journal) y no había granularidad por sesión.
**Decision**:
1. **El adaptador lee `session_part`.** `_v2_stored_parts` agrupa por mensaje y `ordinal`, normaliza texto y tool con `callID` y deja `raw.json` con material; el delta ya no necesita re-descubrir la ventana. Palancas `--since` (re-render de una ventana) y `--session` (una sesión) en `memento_migrate`.
2. **`session_policy` es tabla propia en `session.db`** (`provider`+`session_id`, `session_kind`, `ingest`, `artifact`, `title`, `marked_by`, `marked_at`, huella fantasma). No son columnas de `session_registry`: una sesión aún no registrada no debe fabricar una fila de alma con `continuity_id`/`mission_id` NOT NULL. Default `dialog/full`; `bench`/`ops` → `artifacts`; `dry-run` → `skip` y fantasma (se sabe que existió, no qué dijo).
3. **La política se aplica en el pipeline, no en cada adaptador**: `_find_pending` y el render de `memento_migrate` la consultan para todas las fuentes (`opencode`, `pi`, `claude_code`, `antigravity`, `memory_queue`); `pending_agentic` respeta `skip`. `artifacts` **sí se destila y anota**: cambia el marco, no si entra en memoria. El único corte es `skip`.
4. **La nota de artefacto es autosuficiente y honesta**: aviso explícito («esto NO es una conversación»), procedencia (cwd, rama, commit, misión, quién marca), tablas del informe (`*/table.md`, una sesión puede tener varias corridas) y fecha de la última actividad del registro (sin timestamp, el render escribe `## (sin fecha)` y el mapa de ciclos no ve la sesión).
5. **Marca por CLI y por nacimiento**: `red-pill session mark` / `session policy`, `RED_PILL_SESSION_KIND` al abrir, y hint automático por cwd/misión de banco (la marca explícita siempre gana). Marcar una sesión ya renderizada dispara su re-render.
6. **Cierre robusto**: `part_done` compara también el hash de contenido (una parte con material nuevo no se da por hecha) y `close_from_parts` prefiere el hash de la parte al mapa viejo de `cycles.json`; las partes de otro render se podan en vez de bloquear el cierre para siempre.
7. **El engrama nace con la marca de la sesión (AD-179)**: `session_kind`/`ingest`/`evidence_type` en el payload y `[BENCH · ARTEFACTO]` en el recall. Distingue, no esconde: la ascensión, la significancia y la escalera no cambian.
**Alternatives**: (a) columnas en `session_registry` — el NOT NULL de alma obliga a inventar filas; (b) solo `RED_PILL_SESSION_KIND` — una marca por entorno se pierde al reiniciar y no cubre sesiones ya nacidas; (c) `skip` para el banco — el método y las tablas son conocimiento, perderlos era el otro extremo; (d) un flag por adaptador — repetía la misma política cinco veces y la dejaba incompleta.
**Rationale / Evidence**: re-render de la ventana con `--since`: **102 sesiones, 0 fallos**; 78/82 sesiones de diciembre con contenido del assistant y 6.325 mensajes frente a 6.337 pasos (99,8 %). Prueba real: `pi:01a26f1b` marcada `bench/artifacts` con el directorio de resultados; nota de 9,9 KB con las tablas de `benign550` y `32k`, sin transcript, 10 notas con K2 (`max_significance=0.90`, `cierre: OK`) y 7 ascensibles (3 `dual_route: none`). Sandbox del marcador con esas 10 notas: 7/7 con `bench/artifacts/test`; contraprueba sin marca, mismas 7 con payload intacto. Limpieza del sueño previo: 127 puntos de chat del banco borrados (126 engramas + hub de sesión) y 5 hubs de método conservados. Gate: con `force=True` el pase baja de 1.633 a 1.632 sesiones (la marcada `skip` no entra).
**Consequences**: el banco deja de contaminar el recall con conversación y su método asciende como método; la transcripción permanece en `raw/` (re-derivable). La lección operativa queda escrita: **marcar antes de que la sesión termine**; si el chat asciende primero, se limpia por `session_id`. Purgar por tipo es un filtro (`session_kind=bench`). Pendiente: decidir si `interaction_memories` (TTL 72 h) también lee `skip` (Q4) y si `artifacts` emite una nota por corrida o por hallazgo (Q1).

## [AD-181] Dependencias del release: `filelock` al día y `orjson` sin parche publicado

**Date**: 2026-12-14
**Status**: ACEPTADO (temporal) e IMPLEMENTADO en `next`; audit local `No known vulnerabilities found, 7 ignored`.
**Context**: la puerta de seguridad del CI (SEC-F01, bloqueante) tumbó el PR de release #143. Dos hallazgos distintos: (a) `filelock 4.2.4` —dependencia **directa** (`filelock>=4.2.1`)— acumulaba 18 IDs de `CVE-2026-1443xx` con fix en `4.3.0`; (b) `orjson` —transitivo vía `pymilvus`— con `PYSEC-2026-4403/4405/4406` en 3.11.9 y también en el último 3.13.0, **sin versión parcheada** publicada (hash collisions en `loads()` y overflows/use-after-free en `dumps()`).
**Decision**:
1. **`filelock` sube a `>=4.5.3`** (lock 4.5.3): es directa y hay parche; no se ignora nada.
2. **`orjson` sube a 3.13.0** (último) y sus cuatro PYSEC se añaden a `[tool.pip-audit] ignore-vuln` y al paso bloqueante del CI, con comentario fechado. No es un WONTFIX del protocolo: es una excepción de dependencia con fecha y motivo.
3. **La ruta no es alcanzable con datos de terceros**: `MILVUS_ENABLED` está desactivado por defecto y ningún camino del kernel deserializa JSON ajeno con `orjson` (se usa `json`/YAML del propio material).
4. Se elimina el `--ignore-vuln CVE-2026-114613` duplicado del paso de CI.
**Alternatives**: (a) forzar un fork/local de orjson — sin parche upstream, se cambia un CVE por deuda de mantenimiento; (b) quitar `pymilvus` — Milvus/HiveMind es una capacidad opt-in y su extirpación es un cambio de alcance mayor, no de release; (c) bloquear el release hasta que haya parche — deja la memoria sin el arreglo del adaptador por una dependencia que no se usa.
**Rationale / Evidence**: `uv lock --upgrade-package filelock --upgrade-package orjson` → 4.5.3/3.13.0; export de dependencias directas + `pip-audit` con los ignores → **0 vulnerabilidades, 7 ignoradas**. CI del PR #143 reproduce exactamente el fallo y el mismo comando local lo cierra.
**Consequences**: CI vuelve a verde sin bajar la guardia para dependencias directas; la excepción se revisa al primer parche de orjson y se retira de pyproject + CI. `MILVUS_ENABLED=false` sigue siendo el default y el riesgo real es local/bajo.

## [AD-182] El queue worker cae sin inhibidor si `systemd-inhibit` no está disponible

**Date**: 2026-12-15
**Status**: IMPLEMENTADO en `next` (merge local `2849e1d`, sin push); `tests/test_queue_sleep_inhibit.py` (4) + `test_nightly_cycle.py` (5) verdes; unit regenerada en vivo sin reiniciar el worker.
**Context**: tras el apagado de las 03:30, el equipo arrancó a las 11:05 en la pantalla de login (user manager con linger pero sin sesión activa). `systemd-inhibit --what=sleep` exige autenticación interactiva por polkit: salió con código 1 **sin lanzar el comando**, el timer de `redpill-queue.service` reintentaba cada minuto y toda la cola quedaba muerta; el nocturno `42314f4d` seguía `PENDING` desde las 03:00. El inhibit era un prerequisito implícito de que el worker pudiera arrancar.
**Decision**:
1. **Wrapper `scripts/run_with_sleep_inhibit.sh`**: prueba el inhibidor con `true`; si funciona, ejecuta el comando bajo `systemd-inhibit --what=sleep`; si falla (p. ej. sin sesión activa), avisa por stderr y ejecuta el comando igual. Propaga el código de salida con `exec`.
2. **`schedule_pulse.py`** genera la unit `redpill-queue.service` llamando al wrapper en vez de a `systemd-inhibit` directo. El inhibit pasa a ser **best-effort**: protege de la suspensión cuando hay sesión, no bloquea el arranque cuando no la hay.
3. El worker conserva `MemoryMax=10G` y `Type=oneshot`; no cambia el contrato de cola ni el `flock`.
**Alternatives**: (a) exigir una sesión de usuario antes de procesar la cola — deja la memoria parada hasta que alguien haga login; (b) quitar el inhibidor siempre — un step de GPU muere por suspensión del portátil; (c) meter el fallback inline en la unit — menos testeable y repetido en cada regeneración; el wrapper se prueba en aislamiento.
**Rationale / Evidence**: con un `systemd-inhibit` falso se cubren las dos ramas (denegado → ejecuta y avisa; permitido → ejecuta inhibido), el wrapper es ejecutable y `schedule_pulse.py` ya no contiene la invocación directa. `bash -n` y `ruff` limpios; 9 tests verdes en la rama y tras el merge. `premerge_gate --skip-bench`: estilo, suite **5.530 passed** (17 skipped, 3 xfailed), hook vivo y presupuesto 70 %; capacidades SKIP (sin sandbox). En vivo: `schedule_pulse.py` regeneró la unit con el wrapper, el worker activo mantuvo su PID y el nocturno avanzó de `distill 6/13` a `7/13` durante el `daemon-reload`, y siguió avanzando después (`5/127`, `polaroids 3/101`).
**Consequences**: la cola y el nocturno funcionan antes del login; con sesión activa el inhibidor sigue operando. El despliegue en hosts nuevos o actualizados requiere ejecutar `schedule_pulse.py` para reescribir la unit. AD-031 sigue vigente: `job kick` dispara el mismo service, ahora con fallback.

## [AD-183] El Janitor adelanta la purga de `DEGRADED` ya pagados

**Date**: 2026-12-15
**Status**: IMPLEMENTADO en `next` (merge local, sin push); 4 tests nuevos + 74 passed en las suites de cola/Janitor; `ruff` limpio.
**Context**: el nocturno `02158f5b` (12-dic) quedó `DEGRADED` por 3 etapas `on_fail=warn`; el ciclo siguiente `80aa4fb7` cerró `COMPLETED 34/34` y pagó la deuda. AD-178 hizo que esa deuda pagada dejara de sostener el dolor `jobs_degraded`, pero la fila `DEGRADED` seguía en la cola hasta los 7 días de `purge_hygiene`, apareciendo en `job list` como si nada la hubiera superado. El Operador pidió adelantar la purga para los `DEGRADED` que ya están completados.
**Decision**:
1. **Mismo predicado que AD-178**: `purge_hygiene` borra de inmediato un `DEGRADED` cuando existe un `COMPLETED` **limpio posterior** de la misma `mission_id` + `source` (sin `soft_failures`); reutiliza el fragmento SQL `_SUPERSEDED_SQL` para que la purga y el dolor no puedan discrepar.
2. **Salvaguardas intactas**: no toca `DEGRADED` vivos (sin `COMPLETED` limpio posterior), ni `DEGRADED` con `mission_id` nulo, ni `COMPLETED` con deuda escondida; el respaldo de edad de `completed_days` sigue retirando el resto a los 7 días.
3. `purge_hygiene` devuelve el contador nuevo `superseded_degraded_purged`; el plugin del Janitor `queue_hygiene` lo registra en su log y conserva el resto de su contrato (stuck → FRUSTRATED, entierro de `queue_stuck_tasks`).
**Alternatives**: (a) dejar los 7 días — mantiene filas ya resueltas en la lista y obliga al Operador a distinguir deuda viva de cicatriz; (b) borrar todo `DEGRADED` sin ventana — borraría fallos reales sin deuda pagada; (c) un plugin nuevo — duplicaría la transacción y el contador de la cola; extender `purge_hygiene` conserva una sola fuente.
**Rationale / Evidence**: superseded actual (degraded 2 h, clean 1 h) → borrado y `superseded_degraded_purged=1`; degraded sin limpio, clean con `soft_failures`, mission nula y degraded antiguo sin superseder conservan el comportamiento esperado; el plugin mantiene el entierro de la señal. Suites `test_job_degraded_supersession.py`, `test_job_manager.py`, `test_janitor_signal_burial.py` y `test_job_monitor_attribution.py` → **74 passed**.
**Consequences**: `job list` deja de arrastrar el `DEGRADED` pagado en cuanto corre el Janitor (siguiente pasada diaria o `run_janitor_sweep.py`); la fila histórica se conserva si no hay prueba de pago. La purga por edad sigue siendo el respaldo para `DEGRADED` sin superseder.

## [AD-184] Receta `memento_drain`: drenar el backlog de Memento sin techo

**Date**: 2026-12-15
**Status**: IMPLEMENTADO en `next` (sin push); `tests/test_memento_drain_recipe.py` verde + validación en seco del submit.
**Context**: tras el re-render masivo del adaptador opencode (93 sesiones del 14-dic), el nocturno `42314f4d` gastó 171 de sus 180 min en `distill`, solo hizo 4/366 partes de `annotate` (ETA del backlog: 15,6 h) y difirió 465 unidades. El Operador pidió preparar una receta de drenaje sin techo para lanzar en casos excepcionales y dejarla guardada. Al revisar el motor se confirmó que el `control.deadline_minutes: 180` de `chronicle.yaml` solo se lee como techo del COMPUESTO `chronicle` cuando `nightly` lo incrusta (`DagRefStageType.compose` lo lleva al compound): lanzado suelto, `chronicle` no tiene compound y el techo no lo acota (el job `b6dc8343` ya corría sin `stage_deadline_ts`).
**Decision**:
1. **Receta `configs/jobs/memento_drain.yaml`** que compone `chronicle` (`type: dag recipe: chronicle`) y fija `deadline_minutes: 0` en la etapa `dag` (pisa el 180 que compose copiaría del sub-payload; D-NB-12: 0 = sin techo). `control.deadline_minutes: 0` queda documentado por si se compone en otra receta.
2. **Prioridad 8 y `nightly_exempt: true`**: `has_higher_priority_pending` es estricto (>), así que el nightly de las 03:00 (prioridad 8) no lo desaloja a mitad de fan-out; espera y corre cuando el drenaje termina. No se usa prioridad 9 para no darle más rango que al ciclo nocturno.
3. **Sin duplicar la cadena**: cualquier etapa nueva o cambio de `chronicle` viaja a `memento_drain`; el techo individual de cada etapa atómica (timeouts de `chronicle`) se conserva.
4. Se aclara en `chronicle.yaml` que su techo de 180 solo aplica al compuesto incrustado en `nightly`; no se cambia la semántica de `chronicle` suelto ni la del nightly.
**Alternatives**: (a) copiar las 11 etapas de `chronicle` en una receta nueva — se desincroniza al primer cambio; (b) subir el techo global de `chronicle` — afecta todas las noches y no resuelve un rescate que quiera correr de día; (c) soporte CLI de override de techo — más superficie para una excepción que se guarda como archivo; (d) prioridad 9 — bloquearía cualquier otro trabajo por encima del nightly.
**Rationale / Evidence**: `load_recipe` + `validate_payload` + `expand_manifest` del wrapper dejan `compound.deadline_minutes == 0` y `DagJobDriver._compound_deadline(..., "chronicle/memento-annotate") == ("chronicle", 0)`; test nuevo. El `deadline_minutes: 0` ya está cubierto por `test_zero_deadline_means_no_ceiling` (flag ON, corren todas las hojas). En vivo, `b6dc8343` (chronicle suelto) muestra `stage_deadline_ts: None` y sigue procesando más allá de sus 180 min al no existir compound.
**Consequences**: el drenaje excepcional se lanza con `red-pill job submit --recipe memento_drain --singleton --kick` y no se corta a las 3 h; el nightly normal conserva su techo de 180 por compuesto. Limitación: si un `nightly` ya está en cola con prioridad 8, el drenaje no cede y el nightly espera a que termine (deseado en un rescate).

## [AD-185] `job recipe-list`: las recetas se documentan en su YAML

**Date**: 2026-12-15
**Status**: IMPLEMENTADO en `next` (sin push); `tests/test_job_recipe_list.py` (5) + recetas portables/memento_drain verdes; `ruff` limpio.
**Context**: había 96 recetas YAML visibles (64 en `configs/jobs/`, 27 locales en `.red-pill/jobs/`, 5 en el workspace padre), con su explicación repartida en comentarios de cabecera y `title`, sin forma de listarlas sin recorrer ficheros. El Operador pidió una vista de catálogo (`red-pill job recipe-list`) con descripción y parámetros, y que la descripción/ayuda viva en el propio YAML.
**Decision**:
1. **Tres claves de documentación top-level**, reservadas y excluidas del payload: `description` (resumen), `help` (texto largo) y `params` (mapa o lista normalizada a `[{name, description, default?, type?, required?, values?}]`). `recipes.py` las añade a `_META_KEYS` (`RECIPE_DOC_KEYS`), así que ningún driver las recibe.
2. **Fallback para las recetas históricas**: si faltan `description`/`help`, el catálogo usa `title` y el bloque de comentarios de cabecera (`# ...`) ya presente en las recetas; no hace falta editar las 96 para tener catálogo útil. `params` sin declarar se muestra como «—» y `--long` recuerda los flags comunes de `job submit`.
3. **Descubrimiento idéntico al submit** (`discover_recipe_paths`): sube desde el cwd recorriendo `.red-pill/jobs`, `configs/jobs`, `jobs`; la primera aparición de un nombre gana (local sobre versionada), y `template` marca `_TEMPLATE_*`.
4. **CLI `red-pill job recipe-list [pattern] [--source S] [--all] [--long] [--json]`**: por defecto excluye seeds y plantillas; `--all` las incluye marcadas; `--long` muestra título, ayuda, parámetros propios y ruta; `--json` devuelve `{count, recipes}` con los campos completos. No instancia la cola ni toca SQLite.
5. **Metadatos en las plantillas y recetas clave** (`_TEMPLATE_*`, `memento_drain`, `chronicle`, `nightly`, `sleep`) como ejemplo vivo del esquema; `CLI_REFERENCE` documenta el subcomando y las claves.
**Alternatives**: (a) un README por receta — se desincroniza y no se lista desde CLI; (b) escanear/comentar en código — duplica lo que ya dice el YAML; (c) exigir `description` en todas — rompe recetas antiguas y duplica comentarios existentes; el fallback conserva una sola fuente (la cabecera) hasta que se quiera sobreescribir.
**Rationale / Evidence**: `list_recipes` con directorio temporal prueba precedencia local, filtro `source`/`pattern`, `seed` oculto por defecto y `--all`; `load_recipe` confirma que `description/help/params` no entran al payload (test `test_metadata_no_viaja_al_payload`). En vivo: 89 activas y 96 con `--all`; `recipe-list memento_drain --long` imprime ayuda y los parámetros declarados; `--json` parsea limpio.
**Consequences**: descubrir y documentar recetas deja de exigir abrir YAML uno a uno; las recetas nuevas declaran `description`/`help`/`params` si quieren un catálogo más rico, y las viejas siguen funcionando sin migración. `recipe-list` no valida el payload ejecutable (para eso sigue el `validate` del `submit`): es un catálogo, no un linter.

## [AD-186] El Janitor paga `DEGRADED` por evidencia cruzada de lo que falló

**Date**: 2026-12-16
**Status**: IMPLEMENTADO en `next` (merge local, sin push); `test_job_degraded_supersession.py` + `test_job_manager.py` + `test_janitor*.py` **88 passed**; `ruff`/`mypy` limpios.
**Context**: AD-183 adelantaba la purga sólo si existía un `COMPLETED` limpio posterior de la **misma** `mission_id` + `source`. Ayer la reanotación `b6dc8343` (`chronicle-daily`, `DEGRADED` por `annotate-98`, `annotate-299` y `close-parts`) fue curada por el ciclo nocturno `36260826` (`nightly-cycle`): su `fanout_items.chronicle/memento-annotate` contiene exactamente los dos items fallidos (`ddf62#cycle-001/part-10`, `da48c786#cycle-001/part-01`) y `chronicle/memento-close-parts` cerró `success`. Como no existía otro `chronicle-daily`, la fila nunca entraba en AD-183 y habría aguantado 7 días. Además el ciclo limpio terminó a las 03:12 UTC y `b6dc8343` actualizó su fila a las 03:56 UTC (se solaparon, b6 cerró tarde), así que exigir `clean.updated_at > degraded.updated_at` tampoco lo hubiera visto.
**Decision**:
1. **Dos vías de pago, mismo predicado para dolor y purga** (`_superseded_degraded_ids`): (a) la de AD-178/183 (misma misión + source, limpio posterior); o (b) **evidencia cruzada** — un `COMPLETED` sin `soft_failures`, mismo `source`, posterior (o creado después, para el caso de solape) que completó con éxito **todas** las `soft_failures` del `DEGRADED`.
2. **Cómo se comprueba "eso que falló"**: etapa directa por sufijo (`memento-close-parts` ↔ `chronicle/memento-close-parts`) o instancia de fan-out mapeada por `fanout_items`: se toma el item fuente del índice fallido del DEGRADED y se exige ese mismo item en el fan-out del COMPLETED y la instancia correspondiente con `result == "success"`. No basta con que el índice exista en otra pasada, ni con un item distinto, ni con una sola de las deudas.
3. **Salvaguardas**: mismo `source` (no mezcla carriles), `COMPLETED` debe ser limpio (sin deuda escondida), y si no hay evidencia de todas las fallas no se toca nada. La purga por edad de `completed_days` sigue como respaldo.
**Alternatives**: (a) purga manual de cada `DEGRADED` curado por otra misión — invisible para el Janitor y repetitiva; (b) superseder por cualquier `COMPLETED` posterior — enmascararía fallos ajenos; (c) relajar por sufijo de misión (`chronicle-*`) — acoplamiento frágil; la evidencia en el checkpoint es la prueba concreta.
**Rationale / Evidence**: validación read-only contra la cola real antes de purgar: `_superseded_degraded_ids` devuelve `{b6dc8343…}`; `42314f4d` ya había sido purgado por `purge_hygiene` con el predicado anterior. 7 tests nuevos: curación cruzada (dolor 0, purga borra), item distinto no paga, falta una etapa fallida no paga, `COMPLETED` con `soft_failures` no paga, otro `source` no paga, y solape donde el `COMPLETED` termina antes pero arranca después.
**Consequences**: `job list` y `jobs_degraded` dejan de arrastrar `DEGRADED` cuyo contenido fallido ya fue completado por otra pasada del mismo carril; la fila se conserva hasta que el Janitor purga o la deuda quede probada.

## [AD-187] Recetas del desk con hogar + índice perezoso y CLI mecánico `desk.py`

**Date**: 2026-12-16
**Status**: IMPLEMENTADO en `next` (merge local, sin push); `tests/test_desk_cli.py` (6) + suite dirigida 32 passed; smoke E2E en contenedor desechable.
**Context**: las recetas del desk vivían sueltas junto al RFC-RECIPE-001 (4 dogfoods reales, sin hogar ratificado, sin índice) y lo mecánico del planner se repetía a mano releyendo convenciones (plantillas/frontmatter, `git mv` de cola/archivo, regenerar `STATE.md`/`INDEX`, gates de ratificación). Se evaluaron FreeHand y OpenSpec: su CLI estándar no encaja (no resuelve identidad/Búnker ni nuestro `desk-first`, y no queremos una dependencia de formato externa), pero sí su lección de **superficie determinista** para que el modelo no adivine. El Operador fijó la postura: receta = criterio del agente; CLI = mano mecánica, y el CLI debe explicarse solo sin leer convenciones antes.
**Decision**:
1. **Hogar único de recetas**: `planner/recipes/` (D-REC-01, RFC_RECIPE-001 §4ter/§8). Se movieron las recetas dogfood #3 y #4 desde `design/recipe_authoring/recipes/`; se repararon sus bloques YAML a YAML válido y se añadió `verified:` (fecha de anti-casos). `INDEX.md` es generado (no a mano) y ligero: slug, kind, status, `applies_when`, `does_not_apply_when` y `verified`; solo `active` se ofrece, el cuerpo se lee cuando dispara.
2. **Ciclo y alcance**: `draft → active` tras uso real, `deprecated`/`superseded` conservados; nace local del puesto y promocionar a proyecto/arnés/skill es acto editorial del Operador (D-REC-02/05). Sin motor semántico ni pre-flight en el arnés en este corte.
3. **CLI `seeds/desk/planner/tools/desk.py`** (sembrado al desk) con `new`, `status`, `sync`, `check`:
   - `new <kind> <ID> --title ...`: crea `idea|research|design|pending|in_progress|recipe` con frontmatter+plantilla; rechaza ID/ruta duplicados; `--dry-run`/`--json`.
   - `status <ruta|ID> <status>`: valida gates (`ratified` = 0 decisiones `open` de blast ≥ medium + IC con Entradas/Salidas/Invariantes/Errores/Non-goals/Acceptance; `paused`/`blocked` exigen `reason`; `archived` exige motivo + evidencia), actualiza solo `status`/`updated` conservando el resto del frontmatter, mueve `pending→in_progress` y a `archive/<project>/`.
   - `sync`: regenera `STATE.md`, `planner/design/INDEX.md` y `planner/recipes/INDEX.md`; `check`: decisions + links + state + recipes-index.
4. **El CLI se explica solo**: sin argumentos imprime guía breve; `--help`/`<verbo> --help` con ejemplos; errores accionables. `AGENTS.md` del desk (bloque del seed) solo dice que para lo mecánico del planner se llame al CLI; no enseña convenciones ni pide editar plantillas a mano. `planner/tools/README.md` conserva la referencia.
5. **Verificación hermética**: suite `tests/test_desk_cli.py` (incluye guía sin argumentos, gates y movimientos) + vecinos de desk = 32 passed; `ruff check`/`format` limpios; smoke E2E dentro de `localhost/dokime:latest` con `podman run --rm --network none` y el desk real montado `:ro` (copia en `/tmp/desk`, `desk.py` del worktree): `new`, duplicado rechazado, `paused` sin motivo rechazado, `paused` con motivo, `pending→in_progress→archived`, `ratified` sin IC rechazado, `sync`+`check` → `SMOKE_OK`. El desk real quedó intacto.
**Alternatives**: (a) instalar OpenSpec como framework de specs — su CLI/estructura no cubre el desk privado ni la gobernanza de evidencias y añade dependencia/churn; (b) un motor de recetas con matching semántico — otro silo antes de medir el dogfood; (c) una skill por cada operación del planner — más ceremonia y duplicación de convenciones; (d) auto-ratificar/archivar desde el CLI — el CLI no debe decidir el QUÉ.
**Rationale / Evidence**: el desk real tenía 4 recetas sin hogar y errores de `status`/plantilla se repetían; `desk.py check` queda verde en el desk real (`recipes-index`, `decisions`, `links`, `state`). El contenedor desechable demuestra que la mecánica funciona contra una copia del desk real sin tocarla. La prueba definitiva pendiente es el **dogfood real** de la próxima idea/RFC (si no ahorra fricción, se aparca).
**Consequences**: crear/mover/cerrar en el planner deja de depender de releer convenciones; `AGENTS.md` apunta al CLI y el CLI resuelve las reglas. Las recetas tienen un único hogar y un índice que no contamina contexto; las maduras podrán graduarse a skill. El germen `seeds/desk/` es la fuente canónica de `desk.py`.

## [AD-188] El desk del seed viaja de verdad en install/update

**Date**: 2026-12-16
**Status**: IMPLEMENTADO en `next` (merge local, sin push); `test_desk_seed.py`, `test_bunker_lifecycle.py` y `test_install_neo_logic.py` verdes; `premerge_gate` verde (suite 5.572 passed, 17 skipped, 3 xfailed; capacidades SKIP sandbox apagado).
**Context**: tras aterrizar `desk.py` se detectó que solo `install_neo.sh` ejecutaba `scripts/scaffold_desk.sh`: `red-pill bunker update`, `red-pill bunker install` y `scripts/upgrade.sh` no refrescaban el desk, así que una instalación existente nunca recibía el CLI ni las recetas. Además el desk local tenía deriva genérica que no estaba en `seeds/desk/` (el `scaffold_desk.sh` la revertía con backup): `panel.py`/`families.py` sin `in-observation`, `state.py` sin `--check`, hook pre-commit sin el aviso de STATE, `FRONTMATTER_TEMPLATE.md` sin `decisions`/`assumptions`/`observed_evidence`, `AGENTS.md` sin la nota `parked/*`, y `planner/recipes` sin el README de recetas ni índice inicial en el seed. Al revisarlo aparecieron dos bugs del propio seed: la primera generación de `STATE.md` no se listaba a sí misma y `--check` la daba por desfasada en la segunda pasada; y `desk.py` sellaba `created: hoy` en `planner/recipes/INDEX.md`, por lo que `check`/`sync` lo reescribían cada día.
**Decision**:
1. **Un solo contrato de siembra en las tres puertas**: `scripts/install_neo.sh` (ya lo hacía), `scripts/upgrade.sh` y `bunker_lifecycle.bunker_update()`/`bunker_install()` vía `refresh_desk_scaffold(project_root)` (pasa `REPO_ROOT` y `AGENT_CORE_DIR` resuelto por `core.paths.get_agent_core_root()`; si falta el seed/script avisa y no tumba el update). `install_neo.ps1` es legado no soportado (README no garantiza Windows) y queda fuera.
2. **Promocionar al germen la deriva genérica del desk**: `panel.py`/`families.py` aceptan `in-observation`; `state.py` gana `--check`/`normalize` y excluye `STATE.md` de su propio panel (idempotente desde la primera generación); `hooks/pre-commit` avisa de STATE desfasado (`STATE_STRICT=1` bloquea); `planner/tools/README.md` documenta ambos; `AGENTS.md` añade la convención `parked/*`; `FRONTMATTER_TEMPLATE.md` se normaliza genérico (sin nombres de desk/proyecto) con `decisions`/`assumptions`/`production_claim`/`observed_*`/estados `in-progress`/`in-observation`/`paused`/`blocked`.
3. **Recetas en el seed**: `planner/recipes/README.md` como bloque gestionado (`.blocks`) + `INDEX.md` vacío copy-if-absent; `desk.py` conserva `created` del índice al regenerar (comparación y escritura sin churn diario). `seeds/desk/README.md` documenta el contenido.
4. **Tests de la siembra**: `test_desk_seed.py` verifica que el seed contiene CLI/recetas/gates y ejecuta `scaffold_desk.sh` real sobre un desk temporal (incluido `state.py --check` verde y rojo al manipular `STATE.md`); `test_bunker_lifecycle.py` cubre la llamada en install/update y el paso de env; `test_install_neo_logic.py` valida sintaxis y llamada de `upgrade.sh`.
**Alternatives**: (a) tocar solo el desk local y confiar en el scaffold manual — la próxima instalación/actualización revertiría la deriva; (b) duplicar el scaffold en Python dentro de `bunker_lifecycle` — dos implementaciones de la matriz de 3 hashes; se delega en el script testeado; (c) sembrar las recetas dogfood concretas — son contenido del puesto, no del seed; solo viaja el hogar y su índice vacío.
**Rationale / Evidence**: `seeds/desk/planner/tools/{desk,state,panel,families}.py` y `hooks/pre-commit` alineados con el desk real; `desk.py check` verde en el desk real tras `sync`; `upgrade.sh` con `bash -n` verde; scaffold real sobre desk temporal ✓; tests dirigidos 62 passed (seed/CLI/bunker/install/desk) y `ruff check` limpio. Puerta pre-merge final en `next`: estilo limpio, **5.572 passed** (17 skipped, 3 xfailed), hook vivo 200, presupuesto 70 % (full 12.647 → gateway 3.840 tok); capacidades SKIP porque el sandbox `dokime` está apagado. Queda pendiente el push.
**Consequences**: una instalación nueva y una actualización existente reciben el mismo desk (código y convenciones); lo que el operador haya puesto en su desk sigue siendo copy-if-absent para contenido de puesto y merge de 3 vías para prosa. Cualquier cambio futuro de una tool del desk debe nacer editando `seeds/desk/` (o promocionarse ahí) y los índices generados conservan fecha estable.

## [AD-189] Guard de clientes del router local: ningún provider apunta al puerto del modelo

**Date**: 2026-12-17
**Status**: IMPLEMENTADO en `next` (sin push); `tests/test_local_router_clients.py` (11) + `test_cli_local_model.py` + `test_doctor.py` verdes; `ruff check` limpio.
**Context**: Pi devolvía `ECONNREFUSED 127.0.0.1:8080` al intentar levantar a Aleth sobre Qwen4 local. El router (`redpill-local-router`, `:8780`) funcionaba; el provider `polystrata` de `~/.pi/agent/models.json` apuntaba directo al puerto de `polystrata-qwen4.service` (`8080`), una unidad `disabled` que solo arranca el router bajo demanda. El provider `polystrata-abliterated` sí apuntaba a `:8780`. Se revisó el repo: los providers de OpenCode y Pi son configuración del Operador y los injectors no los tocan (`scripts/inject/pi` lo declara explícitamente y `seeds/opencode/settings/v2/opencode.jsonc` no trae providers); solo `LOCAL_ROUTER.md` decía, a mano, que el provider debía apuntar al router. Nada detectaba la deriva.
**Decision**:
1. **Detector puro en `src/red_pill/local_router_clients.py`**: lee `~/.config/red-pill/local_router.json` (puerto de `listen` y `port`/`model_name` de cada modelo) y descubre providers en `opencode.jsonc`/`opencode.json` (`settings`/`options.baseURL`, ids de `models`) y `~/.pi/agent/models.json` (`providers.*.baseUrl`, `models[].id`). Hay deriva si un provider declara un id o `model_name` del catálogo con una URL base que no es la del router, o si su URL base apunta a un puerto de modelo del catálogo aunque los ids no coincidan. Providers de nube y otros servicios locales ajenos se ignoran; sin config del router el chequeo es `N/A`.
2. **`red-pill local-model check`**: imprime la deriva con fichero, provider, URL y URL esperada, y sale con código 1; con todo correcto resume `ok` y cuántos providers revisó. Sin config del router no falla.
3. **Doctor**: `_check_local_router_clients()` devuelve rojo accionable por cada deriva, amarillo si la config del router es ilegible, informativo si no está configurado. `upgrade.sh` ya ejecuta doctor, así que el gate post-update lo cubre sin tocar los injectors ni reescribir config del Operador.
4. **Docs**: `LOCAL_ROUTER.md` gana la regla «todos los providers locales apuntan al router» y el paso de verificación al añadir un modelo; `CLI_REFERENCE.md` documenta `check`.
**Alternatives**: (a) sembrar/reescribir los providers en `inject` — rompe la regla de que la config de proveedores es del Operador y tocaría JSONC con comentarios; (b) resolver el puerto en el picker del IDE — no podemos interceptar a Pi/OpenCode; (c) solo documentarlo — es exactamente lo que ya falló hoy; el guard determinista convierte la deriva en rojo visible.
**Rationale / Evidence**: `red-pill local-model check` real sobre la máquina tras corregir Pi: `ok: clientes locales apuntan al router http://127.0.0.1:8780/v1 (2 providers revisados)`; los tests reproducen el caso (Pi a `:8080` → deriva `catalog_model`, puerto de modelo sin ids → `backend_port`, nube/ajeno ignorado, JSONC con comentarios, config ausente/corrupta) y el doctor marca rojo con la URL esperada.
**Consequences**: el fallo deja de ser invisible hasta que un IDE devuelve ECONNREFUSED; `local-model check` y el doctor lo detectan estáticamente y dicen exactamente qué provider y URL corregir. Límite: el chequeo cubre OpenCode y Pi (los arneses con provider local declarado); si aparece otro arnés con provider local, se añade su parser junto a los existentes.

## [AD-190] Catálogo local estándar (`/v1/model-catalog`) y plugins de IDE que lo consumen

**Date**: 2026-12-17
**Status**: IMPLEMENTADO en `next` (sin push); `tests/test_local_catalog.py` (6), `test_opencode_local_catalog_plugin.py` (2), `test_pi_local_catalog.py` (3) y suites de inject/router/clientes verdes; `ruff check` limpio; E2E real con `opencode` y `pi`.
**Context**: OpenCode y Pi declaraban a mano los modelos locales en `opencode.jsonc` / `models.json` (contexto, efforts, variantes, nombres). El 2026-12-17 esa duplicación dejó a Pi apuntando al puerto `8080` y provocó `ECONNREFUSED`; el guard (AD-189) detecta la deriva, pero la raíz era mantener a mano en dos arneses lo que el router ya sabe. La research de `strata_polystrata` (§8) dejaba abierta la idea del «plugin de catálogo local»: `provider.models` en OpenCode y `registerProvider`/`refreshModels` en Pi, con el proxy/router como única fuente.
**Decision**:
1. **Base común = endpoint estándar servido por el router**: `GET /v1/model-catalog` (`schema: redpill.local-catalog/v1`), construido por `src/red_pill/local_catalog.py` desde `local_router.json` + estado en vivo (`status`, `active`, `loading`). Documento detectable y autodescriptivo: `provider` (`id`, `name`, `api`, `base_url`, `api_key`, `listen`, `default_model`, `idle_timeout_s`, `load_timeout_s`) y `models[]` con `id`, `name`, `model_name`, `context_window` efectivo, `max_output_tokens`, `input`/`output`, `capabilities`, `reasoning` (`supported`, `format`, `request_field`, `efforts[]`, `default`, `thinking_levels` canónicos y `note`), `cost`, `status`/`active`/`loading`, `quantization`/`role`/`hardware`/`flavor`/`measured`/`license`/`notes`/`tags` y la `card` cruda. `thinking_levels` se derivan de `card.effort` (`values`/`default`/`map`) con `medium → default` cuando el motor no declara `medium` (Qwen4: `high`).
2. **Adaptador OpenCode** (`seeds/opencode/plugins/redpill-local-catalog.js`, desplegado por el injector): pide el catálogo con timeout corto y caché compartida `~/.cache/red-pill/local-catalog.json`; traduce a `ModelV2Info` (`limit.context/output`, `capabilities`, `variants[]` con `settings.reasoningEffort`, `cost[]`) y hace UPSERT vía `ctx.model.transform` (compatible también con el draft nuevo `ctx.catalog.transform` + `draft.model.update`). Respeta los ids declarados a mano (el Operador manda) y tiene CLI `--status/--refresh/--list`. El config de OpenCode queda reducido al provider shell `local-router` sin mapa `models`.
3. **Adaptador Pi** (`seeds/pi/extensions/redpill-local-catalog.ts`, añadido a la lista del injector): fábrica async que pide el catálogo (o caché) y llama `pi.registerProvider("local-router", { name, baseUrl, apiKey, api, models, refreshModels })`; mapea `contextWindow`, `maxTokens`, `input`, `cost` (cacheRead/cacheWrite), `reasoning`, `thinkingLevelMap` (6 niveles canónicos, incluido `medium→high` y `max:null`) y `compat` openai; `refreshModels` revalida contra el router y `AbortError` no ensucia el log. `~/.pi/agent/models.json` deja de declarar providers locales.
4. **Caché compartida y degradación**: ambos adaptadores escriben/leen el mismo wrapper atómico `{fetched_at, url, catalog}`; si el router no responde al arrancar sirven la caché; sin caché, OpenCode no inyecta y Pi no registra provider (fail-soft).
5. **Docs**: `docs/TECHNICAL/LOCAL_CATALOG.md` con esquema, campos, `thinking_levels` y tablas de mapeo por IDE; `LOCAL_ROUTER.md` enlaza endpoint y plugins; `seeds/pi/README.md` actualizado.
**Alternatives**: (a) plugin que lea `local_router.json` directo — cada arnés replicaría resolución de config/estado; el endpoint común queda agnóstico de lenguaje y vale para futuros IDEs; (b) mantener los modelos a mano y solo el guard — el guard avisa pero la duplicación sigue; (c) una librería JS/TS compartida entre plugins — los dos arneses cargan plugins desde dirs distintos y añade acoplamiento de rutas; el contrato HTTP+esquema es la base común.
**Rationale / Evidence**: `GET /v1/model-catalog` en vivo devolvió 6 modelos con `context_window` 262144/32768/131072, `efforts` `off/low/high/xhigh` y `thinking_levels.medium=high`; `opencode models | grep '^local-router'` y `pi --list-models` listan los 6; un turno real en cada arnés (`opencode run -m local-router/qwen4-35b-a3b-ud-iq2_xs` y `pi -p --model local-router/...`) respondió `ok`. Tests JS reales con HTTP falso + draft/pi falsos cubren mapeo, ids declarados, draft nuevo, caché y fail-soft. `red-pill local-model check` descubrió además que OpenCode v2 usa `providers` (plural); el parser acepta plural y `provider` legacy.
**Consequences**: los modelos locales se gestionan en un solo sitio (`local_router.json` → catálogo estándar); añadir un modelo o flavor deja de exigir editar OpenCode/Pi. Un IDE nuevo solo necesita un adaptador que lea el endpoint y mapee los campos documentados. Límite: OpenCode necesita conservar el provider shell declarado (el transform no crea providers desde cero) y los overrides manuales por id siguen mandando; si el router está caído sin caché el picker local queda vacío hasta el siguiente arranque.

## [AD-191] Lease de GPU en el router local, admisión por medida y restauración garantizada (RFC-S04 F0)

**Date**: 2026-12-17
**Status**: IMPLEMENTADO en `next` (sin push); tests dirigidos verdes (router/lease/drivers/gen_cli/receta) y `ruff` limpio; E2E real job `59534cfd` con Qwen4 residente → Qwen Image 2.1 → Qwen4 restaurado.
**Context**: con Qwen4 256K residente (~7,2 GiB VRAM) un job de imagen (pico medido 5.739 MiB en el E2E) no cabe; el preflight de jobs liberaba VRAM con `POST /v1/unload` al proxy 8760 sin dueño único, sin admisión conjunta y sin restaurar el modelo, y `gen_cli` hacía lo mismo. RFC-S04 F0 pide convertir ese unload en un swap con guardas: lease exclusivo, admisión por medida, unload/load por el router (8780) y restauración en todas las salidas. El PoC F1 previo (mismo día) midió `SAVE`/`RESTORE` de PolyStrata en 200K (4,4 GiB, 1,9 s save / 9,6 s restore / 20,8 s load, continuación exacta) y dejó D-19 abierto para conversaciones aparcadas.
**Decision**:
1. **Router como árbitro único**: `RouterConfig.lease_ttl_s` (60 s default), lease con `lease_id/fence/owner/purpose/expires_at/previous_model`, journal atómico `local_router_lease.json` junto a la config, endpoints `POST /admin/lease`, `/admin/lease/renew`, `/admin/lease/release`; `/status` añade `lease`, `swap` (`phase`/`restore_model`), `last_recovery` y `paused_sessions`. Con lease activo, chat y `/admin/unload`/`/admin/load` sin el `lease_id` vigente responden `409 lease_held`/`lease_invalid` (ni `force` salta el lease).
2. **Restauración garantizada**: al descargar bajo lease se guarda `restore_model` en el journal; `release` recarga el modelo previo antes de limpiar (si falla → `502 restore_failed` y conserva lease/journal), un watchdog cada 1 s restaura al caducar el TTL y `recover_journal()` completa el swap al arrancar el router tras un crash.
3. **Drivers de job**: `preflight.gpu_lease: true` adquiere/renueva el lease (heartbeat en steps largos) y `preflight.vram_admission: true` calcula objetivo `max(min_free_vram_mb, perfil.vram_footprint.peak_mb + margen)` + RAM si hay `ram_footprint.peak_mb`; si cabe no descarga nada; si no, `POST /admin/unload` con lease y verifica VRAM/RAM liberada. Fallo de router/lease ocupado/margen insuficiente → `JobDeferred` (sin quemar intento ni caer al 8760); `teardown` libera el lease en todas las salidas; el hijo recibe `RP_GPU_LEASE_ID`. `vram_unload` sin `gpu_lease` conserva el camino legado 8760.
4. **`gen_cli`/receta**: en modo job (`RP_GPU_LEASE_ID` o `--no-unload`) no toca VRAM; en CLI interactivo adquiere lease, descarga y libera por el router (restaura al salir; `atexit` cubre salidas normales); `configs/jobs/imagegen_generate.yaml` declara `gpu_lease: true`, `vram_admission: true`, `vram_unload: true` y conserva `min_free_vram_mb: 6000`. `LOCAL_ROUTER.md` y `MEDIA_MODELS.md` actualizados.
**Alternatives**: (a) mantener el unload al 8760 y solo restaurar desde el job — sin dueño único ni lease dos jobs pueden pisarse y el router no sabe quién tiene la GPU; (b) lease en `GpuReservationManager` por PID — no expira/restaura ni conoce el modelo previo; (c) admisión con `min_free_vram_mb` solo — no mira el perfil del media ni RAM, o descarga siempre; (d) `gen_cli` sigue tocando VRAM en jobs — bypass del lease.
**Rationale / Evidence**: E2E real `59534cfd` (element_job con bloque `media` de `qwen_image_2_1_turbo` y `preflight.gpu_lease/vram_admission`): con Qwen4 activo el router concedió lease `93ce4ca3c4c2`, pasó a `swap.phase=unloaded`, el job generó el PNG en 36,09 s (pico 5.739 MiB, `metrics.jsonl`), `release` restauró `qwen4-35b-a3b-ud-iq2_xs` (`last_recovery.ok=true`, `active_model=qwen4`, `lease=null`, unidad `active`, `/health` sano). Tests nuevos: `test_local_router_lease.py` (9: lease exclusivo/renew/release/caducidad, endpoints/status, bloqueo chat/unload, release/watchdog/arranque) y `test_local_router_gpu_drivers.py` (11: admisión cabe/no cabe, RAM, difiere, renew/reacquire, env, legado 8760, mapeo de errores HTTP) + 5 en `test_imagegen_gen_cli.py`; suites vecinas (router, catálogo, clientes, drivers, media) verdes.
**Consequences**: la GPU tiene un dueño explícito con TTL y journal; un job de media ya no descarga a ciegas ni deja Qwen4 caído si muere/defiere. Límite: F0 no congela KV (el siguiente turno paga prefill; F1 medido pero pendiente de D-19 para aparcadas), los clientes externos directos al puerto siguen fuera de `active_requests`/lease, y la restauración tras crash asume que el router/journal sobrevive (si el modelo no arranca, queda `last_recovery.ok=false` y el router responde `502`/lo recarga bajo demanda).

## [AD-192] Freeze nativo de KV en el swap del router, manifiesto fail-closed y session_id de los arneses (RFC-S04 F1)

**Date**: 2026-12-17
**Status**: IMPLEMENTADO en `next` (sin push); tests dirigidos + plugins verdes y `ruff` limpio; E2E real conversación→job de imagen→restauración con `cached_tokens=71`.
**Context**: F0 hacía swap en frío (lease/restore del modelo) pero al volver se repagaba el prefill de la conversación; el PoC F1 midió `SAVE`/`RESTORE` de PolyStrata (Qwen4 256K BasinKV+MTP, 200K: 4,4 GiB, save 1,9 s, restore 9,6 s, continuación exacta) y dejó A-12 DISPROVEN (`/slots/0` solo guarda la conversación activa; las aparcadas en RAM mueren en el unload) con D-19 por cerrar. RFC-S04 F1 pide adaptador PolyStrata, manifiesto verificado fail-closed, propagación de `session_id` y fallback a replay con aviso.
**Decision**:
1. **Adaptador + manifiesto**: `src/red_pill/core/kv_freeze.py` (`PolyStrataHibernateAdapter`) lee `/props` (engine/versión/model_path), mapea `save_state`/`restore_state` a `/slots/0?action=save|restore` y escribe manifiestos atómicos `redpill.kv-freeze/v1` (0600 en dir 0700) con clave `(session_id, model_id, flavor)`, `kv`, `n_ctx`, `mtp`, tokens, bytes, sha256, owner y timestamps. La clave/nombres de blob se derivan por sha256; nunca se registra contenido en logs.
2. **Verificación fail-closed (G5/D-04)**: en restore se relee fingerprint, se comparan identidad motor/modelo/KV/versión/model_path/mtp, tamaño y sha256; cualquier mismatch, ausencia o error del motor descarta blob+manifiesto y cae a replay en frío (`fallback_replay`) con aviso en `/status`/log sin tumbar el modelo. `SAVE` no soportado (501/props/sin sesión) degrada a replay y el job sigue.
3. **Router**: config `freeze {enabled, dir, min_free_disk_mib}`; tracking de sesión por cabecera `X-RedPill-Session-Id` o fallback `prefix:<sha256 de system+primer user>`; SAVE antes de `unload` bajo lease; RESTORE tras el load en `release`/watchdog/`recover_journal`/`/admin/restore`/primera petición tras unload sin lease; manifiestos sin journal se recogen al arrancar (`recover_frozen_manifests`). `SessionRefused` 503 si el disco libre < `min_free_disk_mib` o el motor devuelve 507 (no se descarga nada). Journal añade `pending_restore`/`swap_id`; `/status` añade `swap.last_freeze/last_restore`, `freeze` y `paused_sessions`; endpoints `POST /admin/freeze|restore`. El catálogo estándar publica `hibernate: native|replay`.
4. **`session_id` y D-19**: plugins actualizados — OpenCode `seeds/opencode/plugins/redpill-local-catalog.js` usa `session.hook("model.request")` (filtrado a `local-router`) y Pi `seeds/pi/extensions/redpill-local-catalog.ts` usa `before_provider_headers`; ambos mutan `/header` a `opencode:<sid>` / `pi:<sid>` (A-07 VERIFIED). D-19 para F1: se congela la sesión activa; las aparcadas en RAM se descartan **con aviso explícito** (`last_freeze.discarded_sessions`/`warning` y log) y se re-prefillan al volver; guardar por turno o `--conversation-spill-persist` y multi-sesión quedan para F2.
**Alternatives**: (a) restore ciego al path guardado — viola G5, un blob de otro flavor/versión corrompe la conversación; (b) borrar/encryptar ya en F1 — cifrado y TTL/LRU son F2 (aceptado en D-10/D-11); (c) fallar el job si freeze falla — bloquea el trabajo por una optimización, D-04 pide replay con aviso; (d) hash de prefijo como clave única — dos subagentes con mismo system prompt colisionan; la cabecera del arnés (D-06) es la clave principal.
**Rationale / Evidence**: E2E real (2026-12-17): turno 1 `opencode:ses_f1_e2e_20261217` (68 prompt tok, respuesta LISTO) → job `53c549a5` de Qwen Image 2.1 con Qwen4 residente → `last_freeze` frozen (71 tok, 200.173.972 B, save 238 ms, lease `c8f976a534a1`, unity `polystrata-qwen4.service` arrancada con `--slot-save-path`) → PNG 1,4 MB, load 25,1 s → `last_restore` restored (71 tok, 70,6 ms) → turno 2 misma sesión: `cached_tokens=71`, `COBALTO-9421.` correcto en 0,84 s; `lease:null`, `paused_sessions:[]`, `last_recovery.ok=true`, dir `kv-freeze` 0700 vacío tras restore. Tests nuevos/ampliados: `tests/test_local_router_freeze.py` (17: roundtrip, manifiestos flavor/sha/versión, 501, 507/disco, motor no soportado, multi-sesión D-19, prefijo sin cabecera, error restore, watchdog, recovery journal, endpoints admin, lazy restore, manifiestos sin journal, config), catálogo `hibernate`, plugins OpenCode/Pi con cabecera.
**Consequences**: la conversación activa sobrevive a un swap de GPU sin pagar prefill (medido 71/71 cached en el E2E; el PoC de 200K midió ~30 s vs 310 s). Límites: F1 solo cubre la sesión activa (D-19 avisa de las aparcadas), no tiene TTL/LRU/cifrado en reposo (F2), requiere `--slot-save-path` en la unidad del modelo (habilitado en `polystrata-qwen4.service`; otros flavors caen a replay si su unidad no lo tiene), `quest/int8`/262K completo sin medir y las variantes de un mismo motor comparten `freeze.dir`.

## [AD-193] Supervisor multisesión de KV en el router: checkpoints cifrados, TTL/LRU/presupuesto y cola con prioridades (RFC-S04 F2)

**Date**: 2026-12-17
**Status**: IMPLEMENTADO en `next` (sin push); `tests/test_local_router_freeze_f2.py` (15) + F1 intacto, 354 passed en suites dirigidas, `ruff check` limpio y format limpio en ficheros nuevos; E2E real principal+subagente→job de imagen→restore con `cached_tokens` 64/72.
**Context**: F1 congelaba solo la sesión activa al unload y avisaba de las aparcadas en RAM (D-19); el PoC midió que `POST /slots/0?action=save` solo guarda la conversación del slot 0 y que a 262K cada blob ronda ~5,6 GiB (200K=4,4 GiB). F2 del RFC-S04 pide varias sesiones/subagentes en disco con prioridades, LRU/TTL, cifrado en reposo, presupuesto, rehidratación tras reinicio y reconexión/cola de cliente; las decisiones D-10/D-11/D-12/D-14/D-18/D-19 seguían en `accepted_default`.
**Decision**:
1. **Checkpoints por sesión**: `_activate_session` hace checkpoint de la sesión anterior con `SAVE` slot 0 si está dirty al cambiar de conversación/modelo (`session_switch`/`model_switch`) y `unload` congela la activa; `save_on_turn` (opt-in, default off) guarda al terminar turno non-stream/stream. La generación global sube al parar/arrancar unidad o al recuperar manifiestos; una sesión con manifiesto de generación anterior se restaura bajo demanda en su primera petición (verifica/descifra/RESTORE y borra blob+manifiesto), mientras la residente usa la cache RAM del motor. Con `multi_session=false` se conserva el contrato F1 y su aviso D-19.
2. **Cifrado AES-256-GCM en reposo (D-10/G9)**: `kv_freeze.encrypt_file`/`decrypt_file` por chunks de 4 MiB con cabecera `RPKFC\x01`, nonce base+contador, AAD blob+chunk; clave HKDF-SHA256 del `vault.seed` del Búnker por defecto, o `freeze.key_file`, o clave efímera persistente 0600 en `<config>/kv_freeze.key`; manifiesto declara `encryption {alg, chunk_mib, key_source}`, `plaintext_bytes`, `priority`, `generation`, `updated_at`/`last_used_at`. Restore descifra a `rp-restore-<hex>.bin` en `freeze.dir` y lo borra en `finally`; clave/tag/sha256/motor malos → descarte fail-closed y `fallback_replay`; logs solo sesión/métricas.
3. **TTL/LRU y presupuesto (D-11/G6)**: config `freeze.max_disk_mib` (default 20480), `ttl_hours` (default 24), `min_free_disk_mib` (4096) y `encryption` (default true); `prune_freeze_dir` limpia temporales/huérfanos/manifiestos inválidos, evicta por TTL desde `last_used_at` y por presupuesto ordenando `batch` < `foreground` < `interactive` (rango descendente) y LRU, protegiendo el blob recién escrito; el GC corre en arranque, watchdog (cada 60 s), checkpoints y `POST /admin/freeze/gc`. Un blob que no cabe en el techo → `FreezeRefused` → `503 session_refused` sin tocar modelo/lease.
4. **Cola y prioridades (D-12/G7)**: `freeze.queue_timeout_s` (0 default, 5 s en vivo) con cola acotada cuando hay lease; prioridades `interactive` (chat default) > `foreground` (lease default) > `batch`, cabecera `X-RedPill-Priority`, campo `priority` en `/admin/lease`; head por `(rank, seq)` al liberarse el lease, timeout → `409 lease_held` con `Retry-After: 5` y `X-RedPill-State: paused`; `/status` añade `scheduler {queue_timeout_s, queue, last_admission}` y enriquece `paused_sessions`/`freeze` (`paused_bytes`, `last_gc`, `key_source`).
5. **Restart y admin (D-14)**: `recover_frozen_manifests` aplica GC, carga todos los manifiestos válidos, sube la generación y deja como pendiente la sesión más reciente por modelo (el resto restaurable bajo demanda); `/admin/restore` acepta `session_id` para restaurar un checkpoint concreto y `POST /admin/freeze/gc` expone el GC.
**Alternatives**: (a) depender solo de `--conversation-spill-persist` del motor — sin clave por sesión ni cifrado propio y fuera del presupuesto/manifiesto del router; se deja como tier auxiliar opcional; (b) guardar todas las conversaciones en el unload — la API de PolyStrata solo guarda slot 0 (A-12 DISPROVEN), por eso se guarda al cambiar de sesión/turno; (c) cifrar en un solo AESGCM en memoria — un blob de 5,6 GiB no cabe; chunks de 4 MiB; (d) 409 inmediato sin cola — se mantiene con timeout 0 y mejora con cola configurable; (e) restaurar de disco en cada cambio de sesión — tira la cache RAM del motor y cuesta 9,6 s; solo se restaura si la generación cambió.
**Rationale / Evidence**: E2E real (2026-12-17) evidencia en `Aleth_Core/planner/research/strata_polystrata/f2_e2e_20261217/`: turnos principal (`opencode:ses_f2_principal_20261217`, 70 tok) y subagente (`opencode:ses_f2_subagente_20261217`, 62 tok) → checkpoint cifrado de la principal al cambiar (200.197.482 B, `key_source=vault`, `0600`, magic `RPKFC\x01`, sin `KV:` en claro) → job `3f3c859e-8bbe-4352-b008-6456a320f5aa` de Qwen Image 2.1 con lease (`paused_sessions=2`, PNG 1.178.384 B, seed 11) → `last_freeze` subagente 64 tok/200.017.226 B cifrado → `release` `last_restore` subagente restaurada (64 tok, 114,7 ms, `encrypted=true`) → subagente turno 2 `cached_tokens=64`, `SUBAGENTE-F2-4820` en 0,71 s → principal turno 2: `session_switch` checkpoint subagente 100 tok/200.828.378 B cifrado y restore principal `reason=request` (72 tok, 116 ms) → `cached_tokens=72`, `PRINCIPAL-F2-7319` en 1,2 s; `lease=null`, dir `0700`, único blob `0600`, sin `rp-restore-*`, `last_gc` sin evicciones. Config viva con `freeze {enabled, dir, min_free_disk_mib:4096, max_disk_mib:20480, ttl_hours:24, encryption:true, multi_session:true, save_on_turn:false, queue_timeout_s:5}` (backup `.bak-freeze-f2-20261217`) y router reiniciado adoptando Qwen4. Tests F2 (15): cifrado/multi-sesión, tamper/unencrypted/alg/clave mala, decrypt directo, save_on_turn non-stream/stream y off, TTL/LRU prioridad/huérfanos, presupuesto evicta y sesión gigante 503, cola interactive antes que batch, timeout 409, rehidratación tras reinicio, admin restore por `session_id` + GC endpoint + lease priority HTTP, config campos/defaults/errores.
**Consequences**: un swap de GPU ya no obliga a elegir una sola conversación: principal y subagentes sobreviven cifrados en disco y vuelven con su KV cacheada; el disco se autogestiona con TTL/LRU/techo y los clientes esperan en cola acotada bien priorizada. Límites: checkpoints solo con adaptador PolyStrata y `--slot-save-path`; `save_on_turn` off por coste (~200 MiB/turno); no se hace SAVE/RESTORE en caliente si hay otra petición en vuelo en la misma unidad; `quest/int8`/262K exacto y demás unidades sin medir; `--conversation-spill-persist` no usado. Límite de retención a 20 GiB ≈3 sesiones 262K.

## [AD-194] Freeze nativo en todos los flavors PolyStrata y medición real 128K/262K

**Date**: 2026-12-17
**Status**: IMPLEMENTADO (config de unidades locales + medición; sin cambios de código de producción); job `fa5b43dd-8e14-4fff-b0c8-f90f3462fc84` COMPLETED, ambos casos `ok=true`; docs/RFC actualizados; commits locales en `next`/desk (sin push).
**Context**: F2 dejó abiertos dos pendientes: habilitar `--slot-save-path` en las cinco unidades PolyStrata restantes (el catálogo ya las anunciaba `hibernate: native` pero sin el flag caían a `fallback_replay` por 501) y medir de verdad con el router F2 + cifrado `quest/int8` (128K) y el flavor principal a ~262K. El PoC F1 solo midió `wht_int4` 256K a 200K (4,4 GiB); `quest/int8` y 262K completo estaban sin medir y la extrapolación de ~5,6 GiB/sesión 262K no se había validado con cifrado F2.
**Decision**:
1. **Unidades**: añadir `--slot-save-path ~/.local/share/red-pill/kv-freeze` a `polystrata-qwen4-32k`, `polystrata-qwen4-128k`, `polystrata-qwen4-abliterated`, `polystrata-qwen4-abliterated-32k` y `polystrata-qwen4-abliterated-128k` (backups `.bak-freeze-followup-20261217`) y `systemctl --user daemon-reload`; `polystrata-qwen4.service` ya lo tenía de F1. Las 6 unidades comparten el `freeze.dir` del router y sus claves de blob incluyen `model_id`+`flavor`, sin colisión entre flavors/modelos.
2. **Medición vía router real**: script `planner/research/strata_polystrata/followup_20261217/measure_router.py` ejecutado como `script_job` del Job Manager (cota 45 min) contra `127.0.0.1:8780`; por caso: prompt largo con needle a ~60% (tokenizer PolyStrata), turno 1, `POST /admin/unload` (freeze cifrado F2 + parada del motor), turno 2 misma sesión (recarga + restore bajo demanda + continuación), captura de `/status`, manifiesto y stats del blob; limpieza de blobs de prueba (ids `ses_measure_*`) y vuelta a Qwen4 256K. Sin servidor temporal ni parada manual del router.
3. **Cifrado/guardas verificados en grande**: ambos blobs en disco con cabecera `RPKFC\x01`, modo `0600`, `encryption.alg=aes-256-gcm`, `key_source=vault`, dir `0700`; ningún contenido en logs; blobs borrados tras RESTORE y dir vacío al terminar.
**Alternatives**: (a) reutilizar el servidor temporal del PoC F1 — otra vez parando producción y sin probar el router F2; se usó el router real con F2; (b) medir solo el tamaño de arqueta/estimación — se midió prefill+swap+restore+needle reales; (c) dejar las unidades sin flag y que caigan a replay — contra el catálogo `hibernate: native`; ahora coinciden; (d) medir 128K en la misma unidad 256K — 128K quest/int8 es otro flavor/unidad (`polystrata-qwen4-128k`, puerto 8084) y con el flag ya arranca con freeze nativo.
**Rationale / Evidence**:
- **quest/int8 128K** (`qwen4-35b-a3b-ud-iq2_xs-128k-basinkv-quest-int8`, flavor `basinkv/quest/int8/131072`): prompt 129.947 tok encodados → turno 1 `prompt_tokens=129.970`, `OK.`, **186,982 s**; `unload` 18,313 s con freeze `frozen`: 129.972 tokens, `plaintext_bytes=3.127.103.304`, blob cifrado **3.127.118.242 B (2,91 GiB)**, `save_ms=5.805,5`, `freeze_ms=16.474`; turno 2 (recarga+restore+continuación) HTTP **40,477 s** (`restore_ms=4.636,6`, `restore_s=13,685`), `prompt_tokens=130.000`, **`cached_tokens=129.972`**, contenido `QUESO-128K-7319` (needle correcto). Blob/manifiesto `0600` con magic `52504b464301…`; dir vacío tras restore.
- **Qwen4 256K `wht_int4`** (`qwen4-35b-a3b-ud-iq2_xs`, flavor `basinkv/sphere/wht_int4/262144`): prompt 260.987 tok encodados → turno 1 `prompt_tokens=261.010`, `OK.`, **521,456 s** (~8m41s); `unload` 17,163 s con freeze `frozen`: 261.012 tokens, `plaintext_bytes=6.079.696.584`, blob cifrado **6.079.725.602 B (5,66 GiB)**, `save_ms=2.975,2`, `freeze_ms=15.609`; turno 2 HTTP **46,144 s** (`restore_ms=7.083,9`, `restore_s=20,241`), `prompt_tokens=261.040`, **`cached_tokens=261.012`**, contenido `PLATINO-262K-4820` (needle correcto). Blob/manifiesto `0600`, magic `52504b464301…`; dir vacío tras restore.
- **Coste del swap**: ~59 s (128K: 18,3+40,5) frente a 187 s de prefill (~3,2×); ~63 s (262K: 17,2+46,1) frente a 521 s (~8,3×). Presupuesto: 5,66 GiB cifrado por sesión de 262K ⇒ 20 GiB retienen ~3 sesiones (el ciphertext añade ~29 KiB sobre 5,66 GiB, overhead despreciable).
- **Estado local**: job `fa5b43dd-8e14-4fff-b0c8-f90f3462fc84` COMPLETED `ALL ok=True`; router reiniciado tras la prueba y `active=qwen4-35b-a3b-ud-iq2_xs`, `lease=null`, `paused_sessions=[]`, dir `0700` vacío, `:8080/health` OK. Evidencia (`case_*.json`, `status_*.json`, `manifest_*.json`, `kv_dir_unloaded_*.json`, `job_fa5b43dd.log`, `units_slot_save_path.txt`) en `Aleth_Core/planner/research/strata_polystrata/followup_20261217/`. No se tocó código del repo `sharing` (solo docs) y no se hizo push.
**Consequences**: el freeze nativo F2 ya está habilitado en las seis unidades PolyStrata del catálogo local (128K quest/int8 medido; 32K dense y abliterados pendientes solo de E2E directo, misma unidad y motor con el flag); `quest/int8` y 262K dejan de ser incógnitas y confirman la extrapolación de tamaño (~5,66 GiB/sesión 262K, ~2,91 GiB/sesión 128K int8). Próximos pasos: adaptador `llama.cpp`, E2E de 32K dense/abliterados si se usan, y push cuando el Operador lo indique.

## [AD-195] E2E directo de freeze en los cuatro flavors restantes (cobertura completa de las seis unidades PolyStrata)

**Date**: 2026-12-17
**Status**: IMPLEMENTADO (sin cambios de código; medición E2E real); job `c97800a9-f991-49e9-b01f-fccfe5e68878` COMPLETED `ALL ok=True`, 4/4 casos `ok=true`; docs/RFC/plan actualizados; commits locales en `next`/desk (sin push).
**Context**: AD-194 habilitó `--slot-save-path` en las cinco unidades restantes y midió `quest/int8` 128K y Qwen4 256K a 261K, pero dejó pendiente el E2E directo de los flavors `32k-dense`, `abliterated`, `abliterated-32k-dense` y `abliterated-128k-quest-int8`. El catálogo ya los anunciaba `hibernate: native` y las unidades ya arrancaban con el flag; faltaba comprobar en vivo que el router F2 congela y restaura el KV de cada flavor (incluido el cifrado y el restore bajo demanda) sin romper el flujo de swap.
**Decision**:
1. **Script de E2E** `planner/research/strata_polystrata/e2e_flavors_20261217/measure_flavors.py` ejecutado como `script_job` del Job Manager (cota 45 min) contra el router real `127.0.0.1:8780`: cuatro casos secuenciales con prompt dimensionado al contexto (`~30K` para dense 32K, `~130K` para abliterated 256K, `~120K` para abliterated 128K quest/int8) y needle a ~60%.
2. **Por caso**: turno 1 → `POST /admin/unload` (freeze cifrado F2) → turno 2 con la misma sesión (recarga + restore bajo demanda + needle) → `POST /admin/unload` + limpieza del blob/manifiesto de la sesión de prueba. Criterio `ok`: turno 1 y 2 HTTP 200, freeze y restore `encrypted`, sesión restaurada correcta, blob `0600` con magic `52504b464301…`, `cached_tokens >= prompt_tokens_turno1 - 2` y needle exacto.
3. **Sin cambios de código ni de config**: se usó el router y las 6 unidades ya existentes; única adición local deja el dir `kv-freeze` `0700` vacío y el router con Qwen4 activo.
**Alternatives**: (a) probar solo un flavor representativo de cada tipo de KV — se probaron los cuatro restantes para cubrir literalmente todo el catálogo; (b) usar prompts a contexto máximo en todos — innecesario para verificar el path de freeze/restore por flavor y habría alargado el job; los 32K dense ya iban cerca de su techo; (c) servidor temporal — se usó el router real de producción y se limpió cada sesión.
**Rationale / Evidence**:
- **Job**: `c97800a9-f991-49e9-b01f-fccfe5e68878` (`script_job`, `COMPLETED`, `ALL ok=True`; log `job_c97800a9.log`; evidencia por caso `case_<tag>.json`, `manifest_<tag>.json`, `status_*.json`, `kv_dir_unloaded_*.json`, `final_dir.json`).
- **`32k-dense`** (`qwen4-35b-a3b-ud-iq2_xs-32k-dense`, `dense/32768`): 29.985 tok encodados → turno 1 `prompt_tokens=30.008` en 21,881 s; unload+freeze 5,422 s (30.010 tok, `plaintext_bytes=1.043.826.528`, blob cifrado **1.043.831.526 B (1,04 GB)**, `save_ms=1.106,6`, `freeze_ms=3.923`); turno 2 27,569 s (`restore_ms=678,7`, `restore_s=2,786`), `cached_tokens=30.010`, `DENSE-32K-4137` ✓.
- **`abliterated-32k-dense`** (`qwen4-35b-a3b-ud-iq2_xs-abliterated-32k-dense`, `dense/32768`): 29.986 tok → turno 1 `prompt_tokens=30.009` en 40,495 s; unload+freeze 6,591 s (30.011 tok, `plaintext_bytes=1.043.854.692`, blob **1.043.859.690 B (1,04 GB)**, `save_ms=805,1`, `freeze_ms=5.647`); turno 2 33,406 s (`restore_ms=2.149,4`, `restore_s=8,008`), `cached_tokens=30.011`, `ABLIT-32K-5820` ✓.
- **`abliterated` 256K** (`qwen4-35b-a3b-ud-iq2_xs-abliterated`, `basinkv/sphere/wht_int4/262144`): 129.947 tok → turno 1 `prompt_tokens=129.970` en 158,603 s; unload+freeze 14,158 s (129.972 tok, `plaintext_bytes=3.127.103.304`, blob **3.127.118.242 B (2,91 GiB)**, `save_ms=3.034,3`, `freeze_ms=12.317`); turno 2 34,621 s (`restore_ms=3.784,9`, `restore_s=9,541`), `cached_tokens=129.972`, `ABLIT-130K-7402` ✓.
- **`abliterated-128k`** (`qwen4-35b-a3b-ud-iq2_xs-abliterated-128k-basinkv-quest-int8`, `basinkv/quest/int8/131072`): 119.987 tok → turno 1 `prompt_tokens=120.010` en 149,817 s; unload+freeze 11,051 s (120.012 tok, `plaintext_bytes=2.902.684.584`, blob **2.902.698.462 B (2,70 GiB)**, `save_ms=1.654,2`, `freeze_ms=9.438`); turno 2 35,306 s (`restore_ms=3.400,9`, `restore_s=9,811`), `cached_tokens=120.012`, `ABLIT-128K-9615` ✓.
- **Cifrado/limpieza**: los 4 blobs `0600` con magic `52504b464301…` (`RPKFC\x01`) y manifiestos `encryption.alg=aes-256-gcm`, `chunk_mib=4`, `key_source=vault`; cada caso borró `kv_*.bin` y `kv_*.json` (`cleanup_removed`), `kv_dir_after_case=[]`. Estado final: `active=qwen4-35b-a3b-ud-iq2_xs`, `lease=null`, `paused_sessions=[]`, resto de unidades `inactive`, `:8080/health` OK, `local-model check` verde, dir `0700` vacío. No se tocó código del repo `sharing` (solo docs) y no se hizo push.
**Consequences**: cobertura E2E completa de los 6 flavors PolyStrata del catálogo local (principal 256K, `quest/int8` 128K, `32k-dense`, `abliterated`, `abliterated-32k-dense`, `abliterated-128k`), todos con freeze/restore nativo cifrado verificado vía router F2. Queda pendiente solo el adaptador `llama.cpp`, KMS externo y `--conversation-spill-persist` como tier auxiliar; push de `next`/desk cuando el Operador lo indique.

## [AD-196] Fallback de reascensión desde raw verbatim (MEM-015 S-04, D-M17)

**Date**: 2026-12-18
**Status**: IMPLEMENTADO en rama `awaken/20261218-0200-raw-fallback` (worktree `~/.local/share/red-pill/worktrees/awaken-20261218-0200`, base `next@0eda8a90`), sin push; tests herméticos 34 passed, ruff limpio.
**Context**: MEM-015 S-01/S-02/S-03 ya aterrizados cubren el ledger `deep_recall.log`, la reascensión de notas selladas y la fase `deep_sleep` guiada por ledger. Faltaba el fallback desde `raw/` de D-M17: sesiones recurrentes que no tienen notas curadas utilizables (o marcadas / de significancia alta) no tenían camino de reascensión.
**Decision**:
1. Nuevo módulo `src/red_pill/memento/raw_fallback.py`: `plan_raw_fallback` / `reascend_from_raw` / `raw_fallback_pass`. Disparadores D-M17 en orden: `operator_mark` (`source=operator` en el ledger), `high_significance` (≥0.8), `no_notes` (sin annotate/refine y sesión recurrente ≥3/≥3.0), `insufficient_notes` (notas sin ninguna que pase `_quality_reject`). Si hay notas suficientes y no hay marca ni significancia alta, se salta (`notes_sufficient`): notas siempre primero.
2. Solo se acepta `raw/` verbatim (`raw_reconstructed` y `raw_missing` se rechazan); el texto se extrae de formatos conocidos (`raw.json` con `part_rows` de opencode, JSON/JSONL/markdown), se aplica `scrub_secrets`, mínimo 40 chars y quality gate `is_garbage_reason`.
3. Presupuesto `RAW_BUDGET=3` (D-M13: 1-3/noche), orden por marca explícita y peso decaído; `point_id` determinista `raw_point_id(session_id)` (uuid5 `raw/raw` + `raw_fallback`, idempotente); si el punto ya está vivo en Qdrant se salta (`already_live`); el engrama lleva `hub_synthesized_from=memento_raw`, `raw_ref`, `raw_kind=verbatim`, `fallback_reason`, `engine=raw_fallback` y se registra en el registry; tras reascender se compacta el ledger de la sesión.
4. Integrado en `deep_sleep_pass` y `DeepSleepPhase` después de la pasada de notas (métricas `raw_candidates`/`raw_reascended`); dry-run por defecto. `branch_pruning`/`hub_reflower` se dejan para un corte siguiente (no entran en S-04).
**Tests**: `tests/test_memento_raw_fallback.py` (8 tests herméticos: disparadores, notas suficientes bloquean, mark, significancia alta, reconstructed rechazado, presupuesto/already_live, raw corto, integración `deep_sleep_pass`); 34 passed con deep_sleep/reascension/deep_recall; ruff limpio.
**Consequences**: las sesiones sin notas curadas recuperan camino desde raw bajo control de presupuesto, scrubbing y quality gate. Queda S-05 (calibración fina de umbrales/presupuesto, AD de cierre y prueba real/dry-run) y S-06 (decisión del Operador sobre 9.200 notas `no_title`).

## [AD-197] Calibración fina de deep-recall y preparación del fallback raw (MEM-015 S-05)

**Date**: 2026-12-18
**Status**: IMPLEMENTADO en rama `awaken/20261218-0200-raw-fallback` (worktree `~/.local/share/red-pill/worktrees/awaken-20261218-0200`), sin push; 12 tests de calibración+raw y 38 de regresión passed, ruff limpio.
**Context**: S-05 de MEM-015 pedía calibrar gain/floor/gate/presupuesto, prueba real/dry-run contra el hueco medido y cerrar las decisiones abiertas de `HUB_RECALL_002` que apliquen. El ledger `deep_recall.log` se estrenó el 2026-12-17 y aún tiene 0 ledgers/0 entradas en producción, así que no hay datos de uso real para mover umbrales: la calibración es analítica + sonda read-only reproducible.
**Decision**:
1. **Defaults congelados** (sin cambio de valores, ahora documentados y medibles): `DEFAULT_TAU_DAYS=90.0`, `DEFAULT_FLOOR=0.25` → horizonte efectivo `τ·ln(1/floor)=124.77 días` para peso 1.0 (una entrada aguanta ~4 meses sin refuerzo antes de que la compactación la purgue; sin TTL de calendario). Gates: nota ≥2 recuperaciones o peso ≥2.0; polaroid ≥2 o ≥2.0; sesión ≥3 o ≥3.0; presupuesto 30 notas / 20 polaroids / 3 sesiones y 3 raw por noche (D-M13 1-3). Fallback raw: significancia ≥0.8 inclusiva, presupuesto 3, raw verbatim ≥40 chars y ≤8000 chars de cuerpo, scrub + quality gate.
2. **Sonda read-only** `scripts/deep_recall_calibrate.py` (`--root`, `--json`): reporta defaults, horizonte del suelo, sensibilidad de gates para τ∈{60,90,120} sobre las entradas reales, plan dry-run de raw fallback y censo de preparación del corpus. No escribe ni compacta nada.
3. **Prueba real/dry-run contra el hueco medido** (raíz `~/.local/share/red-pill/memento`, 2026-12-18 04:xx): `ledgers=0`, `entries=0`, `raw_plan candidates=0/selected=0`; censo 1.662 sesiones: `raw:verbatim=1645`, `raw:reconstructed=17`, `notes:sufficient=299`, `notes:insufficient=1052`, `notes:none=311`; `high_significance_insufficient=977` (sesiones con notas no utilizables y significancia ≥0.8) y `high_significance_no_notes=0`. Es decir: el mecanismo está listo y la red de seguridad tiene material (311 sesiones sin notas + 977 con significancia alta), pero el ledger vacío mantiene la salida en silencio; si el uso real empieza a registrar deep-recall en esas sesiones, el presupuesto de 3/noche acota el coste.
4. **Tests** `tests/test_memento_calibration.py` (4 herméticos): horizonte 124.8d; frontera de significancia 0.799 no dispara y 0.800 sí; presupuesto 3 con marca de operador primera y 2 sobre presupuesto; `report()` read-only (no toca el ledger) y censo correcto.
**Consequences**: calibración cerrada con defaults justificados y sonda reproducible para re-medir cuando haya entradas reales en el ledger (guardar el JSON del reporte y mover umbrales solo con datos). Queda observado para el Operador el colectivo de 977 sesiones con significancia alta y notas insuficientes (mayoría legacy `no_title`): no se cambia D-M17 ni la semántica; S-06 sigue siendo decisión suya. Sin push.

## [AD-198] El reloj del handshake es por sesión, no global (fix heartbeat)

**Date**: 2026-12-18
**Status**: IMPLEMENTADO en `next` (sin rama aparte: fix de 3 archivos), tests 10/10 passed en `test_pulse_time.py`, ruff+mypy vía pre_pr.
**Context**: detectado por el Operador en sesión del 2026-12-18: el harness inyectó "sesión desde 2026-10-31 (48d)" en una sesión de ~20 minutos. Causa: `record_interaction()` anclaba `session_start` en un `pulse.json` global compartido por todas las instancias del arnés — una sesión nueva heredaba el `session_start` anterior siempre que el hueco fuera menor que `CADENCE_ABSENCE_THRESHOLD` (2 días), así que el reloj mentía sobre la edad de la sesión.
**Decision**: `record_interaction()` recibe el `session_id` del arnés vía ContextVar (`set_current_session`/`get_current_session`), establecido en `handle_interceptor_rp` desde el `originator`. `pulse.json` persiste el `session_id`; si difiere del en disco, se fuerza sesión nueva (`session_start = now`). Si el llamador no aporta id (barridos), se conserva el persistido — backward-compat.
**Tests**: `tests/test_pulse_time.py` +3 regresiones: cambio de id abre sesión nueva; mismo id conserva; sin id conserva la persistida. 10/10 passed.
**Consequences**: la línea "sesión desde …" refleja la sesión real; los barridos no la reinician; un arnés que nunca pase id mantiene el comportamiento viejo (gap-based).
**Corrección (2026-12-18 22:xx)**: fijar el ContextVar dentro de `handle_interceptor_rp` no servía: el backend MCP es stateless (`stateless=True`, una task/HTTP request por tool call) y el proxy abre una conexión corta por llamada, así que el valor se perdía antes del `add_memory` siguiente (`pulse.json` seguía con `session_id: null`). Ahora `IdentityMiddleware` fija `pulse.set_current_session(...)` por petición desde la cabecera `X-RedPill-Proxy` (misma fuente de confianza que el resto de la identidad) y lo resetea al terminar; `handle_interceptor_rp` queda sólo como fallback si no hay sesión en contexto. Además, quien escribe `pulse.json` en el flujo normal es el queue worker (situation/semaphore, sin sesión), así que el hook `/hook/context` registra la interacción con `req.session_id` al inyectar el turno (`full`/`light`) y `interceptor_rp` hace lo mismo para arneses sin hook; el queue worker conserva el id persistido. Un `pulse.json` legacy sin `session_id` abre sesión nueva al recibir el primer id. Tests: `test_identity_middleware_propaga_session_id_a_pulse` (incluye `ambiguous` → no atribuye), `test_light_registra_session_id_en_pulse`, `test_interceptor_rp_registra_session_id_en_pulse`, `test_session_id_sin_id_previo_abre_sesion_nueva`. 44 passed + ruff/mypy limpios.

## [AD-199] Sello determinista de títulos legacy pre-AD-148 (MEM-015 S-06)

**Date**: 2026-12-18
**Status**: IMPLEMENTADO y aterrizado en `next` (commit `395633b1`, pusheado). S-06 cerrado: selladas 17.033 notas, 34 retituladas y barrido de reascensión completado (9.295 notas, `missing 0`; 92 `dual_route_none` + 1 `validator_rejected` fuera; 669 ledgers compactados).
**Context**: el barrido de reascensión de MEM-015 S-02 medía 9.291 notas selladas sin punto vivo y lo atribuía a `no_title`. El diagnóstico fino (18-dic): **ninguna está sin título** — 15.002 notas `annotate/` selladas tienen `title` no vacío (mediana 54 chars, máx. 80) pero son **pre-AD-148** y no llevan la clave `title_version` (el pase de títulos posterior la sella). El gate `no_title` de `ascension.py`/`reascension.py` exigía ambos y filtraba las 9.291 antes incluso de consultar Qdrant. El corpus tiene además 3.737 notas nuevas con `title_version: ""` (título provisional de annotate, que sí deben titularse con LLM).
**Decision**: (1) `scripts/memento_seal_legacy_titles.py`: una pasada determinista, idempotente y sin LLM que sólo toca notas `annotate/` **sin la clave** `title_version`, con `title` no vacío, y añade `title_version: legacy-annotate-v1` + `title_engine: legacy_annotate` al final del frontmatter; conserva nombre, cuerpo y orden (round-trip YAML validado), `--dry-run`, backup relativo a la raíz Memento; las notas con clave `title_version` (aunque sea `""`) no se tocan. (2) Opcional: los títulos legacy que coinciden con anti-patrones de `titles._valid_title` (34: 16 sellados + 18 legacy no ascendidos) se re-titulan con el pase de títulos (`scripts/memento_retitle_invalid_legacy.py`, Bonsai 2-9B; job `ef92ab55` COMPLETED 34/34). (3) Tras sellar, el barrido de reascensión (9.296 notas / 626 sesiones) se lanza como job del Job Manager con presupuesto explícito (job `0e81663b` COMPLETED, 10,5 min); los 92 `dual_route_none` siguen fuera por calidad.
**Consequences**: 17.033 notas legacy selladas de forma determinista (15.002 ya selladas + 2.031 legacy no ascendidas); el gate `no_title` se mantiene intacto para notas nuevas sin título sellado, y el pase de títulos (versión distinta de `legacy-annotate-v1`) puede re-titularlas si algún día se pasan con LLM. Tests herméticos en `tests/test_memento_legacy_titles.py`; dry-run real antes de escribir y segunda pasada 0 cambios. Verificación final de S-06: `scanned 42097 · sealed 31078 · live 30985 · missing 0 · filtered: dual_route_none 92 + validator_rejected 1`.

## [AD-200] `interaction_ttl` en días activos y matching de claves compuestas `pi`

**Date**: 2026-12-20
**Status**: IMPLEMENTADO en `next` (local, sin push); tests dirigidos 91 passed; `ruff` check/format limpios.
**Context**: el despertar avisó de 8 turnos sin renderizar a ≤7 días del tope de 30. Diagnóstico: 2 turnos Gemini legacy sin `session_id` (contenido real), 3 `pi` y 3 `opencode` de smoke tests cuyas sesiones ya no existen en sus stores. Además, el "Korsakoff guard" no es general: hoy `INTERCEPTOR_ENABLED=False` ni siquiera emite `korsakoff_amnesia` (solo señal, sin consumidores tras retirarse el antiguo `SLEEP_CULL_THRESHOLD`); la única protección real de ausencia es el reloj de días activos de `forgetting.py` (engramas), mientras `interaction_ttl` usaba días de calendario. Y el matching del registro fallaba con las claves compuestas `pi:<cwd>/<ts>_<uuid>` frente al uuid crudo del buffer (32 puntos ya renderizados contaban como no renderizados).
**Decision**:
1. `interaction_ttl` mide aviso (`INTERACTION_WARN_BEFORE_DAYS`) y tope duro (`INTERACTION_MAX_AGE_DAYS`) en **días activos** con `read_active_day_clock()` (read-only, fail-closed si no hay reloj); `_active_day_cutoff(days, N) = days[-N]` permite conservar los filtros Qdrant de `timestamp`/`created_at`. Un turno con edad de calendario alta pero pocos días activos no caduca ni dispara purga al volver; la puerta de purga de sesiones ya renderizadas sigue liberando el buffer caliente sin pérdida.
2. `MementoRegistry.is_rendered` y `registry_session_aliases()` normalizan claves con prefijo de fuente y compuestas `pi` (sufijo UUID validado); los usan `interaction_ttl` y `rescue_unrendered_buffer.py`. `rescue` reutiliza el registro abierto y evita duplicados con claves compuestas.
3. Operación previa: rescate a Memento de 13 puntos (7 Gemini legacy sin `session_id`, 6 de fuentes muertas) como 7 sesiones `reconstructed`, metadata marcada y backups en `/tmp/opencode/`; señal `interaction_expiring_soon` evaporada tras verificar 0 expirando.
**Rationale / Evidence**: los turnos Gemini de 28,5 d caducaban el 21-dic 22:59 (janitor del 22 00:25); los 6 smoke el 23-dic. Tras el rescate: 0 puntos sin `session_id`, 0 unrendered >0,2 d; verificación viva con reloj real (73 días activos): 173 puntos, 17 recientes pendientes de nocturno, 0 unrendered expirando/sobre tope. Tests nuevos/actualizados: `tests/test_interaction_ttl_active_days.py` (5: ausencia/regreso, calendario vs días activos, sin reloj fail-closed, cap con días suficientes, `pi` compuesto), `tests/test_interaction_ttl_warning.py` (reloj inyectado), `tests/test_rescue_unrendered_buffer.py` (+ clave compuesta), `tests/test_sw_m0_capture.py` (reloj para el cap).
**Consequences**: una ausencia no avanza la edad del buffer sin renderizar; el primer día de regreso no purga lo que no venció por ausencia. Límites: el reloj de días activos lo avanza el nocturno (`run_ladder`) y puede incluir días con sesiones de sistema si las hubiera; el camino sin gate (`SW_PURGE_GATE_ENABLED=False`) mantiene su TTL de calendario (en vivo el gate está activo). Otros timers del janitor (logs, scratch, cola) siguen con TTL de calendario por ser artefactos descartables.

## [AD-201] Relojes de actividad etiquetables: toda la memoria en `operator` (parametrizable)

**Date**: 2026-12-20
**Status**: IMPLEMENTADO en `next` (local, sin push); tests dirigidos y de regresión verdes; `ruff` check/format limpios.
**Context**: AD-200 midió el buffer en `días activos`, pero el Operador señaló que la dependencia debe generalizarse con una etiqueta de reloj: no todo depende de la presencia del humano (el agente sigue trabajando si el equipo está arriba) ni todo depende del sistema inicializado (hay deadlines naturales). Para evitar dos "modos ausencia" ad-hoc se definen cuatro relojes operativos: `operator`, `agent`, `system` y `natural`/`null`. Decisión del Operador para esta etapa: **todo lo que hable de memoria (sueño, Memento, engramas, buffers/retención de memoria) se asigna a `operator`** y se deja parametrizable para cambiarlo después: prefiere que la memoria se acumule mientras no está delante antes que arriesgar purgas por dolor no atendido.
**Decision**:
1. **`core/activity_clocks.py`** es el registrador único de días activos por reloj (`state/activity_clocks.json`, monótono, backfill ignorado, escritura atómica con lock entre procesos). `natural` no tiene estado: corte exacto de calendario. Los tres relojes activos devuelven `None` sin estado/días suficientes → fail-closed en todos los consumidores. El histórico `olvido_active_days.json` se migra como historia de `operator`.
2. **`MEMORY_CLOCK`** (default `operator`; `operator|agent|system|natural`/vacío/`null`) parametriza toda la memoria; valor inválido lanza error de config (nunca degrada en silencio a calendario). Consumidores: escalera y reaper (`forgetting.py`), erosión de hubs (`maintenance.py`), `interaction_ttl`, `queue_purge_rendered`, `session_mirror` (purge/stub/budget), `situation_semaphore` y contador `active_days_at_recall` (columna de identidad `active_days_clock`; índices de otro reloj se ignoran y se mide por timestamp, sin mezclar escalas).
3. **Fuentes de día activo**: `operator` desde `session_mirror` (filas `role='user'` de sesiones cuyo origen no es autónomo/sistema; orígenes ausentes = Operador) más registro explícito en interacciones no autónomas; `agent` en `record_interaction`/despertares `worked`/`error`; `system` en el latido del daemon de telemetría (`redpill-telemetry` 30 s).
4. **Memoria por defecto `operator`**: una ausencia del Operador no añade días al reloj y no cobra edad a nada de memoria; al volver suma el día real de regreso, no los de calendario. `natural` queda para deadlines externos/timeouts (no para retenciones de memoria); otros artefactos del janitor (logs/scratch) conservan su reloj natural hasta que se etiqueten.
**Rationale / Evidence**: `tests/test_activity_clocks.py` (12) y suites de olvido/janitor/Memento/espejo/situación/config/pulso/mcp (203 + 144 + 12 dirigidos, sin fallos); `ruff` check/format limpios. El typo de config se rechaza (`normalize_clock(strict=True)`); el fixture de `conftest.py` simula Operador activo diario en estado aislado para conservar la semántica de calendario en tests heredados, y los tests nuevos cubren explícitamente ausencia/regreso y fail-closed. `erode_work_hubs` (manual) y `reap_leafless_branches` (automático) usan el corte de días activos; las ramas creadas durante la ausencia quedan por encima del corte y no se tocan. `interaction_ttl` sin reloj legible sigue fail-closed; `run_ladder` y reaper igual.
**Consequences**: cambiar a `agent`/`system`/`natural` es una línea de `.env` y no requiere tocar código; cada memoria envejece sólo en los días del dueño configurado. Límites: los días activos son conjuntos de medianoches (día entero; `hub_reap_min_age_hours` de 12 h exige 1 día activo); el reloj de memoria `operator` se refresca en el ciclo nocturno y con los registros explícitos (una interacción operator hoy puede tardar hasta el nocturno en verse si no pasó por los caminos instrumentados); los caminos de bajo nivel de `SessionMirror.purge/stub` sin `clock` mantienen el reloj natural para compatibilidad; los timeouts de ejecución no usan esta etiqueta.

## [AD-202] La etiqueta del buffer depende del origen del dato: `BUFFER_CLOCK=agent`

**Date**: 2026-12-20
**Status**: IMPLEMENTADO en `next` (local, sin push); tests dirigidos 89 passed; `ruff` check/format limpios.
**Context**: AD-201 puso toda la memoria bajo `MEMORY_CLOCK=operator` para protegerla de la ausencia. El Operador afina el criterio para los **buffers**: su reloj no depende de que sean "memoria" sino de quién genera los datos. Si los acumula el propio sistema sin intervención del agente/operador → `system`; si los genera la interacción del agente (por su cuenta o con el Operador) → `agent`. Inspección viva: `interaction_memories` (176 puntos: 134 opencode, 35 pi, 7 legacy Gemini) es todo `USER:`/`ASSISTANT:` de sesiones del agente; `memory_queue` (135 filas) son pares prompt/respuesta de opencode/pi. Ninguno es dato autogenerado por el sistema.
**Decision**:
1. `BUFFER_CLOCK` (default `agent`, validación estricta igual que `MEMORY_CLOCK`, override `clock` por plugin) y `buffer_cutoff()` para los buffers de interacción (`interaction_memories` y `memory_queue`); `interaction_ttl` y `queue_purge_rendered` lo consumen.
2. `MEMORY_CLOCK=operator` se conserva para la memoria curada: escalera/reaper/erosión del olvido, Memento, `session_mirror`, semáforos.
3. El reloj `agent` se siembra de `session_mirror` la primera vez que recibe un día (histórico de días con actividad del agente) y sigue registrando turnos/despertares `worked`/`error`.
**Rationale / Evidence**: los datos mueven la etiqueta: con el agente dormido (sin turnos ni despertares) `agent` no avanza y el buffer no caduca; si trabaja en solitario (awakenings) sus turnos envejecen en días de trabajo del agente, no en días de Operador ni de sistema. Tests: `test_activity_clocks.py` ampliado (BUFFER_CLOCK/validación, separación memoria vs buffer, siembra histórica agent); fixtures de TTL/cola actualizados; 89 passed en suites dirigidas; `ruff` limpio.
**Consequences**: el buffer de interacción queda protegido cuando no hay actividad del agente y se purga con normalidad cuando el agente trabaja; cambiar la política es `BUFFER_CLOCK=<natural|operator|agent|system>`. Límites: `session_mirror` y `situation_memories` siguen bajo `MEMORY_CLOCK=operator` por la decisión previa de memoria; si se aplica el mismo criterio de origen, `session_mirror` sería `agent` y los semáforos derivados del metabolismo `system` (pendiente de confirmar).

## [AD-203] Espejo canónico en `agent` y semáforos de situación en `system`

**Date**: 2026-12-20
**Status**: IMPLEMENTADO en `next` (local, sin push); tests dirigidos 96 passed; `ruff` check/format limpios.
**Context**: AD-202 cerró el criterio de origen para los buffers de interacción y dejó explícitos dos pendientes de confirmación del Operador: `session_mirror` (hasta entonces bajo `MEMORY_CLOCK=operator`) y `situation_memories` (idem). El Operador confirma aplicar el criterio de origen a ambos: el espejo guarda turnos generados por la interacción del agente (por su cuenta o con el Operador) → `agent`; los semáforos de situación los deriva automáticamente el metabolismo del sistema sin intervención directa → `system`.
**Decision**:
1. `SESSION_MIRROR_CLOCK` (default `agent`, validación estricta, override `clock` en el plugin `session_mirror_purge`) gobierna retención/purga/stub/budget de `session_mirror`.
2. `SITUATION_CLOCK` (default `system`, validación estricta) gobierna `evict_situation` (`SITUATION_TTL_DAYS`); sin reloj `system` legible devuelve 0 (fail-closed).
3. `MEMORY_CLOCK=operator` queda acotado a la memoria curada: escalera/reaper/erosión del olvido, Memento y engramas.
**Rationale / Evidence**: `tests/test_activity_clocks.py` ampliado (defaults/validación de ambos campos y overrides; evicción real de `situation_memories` con 40 días `system`: borra el semáforo de 35d y conserva el fresco; fail-closed sin reloj) + `test_session_mirror.py`, `test_session_mirror_janitor.py`, `test_sw_m8_situation.py`, `test_situation_tags.py`, `test_config.py`, `test_sound_of_silence.py`, TTLs y janitor: 96 passed; `ruff` check/format limpios.
**Consequences**: cada retención envejece ya en el reloj de quien genera/depende sus datos: buffers y espejo de turnos con días de trabajo del agente; semáforos derivados con días del sistema arriba; memoria curada con días del Operador; artefactos/timeouts no-memoria siguen en natural hasta etiquetarse. Todo cambiable por `.env` sin tocar código.

## [AD-204] Ventana caliente del buffer en su reloj y artefactos operativos por origen; auditoría del retorno

**Date**: 2026-12-20
**Status**: IMPLEMENTADO en `next` (local, sin push); tests dirigidos 208 passed; `ruff` check/format limpios.
**Context**: el Operador pide asegurar que al volver el 27-dic y arrancar el equipo no se purgue nada que dependa de que el Operador o el agente hayan estado ausentes. Auditoría de TTLs restantes: (a) `interaction_ttl` purgaba copias renderizadas del buffer por 72 h de calendario (`time.time()`) incluso en el gate; (b) los artefactos operativos del janitor seguían con TTL de calendario pese al criterio de origen (sistema → `system`, generados por el agente → `agent`). Regla del Operador: datos que acumula/genera el sistema → `system`; los que genera la interacción del agente (solo o con el Operador) → `agent`; memoria curada → `operator`; deadlines/timeouts → `natural`.
**Decision**:
1. **`interaction_ttl`**: también la purga de la ventana caliente (`ttl_hours`) usa `BUFFER_CLOCK` (`cutoff_from_snapshot(clock, ttl_hours/24)`); sin reloj legible, omitida (fail-closed). El resto (aviso/tope duro) ya lo usaba.
2. **`SYSTEM_OPS_CLOCK=system`** (validado estricto): `events_db_purge`, `log_rotation`, `session_liveness` y `queue_hygiene` (edad de COMPLETED/FRUSTRATED vía `completed_before`/`frustrated_before`; el watchdog de PROCESSING y los leases/timeouts siguen en reloj natural).
3. **`AGENT_OPS_CLOCK=agent`** (validado estricto): `awakening_logs`, `scratch_purge`, `harness_scratch_purge`, `state_artifacts_purge`. Override `clock` por plugin en todos.
**Rationale / Evidence**: `tests/test_activity_clocks.py` (+ ausencia de 8 días sin mover cortes para operator/agent/system y regreso que suma un día activo; validación/resolución de `SYSTEM_OPS_CLOCK`/`AGENT_OPS_CLOCK`), `tests/test_interaction_ttl_active_days.py` (+ gate no purga con reloj de buffer insuficiente), `test_janitor.py` fecha natural explícita, fixtures/ops: **208 passed**; `ruff` check/format limpios. Auditoría viva con los relojes del 20-dic congelados a 8 días (27-dic): `operator` 73 días, `agent` 33, `system` 1; cortes 30d/3d/7d/etc. idénticos ahora y en retorno; buffer sin renderizar: 0 a punto de caducar/sobre tope; gate/cola/espejo/situación sin nuevos elegibles; escalera/reaper tampoco (la deuda ya vencida antes de salir —685+183 engramas planificados, 0 ramas— no depende de la ausencia); los artefactos de sistema no llegan a 7/30 días de reloj y quedan; los de agente tampoco se mueven sin trabajo. Al volver, cada reloj suma como máximo el día activo real del dueño que trabaje (un eslabón de su lista, nunca los 8 días de calendario).
**Consequences**: la ausencia no añade edad a memoria, buffers, espejo, semáforos ni artefactos operativos; lo vencido antes de salir sigue su curso normal al reanudar la actividad (no es deuda causada por la ausencia), y los timeouts/deadlines siguen naturales por diseño. Todo es parametrizable en `.env`.

## [AD-205] Swift Qwen4-35B-A3B GSQ-RCO IQ2_S: tabla PLE BF16, `--ple-direct`, router/catálogo y prueba CORO

**Date**: 2026-12-20
**Status**: IMPLEMENTADO (config local del equipo + docs; sin cambios de código de producción para el modelo). Smoke test, switch por router y ciclo CORO verificados; sin push.
**Context**: se descargó el tier `IQ2_S` de `ukisai/Swift-Qwen4-35B-A3B-GSQ-RCO-GGUF` (fine-tune de razonamiento, no abliterado) para valorarlo como motor de sesión agéntica local. El pack pesa 54,3 GB, el doble de lo esperado: el shard 2 (40,96 GB) no es un n-gram opcional sino un único tensor `per_layer_token_embd.weight` `[128 × 160.003.584]` en BF16 (tabla PLE de `qwen4exp`); el Qwen4 normal/abliterado tiene el mismo tensor cuantizado a IQ2_XS (11,52 GB). Mapear 41 GB en una máquina de 29 GB de RAM con el motor actual residente lleva a OOM (se vieron dos kills de `strata-poly` a las 22:11 y 22:12).
**Decision**:
1. **Motor**: config `strata-swift-iq2_s-256k.json` con `--max-context 262144`, `--expert-profile` copiado del pack normal a `packs/qwen4-swift-iq2_s/`, BasinKV `sphere/wht_int4`, `--vram-pool --vram-reserve-mib 256` y **`--ple-direct` obligatorio** (lectura de filas PLE del SSD sin mapear el fichero). Tokenizer reutilizado del pack `qwen4-ud-iq2_xs/tokenizer`. Unit `polystrata-qwen4-swift.service` (puerto 8089, `MemoryHigh=24G`, `MemoryMax=27G`, `disabled` como el resto de modelos; la arranca el router).
2. **Router y plugins**: alta en `~/.config/red-pill/local_router.json` con id/model_name `qwen4-35b-a3b-swift-gsq-rco-iq2_s`, rol `experimental` y ficha con `ple_direct: true`; backup `local_router.json.bak-swift-20261220`. Los plugins de catálogo de OpenCode y Pi lo reciben solos desde `/v1/model-catalog`; se refresca la caché compartida y se añade a `enabledModels` de Pi (backup de settings). No se toca el `default_model`.
3. **Alta en CORO**: la sesión Swift nació sin fila en `session_registry` por un bug del camino hook (ver AD-206); se registró con `sovereign_handshake` y `caller_leg`, y se validó el ciclo CORO `send ask` → despierta Swift → `shell` + `redpill_call` (`coro_api inbox/reply`) → reply en el inbox de la sesión cloud.
**Alternatives**: (a) cargar Swift sin `--ple-direct` — descartado por OOM/swap thrash con la tabla PLE BF16 de 41 GB; (b) recuantizar la tabla PLE a IQ2_XS — release no necesario tras verificar que `--ple-direct` funciona; (c) meter el modelo a mano en cada provider — innecesario con los plugins de catálogo; (d) sustituir el abliterado — se deja como candidato experimental (no abliterado, identidad/tono pendientes).
**Rationale / Evidence**:
- SHA256 verificados (shard 1 `ede972df…`, shard 2 `7acac59c…`); arquitectura `qwen4exp`, 912 tensores, compatible con strata-poly; el log confirma BasinKV 256K y `--ple-direct`.
- Carga: 22,8 s; 4.603/10.496 expertos en VRAM (4,1 GiB), 7.120 fuera en 6,9 GiB pinned; 69,8 MiB/token desde host (5,49 ms); cgroup pico 21,5 GB.
- Turnos: 92 tokens a 108,3 t/s; `tool_call` `ping` correcto a 109,9 t/s; logs de sesión 110-120 t/s; prefill 200 tok 473,8 t/s; **NIAH/256K largos sin medir**.
- Router: `POST /admin/load` a Swift 200 en 26,9 s (para abliterado, arranca Swift); petición de chat por `:8780` 200 en 0,63 s; vuelta al abliterado 200 en 25,4 s; `/v1/model-catalog` y `redpill-local-catalog.js --list` muestran 7 modelos.
- CORO: evento `b254f4d6…` (ask) y reply `bcf8995c…`; Swift usó `shell` (`CORO_SWIFT_OK · 22:54:57`) y `redpill_call`; al principio falló dos nombres de tool y se autocorrigió vía `redpill_search`.
**Consequences**: Swift Qwen4 está disponible en el router y en los plugins como modelo experimental, con la misma receta operativa que Qwen4 (un solo motor a la vez; `--ple-direct` obligatorio). Se documenta la ficha y la trampa PLE en `LOCAL_MODELS_RECIPE.md` (Ficha 4), el flujo de alta en `LOCAL_ROUTER.md`, el catálogo vivo en `LOCAL_CATALOG.md` y el disco en `docs/MODELS/INVENTORY.md`. Pendiente: NIAH/256K, valoración de carácter dentro del arnés, bake-off para distill/annotate y decisión de purga del Qwen4 normal.

## [AD-206] Alta de la sesión nueva en `session_registry` por `/hook/context` con `session_id` exacto

**Date**: 2026-12-20
**Status**: IMPLEMENTADO (local, sin push); tests dirigidos 84 passed + 28 passed/2 skipped en identidad/MCP/plugins; `ruff` check/format limpios en los ficheros de código tocados.
**Context**: una sesión nueva de OpenCode sobre Swift (2026-12-20) respondía y usaba tools, pero no tenía fila en `session_registry` ni alma: `coro_api.board` no la listaba y no podía recibir mensajes por CORO. Diagnóstico: en `hooks/routes.py::handle_context` se llama a `_resolve_session_identity({"caller_leg": None}, persist=True)` con `shared={"originator": req.originator, ..., "hook": True, "ambiguous": False}`; en `mcp_server.py` la rama `shared is not None` descartaba `shared_originator` si `_workspace_souls(channel_workspace) > 1`. `_workspace_souls` cuenta todas las filas no expiradas del worktree (12 en `sharing`, incluidas sesiones históricas), así que una sesión nueva quedaba sin `originator`, no emitía `continuity_id` y no hacía `upsert_session`. El hook seguía inyectando identidad con `req.originator` de fallback, por lo que el fallo era silencioso. El mecanismo `_bridge_birth_row` existía para dar de alta cuerpos nuevos, pero solo se invocaba con un `caller_leg` declarado, que el hook no pasaba.
**Decision**:
1. En `_resolve_session_identity`, cuando `shared["hook"]` es verdadero y hay `shared_originator`, se usa ese originator exacto sin el gate `souls_here <= 1`: el payload del hook trae `session_id`, no la correlación por cwd del proxy. `identity_source` pasa a ser `"hook"` en ese caso (el proxy sigue con `"proxy"` y su regla de ambigüedad intacta).
2. En `handle_context`, el dict `shared_identity` propaga también `workdir`/`project_dir` si el payload los trae (para resolver bien el workspace/misión; no sobreescriben el bridge si faltan).
3. No se toca el camino del proxy (`X-RedPill-Proxy`): con 2+ almas y sin `caller_leg`/diario/actividad sigue devolviendo `originator=None` (fail-closed, sin mensajes cruzados). No se toca `record_interaction(session_id=req.session_id)` ni `pulse.json`: el fix del reloj de sesión (AD-198) es independiente y sus tests siguen verdes.
**Rationale / Evidence**: tests nuevos `test_hook_da_de_alta_sesion_nueva_con_varias_almas_en_workspace` (`/hook/context` con dos filas activas crea alma y fila `active`) y `test_hook_con_session_id_exacto_no_es_ambiguo` (`identity_source == "hook"` con dos almas); se mantienen `test_con_dos_almas_el_proxy_no_basta` y el resto de `test_coro_identidad_ambigua.py`, `test_hook_routes.py`, `test_pulse_time.py`, `test_hook_context_api.py`, `test_mcp_shared.py`, `test_mcp_proxy_identity.py`, `test_identity_policy.py`, plugins OpenCode. El alta manual que desbloqueó la prueba de Swift (sobre `caller_leg`) queda como caso de uso legítimo, pero ya no es necesaria para una sesión hook nueva.
**Consequences**: una sesión nueva de OpenCode/Pi con hook nace con alma y fila en `session_registry` aunque haya otras sesiones activas en el mismo workspace, sin relajar la ambigüedad del proxy ni reintroducir atribuciones cruzadas; el fix del reloj de sesión (AD-198) queda separado y cubierto por sus tests.

## [AD-207] Router local como gobernador único: F2 de RFC-INFER-001

**Date**: 2026-12-31
**Status**: IMPLEMENTADO en rama `feat/infer-f1-inference-client` (worktree `infer-f1-inference-client`, sin push); F2-a..F2-e cerrados con tests; F2-d completado en AD-208 (legacy retirado tras integrar en `next` y bench Dokimé 15/15).
**Context**: el router local (`scripts/local_router.py`) importaba `red_pill.core.kv_freeze`, `red_pill.local_catalog` y `red_pill.core.paths`, no tenía transporte UDS ni CLI propia, y el contrato §4.0.4 D-05/D-08/D-10 (UDS/TCP, placement, sesión/continuidad, `/admin/sessions/drop`) aún no estaba implementado. El dual-bind legacy seguía siendo un segundo gobernador en `:8760`.
**Decision**:
1. **Secesión interna**: `local_router/` es el paquete propio del router con `paths.py`, `kv_freeze.py`, `catalog.py`, `router.py`, `cli.py` y `__main__.py`; cero imports `red_pill.*`; `scripts/local_router.py` se retira y el único entrypoint es `python -m local_router`. `python -m local_router --check` arranca con `red_pill` bloqueado y sin `llama_cpp`/`torch`/`/dev/nvidia*`.
2. **Transporte dual (D-05)**: UDS por defecto (`$XDG_RUNTIME_DIR/red-pill/local_router.sock`, 0600) + TCP loopback opcional, sirviendo la misma app/contrato; `socket: ""` lo desactiva.
3. **CLI propio (D-06)**: `python -m local_router.cli` con salida texto y `--json` para `status`, `models`, `catalog`, `load`, `unload`, `sessions`, `session drop`, `classify`, `lease`; es fachada de la API, nunca un segundo camino de red-pill.
4. **Placement (D-08)**: `placement {device, mode, wait_timeout_s}` validado; `devices` por modelo en config; `require` sin fallback (`503 placement_unavailable`), `prefer` declara `X-Inference-Device` sin cambiar modelo, espera `0` falla inmediata y `>0` agota en `504 load_timeout`; se rechazan campos de dominio (`task`/`profile`/`lane`/`priority`).
5. **Sesión/continuidad (D-10)**: cabeceras `X-Inference-Session`/alias legacy y `X-Inference-Continuity: none|session` (default `none`); solo `session` con id congela/restaura; unload/lease no congelan sesiones `none`; `POST /admin/sessions/drop` limpia checkpoints; `/status.sessions` unifica activas y congeladas.
**Alternatives**: mantener el router en `scripts/` e importar copias de vuelta desde red-pill — rechazado (rompe la auditoría de imports y F3); exponer CLI con lógica propia contra systemd — rechazado (duplicaría la API y abriría un camino no contractual).
**Rationale / Evidence**: `tests/test_local_router_isolation.py` (AST sin `red_pill`, `--check` con import bloqueado, sin motores/nvidia), `tests/test_local_router_f2.py` (placement, continuidad, drop/restore, UDS y TCP con el mismo resultado, CLI texto/`--json` = API), `tests/test_task_models.py` (matriz de paridad de tareas activas + router sin nombres de dominio). Docs actualizadas: `LOCAL_ROUTER.md`, `LOCAL_CATALOG.md`, `ARCHITECTURE.md`, unidad `deploy/local_router/redpill-local-router.service` (`python -m local_router`).
**Consequences**: el router ya es independiente de red-pill en código y contrato; el legacy SIP se retiró en F2-d (AD-208). No se hace push.

## [AD-210] KV-cache roto por contexto efímero inyectado en el system prompt (opencode harness)

**Date**: 2027-01-01
**Status**: IMPLEMENTADO en `next`.
**Context**: aun con `local_router` en `continuity=session` y el runner reutilizando prefijo (verificado a 60k tokens), la sesión opencode contra NemoChonk re-prefill-eaba ~96k tokens (~130 s) en cada turno. Diff de peticiones consecutivas (`PREFIXDIFF`) mostró divergencia en el mensaje `system`: (1) el sobre `<redpill_data id="<nonce>">` de `redpill-harness` usaba un nonce aleatorio nuevo en cada petición; (2) el bloque efímero de telemetría (`Ahora: … · turno anterior: … · OPEN LOOPS …`) cambiaba cada turno. Ambos se añadían al final de `event.system`, antes del historial → invalidaban todo el prefijo KV desde ahí.
**Decision**:
1. Nonce estable por sesión (`sha256("redpill_data:<session-id>")[:8]`) en `seeds/opencode/plugins/redpill-harness.js`, `seeds/pi/extensions/red-pill-context.ts` y `seeds/settings/hooks/redpill_harness.py` (mismo nonce en todos los turnos del hilo, sigue siendo impredecible para contenido de terceros sin el session-id).
2. El contexto efímero de `redpill-harness` (opencode) se añade como mensaje `role=system` **al final de `event.messages`**, no al `system` prompt: el prefijo system+historial queda byte a byte estable y el bloque volátil solo invalida su propia cola. El servidor PolyStrata acepta un mensaje `system` final (verificado).
3. El contexto completo (`BUNKER_CONTEXT`) sigue inyectándose igual; solo cambia su posición y el nonce.
**Alternatives**: dejar el nonce aleatorio y aceptar el miss (130 s/turno) / mover el bloque a un tool o quitar la telemetría (peor UX y más coste).
**Rationale / Evidence**: sesión de prueba `ses_perfdiag001` con el plugin instalado: turnos consecutivos pasan de 20 s a 3–4 s con `cache.read=11766/11817`; `node --check` OK; `34 passed` en `test_local_router_f2.py`, `test_local_router_isolation.py` y `test_claude_harness_hook.py`.
**Consequences**: el KV-cache del runner se reutiliza entre turnos de opencode mientras el system prompt y el historial no cambien; los bloques efímeros al final no invalidan el prefijo. Si opencode cambia su `system`/`tools` el prefijo sí se invalida (fuera de control del harness).

## [AD-209] Continuidad KV automática por prefijo para clientes headerless (opencode /v1)

**Date**: 2027-01-01
**Status**: IMPLEMENTADO en `next`.
**Context**: una sesión de opencode con el modelo NemoChonk por `baseURL http://127.0.0.1:8780/v1` re-prefill-eaba ~107k tokens en cada turno (~150 s a ~700 tok/s) porque el endpoint HTTP ponía `continuity=none` por defecto cuando no llegaban `X-Inference-Session`/`X-Inference-Continuity`; el router no congelaba/restauraba KV y el motor releía el prompt entero. El runner sí reutiliza prefijo (verificado con `cached_tokens` en llamadas directas).
**Decision**:
1. En `POST /v1/chat/completions`, si no viene `X-Inference-Continuity`, el default pasa a `session`; si tampoco hay `X-Inference-Session`, el router deriva `prefix:<hash>` con `conversation_prefix_hash` (prefijo estable hasta el primer mensaje `user`) y lo usa como sesión, por lo que los turnos siguientes comparten clave y KV.
2. `X-Inference-Continuity: none` explícito sigue siendo one-shot sin checkpoints; `session` explícito sin `X-Inference-Session` sigue siendo `400`.
3. `freeze.save_on_turn` queda en `false` en la config viva (backup `.bak-auto-session-20270101`): la continuidad entre turnos la da el KV vivo del runner; el freeze solo se hace en unload/swap/switch para no escribir ~0,5–1 GB por turno en sesiones grandes.
**Alternatives**: exigir cabeceras al cliente (opencode las ignora) / dejar el one-shot por defecto — rechazados: obligaban a re-prefill completo por turno.
**Rationale / Evidence**: tests `test_sin_cabeceras_auto_sesion_por_prefijo` y `test_turnos_misma_conversacion_misma_sesion_prefijo` en `tests/test_local_router_f2.py`; suite F2 18 passed; router reiniciado (active) con `redpill-local-router.service`.
**Consequences**: la continuidad KV deja de ser opt-in para clientes OpenAI estándar; sesiones headerless aparecen en `/status` como `prefix:…` y se congelan/restauran como cualquier otra.

## [AD-208] F2-d: retirada del legacy dual-bind, runner Granite nativo y cierre de F2

**Date**: 2026-12-31
**Status**: IMPLEMENTADO en `next` (merge local de `feat/infer-f1-inference-client`, sin push); router desplegado y bench Dokimé 15/15; legacy apagado y retirado.
**Context**: tras integrar F2-a/b/c/e en `next` y verificar el router nuevo con `scripts/bench_suite.py --provider local-router --model puli-1.5-30b-ptq1g` desde Dokimé (15/15 OK), faltaba cerrar F2-d: apagar el daemon dual-bind (`redpill-llm.service`/`run_dual_bind.py`) y retirar su template. El catálogo vivo servía `granite_4_2_8b` a través de ese daemon, así que retirarlo sin sustituto rompía `refine`/`validate`/`conversation`/`edge`.
**Decision**:
1. `granite_4_2_8b` pasa a un runner tonto propio (`deploy/local_router/redpill-granite.service`): `llama-server` con `--alias granite_4_2_8b` en `127.0.0.1:8760`, gestionado por el router (unidad `redpill-granite.service` en `local_router.json`).
2. Se retira `scripts/setup_background_model.sh` y los centinelas/plugins del legacy (`check_sip.py`, `check_sip_provisioning.py` y sus tests); el auto-heal `sip_provisioning` de `rituals.py`/`mcp_server.py` queda como aviso de retirada. En la máquina se para/deshabilita `redpill-llm.service`, se retiran `run_dual_bind.py`/`start.sh` y el socket `red_pill.sock`; ningún gobernador de inferencia fuera del router.
3. `utils/sip.py` permanece solo como adaptador de entrada legacy que proxy al router; `task_profiles`/prompts siguen en red-pill (D-06).
**Alternatives**: mantener `redpill-llm.service` como runner de Granite — rechazado (era el gobernador legacy, carga `llama_cpp` in-process y no acepta `stream_options` del arnés); borrar Granite sin sustituto — rechazado (rompe tareas activas).
**Rationale / Evidence**: bench Dokimé con el router nuevo `15/15 OK` (Puli); suite completa tras la retirada en el worktree; `--check`/auditoría de imports de `local_router` sin `red_pill.*`; router vivo en `next` con UDS+TCP, `classifiers` Laya activo y `classify` real 200; `redpill-llm.service` inactivo y sin listener `:8760` fuera de un runner.
**Consequences**: un solo gobernador (`local-router`) y `redpill-llm.service`/`run_dual_bind.py` fuera de la máquina; las unidades de modelo son runners tontos en loopback. F2 se cierra; queda F3 (extraer el router a repo propio y borrar código muerto de inferencia/`llama_cpp` en red-pill). Sin push.

