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
| Tests | `tests/test_local_router.py` (10) |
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
  "models": {
    "<model-id>": {
      "unit": "<unidad>.service",
      "port": 9000,
      "context": 131072,
      "model_name": "<nombre-que-publica-el-servidor>",
      "display_name": "<nombre legible>",
      "card": {"capabilities": {"tools": true}, "flavor": {"kv": "dense"}}
    }
  }
}
```

- `model_name` es el id que devuelve el backend en `/v1/models`. Los **flavors**
  de un mismo modelo comparten `model_name`; el `id` del flavor es lo que elige
  el cliente.
- `card` es la ficha que se publica en `/v1/models`; el router no la interpreta.

## Endpoints

- `GET /healthz` — `{"ok": true}`.
- `GET /v1/models` — catálogo con `context_length`, `status`, `active` y `card`.
- `GET /status` — modelo activo, `loading`, peticiones en vuelo, `last_switch_ms`.
- `POST /v1/chat/completions` — proxy OpenAI; `stream=true` pasa el SSE tal cual.

## Cómo se usa

En OpenCode, el provider apunta a `http://127.0.0.1:8780/v1` y los modelos son
los ids del catálogo:

```bash
opencode run -m <provider>/<model-id> "…"
curl -s http://127.0.0.1:8780/status | python3 -m json.tool
```

## Política de cambio

1. Si el modelo pedido es el activo, proxy directo.
2. Si no, lock global y espera a que el actual esté **idle**
   (`active_requests == 0`) hasta `idle_timeout_s` (30 s).
3. Si sigue ocupado, `409 model_busy` con `Retry-After`. **Nunca se corta una
   generación en curso.**
4. Si está idle: se paran **todas** las demás unidades del catálogo (no solo la
   activa), se arranca la destino y se sondea `/v1/models` hasta
   `load_timeout_s` (240 s).
5. `502 backend_unavailable` si no arranca; `504 load_timeout` si no queda
   listo; `400 unknown_model` si el id no está en el catálogo.

### El límite duro

Cambiar de modelo/flavor **mata la KV y el prompt cache** del anterior. Al volver
a una conversación se repaga su prefill. Sin hibernación no hay cambio en
caliente: el router solo cambia en idle y el retorno cuesta.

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

## Añadir un modelo

1. Crea la unidad systemd y su config de motor (puerto propio).
2. Añade la entrada en `~/.config/red-pill/local_router.json` (`unit`, `port`,
   `context`, `model_name`, `display_name`, `card`).
3. Añade el modelo al provider del IDE con su `limit.context`.
4. `systemctl --user restart redpill-local-router.service`.
5. `curl /v1/models` para confirmar que aparece como `available`.

## Tests

```bash
.venv/bin/python -m pytest tests/test_local_router.py -q
```

Cubren catálogo, modelo desconocido, `409 busy`, switch, fallo de arranque,
config, ficha y el caso de flavors que comparten `model_name`.

## Futuro

- Delegar el control de unidades en `redpill-llm` (8760) para compartir lock y
  catálogo con los jobs, en vez de un segundo router.
- Catálogo desde `model_catalog.yaml` / `model_profiles.yaml`.
- Hibernación para cambiar de modelo/flavor sin perder la KV.
