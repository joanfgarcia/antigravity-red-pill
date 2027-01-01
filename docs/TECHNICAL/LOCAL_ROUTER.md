# Router local de modelos (opt-in)

> **Puente opt-in, no vía canónica.** Este router sirve para que OpenCode/Pi
> elijan un modelo local por `model` y el router cargue la unidad que toque. No
> sustituye a llama.cpp ni a la NPU: es otro sabor. La **receta de modelos**
> (parámetros, contextos, KV y medidas) está en
> [LOCAL_MODELS_RECIPE.md](./LOCAL_MODELS_RECIPE.md); aquí solo está la
> mecánica del puente.

## Qué resuelve

Un endpoint OpenAI-compatible estable (`127.0.0.1:8780` por defecto) delante de
unidades que sirven un modelo cada una. El cliente elige por `model`; si no está
cargado, el router para la unidad actual y arranca la pedida. Solo un modelo vive
en la GPU a la vez.

## Topología

```
OpenCode / Pi / red-pill (inference_client)
      │  UDS $XDG_RUNTIME_DIR/red-pill/local_router.sock (default)
      │  o http://127.0.0.1:<router-port>/v1 (TCP opcional)
      ▼
 redpill-local-router  (python -m local_router)
      │  systemctl --user start/stop
      ├── <unidad-modelo-A>  → 127.0.0.1:<puerto-A>
      └── <unidad-modelo-B>  → 127.0.0.1:<puerto-B>
```

- Un modelo/flavor = una unidad + config + puerto.
- El router no arranca nada al inicio: adopta el modelo que ya esté escuchando.
- `GET /v1/models` publica el catálogo; `GET /status` el modelo activo.
- **Gobernador único (RFC-INFER-001 F2)**: el paquete `local_router/` no importa
  `red_pill.*`; posee config/paths, `kv_freeze`, catálogo, placement, sesión y
  CLI. `python -m local_router --check` valida la config sin cargar motores ni
  pesos. El TCP y el UDS exponen el mismo contrato.
- **Legacy retirado (RFC-INFER-001 F2-d)**: `redpill-llm.service`,
  `run_dual_bind.py` y `scripts/setup_background_model.sh` desaparecen; los
  runners (`llama-server`/PolyStrata) son unidades tontas que solo escuchan en
  loopback detrás del router. `utils/sip.py` queda solo como adaptador de
  entrada legacy que proxy al router.

## CLI del router

```bash
python -m local_router.cli status [--json]
python -m local_router.cli models|catalog [--json]
python -m local_router.cli load <model-id> [--lease-id ID]
python -m local_router.cli unload [--force] [--lease-id ID]
python -m local_router.cli sessions [--json]
python -m local_router.cli session drop <session-id>
python -m local_router.cli classify <clf-id> <texto> [--labels a,b] [--timeout-ms N]
python -m local_router.cli lease acquire <owner> | renew <id> | release <id>
```

Es una fachada fina de la misma API (`--url`/`--socket`; por defecto
`REDPILL_ROUTER_SOCKET`/`REDPILL_ROUTER_URL` o el UDS XDG). `--json` imprime el
JSON exacto de la API. red-pill habla la API con `inference_client`, nunca
ejecuta este CLI como subprocess (D-06).

## Cliente red-pill (RFC-INFER-001 R2/R3/R4)

Los módulos de dominio de red-pill **no** abren endpoints de motores: hablan el
contrato del router por el seam `red_pill.core.inference_client` (UDS por
defecto; `REDPILL_ROUTER_URL`/`REDPILL_ROUTER_SOCKET` para override). Red-pill
resuelve `task → model_id` y la conducta (`temperature`, `max_tokens`,
`thinking`, sampling) con `core/task_models.py`, y envía solo el contrato
OpenAI-compatible + `placement`; el campo de dominio `task` nunca viaja al
router. `samantha_on_demand`, Memento (`http_transport`), síntesis del sueño,
`drive_evaluator`, oracle, doctores y el lease/estado de los drivers de job
pasan por este seam; `MLX_LM_URL`/`DUAL_BIND_PROXY_URL` y `core/llm_endpoint.py`
desaparecieron. La guardia `tests/test_runtime_direct_endpoint_guard.py` impide
reintroducir URLs/puertos/sockets directos en `src/red_pill` (salvo allowlist
R3 del adaptador SIP legacy).

Desde R3, `core/providers.py::RouterInferenceProvider` es el provider por
defecto (`ProviderRegistry` key `router`, con alias de compatibilidad `sip`):
`generate`/`chat` resuelven `task → model_id` localmente (task por defecto
`conversation` en generate y `minion_tool` en chat), reenvían
`tools`/`tool_choice`/`response_format` y errores tipados del seam. Ya no
existe el HTTP/UDS crudo al daemon SIP ni `LlamaCppInferenceProvider`/
`local_gguf` en el runtime; `utils/sip.py` queda solo como adaptador de
entrada legacy que proxya al router.

Desde R4 el etiquetado de turnos (`core/realtime_tag.py`) ya no abre el socket
de Laya: llama `InferenceClient.classify` (`POST /v1/classify`) con el
`model_id` de clasificador configurado por red-pill
(`MEMENTO_REALTIME_TAG_MODEL`, default `laya-multilingual`) y conserva
`tag_status=ok|degraded|failed` y timeout explícito. La guardia de endpoints
prohíbe `laya_tag.sock`/`LAYA_TAG_SOCKET` en el runtime de red-pill.

Las métricas locales `task → model_id` (llamadas, errores, latencia total y
última) se agregan en `core/inference_metrics.py` y persisten en
`$XDG_DATA_HOME/red-pill/inference_metrics.json` (override
`REDPILL_INFERENCE_METRICS_FILE`); las escribe cada `task_chat`/`task_generate`
y el `classify` del tag. El router nunca recibe nombres de tarea (D-06).

### Clasificación genérica (`POST /v1/classify`, D-09)

El router expone una capacidad `classify` independiente del modelo que la
implemente. Petición: `{model, input, labels?, schema?, timeout_ms?}` (campos
desconocidos → `400 invalid_request`). Respuesta estable:
`{model, latency_ms, result, labels?, metadata?}`; errores con el envelope
habitual (`unknown_model`, `invalid_request`, `backend_unavailable`,
`504 classify_timeout`).

El adaptador se declara en la config del router (`classifiers`), con su unidad
systemd y socket; el router la arranca si está inactiva y espera a que el
adaptador responda (`ready`) dentro del timeout:

```json
"classifiers": {
  "laya-multilingual": {
    "adapter": "laya",
    "unit": "redpill-laya-tag.service",
    "timeout_ms": 5000
  }
}
```

`adapter: "laya"` usa el sidecar CPU existente (`scripts/laya_tag_server.py`,
UDS `LAYA_TAG_SOCK` o `$XDG_RUNTIME_DIR/red-pill/laya_tag.sock`, nunca conocido
por red-pill) y traduce su respuesta a `result.emotion/theme/confidence/
low_confidence` + `labels` + `metadata`. Sustituir el adaptador por otro que
cumpla el mismo contrato no cambia a red-pill. `GET /status` publica
`classifiers` con estado de unidad, peticiones, errores y última latencia; el
registro por `model_id` cubre la atribución del lado router (F1 #5).

## Ficheros

| Pieza | Ruta |
|---|---|
| Router | `local_router/router.py` (`python -m local_router`) |
| Config/paths propios | `local_router/paths.py` |
| Adaptador KV | `local_router/kv_freeze.py` (copia propia del router) |
| Catálogo estándar | `local_router/catalog.py` |
| CLI | `local_router/cli.py` (`python -m local_router.cli`) |
| Tests | `tests/test_local_router.py`, `tests/test_local_router_lease.py`, `tests/test_local_router_gpu_drivers.py`, `tests/test_local_router_freeze.py`, `tests/test_local_router_freeze_f2.py`, `tests/test_local_router_classify.py`, `tests/test_local_router_f2.py`, `tests/test_local_router_isolation.py` |
| Config local | `~/.config/red-pill/local_router.json` (**no se versiona**) |
| Unidad de ejemplo | `deploy/local_router/redpill-local-router.service` |
| Runner Granite (F2-d) | `deploy/local_router/redpill-granite.service` (llama-server detrás del router) |

La config real es del equipo: unidades, puertos, modelos instalados y flavors
probados. En el repo solo vive el código y la unidad de ejemplo.

## Configuración (forma, no valores)

```json
{
  "listen": {"host": "127.0.0.1", "port": 8780},
  "socket": "$XDG_RUNTIME_DIR/red-pill/local_router.sock",
  "default_model": "<model-id>",
  "idle_timeout_s": 30,
  "load_timeout_s": 240,
  "lease_ttl_s": 60,
  "freeze": {
    "enabled": true,
    "dir": "~/.local/share/red-pill/kv-freeze",
    "min_free_disk_mib": 4096,
    "max_disk_mib": 20480,
    "ttl_hours": 24,
    "encryption": true,
    "multi_session": true,
    "save_on_turn": false,
    "queue_timeout_s": 5
  },
  "models": {
    "<model-id>": {
      "unit": "<unidad>.service",
      "port": 9000,
      "context": 131072,
      "model_name": "<nombre-que-publica-el-servidor>",
      "display_name": "<nombre legible>",
      "card": {"capabilities": {"tools": true}, "flavor": {"kv": "dense"}},
      "inject": {"reasoning_budget_tokens": 1536},
      "devices": ["gpu", "cpu"],
      "engine": "strata-poly"
    }
  }
}
```

- `socket` (opcional; default `$XDG_RUNTIME_DIR/red-pill/local_router.sock`) es
  el UDS del router; `""` o `false` lo desactiva. `listen` TCP es opcional pero
  ambos exponen el mismo contrato.
- `devices` (opcional; default `["gpu"]`) declara dónde puede correr ese mismo
  modelo para `placement` (`gpu|cpu`). El router nunca cambia de modelo por
  placement: `require` falla con `503 placement_unavailable` si el device no
  está; `prefer` puede usar otro device del mismo modelo y lo declara en
  `X-Inference-Device`. `wait_timeout_s=0` falla inmediato; `>0` agota en
  `504 load_timeout`.

- `model_name` es el id que devuelve el backend en `/v1/models`. Los **flavors**
  y las variantes de un mismo modelo comparten `model_name`; el `id` del flavor
  o de la variante es lo que elige el cliente.
- `card` es la ficha que se publica en `/v1/models`; el router no la interpreta.
- `inject` (opcional) son campos que el router añade al body **si el cliente no
  los trae**; lo que manda el cliente siempre gana. Ver *Variantes por petición*.
- `freeze` (opcional) activa la hibernación de KV del RFC-S04 F1/F2: `dir` debe
  coincidir con el `--slot-save-path` de la unidad del modelo (por defecto
  `~/.local/share/red-pill/kv-freeze`); `min_free_disk_mib` exige margen libre
  antes de SAVE (default 4096); `max_disk_mib` es el techo global de blobs
  (default 20480 = 20 GiB; `0` desactiva el techo); `ttl_hours` caduca
  checkpoints sin uso (default 24); `encryption` (default `true`) exige AES-256-GCM
  en reposo; `key_file` opcional fuerza la clave maestra (si no, se deriva del
  `vault.seed` del Búnker con HKDF o se crea una clave efímera 0600 en
  `~/.config/red-pill/kv_freeze.key`); `multi_session` (default `true`) guarda
  checkpoints por sesión al cambiar de conversación/modelo y restaura bajo
  demanda; `save_on_turn` (default `false`, opt-in) hace checkpoint al terminar
  cada turno; `queue_timeout_s` (default `0`) da una cola acotada con prioridad
  a las peticiones de chat mientras hay lease. `engine` (default `strata-poly`)
  elige el adaptador; un motor no soportado degrada a replay con aviso.

## Endpoints

- `GET /healthz` — `{"ok": true}`.
- `GET /v1/models` — catálogo OpenAI con `context_length`, `status`, `active` y `card`.
- `GET /v1/model-catalog` — **catálogo estándar** (`redpill.local-catalog/v1`):
  contexto efectivo, salida máxima, capabilities, efforts/thinking_levels,
  coste, ficha técnica y estado en vivo. Es la base común que consumen los
  plugins de OpenCode y Pi; esquema y mapeos en
  [LOCAL_CATALOG.md](./LOCAL_CATALOG.md).
- `GET /status` — modelo activo, `loading`, peticiones en vuelo, `last_switch_ms`,
  `lease` (o `null`, con `priority`), `swap` (`phase`/`restore_model`/`swap_id`/
  `last_freeze`/`last_restore`), `last_recovery`, `paused_sessions`
  (checkpoints en disco con `session_id`, `priority`, `encrypted`, `generation`,
  `last_used_at`, `expires_at`, `active`…), `freeze` (`enabled`/`dir`/
  `min_free_disk_mib`/`max_disk_mib`/`ttl_hours`/`encryption`/`key_source`/
  `multi_session`/`save_on_turn`/`paused_bytes`/`last_gc`) y `scheduler`
  (`queue_timeout_s`, `queue`, `last_admission`).
- `POST /v1/chat/completions` — proxy OpenAI; `stream=true` pasa el SSE tal cual.
  Con lease activo responde `409 lease_held` (`Retry-After`), nunca corta la
  generación del job. Acepta `placement` opcional y cabeceras
  `X-Inference-Session` (alias legacy `X-RedPill-Session-Id`) y
  `X-Inference-Continuity: none|session` (default `session`; si el cliente no
  manda cabeceras como opencode con `baseURL=/v1`, el router deriva
  `prefix:<hash>` del prefijo estable hasta el primer `user`, de modo que cada
  conversación conserva su KV entre turnos; `continuity=session` explícito sin
  `X-Inference-Session` sigue siendo `400`; `none` explícito es one-shot y
  nunca escribe checkpoints). Responde con `X-Inference-Model`,
  `X-Inference-Device` y `X-Inference-Continuity`; rechaza campos de dominio
  `task`/`profile`/`lane`/`priority` con `400 invalid_request`.
- `POST /admin/lease` — pide el lease exclusivo de GPU:
  `{"owner": "<texto>", "purpose"?: "...", "ttl_s"?: 60}`. Devuelve `lease_id`,
  `fence`, `expires_at`, `previous_model`; si ya hay un lease activo →
  `409 lease_held`.
- `POST /admin/lease/renew` — `{"lease_id": "<id>"}` renueva `expires_at`.
- `POST /admin/lease/release` — `{"lease_id": "<id>"}` libera (idempotente) y,
  si el lease descargó un modelo, lo **restaura** antes de cero; si la
  restauración falla devuelve `502 restore_failed` y conserva lease/journal
  para el watchdog.
- `POST /admin/load` — arranca un modelo del catálogo sin generar:
  `{"model": "<id>", "lease_id"?: "<id>"}`. Para el resto, levanta la unidad y
  espera a que responda (240 s); devuelve `model`, `port`, `context` y
  `switch_ms`. Con lease activo exige el `lease_id` vigente. Sin este endpoint,
  la única forma de calentar un modelo era pedirle una generación.
- `POST /admin/unload` — descarga las unidades del catálogo (se van VRAM y RAM
  del cgroup) y devuelve `unloaded`, `before`/`after` (VRAM MiB y RAM MB). Con
  lease activo exige `{"lease_id": "..."}` (ni `force` lo salta) y apunta el
  modelo previo en el journal `local_router_lease.json` junto a la config.
  Body opcional `{"force": true}`: sin `force`, `409 model_busy` si hay una
  generación en vuelo. El router sigue escuchando; el siguiente request recarga.
- `POST /admin/freeze` — congela la conversación activa del modelo residente
  (`{"lease_id"?: "<id>"}` si hay lease). Devuelve `{ok, freeze}` con resumen
  (`status`, `session_id`, `tokens`, `bytes`, `sha256`, `save_ms`, `warning`,
  `discarded_sessions`); `409 lease_held` sin el lease vigente y `503
  session_refused` si falta margen de disco.
- `POST /admin/restore` — restaura la KV congelada pendiente de un modelo
  (`{"model": "<id>", "lease_id"?: "<id>", "session_id"?: "<texto>"}`),
  verificando manifiesto+blob; con `session_id` elige el checkpoint más reciente
  de esa sesión. Si no hay KV pendiente/sesión → `404 session_not_found`. Un
  fallo de verificación/motor se devuelve como `{ok: false, restore: {status:
  "fallback_replay"}}` con el modelo igualmente cargado.
- `POST /admin/freeze/gc` — ejecuta limpieza de temporales/TTL/LRU/presupuesto
  y devuelve `{ok, gc, paused_sessions, freeze}`.
- `POST /admin/sessions/drop` — `{"session_id": "<namespaced>"}` borra los
  checkpoints y referencias en memoria de esa sesión y devuelve
  `{ok, session_id, dropped, removed}`. `GET /status` publica `sessions`
  (id/modelo/continuidad/bytes/`last_seen`/estado) además de `paused_sessions`.

## Cómo se usa

En OpenCode, el provider apunta a `http://127.0.0.1:8780/v1` y los modelos son
los ids del catálogo:

```bash
opencode run -m <provider>/<model-id> "…"
red-pill local-model list          # ids, contexto y estado
red-pill local-model status        # activo, unidades, VRAM/RAM
red-pill local-model unload        # liberar la GPU
```

`red-pill local-model` (en el paquete) es el cliente del router; no hay un
segundo script que hable con systemd salvo el *fallback* de `unload` cuando el
router está caído.

### Todos los providers locales apuntan al router

Los providers de OpenCode (`~/.config/opencode/opencode.jsonc`) y de Pi
(`~/.pi/agent/models.json`) son configuración del Operador: el repo no los
siembra ni los pisa. Pero si ofrecen un modelo del catálogo, su URL base debe
ser **siempre** la del router (`http://127.0.0.1:8780/v1`), nunca el puerto de la
unidad del modelo (`8080`, `8083`…). Esas unidades están `disabled` y solo las
levanta el router: un provider directo recibe `ECONNREFUSED` cuando el modelo
está descargado (caso real: Pi `polystrata` → `8080` en `models.json`).

```bash
red-pill local-model check   # exit 1 si algún provider local apunta a un puerto de modelo
red-pill doctor              # el mismo chequeo como rojo accionable post-install/update
```

El chequeo lee `~/.config/red-pill/local_router.json` (puerto del router y
puertos/ids del catálogo) y marca dos derivas: un provider que anuncia un id del
catálogo con URL que no es la del router, o una URL base al puerto de una unidad
del catálogo. Los providers de nube y otros servicios locales ajenos se ignoran.

### Plugins de catálogo (OpenCode y Pi)

Los modelos locales ya **no** se escriben a mano en la config de cada IDE: el
router publica `GET /v1/model-catalog` y cada arnés tiene un adaptador delgado
que lo consume y registra el provider `local-router`.

| Arnés | Adaptador sembrado | Config del Operador |
|---|---|---|
| OpenCode | `seeds/opencode/plugins/redpill-local-catalog.js` → `~/.config/opencode/plugins/` | solo el provider shell `local-router` (`name`/`package`/`settings.baseURL`) en `opencode.jsonc`, sin `models` |
| Pi | `seeds/pi/extensions/redpill-local-catalog.ts` → `~/.pi/agent/extensions/` (lo siembra `inject_cli.py`) | `~/.pi/agent/models.json` sin providers locales manuales |

Ambos usan la caché compartida `~/.cache/red-pill/local-catalog.json` y degradan
a ella si el router no responde al arrancar. Esquema estándar, tablas de mapeo
y overrides en [LOCAL_CATALOG.md](./LOCAL_CATALOG.md).

## Política de cambio

1. Si el modelo pedido es el activo, proxy directo.
2. Si no, lock global y espera a que el actual esté **idle**
   (`active_requests == 0`) hasta `idle_timeout_s` (30 s).
3. Si sigue ocupado, `409 model_busy` con `Retry-After`. **Nunca se corta una
   generación en curso.**
4. Si está idle: se paran **todas** las demás unidades del catálogo (no solo la
   activa, salvo las que comparten unidad con la destino), se arranca el modelo
   y se sondea `/v1/models` hasta `load_timeout_s` (240 s). Cambiar entre
   variantes de la misma unidad no para nada: solo cambia el body.
5. `502 backend_unavailable` si no arranca; `504 load_timeout` si no queda
   listo; `400 unknown_model` si el id no está en el catálogo.

### El límite duro

Cambiar de modelo/flavor **mata la KV y el prompt cache** del anterior. Al volver
a una conversación se repaga su prefill. Sin hibernación no hay cambio en
caliente: el router solo cambia en idle y el retorno cuesta.

### Lease de GPU y swap por job (RFC-S04 F0)

Para que un job de imagen (Qwen Image 2.1) entre cuando Qwen4 ocupa la GPU, el
router es el **árbitro único**:

- Un job declara en su receta `preflight: {gpu_lease: true, vram_admission: true,
  vram_unload: true, min_free_vram_mb: 6000}`. Al primer preflight adquiere el
  lease (`owner=job:<source>:<job_id>`), lo renueva cada step y durante steps
  largos; en `teardown` (fin, pausa, kill, deferral o fallo) lo libera.
- **Admisión por medida**: si la VRAM libre cubre el objetivo
  (`max(min_free_vram_mb, perfil.vram_footprint.peak_mb + margen)` y, si hay
  `ram_footprint.peak_mb`, la RAM disponible también), **no se descarga nada**;
  el job corre con el modelo residente. Si no cabe, `POST /admin/unload` con el
  `lease_id` descarga las unidades (nunca el proxy 8760), verifica que la VRAM
  liberada alcanza y genera el hijo con `RP_GPU_LEASE_ID` (no se le deja tocar
  la VRAM por su cuenta).
- Al liberar el lease el router recarga el `previous_model`; `local_router_lease.json`
  es el journal atómico que permite al watchdog (lease caducado) y al arranque
  del router completar la restauración si el job o el router murieron.
- Recetas legadas sin `gpu_lease` usan `preflight.vram_unload`, que desde
  RFC-INFER-001 R2 dispara `POST /admin/unload` en el router (mismo lease/admin
  que el resto; sin URL directa al dual-bind).
- `media-gen`/`gen_cli` en CLI interactivo también usa el router
  (lease → unload → release); en modo job (`RP_GPU_LEASE_ID`) no toca la VRAM.
- F0 no congela KV: es un **swap en frío** (se repaga el prefill al volver).
  Con F1 (`freeze.enabled`) el mismo swap congela/restaura la conversación
  activa; con F2 (`multi_session`, `encryption`) cada conversación (principal y
  subagentes) tiene su checkpoint cifrado en disco y se rehidrata bajo demanda.
  El PoC F1 (2026-12-17) midió `SAVE`/`RESTORE` de PolyStrata en Qwen4 200K:
  archivo 4,4 GiB, SAVE 1,9 s, RESTORE 9,6 s, load 20,8 s, continuación exacta
  (≈30 s frente a 310 s de re-prefill). A 262K se extrapolan ~5,6 GiB por
  sesión: el presupuesto de 20 GiB retiene ~3 sesiones largas.

### Freeze nativo de KV (RFC-S04 F1/F2)

Con `freeze.enabled` y la unidad arrancada con `--slot-save-path <freeze.dir>`
(PolyStrata `strata-poly` con `disk_sessions`):

- **Antes de cada `unload`** el router guarda la conversación activa de
  PolyStrata (`POST /slots/0?action=save`) y escribe un manifiesto
  `redpill.kv-freeze/v1` (`session_id`, `model_id`, `flavor`, `kv`, `n_ctx`,
  `engine`/`engine_version`, `model_path`, `mtp`, `tokens`, `bytes`, `sha256`,
  `owner`, timestamps). El blob y el manifiesto viven en `freeze.dir` con
  permisos `0600` (dir `0700`).
- **Clave de sesión**: los plugins de OpenCode (`session.hook("model.request")`)
  y Pi (`before_provider_headers`) añaden la cabecera `X-RedPill-Session-Id`
  (`opencode:<sessionID>` / `pi:<sessionID>`). Si no llega, el router usa
  `prefix:<sha256 del prefijo system+primer user>`. La clave es
  `(session_id, model_id, flavor)` y los nombres de fichero son su hash.
- **Restore** tras `release`, watchdog, recuperación del journal, `/admin/restore`
  o la primera petición tras un unload sin lease: relee `/props` del motor,
  compara identidad/config KV/versión/modelo, tamaño y sha256; si todo cuadra
  restaura (`POST /slots/0?action=restore`) y borra blob+manifiesto. Si no,
  **fail-closed**: descarta el blob y cae a replay en frío (`fallback_replay`)
  con aviso en `/status` y log, sin dejar el modelo caído.
- **Guardas**: motor sin `--slot-save-path`/sin `disk_sessions` (501) o sin
  `/props` → fallback replay y el job sigue; falta de margen de disco (507 o
  < `min_free_disk_mib`) o sesión que no cabe en `max_disk_mib` →
  `503 session_refused` y no se descarga nada. Cualquier fallo de verificación,
  descifrado o del motor descarta blob+manifiesto y cae a `fallback_replay` con
  aviso en `/status` y log.
- **E2E F1 (2026-12-17)**: conversación con `opencode:ses_…` (68 tok) →
  job de imagen con lease → `freeze frozen` (71 tok, 200 MiB, save 238 ms) →
  unload/job/load (25,1 s) → `restore restored` (71 tok, 70,6 ms) → continuación
  `cached_tokens=71`, respuesta correcta en 0,84 s; `lease: null`,
  `paused_sessions: []`, `last_recovery.ok=true`.

### Supervisor multisesión y cifrado (RFC-S04 F2)

Con `freeze.multi_session` y `freeze.enabled` el router va más allá de la sesión
activa:

- **Checkpoints por sesión (D-18/D-19)**: `POST /slots/0?action=save` solo guarda
  la conversación activa; por eso el router guarda un checkpoint de la sesión
  anterior al cambiar de conversación o modelo (`reason=session_switch`/
  `model_switch`) si está *dirty*, y otro antes de cada `unload` (sesión activa).
  Con `save_on_turn: true` además guarda al terminar cada turno (non-stream y
  stream); por defecto está off porque el archivo ronda ~200 MiB por turno.
  `--conversation-spill-persist` del motor es un tier auxiliar opcional, no
  requerido.
- **Rehidratación bajo demanda**: la generación del modelo sube al parar/arrancar
  una unidad; al volver una sesión cuyo manifiesto es de una generación anterior
  (tras unload/load, cambio de modelo o reinicio del router), el router
  verifica/descifra su blob y lo restaura en slot 0 antes de la petición. Mientras
  el modelo sigue residente, la alternancia entre sesiones usa la cache RAM del
  motor (no se restaura de disco si la generación no cambió).
- **Cifrado en reposo (D-10/G9)**: AES-256-GCM por chunks de 4 MiB con cabecera
  `RPKFC\x01` + nonce (AAD = nombre del blob + índice de chunk), clave de 32 B
  vía HKDF-SHA256 del `vault.seed` del Búnker (o `key_file` o clave efímera
  `~/.config/red-pill/kv_freeze.key` 0600). El manifiesto declara
  `encryption {alg, chunk_mib, key_source}` más `plaintext_bytes`, `generation`,
  `priority`, `updated_at`/`last_used_at`. Al restaurar se descifra a un temporal
  `rp-restore-<hex>.bin` que se borra siempre; si falta clave o falla el tag /
  sha256 → fail-closed y replay. Logs solo con sesión/métricas, nunca contenido.
- **TTL/LRU y presupuesto (D-11/G6)**: `min_free_disk_mib` (margen antes de SAVE),
  `max_disk_mib` (techo global), `ttl_hours` (caducidad desde `last_used_at`) y
  evicción LRU respetando prioridad (`batch` se evicta antes que `foreground`
  antes que `interactive`), protegiendo el blob que se acaba de escribir. Limpia
  huérfanos, manifiestos inválidos y temporales en arranque/watchdog/cada
  checkpoint y en `POST /admin/freeze/gc`. Un blob individual mayor que el techo →
  `503 session_refused` sin tocar modelo/lease.
- **Cola con prioridades (D-12/G7)**: `freeze.queue_timeout_s > 0` hace que las
  peticiones de chat esperen en una cola acotada mientras hay lease; clases
  `interactive` (default chat) > `foreground` (default lease) > `batch`, con
  orden estable por llegada dentro de la clase y cabecera `X-RedPill-Priority`.
  Al liberarse el lease se admite primero la de mayor prioridad; si vence el
  timeout → `409 lease_held` con `Retry-After: 5` y `X-RedPill-State: paused`
  (el cliente reintenta). `/status.scheduler` publica cola y última admisión.
- **Restart (D-14)**: `recover_frozen_manifests` carga todos los manifiestos
  válidos (no solo uno por modelo), aplica GC, sube la generación y deja la
  sesión más reciente del modelo como pendiente y el resto para restore bajo
  demanda; `/admin/restore` acepta `session_id`.
- **Límites**: un `SAVE`/`RESTORE` en caliente no se hace si hay otra petición en
  vuelo en la misma unidad (se evita tocar slot 0 mid-stream); `save_on_turn`
  puede escribir ~200 MiB por turno (off por defecto); solo adaptador
  PolyStrata (`strata-poly` con `--slot-save-path`); con 20 GiB caben ~3 sesiones
  de 262K (medido 5,66 GiB cifrado por sesión a 261K). El motor `llama.cpp`
  degrada a replay con aviso.
- **E2E F2 (2026-12-17)**: dos sesiones (`opencode:ses_f2_principal_…` 70 tok y
  `opencode:ses_f2_subagente_…` 62 tok) → job `3f3c859e` de Qwen Image 2.1 con
  lease (PNG 1,2 MB) → freeze cifrado de la subagente y checkpoint cifrado de la
  principal en disco (200 MiB cada uno, `0600`, cabecera `RPKFC\x01`, sin KV en
  claro) → `release` restaura la subagente (`encrypted`, 64 tok, 114,7 ms) →
  subagente turno 2 `cached_tokens=64` y `SUBAGENTE-F2-4820` correcto en 0,71 s →
  al volver la principal se re-checkpointea la subagente y se restaura la
  principal (`reason=request`, 72 tok, 116 ms) → turno 2 `cached_tokens=72` y
  `PRINCIPAL-F2-7319` correcto en 1,2 s; `lease: null`, dir `0700`, blobs `0600`,
  sin temporales, `key_source=vault`. Evidencia en
  `Aleth_Core/planner/research/strata_polystrata/f2_e2e_20261217/`.
- **Medición post-F2 en contexto grande (2026-12-17, job `fa5b43dd`, router F2
  con cifrado; `--slot-save-path` ya en las 6 unidades PolyStrata)**: caso
  `quest/int8` 128K (prompt 129.970 tok): turno 1 187,0 s → unload+freeze
  18,3 s (`save_ms` 5.805,5; blob cifrado 2,91 GiB, `0600`, cabecera `RPKFC\x01`)
  → turno 2 con recarga+restore 40,5 s (`restore_ms` 4.636,6),
  `cached_tokens=129.972`, `QUESO-128K-7319`
  correcto; caso Qwen4 256K `wht_int4` (prompt 261.010 tok): turno 1 521,5 s →
  unload+freeze 17,2 s (blob cifrado 5,66 GiB, `plaintext_bytes` 6.079.696.584)
  → turno 2 con recarga+restore 46,1 s (`restore_ms` 7.083,9, `restore_s` 20,2),
  `cached_tokens=261.012`, `PLATINO-262K-4820` correcto. El swap cuesta ~59 s
  (128K) / ~63 s (262K) frente a 187 s / 521 s de re-prefill; el presupuesto de
  20 GiB confirma ~3 sesiones de 262K. Evidencia en
  `Aleth_Core/planner/research/strata_polystrata/followup_20261217/`.
- **E2E directo de los flavors 32K dense y abliterados (2026-12-17, job
  `c97800a9`, router F2 con cifrado)**: los cuatro flavors restantes con
  `--slot-save-path` pasaron turno 1 → unload+freeze cifrado (`0600`, magic
  `RPKFC\x01`, `aes-256-gcm`/`vault`) → turno 2 con restore bajo demanda,
  `cached_tokens` igual a los tokens congelados y needle exacto:
  `32k-dense` (29.985 tok encodados, blob 1,04 GB, restore 678,7 ms,
  `cached_tokens=30.010`, `DENSE-32K-4137`); `abliterated-32k-dense` (29.986 tok,
  1,04 GB, restore 2.149,4 ms, `cached_tokens=30.011`, `ABLIT-32K-5820`);
  `abliterated` 256K `wht_int4` (129.947 tok, 3,13 GB, restore 3.784,9 ms,
  `cached_tokens=129.972`, `ABLIT-130K-7402`); `abliterated-128k` `quest/int8`
  (119.987 tok, 2,90 GB, restore 3.400,9 ms, `cached_tokens=120.012`,
  `ABLIT-128K-9615`). Blobs limpiados por caso, dir `0700` vacío, router sano
  (`active=qwen4-35b-a3b-ud-iq2_xs`, `lease:null`, `paused_sessions:[]`).
  Evidencia en `Aleth_Core/planner/research/strata_polystrata/e2e_flavors_20261217/`.

### Clientes externos

El router solo ve el tráfico que pasa por él. Un puente del bench, un cliente
directo al puerto del modelo o un proceso que arranque la unidad por su cuenta
**no** cuentan en `active_requests`; un switch los corta. Regla: no conmutar con
un consumidor externo en uso. Futuro: lease por consumidor.

## Variantes vs flavors

| Cuándo se fija | Parámetros | Cómo se selecciona |
|---|---|---|
| Por petición | effort, temperatura, `max_tokens`, tools | **Variante** (`model#low`, `#off`…) |
| Al arrancar | contexto, KV denso/BasinKV, cuantización del KV, índice, resident, `vram-pool` | **Flavor**: entrada de modelo + unidad + config + puerto |

El contexto y el KV no se cambian por request. Cada combinación **medida** es una
entrada de flavor; no se publican combinaciones teóricas. La convención y las
fichas medidas están en [LOCAL_MODELS_RECIPE.md](./LOCAL_MODELS_RECIPE.md).

## Variantes por petición (`inject`)

Un parámetro de petición (p. ej. `reasoning_budget_tokens`) se puede exponer como
**varias entradas del catálogo que comparten unidad y puerto**. No son flavors:
no arrancan nada, no gastan VRAM y no pagan switch; solo cambian el body.

```json
"models": {
  "gemma": {
    "unit": "polystrata-gemma.service", "port": 8082, "context": 131072,
    "model_name": "gemma-4-26b-a4b-qat-ud-q4_k_xl",
    "inject": {"reasoning_budget_tokens": 1536}
  },
  "gemma-low": {
    "unit": "polystrata-gemma.service", "port": 8082, "context": 131072,
    "model_name": "gemma-4-26b-a4b-qat-ud-q4_k_xl",
    "inject": {"reasoning_budget_tokens": 512}
  }
}
```

- El puerto repetido solo se rechaza si cambia la unidad.
- El id de la variante se traduce a `model_name` antes de proxear.
- `active_requests` se cuenta por **unidad**: una generación viva en cualquier
  variante bloquea el cambio de modelo.
- Se usa cuando el cliente no puede inyectar el campo (OpenCode ignora
  `variants.settings` con claves que no conoce). Si el cliente puede mandarlo,
  no hace falta la entrada extra.

## Añadir un modelo

1. Crea la unidad systemd y su config de motor (puerto propio). La unidad nace
   `disabled`, igual que las demás: solo la arranca el router bajo demanda. Para
   un modelo con tabla PLE BF16 (caso Swift Qwen4, ver Ficha 4 de
   [LOCAL_MODELS_RECIPE.md](./LOCAL_MODELS_RECIPE.md)) añade `--ple-direct` y
   recuerda que **solo puede haber un motor cargado a la vez**; no lo pruebes con
   la unidad del modelo actual viva.
2. Añade la entrada en `~/.config/red-pill/local_router.json` (`unit`, `port`,
   `context`, `model_name`, `display_name`, `card`). Haz backup antes
   (`local_router.json.bak-<fecha>`).
3. Con los plugins de catálogo (`redpill-local-catalog` en OpenCode y Pi) **no**
   se escribe el modelo a mano en el provider: el router lo publica en
   `/v1/model-catalog` y los plugins lo inyectan al arrancar. Si Pi usa
   `enabledModels` como allowlist, añade ahí `local-router/<model-id>`. Refresca
   la caché compartida con:
   ```bash
   node ~/.config/opencode/plugins/redpill-local-catalog.js --refresh
   node ~/.config/opencode/plugins/redpill-local-catalog.js --list
   ```
   Las instancias de IDE ya abiertas pueden necesitar recargar/reabrir para
   recoger el catálogo nuevo (se inyecta en el arranque).
4. `systemctl --user restart redpill-local-router.service` (el router adopta la
   unidad que ya estuviera escuchando).
5. Verifica en vivo:
   - `curl /v1/models` y `curl /v1/model-catalog` muestran el modelo como
     `available`;
   - `POST /admin/load {"model":"<id>"}` lo arranca y `POST /admin/load` de
     vuelta restaura el anterior (medido en Swift: 26,9 s y 25,4 s);
   - una petición de chat por el router (`127.0.0.1:8780/v1`) devuelve 200;
   - `red-pill local-model check` confirma que los providers apuntan al router.

Caso medido (2026-12-29): el catálogo local queda con dos modelos servidos bajo
demanda — `qwen4-35b-a3b-swift-gsq-rco-iq3_xxs-abliterated` (unidad
`polystrata-qwen4-swift.service`, puerto 8089, 256K; sustituye al Swift IQ3_XXS
oficial y purga los sabores UD-IQ2_XS) y `neutrino-2` (unidad
`redpill-neutrino2.service`, puerto 8010, 65K, runtime Fermion). Ambos
aparecen en el catálogo estándar tras refrescar la caché
(`node ~/.config/opencode/plugins/redpill-local-catalog.js --refresh`); el
`model_name` del backend y el id del router coinciden en los dos. El alta de
Neutrino-2 no toca plugins: basta unidad + entrada en `local_router.json` +
`systemctl --user restart redpill-local-router.service`.

## Puente UDS para el bench Dokimé (2026-12-29)

El sandbox Dokimé (`dokime-net`, `--internal`) no tiene ruta al loopback del
host y el router sigue escuchando sólo en `127.0.0.1:8780` (sin auth ni
exposición LAN). Para que `pi` dentro de Dokimé use los modelos del router se
montó un **puente UDS**, con el mismo patrón que `polystrata-bench-proxy.service`:

```
pi (Dokimé)
   │  http://local-router:8080/v1
   ▼
dokime-router-bridge (sidecar en dokime-net, alias local-router)
   │  tcp:0.0.0.0:8080 -> unix:/run/router.sock
   ▼
redpill-router-uds.service (host: ~/.local/share/dokime/run/router.sock)
   │  unix -> tcp:127.0.0.1:8780
   ▼
redpill-local-router (127.0.0.1:8780) → unidad del modelo bajo demanda
```

| Pieza | Dónde | Notas |
|---|---|---|
| `redpill-router-uds.service` | unidad systemd de usuario (host) | `poly_bridge.py --listen unix:~/.local/share/dokime/run/router.sock --connect tcp:127.0.0.1:8780`; socket 0600 en dir 0700 |
| `dokime-router-bridge.service` | unidad systemd de usuario (host) | `podman run --rm --user 0 --network dokime-net --network-alias local-router` (`localhost/dokime:latest`, `/opt/py/bin/python`), monta `run/` y `poly_bridge.py`; `tcp:0.0.0.0:8080 -> unix:/run/router.sock`. Sólo red interna, sin LAN ni egress |
| `scripts/dokime.py` | repo | inyecta en la caja `REDPILL_LOCAL_CATALOG_URL=http://local-router:8080/v1/model-catalog` y `REDPILL_LOCAL_PROVIDER_BASE_URL=http://local-router:8080/v1` para que `redpill-local-catalog.ts` registre/refresque el provider desde el catálogo vivo; `_write_models_json` mantiene el provider `local` (`http://llama:8080/v1`) y un fallback de `local-router` leído del host al arrancar |
| `scripts/bench_suite.py` | repo | nuevo `--provider local-router` para las 15 tareas con un modelo del router |

Uso sobre un modelo del router (sin unidad de modelo arrancada a mano: el router
la levanta bajo demanda y la para al idle):

```bash
python scripts/bench_suite.py --provider local-router --model puli-1.5-30b-ptq1g
podman exec dokime pi --no-session -p "Responde solo: ok" --provider local-router --model puli-1.5-30b-ptq1g --mode text
python scripts/dokime.py update   # refresca models.json con el catálogo del router
```

Verificado el 2026-12-29: `curl` desde Dokimé a `http://local-router:8080/v1/models`
devuelve los 3 modelos del router; `pi` por `local-router` con Puli responde `ok`
(recorrido completo sandbox → sidecar → UDS → router → unidad 8112) y
`bench_suite --only 1 --provider local-router` da `1/1`. El router no se expone
en ninguna interfaz de red; el socket es sólo de usuario y el sidecar vive en
`dokime-net`.

## Tests

```bash
.venv/bin/python -m pytest tests/test_local_router.py tests/test_local_router_lease.py tests/test_local_router_gpu_drivers.py tests/test_local_router_freeze.py tests/test_local_router_freeze_f2.py -q
```

Cubren catálogo, modelo desconocido, `409 busy`, switch, fallo de arranque,
config, ficha, flavors que comparten `model_name`, `inject` (con el cliente
ganando), variantes que comparten unidad sin switch, stream contado hasta
cerrarse, puerto compartido por la misma unidad, `unload` (todas las unidades,
`409` si hay tráfico, `force` y el endpoint), `load` (arranque por id y modelo
desconocido), y F0: lease exclusivo/renew/release/caducidad, journal y
restauración (release/watchdog/arranque), protección de chat/unload bajo lease,
admisión VRAM/RAM con y sin unload, `RP_GPU_LEASE_ID` y teardown del job, y F1: manifiesto/checksum/flavor/versión
fail-closed, roundtrip SAVE→unload→RESTORE, fallback replay (501/sin sesión),
`SessionRefused` 503 por disco, aviso multi-sesión D-19, endpoints
`/admin/freeze|restore`, watchdog/recuperación y fallback de prefijo sin
cabecera; y F2: cifrado AES-GCM/tamper/clave mala, multi-sesión principal +
subagente a través de swap, save_on_turn (non-stream/stream), TTL/LRU por
prioridad y presupuesto, cola prioridades/timeout, rehidratación tras reinicio,
`/admin/restore` por sesión y `/admin/freeze/gc`, y config.

## Futuro

- Delegar el control de unidades en `redpill-llm` (8760) para compartir lock y
  catálogo con los jobs, en vez de un segundo router.
- Catálogo desde `model_catalog.yaml` / `model_profiles.yaml`.
- **Post-F2**: adaptador `llama.cpp`; estudiar `--conversation-spill-persist`
  como tier auxiliar del motor y KMS externo. Los 6 flavors PolyStrata del
  catálogo tienen freeze nativo y E2E real verificado.
