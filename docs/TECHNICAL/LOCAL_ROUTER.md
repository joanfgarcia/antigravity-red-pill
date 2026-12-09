# Router local de modelos (S-06)

> **Estado:** PoC operativo en `next` desde 2026-12-09. Un solo equipo, una
> sola GPU, un solo operador. Sustituye al conmutador manual en el uso diario;
> no es el catálogo unificado ni la hibernación.

## Qué resuelve

OpenCode y Pi hablan con **un endpoint estable** (`http://127.0.0.1:8780/v1`) y
eligen modelo por el campo `model`. El router garantiza que ese modelo esté
cargado antes de generar: si no lo está, para el actual, arranca el pedido y
espera a que responda. Sin `systemctl` a mano y sin el error de "servidor
apagado" al elegir un modelo que no estaba levantado.

## Topología

```
OpenCode / Pi
      │  http://127.0.0.1:8780/v1
      ▼
 redpill-local-router  (127.0.0.1:8780)
      │  systemctl --user start/stop
      ├── polystrata-qwen4.service    → 127.0.0.1:8080
      ├── polystrata-inkling.service  → 127.0.0.1:8081
      └── polystrata-gemma.service    → 127.0.0.1:8082
```

- Un modelo = una unidad = un puerto. Nunca hay dos modelos en la GPU.
- El router no arranca nada al inicio: adopta el modelo que ya esté escuchando.
- `GET /v1/models` publica **todo el catálogo**, no solo el cargado.

## Ficheros

| Pieza | Ruta |
|---|---|
| Router | `scripts/local_router.py` |
| Tests | `tests/test_local_router.py` (9) |
| Config real | `~/.config/red-pill/local_router.json` |
| Config de ejemplo | `deploy/local_router/config.example.json` |
| Unidad systemd | `deploy/local_router/redpill-local-router.service` |
| Servicio | `redpill-local-router.service` (usuario) |

## Endpoints

- `GET /healthz` — `{"ok": true}`.
- `GET /v1/models` — catálogo con `id`, `context_length`, `max_model_len`,
  `status` (`loaded`/`available`) y `active`.
- `GET /status` — `active_model`, `loading`, `active_requests`,
  `last_switch_ms`, modelos y uptime.
- `POST /v1/chat/completions` — proxy OpenAI; `stream=true` pasa el SSE tal cual.

## Cómo se usa

En OpenCode, el provider es **`local-router`** y los modelos son los ids del
servidor:

```bash
opencode run -m local-router/qwen4-35b-a3b-ud-iq2_xs "…"
opencode run -m local-router/gemma-4-26b-a4b-qat-ud-q4_k_xl "…"
```

Con `curl`:

```bash
curl -s http://127.0.0.1:8780/status | python3 -m json.tool
curl -s http://127.0.0.1:8780/v1/models | python3 -m json.tool
```

Los providers `local`, `local-inkling` y `local-gemma` quedan como
**(directo)** para fallback: apuntan al puerto del modelo y **no** lo arrancan.
El router es el camino normal.

## Política de cambio

1. Si el modelo pedido es el activo, proxy directo.
2. Si no, se toma un lock global y se espera a que el modelo actual esté
   **idle** (`active_requests == 0`) hasta `idle_timeout_s` (30 s).
3. Si sigue ocupado, `409 model_busy` con `Retry-After`. **Nunca se corta una
   generación en curso.**
4. Si está idle: `systemctl --user stop` del actual, `start` del destino y
   sondeo de `/v1/models` hasta `load_timeout_s` (240 s).
5. `502 backend_unavailable` si no arranca; `504 load_timeout` si no queda
   listo; `400 unknown_model` si el id no está en el catálogo.

### El límite duro

Cambiar de modelo **mata la KV y el prompt cache** del anterior. Al volver a
una conversación se repaga su prefill (240K tardaron 415 s con Qwen4). Sin
hibernación (S-04) no hay cambio en caliente: el router solo cambia en idle y
el retorno cuesta. Si el cambio de modelo va a ser frecuente, S-04 deja de ser
opcional.

### Clientes externos

El router solo ve el tráfico que pasa por él. El puente del bench
(`polystrata-bench-proxy` → 8080), Titanium/Dokimé y cualquier cliente directo
al puerto del modelo **no** cuentan en `active_requests`; un switch los corta.
Regla del PoC: **no conmutar con el bench en uso**. Futuro: lease por consumidor.

## Modelos y contextos

| Modelo | Unidad | Puerto | Contexto | Nota |
|---|---|---:|---:|---|
| `qwen4-35b-a3b-ud-iq2_xs` | `polystrata-qwen4.service` | 8080 | 262.144 | Principal; 256K medido |
| `inkling-2-mini-ud-q3_k_xl` | `polystrata-inkling.service` | 8081 | 131.072 | Experimental; 128K medido; 256K falla por VRAM |
| `gemma-4-26b-a4b-qat-ud-q4_k_xl` | `polystrata-gemma.service` | 8082 | 131.072 | 256K cabe; 128K elegido |

Techo de Gemma medido el 2026-12-09 (prompt con aguja, RTX 5070 Laptop 8 GB):

| Contexto | Prompt | Prefill | Decode | RAM | VRAM |
|---:|---:|---|---:|---:|---:|
| 64K | 48.054 tok | 2.053 t/s · 23,4 s | 71,6 t/s | 19,1 GiB | 7,47 GB |
| 128K | 96.054 tok | 1.546 t/s · 62,1 s | 51,5 t/s | 19,8 GiB | 7,47 GB |
| 256K | 180.054 tok | 1.065 t/s · 169,1 s | 30,7 t/s | 20,7 GiB | 7,49 GB |

Techo de Inkling medido el 2026-12-09 (misma aguja):

| Contexto | Prompt | Prefill | Decode | RAM | VRAM | Aguja |
|---:|---:|---|---:|---:|---:|---|
| 64K | 48.050 tok | 1.528,7 t/s · 31,4 s | 45,2 t/s | 18,2 GiB | 7,44 GB | sí |
| **128K** | 96.050 tok | 1.267,5 t/s · 75,8 s | 34,8 t/s | 18,2 GiB | 7,44 GB | sí |
| 256K | 180.054 tok | — | — | — | — | no: `not enough VRAM to grow the attention cache` |

## Ficha de modelo

`GET /v1/models` añade un objeto `card` por modelo. El router no lo interpreta:
lo publica para que el plugin del IDE pueda listar y hacer seleccionable cada
modelo con su ficha real.

```json
"card": {
  "quantization": "UD-IQ2_XS",
  "max_output": 16384,
  "capabilities": {"tools": true, "vision": false, "reasoning": true},
  "effort": {"values": ["off", "low", "high", "xhigh"], "default": "high"},
  "hardware": {"ram_gib": 16, "vram_gib": 8},
  "role": "principal"
}
```

### Effort (niveles de razonamiento)

Lo que acepta el servidor de PolyStrata hoy (código, no medido aún):

| Modelo | Valores | Default | Nota |
|---|---|---|---|
| Qwen4 | `off`, `low`, `high`, `xhigh` | `high` | `medium` se mapea a `high` |
| Inkling | `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` o `0…0.99` | `0.4` | Q2 usa `low` |
| Gemma 4 | `off` / `on` | `on` | binario: piensa o no; sin niveles |

OpenCode ya expone variantes (`model#low`, `#high`, `#off`…) para Qwen4 e
Inkling; Gemma tiene `#off` y `#on`. **Falta medir** latencia, tokens de
razonamiento y calidad por nivel antes de fijar defaults y de publicar la ficha
completa en el catálogo del IDE.

### Variantes vs flavors

No todos los parámetros se eligen igual:

| Cuándo se fija | Parámetros | Cómo se selecciona |
|---|---|---|
| Por petición | `effort`, temperatura, `max_tokens`, tools | **Variante** del modelo (`model#low`, `#off`…) |
| Al arrancar | contexto, KV denso/BasinKV, cuantización del KV, índice, resident, `vram-pool` | **Flavor**: una entrada de modelo con su unidad + config + puerto |

El contexto o el KV no se pueden cambiar por request: el servidor se lanza con
ellos. Por eso cada combinación **medida y probada** merece una entrada propia.
No se publican combinaciones teóricas.

Convención de id: `<familia>-<pesos>-<ctx>-<kv>[-<index>-<kvquant>]`:

- `qwen4-35b-a3b-ud-iq2_xs` — el default actual: 256K, BasinKV `sphere/wht_int4`.
- `qwen4-35b-a3b-ud-iq2_xs-32k-dense`
- `qwen4-35b-a3b-ud-iq2_xs-128k-basinkv-quest-int8`
- `gemma-4-26b-a4b-qat-ud-q4_k_xl-128k-dense`
- `inkling-2-mini-ud-q3_k_xl-256k-basinkv-sphere-wht_int4` (si se mide)

### Flavors medidos

| Modelo | Contexto | KV | Medido |
|---|---:|---|---|
| Qwen4 IQ2_XS | 32K | denso | 1.546,8 t/s prefill · 127,6 t/s decode · NIAH PASS |
| Qwen4 IQ2_XS | 128K | BasinKV `quest/int8` | 120K: 697,9 t/s · 106,8 t/s · NIAH PASS |
| Qwen4 IQ2_XS | 256K | BasinKV `sphere/wht_int4` | 240K: 578,3 t/s · 93,6 t/s · NIAH PASS |
| Gemma 4 QAT-Q4 | 64K/128K/256K | denso | 71,6 / 51,5 / 30,7 t/s decode |
| Inkling UD-Q3_K_XL | 64K/128K | denso | 45,2 / 34,8 t/s · aguja OK |
| Inkling UD-Q3_K_XL | 256K | BasinKV `sphere/wht_int4` | pendiente de probar |

El default de cada familia es la entrada sin sufijo (Qwen4 256K BasinKV, Gemma
128K denso, Inkling 128K denso). Las alternativas se añaden con sufijo y su
propia unidad; el router conmuta y **solo una vive en la GPU**.

> En Gemma la aguja no se validó (el `reasoning_content` consumió el presupuesto
> de 128 tokens); en Inkling sí se encontró a 64K y 128K. La capacidad de Gemma
> está medida; la recuperación a distancia, pendiente.

## Añadir un modelo

1. Crea la unidad systemd y su config de PolyStrata (puerto propio).
2. Añade la entrada en `~/.config/red-pill/local_router.json` (`unit`, `port`,
   `context`, `display_name`).
3. Añade el modelo al provider `local-router` de `opencode.jsonc` con el mismo
   `limit.context`.
4. `systemctl --user restart redpill-local-router.service`.
5. `curl /v1/models` para confirmar que aparece como `available`.

## Tests

```bash
.venv/bin/python -m pytest tests/test_local_router.py -q   # 9 passed
```

Verificado end-to-end: catálogo de tres modelos, SSE (34 chunks), switch
Qwen4→Gemma 16,6 s y Gemma→Qwen4 25,7 s con la config de 128K.

## Bench

El bench quedó **apagado** el 2026-12-09 (contenedores parados, volúmenes
conservados). Para levantarlo:

```bash
DOKIME_BOX=titanium python3 scripts/dokime.py up
DOKIME_BOX=dokime python3 scripts/dokime.py up
systemctl --user start polystrata-bench-proxy.service
```

No cambies de modelo con el bench en uso: el router no ve ese tráfico.

## Futuro

- Delegar el control de unidades en `redpill-llm` (8760) para compartir lock y
  catálogo con los jobs, en vez de un segundo router.
- Catálogo desde `model_catalog.yaml` / `model_profiles.yaml`.
- Hibernación (S-04) para cambiar de modelo sin perder la KV.
