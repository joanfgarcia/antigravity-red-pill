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

## Estado de instalación (2026-12-28)

En este equipo están instalados **Qwen4-35B-A3B** normal y abliterado (23 GB
cada uno, 2 shards cada pack) y, desde el 2026-12-28, **Swift Qwen4-35B-A3B
GSQ-RCO IQ3_XXS** (56,5 GB en disco, 2 ficheros; el shard 2 PLE es el mismo
inodo por hardlink que usaba el antiguo IQ2_S). El **Swift IQ2_S (54,3 GB) se
descartó el 2026-12-28**: se borraron sus pesos y pack al adoptar IQ3_XXS; el
UD-IQ2_XS normal/abliterado se queda de momento. El router los sirve bajo demanda;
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

## Ficha 4 — Swift Qwen4-35B-A3B GSQ-RCO IQ3_XXS

Fine-tune de **ukisai** sobre Qwen4-35B-A3B: destilado para razonar más corto
(la ficha del autor reporta ~-54 % de tokens de pensamiento con benchmark igual
o mejor). **No es abliterado.** Misma arquitectura `qwen4exp` y mismo tokenizer
que Qwen4 (41 bloques, 256 expertos, 8 activos, 912 tensores en 2 shards).
Adoptado el **2026-12-28** en lugar de IQ2_S (medido a 32K/128K/256K y con el
benchset local; ver más abajo).

| Campo | Valor |
|---|---|
| Repo | `ukisai/Swift-Qwen4-35B-A3B-GSQ-RCO-GGUF` (tier `IQ3_XXS`) |
| Descarga | shard 1: 15,54 GB · shard 2: 40,96 GB · **total 56,5 GB** (shard 2 idéntico al de IQ2_S: SHA256 `7acac59c…`) |
| Contexto nativo | 1.048.576 (se arranca a 262.144 como los demás) |
| RAM/cgroup | **19,1 GB de pico medido** en NIAH 32K/128K/256K (límite 24G high / 27G max; estimación inicial ~21,5 GB) |
| VRAM | ~7,3 GB observado (el resto de expertos va a RAM pinned) |
| Cuantización | GSQ-RCO-IQ3_XXS (mezcla mixta, 3,25 bpw) |
| KV | BasinKV `sphere/wht_int4` (mismo que Qwen4) |

### La trampa: el shard 2 es la tabla PLE, no un n-gram opcional

El shard 2 **no es un aditivo que se pueda ignorar**: es un único tensor
`per_layer_token_embd.weight` `[128 × 160.003.584]` en **BF16** (40,96 GB), la
tabla PLE que `qwen4exp` consulta por n-grama. El pack normal/abliterado tiene
exactamente el mismo tensor, pero cuantizado a IQ2_XS: ocupa 11,52 GB (por eso
su pack completo pesa 24,5 GB). De ahí que Swift ocupe 56,5 GB en total pese a
que su shard de pesos (15,54 GB) sea casi igual que el del abliterado (12,95 GB).
El shard 2 es el mismo fichero que usaba IQ2_S: al adoptar IQ3_XXS se conservó
por hardlink (`7acac59c…f70ad49`, idéntico al `ngram/Qwen4-35B-A3B-ngram-BF16.gguf_file`).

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
- El **expert-profile** vive en `packs/qwen4-swift-iq3_xxs/expert-profile.txt`
  (sembrado con una copia del de Qwen4); el motor lo reescribe con el uso real.
  No es un requisito duro.
- SHA256 verificados: shard 1 `f16bc2bd…3ec1a8c`; shard 2 `7acac59c…f70ad49`.

### Medido (2026-12-28)

Run-config: `--max-context 262144 --basinkv --basinkv-index sphere
--basinkv-kv-quant wht_int4 --vram-pool --vram-reserve-mib 512 --ple-direct`.
GPU libre al arrancar; carga 8,5 s; 3.613/10.496 expertos en VRAM (3,9 GiB);
VRAM pool 3.952 MiB; ~7,3 GB observado; 14 hilos de CPU; cgroup pico 19,1 GB.

| Prueba | Prompt | Prefill | Decode | Resultado |
|---|---:|---:|---:|---|
| NIAH 32K | 32.006 | 1.460,8 t/s (21,9 s) | 99,9 t/s | PASS |
| NIAH 128K | 128.007 | 760,6 t/s (146,8 s; 16.384 reusados) | 86,8 t/s | PASS |
| NIAH 256K | 239.967 | 487,1 t/s (404,4 s; 43.008 reusados) | 95,4 t/s | PASS |
| BENCHSET local v1 (quick) | — | — | — | **5/5** (síntesis 7/8 hechos) |

Comparado con IQ2_S en las mismas condiciones: IQ2_S 32K prefill 1.635,0 t/s /
decode 125,5 t/s y benchset 5/5 (síntesis 6/8 hechos); IQ3_XXS es ~10-15 % más
lento en prompt corto y no se discrimina en este benchset. El 256K completo de
IQ3_XXS se midió con 43K de prefijo reutilizado; los resultados detallados y
scripts están en el desk (`planner/research/strata_polystrata/iq3_xxs_20261228/`).

**Lectura:** IQ3_XXS mantiene el contexto largo (NIAH PASS hasta 256K) con la
misma mecánica `--ple-direct` y un pico de memoria algo menor que IQ2_S;
calidad equivalente en el benchset sintético. **Decisión 2026-12-28: adoptar
IQ3_XXS, descartar IQ2_S**; medir calidad más dura o rutas abliterated queda
como siguiente paso separado.

### Ficha para el selector

```json
{
  "id": "qwen4-35b-a3b-swift-gsq-rco-iq3_xxs",
  "quantization": "GSQ-RCO-IQ3_XXS",
  "context": 262144,
  "max_output": 16384,
  "capabilities": {"tools": true, "vision": false, "reasoning": true},
  "effort": {"values": ["off", "low", "high", "xhigh"], "default": "high",
             "note": "medium se mapea a high"},
  "role": "experimental",
  "flavor": {"kv": "basinkv", "index": "sphere", "kv_quant": "wht_int4",
             "vram_pool": true, "vram_reserve_mib": 512, "ple_direct": true},
  "measured": {"prompt_tokens": 239967, "prefill_tps": 487.1,
               "decode_tps": 95.4, "vram_gib": 7.3,
               "ram_pinned_mib": 1452, "ram_cgroup_gib": 19.1,
               "niah": true,
               "note": "medido 2026-12-28: NIAH PASS 32K/128K/256K; benchset 5/5; carga 8,5 s"}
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
strata-poly --serve --model <swift-iq3_xxs-00001-of-00002.gguf> --max-context 262144 \
  --expert-profile <packs>/qwen4-swift-iq3_xxs/expert-profile.txt \
  --basinkv --basinkv-index sphere --basinkv-kv-quant wht_int4 \
  --vram-pool --vram-reserve-mib 512 --ple-direct
```

Para descargar Swift IQ3_XXS (repo `ukisai/Swift-Qwen4-35B-A3B-GSQ-RCO-GGUF`):
bajar `Swift-Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf` (15,54 GB) y
`...-00002-of-00002.gguf` (40,96 GB; SHA256 `7acac59c…`, idéntico al de IQ2_S y
al `ngram` BF16 del repo) y verificar sus SHA256 antes de cargar
(`f16bc2bd…` / `7acac59c…`). El pack de tokenizer del Qwen4 normal sirve tal
cual. Si se prueba en un servicio de prueba, **parar antes la unidad del modelo
actual** y controlar el arranque con `systemd-run --user` o una unit con
`MemoryHigh=24G`/`MemoryMax=27G`; no lanzarlo con el otro motor vivo.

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
- Swift Qwen4 IQ3_XXS: NIAH 32K/128K/256K y benchset local medidos el
  2026-12-28 (PASS, 5/5); queda comparar carácter/tono dentro del arnés (no es
  abliterado) y el bake-off Swift vs actual para distill/annotate del sueño.
  Decidir si se purga el Qwen4 normal (23 GB) cuando el Operador lo confirme.
- Swift Qwen4 + abliterado (revisado 2026-12-28): hay varias opciones de
  terceros, todas Apache 2.0 y experimentales:
  - `SC117/Swift-Qwen4-35B-A3B-abliterated-GSQ-RCO-GGUF` (transplante de 78
    tensores; IQ3_XXS 15,54 GB + shard2 oficial reutilizable; delta BPDELTA1
    de 3,08 GB reconstruible desde el shard1 oficial). Evaluación propia:
    KLD macro 0,036; rechazo residual `off` 24 %, `high` 10 %, `xhigh` 5 %
    (`xhigh` recomendado); IQ2_S/IQ3_S sin eval sensible completa.
  - `OS-Software/Swift-Qwen4-35B-A3B-Uncensored-Heretic-GGUF` (pipeline
    Heretic v3 sobre Swift BF16: 44 proyecciones, 0/40 expertos y 0/30 MTP
    tocados; reporta 207/208→3/208 rechazos y MMLU 81,70→81,45 % en
    UD-Q4_K_XL; tiene GSQ-RCO IQ3_XXS 15,54 GB + PLE IQ4_NL 11,52 GB).
  - `CreeJee/Swift-Qwen4-35B-A3B-Heretic-Multilingual-Fix-GGUF` (merge
    Heretic + langleak-fix + Multilingual-Fix v3.2; IQ3_XXS 16,19 GB + PLE
    IQ4_NL 11,52 GB, con verificaciones; sin eval independiente de español).
  - Otras vías (mradermacher, Plebestrian, IsValorum, LiberShift) son
    cuantizaciones pesadas o variantes de terceros; no descargadas.
  Decisión 2026-12-20 (IQ2_S, SC117): quedarse con el Swift no abliterado y
  recurrir a un abliterado solo si aparecen rechazos en uso real. Pendiente de
  decisión del Operador si se prueba IQ3_XXS abliterado y con qué variante.
