# Catálogo estándar de modelos locales (`redpill.local-catalog/v1`)

> **Base común para todos los IDEs.** El router local compone un documento JSON
> versionado con todo lo que un cliente (OpenCode, Pi, futuros arneses) necesita
> para registrar los modelos locales. Los plugins de cada IDE solo mapean este
> esquema a su tipo nativo; no curan listas ni mantienen fichas propias.

## Endpoint

`GET http://127.0.0.1:8780/v1/model-catalog`

El router (`local_router/router.py`, `python -m local_router`) lo sirve en vivo: el `status`/`active` de
cada modelo refleja qué unidad está escuchando. El builder puro vive en
`src/red_pill/local_catalog.py` (`build_local_catalog`). Los datos de entrada son
`~/.config/red-pill/local_router.json` (modelos, contextos, puertos y `card`) y
el estado en vivo del router; no hay una segunda lista de modelos.

```bash
curl -sS http://127.0.0.1:8780/v1/model-catalog | python -m json.tool
```

## Esquema de alto nivel

```json
{
  "schema": "redpill.local-catalog/v1",
  "schema_version": 1,
  "generated_at": 1797500471,
  "provider": {
    "id": "local-router",
    "name": "PolyStrata local (router)",
    "api": "openai-completions",
    "base_url": "http://127.0.0.1:8780/v1",
    "api_key": "local",
    "listen": {"host": "127.0.0.1", "port": 8780},
    "default_model": "qwen4-35b-a3b-ud-iq2_xs",
    "idle_timeout_s": 30.0,
    "load_timeout_s": 240.0
  },
  "models": [
    {
      "id": "qwen4-35b-a3b-ud-iq2_xs",
      "name": "Qwen4 35B-A3B · IQ2_XS",
      "model_name": "qwen4-35b-a3b-ud-iq2_xs",
      "provider_id": "local-router",
      "api": "openai-completions",
      "context_window": 262144,
      "max_output_tokens": 16384,
      "input": ["text"],
      "output": ["text"],
      "capabilities": {
        "tools": true,
        "vision": false,
        "reasoning": true,
        "temperature": true,
        "streaming": true
      },
      "reasoning": {
        "supported": true,
        "format": "openai",
        "request_field": "reasoning_effort",
        "efforts": [
          {"id": "off", "value": "off", "label": "off", "default": false},
          {"id": "low", "value": "low", "label": "low", "default": false},
          {"id": "high", "value": "high", "label": "high", "default": true},
          {"id": "xhigh", "value": "xhigh", "label": "xhigh", "default": false}
        ],
        "default": "high",
        "thinking_levels": {
          "off": "off", "low": "low", "medium": "high",
          "high": "high", "xhigh": "xhigh", "max": null
        },
        "note": "medium se mapea a high"
      },
      "cost": {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "currency": "USD"},
      "status": "loaded",
      "active": true,
      "loading": false,
      "quantization": "UD-IQ2_XS",
      "role": "principal",
      "hibernate": "native",
      "hardware": {"ram_gib": 16, "vram_gib": 8},
      "flavor": {"context": 262144, "kv": "basinkv", "index": "sphere", "kv_quant": "wht_int4"},
      "measured": {"prompt_tokens": 240026, "prefill_tps": 578.3, "decode_tps": 93.6, "vram_gib": 7.2},
      "license": null,
      "notes": "",
      "tags": [],
      "card": {"...": "ficha cruda original del router (no se pierde nada)"}
    }
  ]
}
```

### Campos de modelo

| Campo | Significado |
|---|---|
| `id` | Id que el cliente manda en `model`; el flavor/variante exacto. |
| `name` | Nombre legible para el picker. |
| `model_name` | Id que publica el backend en su `/v1/models` (los flavors comparten `model_name`). |
| `provider_id` / `api` | Provider lógico (`local-router`) y protocolo (`openai-completions`). |
| `context_window` | Ventana **efectiva** del flavor/contexto medido (no el teórico del modelo base). |
| `max_output_tokens` | Tope de tokens de salida (`card.max_output`). |
| `input` / `output` | Modalidades (`["text"]`, `["text","image"]` si hay visión). |
| `capabilities` | `tools`, `vision`, `reasoning`, `temperature`, `streaming` (booleanos). |
| `reasoning` | `supported`, `format`, `request_field`, `efforts[]` (`id`/`value`/`label`/`default`), `default`, `thinking_levels` canónicos (`off|low|medium|high|xhigh|max` → valor del provider o `null`), `note`. |
| `cost` | Precios por millón de tokens (0 en local; el esquema es agnóstico de nube). |
| `status` / `active` / `loading` | Estado en vivo: `loaded`/`available`/`loading`; `active` si está residente. |
| `quantization` / `role` | Cuantización (`UD-IQ2_XS`) y rol (`principal`/`flavor`/`abliterado`). |
| `hibernate` | `native` si el router tiene freeze de KV activo y adaptador para el motor del modelo; `replay` (swap en frío) en otro caso. |
| `hardware` / `flavor` / `measured` | Ficha técnica y medidas reales del flavor. |
| `license` / `notes` / `tags` | Metadatos opcionales de la ficha. |
| `card` | Ficha cruda original del router, sin recortes, para consumidores que quieran detalles extra. |

### `thinking_levels`

Se derivan de `card.effort` (`values`, `default`, `map`/`thinking_levels`
opcional). Si un nivel no está declarado y es `medium`, se mapea al `default`
(`medium → high` en Qwen4). Si el `card` trae `effort.map` explícito, manda ese
mapa. Los niveles que el motor no soporta se publican como `null` para que el
IDE los oculte en vez de inventar un valor.

## Tablas de mapeo por adaptador

### OpenCode (`seeds/opencode/plugins/redpill-local-catalog.js`)

| Estándar | `ModelV2Info` / config OpenCode |
|---|---|
| `id`, `name` | `id`, `name` |
| `context_window` | `limit.context` |
| `max_output_tokens` | `limit.output` |
| `capabilities.tools` | `capabilities.tools` |
| `input` / `output` | `capabilities.input` / `capabilities.output` |
| `capabilities.temperature` | `capabilities.temperature` |
| `reasoning.supported` | `capabilities.reasoning = {supported: true}` |
| `reasoning.efforts[]` | `variants[] = {id, settings: {reasoningEffort: value}}` |
| `cost` | `cost[]` (`input`/`output`/`cache.read`/`cache.write`) |

- El provider se declara en `opencode.jsonc` como **shell** (`name`, `package`,
  `settings.baseURL`, `apiKey`), sin mapa `models` manual; el plugin inyecta los
  modelos vía `ctx.model.transform` (o `ctx.catalog.transform` en el draft nuevo).
- Los ids declarados a mano por el Operador en el config se respetan (no se
  pisan), igual que el plugin de Cheaper Inference.
- Caché compartida: `~/.cache/red-pill/local-catalog.json` (escritura atómica).
  Overrides: `REDPILL_LOCAL_CATALOG_URL`, `REDPILL_LOCAL_CATALOG_CACHE`,
  `REDPILL_LOCAL_PROVIDER`.
- CLI de diagnóstico: `node ~/.config/opencode/plugins/redpill-local-catalog.js --status|--refresh|--list`.

### Pi (`seeds/pi/extensions/redpill-local-catalog.ts`)

| Estándar | `ProviderModelConfig` de Pi |
|---|---|
| `provider.base_url` / `api` / `api_key` / `name` | `baseUrl` / `api` / `apiKey` / `name` del provider |
| `id`, `name` | `id`, `name` |
| `context_window` | `contextWindow` |
| `max_output_tokens` | `maxTokens` |
| `input` | `input` (`text`/`image`) |
| `reasoning.supported` | `reasoning` (bool) |
| `reasoning.thinking_levels` | `thinkingLevelMap` |
| `reasoning.supported` + formato openai | `compat: {supportsReasoningEffort: true, thinkingFormat: "openai"}` |
| `cost` | `cost: {input, output, cacheRead, cacheWrite}` |

- La extensión llama a `pi.registerProvider("local-router", …)` con el catálogo
  (y `refreshModels` para pedir el catálogo vivo). `models.json` ya no declara
  los providers locales a mano.
- Misma caché compartida y mismos overrides de entorno que OpenCode, más
  `REDPILL_LOCAL_PROVIDER_BASE_URL` para reescribir el `baseUrl` del provider
  cuando el catálogo publica el loopback del host pero el consumidor llega por
  un puente (en las cajas del bench: `REDPILL_LOCAL_CATALOG_URL=http://local-router:8080/v1/model-catalog`
  y `REDPILL_LOCAL_PROVIDER_BASE_URL=http://local-router:8080/v1`;
  `scripts/dokime.py` los inyecta en el contenedor).
- Si el router está caído al arrancar, se registra desde la caché; si no hay
  caché, no se registra nada (fail-soft, el resto de Pi sigue).

### Futuros IDEs

Cualquier adaptador nuevo solo necesita: leer `GET /v1/model-catalog`, mapear
los campos de la tabla anterior a su `Model`, y registrar un provider con
`base_url`/`api_key` del bloque `provider`. El router y el esquema no cambian.

## Verificación y tests

- Builder/endpoint: `tests/test_local_catalog.py`.
- Adaptador OpenCode: `tests/test_opencode_local_catalog_plugin.py` (JS real con
  router HTTP falso y draft falso, draft viejo y nuevo, caché).
- Adaptador Pi: `tests/test_pi_local_catalog.py` (extensión real con `pi` falso,
  `refreshModels`, caché y fail-soft).
- En vivo: `opencode models | grep '^local-router'` y
  `pi --list-models | grep '^local-router'` muestran los modelos del catálogo
  actual; tras añadir un modelo al router hay que refrescar la caché compartida
  (`node ~/.config/opencode/plugins/redpill-local-catalog.js --refresh`) y
  recargar/reabrir las instancias de IDE ya abiertas. En la instancia del
  2026-12-20 son 7: Qwen4 normal y abliterado en 256K/128K/32K + Swift Qwen4
  35B-A3B GSQ-RCO IQ2_S 256K (`qwen4-35b-a3b-swift-gsq-rco-iq2_s`).
