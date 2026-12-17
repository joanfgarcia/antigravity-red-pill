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
OpenCode / Pi
      │  http://127.0.0.1:<router-port>/v1
      ▼
 redpill-local-router
      │  systemctl --user start/stop
      ├── <unidad-modelo-A>  → 127.0.0.1:<puerto-A>
      └── <unidad-modelo-B>  → 127.0.0.1:<puerto-B>
```

- Un modelo/flavor = una unidad + config + puerto.
- El router no arranca nada al inicio: adopta el modelo que ya esté escuchando.
- `GET /v1/models` publica el catálogo; `GET /status` el modelo activo.

## Ficheros

| Pieza | Ruta |
|---|---|
| Router | `scripts/local_router.py` |
| Adaptador KV | `src/red_pill/core/kv_freeze.py` |
| Tests | `tests/test_local_router.py`, `tests/test_local_router_lease.py`, `tests/test_local_router_gpu_drivers.py`, `tests/test_local_router_freeze.py` |
| Config local | `~/.config/red-pill/local_router.json` (**no se versiona**) |
| Unidad de ejemplo | `deploy/local_router/redpill-local-router.service` |

La config real es del equipo: unidades, puertos, modelos instalados y flavors
probados. En el repo solo vive el código y la unidad de ejemplo.

## Configuración (forma, no valores)

```json
{
  "listen": {"host": "127.0.0.1", "port": 8780},
  "default_model": "<model-id>",
  "idle_timeout_s": 30,
  "load_timeout_s": 240,
  "lease_ttl_s": 60,
  "freeze": {
    "enabled": true,
    "dir": "~/.local/share/red-pill/kv-freeze",
    "min_free_disk_mib": 4096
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
      "engine": "strata-poly"
    }
  }
}
```

- `model_name` es el id que devuelve el backend en `/v1/models`. Los **flavors**
  y las variantes de un mismo modelo comparten `model_name`; el `id` del flavor
  o de la variante es lo que elige el cliente.
- `card` es la ficha que se publica en `/v1/models`; el router no la interpreta.
- `inject` (opcional) son campos que el router añade al body **si el cliente no
  los trae**; lo que manda el cliente siempre gana. Ver *Variantes por petición*.
- `freeze` (opcional) activa la hibernación de KV del RFC-S04 F1: `dir` debe
  coincidir con el `--slot-save-path` de la unidad del modelo (por defecto
  `~/.local/share/red-pill/kv-freeze`); `min_free_disk_mib` exige margen libre
  antes de SAVE (default 4096). `engine` (default `strata-poly`) elige el
  adaptador; un motor no soportado degrada a replay con aviso.

## Endpoints

- `GET /healthz` — `{"ok": true}`.
- `GET /v1/models` — catálogo OpenAI con `context_length`, `status`, `active` y `card`.
- `GET /v1/model-catalog` — **catálogo estándar** (`redpill.local-catalog/v1`):
  contexto efectivo, salida máxima, capabilities, efforts/thinking_levels,
  coste, ficha técnica y estado en vivo. Es la base común que consumen los
  plugins de OpenCode y Pi; esquema y mapeos en
  [LOCAL_CATALOG.md](./LOCAL_CATALOG.md).
- `GET /status` — modelo activo, `loading`, peticiones en vuelo, `last_switch_ms`,
  `lease` (o `null`), `swap` (`phase`/`restore_model`/`swap_id`/`last_freeze`/
  `last_restore`), `last_recovery`, `paused_sessions` (manifiestos de KV
  congelada en disco), `freeze` (`enabled`/`dir`/`min_free_disk_mib`).
- `POST /v1/chat/completions` — proxy OpenAI; `stream=true` pasa el SSE tal cual.
  Con lease activo responde `409 lease_held` (`Retry-After`), nunca corta la
  generación del job.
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
  (`{"model": "<id>", "lease_id"?: "<id>"}`), verificando manifiesto+blob; si no
  hay KV pendiente → `404 session_not_found`. Un fallo de verificación/motor se
  devuelve como `{ok: false, restore: {status: "fallback_replay"}}` con el
  modelo igualmente cargado.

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
- Recetas legadas sin `gpu_lease` siguen usando `preflight.vram_unload` vía
  `DUAL_BIND_PROXY_URL` (8760) para no romper jobs existentes.
- `media-gen`/`gen_cli` en CLI interactivo también usa el router
  (lease → unload → release); en modo job (`RP_GPU_LEASE_ID`) no toca la VRAM.
- F0 no congela KV: es un **swap en frío** (se repaga el prefill al volver).
  Con F1 (`freeze.enabled`) el mismo swap congela/restaura la conversación
  activa; el PoC F1 (2026-12-17) midió `SAVE`/`RESTORE` de PolyStrata en Qwen4
  200K: archivo 4,4 GiB, SAVE 1,9 s, RESTORE 9,6 s, load 20,8 s, continuación
  exacta (≈30 s frente a 310 s de re-prefill).

### Freeze nativo de KV (RFC-S04 F1)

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
- **Límites F1**: motor sin `--slot-save-path`/sin `disk_sessions` (501) o sin
  `/props` → fallback replay y el job sigue; falta de margen de disco (507 o
  < `min_free_disk_mib`) → `503 session_refused` y no se descarga nada. D-19:
  solo se congela la sesión activa; las conversaciones aparcadas en la
  conversation cache RAM se re-prefillan al volver y se registran en
  `last_freeze.discarded_sessions`/`warning` (nunca en silencio). Multi-sesión,
  TTL/LRU y cifrado en reposo son F2.
- **E2E real (2026-12-17)**: conversación con `opencode:ses_…` (68 tok) →
  job de imagen con lease → `freeze frozen` (71 tok, 200 MiB, save 238 ms) →
  unload/job/load (25,1 s) → `restore restored` (71 tok, 70,6 ms) → continuación
  `cached_tokens=71`, respuesta correcta en 0,84 s; `lease: null`,
  `paused_sessions: []`, `last_recovery.ok=true`.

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

1. Crea la unidad systemd y su config de motor (puerto propio).
2. Añade la entrada en `~/.config/red-pill/local_router.json` (`unit`, `port`,
   `context`, `model_name`, `display_name`, `card`).
3. Añade el modelo al provider del IDE con su `limit.context`, apuntando
   **siempre** a `http://127.0.0.1:8780/v1` (el router), nunca al puerto de la
   unidad.
4. `systemctl --user restart redpill-local-router.service`.
5. `curl /v1/models` para confirmar que aparece como `available` y
   `red-pill local-model check` para confirmar que los providers apuntan al
   router.

## Tests

```bash
.venv/bin/python -m pytest tests/test_local_router.py tests/test_local_router_lease.py tests/test_local_router_gpu_drivers.py tests/test_local_router_freeze.py -q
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
cabecera.

## Futuro

- Delegar el control de unidades en `redpill-llm` (8760) para compartir lock y
  catálogo con los jobs, en vez de un segundo router.
- Catálogo desde `model_catalog.yaml` / `model_profiles.yaml`.
- **F2**: supervisor multi-sesión/subagentes con prioridades, LRU/TTL, cifrado
  en reposo y presupuesto de disco sobre este lease/journal (F1 ya congela la
  sesión activa y avisa de las aparcadas).
