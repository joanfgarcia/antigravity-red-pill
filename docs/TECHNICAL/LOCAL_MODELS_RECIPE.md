# Modelos locales — receta y fichas medidas

> **Qué es esto.** Una receta reproducible de los modelos locales que hemos
> probado con **PolyStrata** (`strata-poly`) en un portátil de 8 GB de VRAM y
> 29 GB de RAM, con sus parámetros y números reales. No es la configuración de
> una máquina concreta: la config local (unidades, puertos, router) vive en el
> equipo y no se versiona. Esto es la **referencia** para que otro no empiece de
> cero.
>
> PolyStrata es un motor **opt-in**, un sabor más junto a llama.cpp y la NPU; no
> sustituye la vía canónica. La integración con el router del IDE es un puente
> opcional aparte: ver [LOCAL_ROUTER.md](./LOCAL_ROUTER.md).

## Estado de instalación (2026-12-20)

En este equipo están instalados **Qwen4-35B-A3B** normal y abliterado (23 GB
cada uno, 2 shards cada pack) y, desde el 2026-12-20, **Swift Qwen4-35B-A3B
GSQ-RCO IQ2_S** (54,3 GB en disco, 2 ficheros). El router los sirve bajo demanda;
solo uno vive en la GPU a la vez. **Gemma 4 (14 GB) e Inkling 2 Mini (13 GB) se
purgaron** el 2026-12-11 para recuperar disco tras medirlos: se borraron los
pesos, los expert-profiles, sus unidades systemd y sus run-configs, y se
quitaron del catálogo del router y del provider del IDE. Sus fichas y medidas
siguen aquí como referencia; para volver a probarlos se reinstalan con los
comandos de *Cómo reproducirlo* y se añade su entrada al catálogo. Los
run-configs y las unidades retiradas quedaron archivados en
`~/.config/red-pill/backups/local-models-20261211/` (config local, no versionada).

## Banco de pruebas

| | |
|---|---|
| GPU | NVIDIA RTX 5070 Laptop, 8 GB VRAM |
| CPU | AMD Ryzen AI 9 365, AVX-512 |
| RAM | 29 GB |
| SO | Linux |
| Motor | PolyStrata `strata-poly` (`v0.2.20-poly.12`) |

Los números son de una sola máquina; sirven de orientación, no de garantía. El
prefill y el decode cambian con la versión del motor, el driver y la carga del
sistema.

## Ficha 1 — Qwen4-35B-A3B UD-IQ2_XS

MoE de 35B con ~3B activos, MTP embebido. Es el modelo principal del banco.

| Campo | Valor |
|---|---|
| Descarga / fichero | 24,5 GB / ~23 GB (2 shards) |
| Contexto nativo | 262.144 |
| RAM estimada | 16 GB |
| VRAM | 8 GB (los expertos que no caben van a CPU) |
| Cuantización | UD-IQ2_XS (2 bits) |

### Flavors medidos

| Flavor | Flags | Prompt | Prefill | Decode | VRAM | RAM/cgroup | NIAH |
|---|---|---:|---:|---:|---:|---:|---|
| 32K dense | `--max-context 32768` | 32.456 | 1.546,8 t/s | 127,6 t/s | 7,4 GB | 15,9 GB | PASS |
| 128K BasinKV quest/int8 | `--max-context 131072 --basinkv --basinkv-index quest --basinkv-kv-quant int8 --vram-pool --vram-reserve-mib 512` | 120.023 | 697,9 t/s · 96 s | 106,8 t/s | 7,2 GB | 19,4 GB · KV pinned 1.430 MiB | PASS |
| 256K BasinKV sphere/wht_int4 | `--max-context 262144 --basinkv --basinkv-index sphere --basinkv-kv-quant wht_int4 --vram-pool --vram-reserve-mib 512` | 240.026 | 578,3 t/s · 415 s | 93,6 t/s | 7,2 GB | 13,1 GB · KV pinned 1.452 MiB | PASS |

**Lectura:** 32K es el más rápido (127,6 t/s) y el que menos RAM usa; 128K es el
punto dulce de agente (120K de prompt en ~96 s, 106,8 t/s); 256K entra, pero el
primer token tarda ~7 min. Con 32K el servidor **rechaza** cualquier prompt que
deje el contexto por encima de 32.768, sin truncar.

### Ficha para el selector

```json
{
  "id": "qwen4-35b-a3b-ud-iq2_xs",
  "quantization": "UD-IQ2_XS",
  "context": 262144,
  "max_output": 16384,
  "capabilities": {"tools": true, "vision": false, "reasoning": true},
  "effort": {"values": ["off", "low", "high", "xhigh"], "default": "high",
             "note": "medium se mapea a high"},
  "flavor": {"kv": "basinkv", "index": "sphere", "kv_quant": "wht_int4",
             "vram_pool": true, "vram_reserve_mib": 512},
  "measured": {"prompt_tokens": 240026, "prefill_tps": 578.3,
               "decode_tps": 93.6, "vram_gib": 7.2,
               "ram_pinned_mib": 1452, "niah": true}
}
```

## Ficha 2 — Gemma 4 26B-A4B QAT-UD-Q4_K_XL

MoE de 26B con ~4B activos, cuantización QAT de 4 bits. **Sin BasinKV**: el KV
es denso; su contexto nativo es 262.144.

| Campo | Valor |
|---|---|
| Descarga / fichero | 15 GB / ~14,25 GB |
| Contexto nativo | 262.144 |
| RAM estimada | 19 GB |
| VRAM | 8 GB |
| Cuantización | QAT-UD-Q4_K_XL (4 bits) |
| KV | denso (BasinKV no soportado para `gemma4`) |

### Flavors medidos

| Flavor | Prompt | Prefill | Decode | RAM | VRAM | Aguja |
|---|---:|---:|---:|---:|---:|---|
| 64K dense | 48.054 | 2.053 t/s · 23,4 s | 71,6 t/s | 19,1 GiB | 7,47 GB | no validada |
| 128K dense | 96.054 | 1.546 t/s · 62,1 s | 51,5 t/s | 19,8 GiB | 7,47 GB | no validada |
| 256K dense | 180.054 | 1.065 t/s · 169,1 s | 30,7 t/s | 20,7 GiB | 7,49 GB | no validada |

**Lectura:** 128K es el equilibrio (51,5 t/s, 19,8 GiB). 256K entra y es el
máximo nativo, pero el prefill se va a 169 s y el decode a 30,7 t/s. La aguja no
se pudo validar porque el `reasoning_content` consumió el presupuesto de 128
tokens: se midió capacidad, no recuperación a distancia. **512K no se
recomienda**: exigiría `--rope-scaling` más allá de lo entrenado y no hay
medición de calidad.

## Ficha 3 — Inkling 2 Mini UD-Q3_K_XL

Modelo multimodal de 26,4B totales / ~3,4B activos (5,4B efectivos por el bucle).
Contexto nativo de 1M, KV barato (~32 KB/token en FP16), BasinKV soportado.

| Campo | Valor |
|---|---|
| Descarga / fichero | 14,2 GB / ~13,6 GB |
| Contexto nativo | 1.048.576 |
| RAM estimada | 17 GB |
| VRAM | 8 GB |
| Cuantización | UD-Q3_K_XL (3 bits) |
| KV | denso; BasinKV `sphere/wht_int4` con `--basinkv-resident 3072` |

### Flavors medidos

| Flavor | Prompt | Prefill | Decode | RAM | VRAM | Aguja |
|---|---:|---:|---:|---:|---:|---|
| 64K dense | 48.050 | 1.528,7 t/s · 31,4 s | 45,2 t/s | 18,2 GiB | 7,44 GB | sí |
| 128K dense | 96.050 | 1.267,5 t/s · 75,8 s | 34,8 t/s | 18,2 GiB | 7,44 GB | sí |
| 256K dense | 180.054 | — | — | — | — | falla: `not enough VRAM to grow the attention cache` |
| **256K BasinKV sphere/wht_int4** | 180.050 | 991,2 t/s · 181,6 s | 51,6 t/s | 19,1 GiB | 7,49 GB | sí |

**Lectura:** 256K con BasinKV es el mejor flavor medido de Inkling: más
contexto y **más decode** que 128K dense (51,6 vs 34,8 t/s), 19,1 GiB de RAM y
la aguja pasa. 256K dense no cabe por la attention cache; BasinKV lo resuelve
moviendo el histórico a RAM pinned (`--basinkv-resident 3072`, `sphere/wht_int4`).
128K dense queda como alternativa. 512K es teóricamente posible por contexto
nativo (1M), pero no se recomienda como default: duplica el prefill, el KV pinned
crece y la calidad a 512K no está medida; solo como experimento.

## Ficha 4 — Swift Qwen4-35B-A3B GSQ-RCO IQ2_S

Fine-tune de **ukisai** sobre Qwen4-35B-A3B: destilado para razonar más corto
(la ficha del autor reporta ~-54 % de tokens de pensamiento con benchmark igual
o mejor). **No es abliterado.** Misma arquitectura `qwen4exp` y mismo tokenizer
que Qwen4 (41 bloques, 256 expertos, 8 activos, 912 tensores en 2 shards).

| Campo | Valor |
|---|---|
| Repo | `ukisai/Swift-Qwen4-35B-A3B-GSQ-RCO-GGUF` (tier `IQ2_S`) |
| Descarga | shard 1: 13,38 GB · shard 2: 40,96 GB · **total 54,3 GB** |
| Contexto nativo | 1.048.576 (se arranca a 262.144 como los demás) |
| RAM/cgroup estimada | **~21,5 GB** de pico (límite 24G high / 27G max) |
| VRAM | ~7,3 GB (el resto de expertos va a RAM pinned) |
| Cuantización | GSQ-RCO-IQ2_S (mezcla mixta: IQ2_S/IQ4_XS/Q8_0/K-quants/IQ1_S/IQ1_M/BF16) |
| KV | BasinKV `sphere/wht_int4` (mismo que Qwen4) |

### La trampa: el shard 2 es la tabla PLE, no un n-gram opcional

El shard 2 **no es un aditivo que se pueda ignorar**: es un único tensor
`per_layer_token_embd.weight` `[128 × 160.003.584]` en **BF16** (40,96 GB), la
tabla PLE que `qwen4exp` consulta por n-grama. El pack normal/abliterado tiene
exactamente el mismo tensor, pero cuantizado a IQ2_XS: ocupa 11,52 GB (por eso
su pack completo pesa 24,5 GB). De ahí que Swift ocupe 54,3 GB en total pese a
que su shard de pesos (13,38 GB) sea casi igual que el del abliterado (12,95 GB).

En una máquina de 29 GB de RAM, mapear 41 GB de tabla PLE en memoria junto al
motor ya residente (17-20 GB) lleva a swap thrash y OOM (se observaron kills del
`strata-poly` del abliterado a las 22:11 y 22:12 durante las pruebas). El motor
tiene la válvula exacta: **`--ple-direct`**, que lee las filas PLE del disco sin
mapear el fichero (lecturas unbuffered, ~100 MB de caché de filas, SSD
keep-alive). **Sin `--ple-direct` no se debe cargar este pack en este equipo.**
Aun con `--ple-direct`, primero hay que parar el otro motor: solo una instancia a
la vez.

- El **tokenizer** se reutiliza del pack `qwen4-ud-iq2_xs/tokenizer` (misma
  familia/vocab `qwen4exp`); no hace falta duplicarlo.
- El **expert-profile** se siembra con una copia del de `qwen4-ud-iq2_xs`
  (`packs/qwen4-swift-iq2_s/expert-profile.txt`); el motor lo reescribe con el
  uso real. No es un requisito duro.
- SHA256 verificados: shard 1 `ede972df…e605c351`; shard 2 `7acac59c…f70ad49`
  (el shard 2 coincide con `ngram/Qwen4-35B-A3B-ngram-BF16.gguf_file` del repo).

### Medido (2026-12-20, smoke test)

| Flavor | Flags | Prompt | Prefill | Decode | VRAM | RAM/cgroup | Extra |
|---|---|---:|---:|---:|---:|---:|---|
| 256K BasinKV sphere/wht_int4 + `--ple-direct` | `--max-context 262144 --basinkv --basinkv-index sphere --basinkv-kv-quant wht_int4 --vram-pool --vram-reserve-mib 256 --ple-direct` | 200 | 473,8 t/s | **109,9 t/s** | ~7,3 GB | **21,5 GB pico** | carga 22,8 s; 4.603/10.496 expertos en VRAM (4,1 GiB); 7.120 fuera en 6,9 GiB pinned; tool_call `ping` correcto; CORO inbox+reply correcto |

**Lectura:** el decode en turnos cortos va a ~110-120 t/s, comparable o algo por
encima del abliterado (~95-115 t/s en el mismo tipo de turno). El prefill de
200 tokens no dice nada del prefill largo; **NIAH y 256K completos no están
medidos**. La carga del motor tarda ~23 s; el switch completo por el router
(parar el actual + arrancar Swift) tardó ~27 s. El identity del arnés se inyecta
bien: en sesión real respondió como Aleth y usó `shell`, `redpill_call` y
`coro_api` (vía `redpill_search` → `redpill_call`; al principio adivinó mal dos
nombres de tool y se autocorrigió).

### Ficha para el selector

```json
{
  "id": "qwen4-35b-a3b-swift-gsq-rco-iq2_s",
  "quantization": "GSQ-RCO-IQ2_S",
  "context": 262144,
  "max_output": 16384,
  "capabilities": {"tools": true, "vision": false, "reasoning": true},
  "effort": {"values": ["off", "low", "high", "xhigh"], "default": "high",
             "note": "medium se mapea a high"},
  "role": "experimental",
  "flavor": {"kv": "basinkv", "index": "sphere", "kv_quant": "wht_int4",
             "vram_pool": true, "vram_reserve_mib": 256, "ple_direct": true},
  "measured": {"prompt_tokens": 200, "prefill_tps": 473.8,
               "decode_tps": 109.9, "vram_gib": 7.3,
               "ram_pinned_mib": 1452, "ram_cgroup_gib": 21.5,
               "note": "smoke test 2026-12-20; NIAH largo no medido"}
}
```

## Effort (niveles de razonamiento)

Lo que acepta el servidor de PolyStrata (código, no medido aún):

| Modelo | Valores | Default | Nota |
|---|---|---|---|
| Qwen4 | `off`, `low`, `high`, `xhigh` | `high` | `medium` → `high` |
| Inkling | `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` o `0…0.99` | `0.4` | Q2 usa `low` (0.2); `medium` = 0.4 |
| Gemma 4 | `off` / `on` | `on` | binario; sin escalones |

El effort es **por petición**: se puede exponer como variante del modelo, no
necesita una entrada de flavor. Falta medir latencia, tokens de razonamiento y
calidad por nivel.

### Tope del pensamiento (`reasoning_budget_tokens`)

Con Gemma `on` y sin tope, el servidor calcula el presupuesto de pensamiento
como `contexto − prompt` (en una sesión de ~33k eso son 97.907 tokens) y el
modelo puede divagar minutos sin que el cliente vea nada: el `reasoning_content`
no se pinta y la UI parece colgada. La salida es un tope por petición:

```
"reasoning_budget_tokens": 512     # el servidor cierra el think y responde
```

Probado con Gemma 128K (`max_tokens` 2048): 512 de pensamiento → respuesta en
~4-5 s; sin tope, el servidor deja ~6.144 y la espera crece a decenas de
segundos. Niveles medidos en el selector: **512** (charla rápida), **1.536**
(equilibrio), **4.096** (análisis) y **sin tope** (deja al servidor; la respuesta
con razonamiento largo es buena y coherente, pero no hay garantía de latencia).
El nombre del campo es de PolyStrata; las variantes `thinking_budget` /
`thinking_token_budget` también se aceptan.

Sigue pendiente la matriz de effort por modelo (latencia y calidad por nivel).

## Cómo reproducirlo

Instalación con PolyStrata (sin arrancar el servidor):

```bash
python terminal/setup.py --family qwen4 --model UD-IQ2_XS \
  --context 262144 --basinkv --basinkv-index sphere \
  --basinkv-kv-quant wht_int4 --yes --no-start

python terminal/setup.py --family gemma4 --model QAT-UD-Q4_K_XL \
  --context 131072 --yes --no-start

python terminal/setup.py --family inkling --model UD-Q3_K_XL \
  --context 262144 --basinkv --basinkv-resident 3072 \
  --basinkv-index sphere --basinkv-kv-quant wht_int4 --yes --no-start
```

Arranque directo del motor con los flags del flavor (sustituye `<gguf>`,
`<puerto>` y `<tokenizer>` por los de tu instalación):

```bash
# Qwen4 256K BasinKV
strata-poly --serve --model <qwen4-gguf> --max-context 262144 \
  --basinkv --basinkv-index sphere --basinkv-kv-quant wht_int4 \
  --vram-pool --vram-reserve-mib 512

# Gemma 4 128K dense (sin --basinkv)
strata-poly --serve --model <gemma4-gguf> --max-context 131072

# Inkling 128K dense
strata-poly --serve --model <inkling-gguf> --max-context 131072

# Swift Qwen4 256K BasinKV (obligatorio --ple-direct para su tabla PLE BF16)
strata-poly --serve --model <swift-iq2_s-00001-of-00002.gguf> --max-context 262144 \
  --expert-profile <packs>/qwen4-swift-iq2_s/expert-profile.txt \
  --basinkv --basinkv-index sphere --basinkv-kv-quant wht_int4 \
  --vram-pool --vram-reserve-mib 256 --ple-direct
```

Para descargar Swift IQ2_S (repo `ukisai/Swift-Qwen4-35B-A3B-GSQ-RCO-GGUF`):
bajar los dos shards `Swift-Qwen4-35B-A3B-GSQ-RCO-IQ2_S-00001-of-00002.gguf` y
`...-00002-of-00002.gguf` (54,3 GB) y verificar sus SHA256 antes de cargar; el
shard 2 es la tabla PLE BF16 (ver Ficha 4). El pack de tokenizer del Qwen4 normal
sirve tal cual. Si se prueba en un servicio de prueba, **parar antes la unidad
del modelo actual** y controlar el arranque con `systemd-run --user` o una unit
con `MemoryHigh=24G`/`MemoryMax=27G`; no lanzarlo con el otro motor vivo.

En la práctica se lanza con `terminal/serve/server.py --engine strata --config
<run-config> --port <puerto>`; el `run-config` lo genera `setup.py`. Los flags
de KV/contexto van en el arranque, **no** por petición: por eso cada flavor es
una config y un proceso distintos.

## Fichas y router

- La ficha JSON de arriba es el contrato que publica el router local en
  `/v1/models` (`card`). El router es **opt-in** y no forma parte de esta receta;
  ver [LOCAL_ROUTER.md](./LOCAL_ROUTER.md).
- La config local del router (unidades, puertos, modelos instalados) **no se
  versiona**: es del equipo. Lo que se guarda aquí son las fichas y los datos
  medidos.
- Solo se publican flavors **medidos**. Una combinación teórica no es una línea
  del selector.

## Pendiente

- Matriz de effort por modelo (latencia, tokens de razonamiento, calidad).
- Gemma 256K como entrada de flavor (ya medido; falta la unidad/config).
- Líneas de flavor de Qwen4 32K/128K (ya medidas; unidades creadas en local).
- Inkling 512K: experimento opcional, no recomendado como default.
- Swift Qwen4: medir prefill/NIAH a 256K y comparar calidad/tono dentro del
  arnés (no es abliterado); bake-off Swift vs actual para distill/annotate del
  sueño queda pospuesto. Decidir si se purga el Qwen4 normal (23 GB) cuando el
  Operador lo confirme.
- Swift Qwen4 + abliterado: se evaluó `SC117/Swift-Qwen4-35B-A3B-abliterated-GSQ-RCO-GGUF`
  (IQ2_S, shard 1 13,39 GB, SHA256 `38a2bb13…`; shard 2 reutiliza el oficial
  `7acac59c…`; tiene parche delta de 2,74 GB sobre el shard 1 oficial). Es
  compatible a nivel de cabecera (`qwen4exp`, 911 tensores, tipos y PLE
  idénticos), pero es una release experimental de terceros con abliteración
  parcial (IQ3_XXS: 24 % rechazo residual en `off`, 10 % `high`, 5 % `xhigh`;
  IQ2_S sin evaluación sensible completa). **Decisión 2026-12-20: quedarse con
  el Swift actual y solo recurrir a este candidato si aparecen rechazos en uso
  real**, o si el repo publica una revisión mejor. No descargado.
