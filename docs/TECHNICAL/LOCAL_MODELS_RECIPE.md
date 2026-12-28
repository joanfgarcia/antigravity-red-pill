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

## Estado de instalación (2026-12-29)

En este equipo está instalado **Swift Qwen4-35B-A3B GSQ-RCO IQ3_XXS abliterated
(SC117)** —56,5 GB en disco, 2 ficheros; el shard 1 se reconstruyó desde el
shard 1 oficial + delta BPDELTA1 y el shard 2 PLE BF16 es un hardlink del pack
original— y es el único Qwen4 del router. El **2026-12-29** se purgaron el
resto de sabores Qwen4: UD-IQ2_XS normal (23 GB), UD-IQ2_XS abliterated (23 GB)
y el shard 1 del Swift IQ3_XXS oficial (15,5 GB; el shard 2 compartido sigue
vivo por el hardlink del abliterated), además de sus unidades, configs y
entradas de catálogo (~61,5 GB liberados). La abliterated se midió antes de
adoptarla: admisión 3/3, BENCHSET v1 5/5, `bench_suite` Dokimé 15/15 y
`bench_annotate` 10 notas en 42,3 s, sin regresión frente al IQ3_XXS oficial.
Ficha histórica del IQ2_S y del UD-IQ2_XS en Fichas 1 y 4: **probados y
descartados**.

Desde el 2026-12-29 el router también sirve **Fermion Neutrino-2** (runtime
`fermion-research` 0.3.45 en venv propio, pesos 4,8 GB en `~/.fermion/models/`,
unidad `redpill-neutrino2.service`, puerto 8010, 65K). **Gemma 4 (14 GB) e
Inkling 2 Mini (13 GB) se purgaron** el 2026-12-11 para recuperar disco tras
medirlos; sus fichas siguen aquí como referencia. **Loyal Puli 1.5 (7,1 GB),
Dory 2.0 (4,1 GB) y Zaya 1.5 (5,3 GB)** están descargados y medidos (ver
`planner/research/local_models_wave_20261228/RESULTADOS.md` en el desk); Puli
se conserva tras recuperar contexto a 131K con `-b 512 -ub 128`.

Los run-configs y las unidades retiradas quedaron archivados en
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

## Ficha 1 — Qwen4-35B-A3B UD-IQ2_XS (PURGADO 2026-12-29 — ficha histórica)

> **Nota:** modelo probado y descartado. Sus pesos (normal y abliterado) se
> borraron el 2026-12-29 junto con los flavors 32K/128K; la ficha se conserva
> como referencia de medidas.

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

## Ficha 4 — Swift Qwen4-35B-A3B GSQ-RCO IQ3_XXS abliterated SC117 (adoptado 2026-12-29)

Fine-tune de **ukisai** Swift sobre Qwen4-35B-A3B con el parche binario de
**abliteración SC117** (BPDELTA1 sobre el shard 1 oficial: 78 writers
residuales de capas 8–33; Apache-2.0; shard 2 PLE BF16 idéntico al oficial por
hardlink). Sustituye desde el **2026-12-29** al Swift IQ3_XXS oficial y a todos
los sabores Qwen4 UD-IQ2_XS (todos probados y purgados). Misma arquitectura
`qwen4exp` y mismo tokenizer (41 bloques, 256 expertos, 8 activos, 912
tensores en 2 shards).

> **Ficha histórica del Swift IQ3_XXS oficial / IQ2_S**: el shard 1 oficial se
> borró al purgar los sabores Qwen4 el 2026-12-29 (el shard 2 sobrevive por el
> hardlink del abliterated); IQ2_S se borró el 2026-12-28.

| Campo | Valor |
|---|---|
| Repo | `SC117/Swift-Qwen4-35B-A3B-abliterated-GSQ-RCO-GGUF` (base `ukisai` IQ3_XXS + delta `official-to-abliterated.bpdelta1` 3,08 GB) |
| Descarga | shard 1 reconstruido: 15,54 GB (SHA256 `8e7af667…0f42b5`) · shard 2: 40,96 GB por hardlink · **total 56,5 GB** |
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

- El **tokenizer** vive ahora en `packs/qwen4-swift-iq3_xxs-abliterated/tokenizer`
  (copiado del pack UD-IQ2_XS antes de purgarlo; misma familia/vocab `qwen4exp`).
- El **expert-profile** vive en `packs/qwen4-swift-iq3_xxs-abliterated/expert-profile.txt`;
  el motor lo reescribe con el uso real. No es un requisito duro.
- SHA256 verificados: shard 1 abliterated `8e7af667…0f42b5`; shard 2 `7acac59c…f70ad49`.
- Run-config persistente: `terminal/strata-swift-iq3_xxs-abliterated-256k.json`
  (unidad `polystrata-qwen4-swift.service`, puerto 8089).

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
  "id": "qwen4-35b-a3b-swift-gsq-rco-iq3_xxs-abliterated",
  "quantization": "GSQ-RCO-IQ3_XXS abliterated SC117",
  "context": 262144,
  "max_output": 16384,
  "capabilities": {"tools": true, "vision": false, "reasoning": true},
  "effort": {"values": ["off", "low", "high", "xhigh"], "default": "high",
             "note": "medium se mapea a high"},
  "role": "principal",
  "flavor": {"kv": "basinkv", "index": "sphere", "kv_quant": "wht_int4",
             "vram_pool": true, "vram_reserve_mib": 512, "ple_direct": true},
  "measured": {"prompt_tokens": 239967, "prefill_tps": 487.1,
               "decode_tps": 95.4, "vram_gib": 7.3,
               "ram_pinned_mib": 1452, "ram_cgroup_gib": 19.1,
               "niah": true,
               "note": "medido 2026-12-28/29: admisión 3/3, BENCHSET 5/5, suite Dokimé 15/15, annotate 10 notas/42,3 s; VRAM 7,24 GB; NIAH 256K heredado del IQ3_XXS"}
}
```

## Ficha 5 — Fermion Neutrino-2 (runtime Fermion, en router desde 2026-12-29)

Modelo looped de 26,4B sobre Inkling-2-Mini, pesos empaquetados **4,80 GB**
(`neutrino-2-server.weights` + draft 131 MB) en `~/.fermion/models/`. Runtime
oficial **Fermion** (`fermion-research` 0.3.45 en
`~/.local/share/red-pill/venvs/fermion-research`), no GGUF/llama.cpp. Licencia
**Fermion Community 1.1**: uso personal/investigación gratis; comercial para
empresas >1M USD.

| Campo | Valor |
|---|---|
| Arranque | `fermion serve neutrino-2 --ctx 65k --host 127.0.0.1 --port 8010 --served-model-name neutrino-2` |
| Unidad | `redpill-neutrino2.service` (disabled; la arranca `redpill-local-router` bajo demanda) |
| Contexto servido | 65.536 (Fermion-KV 4-bit; el modelo soporta 131K) |
| VRAM | ~6,0-6,9 GB (medido 6.934 MiB de pico en ronda) |
| Admisión / BENCHSET / Dokimé | **3/3 · 5/5 · 15/15** (28-dic/29-dic) |
| `bench_annotate` | 17 llamadas, 9 notas, 0 truncados, 0 JSON inválido, 115,5 s |
| NIAH | PASS 32K (28k reales) y 65K (62,8k reales) |
| A/B producción | 5/5 a 3,5 s/prueba vs Bonsai 2.5 distill 5/5 a 8,9 s (síntesis 6/8 ambos); vs Horizon 7B annotate 40,6 s/10 notas/1 JSON inválido |

Para bind fuera de loopback exige `--api-key` (en el router va por
`127.0.0.1`, sin clave). **No** es un runtime llama.cpp: no entra en
`model_profiles.yaml`; su ficha vive en `local_router.json` y aquí.

## Ficha 6 — Loyal Puli 1.5 30B PTQ1_G (en router desde 2026-12-29)

Modelo ternario sobre Muse Glimmer 1.5 30B (dense, 52 capas), 131K nativos, tools
y thinking. Pesos **`Loyal-Puli-1.5-30B-PTQ1G.gguf`** (7,60 GB, repack CUDA
bit-exacto del `TQ1_G` oficial, 1,8125 bpw) en
`~/.local/share/red-pill/models/puli1.5-30b/`; build fork
`opt/llama.cpp-puli` (`ptq1_g-muse-glimmer` @ `3ec6b614d`). Licencia: base
Apache-2.0 + modificaciones de Loyal bajo **NAL v1.0** (revisar restricciones
antes de uso externo; Anthropic excluida).

| Campo | Valor |
|---|---|
| Unidad / puerto | `redpill-puli15.service` / 8112 (disabled; la arranca el router) |
| Router id | `puli-1.5-30b-ptq1g` |
| Arranque | `llama-server -m …-PTQ1G.gguf --alias puli-1.5-30b-ptq1g -c 131072 -ngl 99 -np 1 --jinja -ot token_embd=CPU --load-mode none -fa on -ctk q4_0 -ctv q4_0 -b 512 -ub 128 --chat-template-kwargs '{"reasoning_effort":"low"}'` |
| Contexto / KV | **131.072** · KV q4_0 · `token_embd` en CPU · `-np 1 -b 512 -ub 128` |
| VRAM | 7,28 GB tras carga a 131K (7.440 MiB pico en NIAH) |
| Effort | `low` por defecto (el template no cierra el thinking con `off`/budget 0 y devuelve `content` vacío) |
| Ronda 28/29-dic | Admisión **3/3** · BENCHSET v1 **4/5** (falla `no_2nd` en entidades) · `bench_suite` Dokimé **14/15** (falla t12 «función más larga») · `bench_annotate` **8 notas / 92,2 s / 0 truncados / 0 JSON inválido** · NIAH PASS 20,4k/30,5k/40,6k/60,9k/**101,3k** tokens reales |
| Velocidad | prefill ~426 t/s (101k en 237,7 s); decode ~43 t/s (corto, effort low) |

**Trampa del contexto:** el KV de 131K cabe de sobra en 8 GB; el OOM a 32K/65K
venía del **grafo de cómputo** con `-b 2048 -ub 512` (y 4 slots). Con
`-np 1 -b 512 -ub 128` el contexto sube de 16K a **131K** sin tocar offload.
Conservado para pruebas de conversación.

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

# Swift Qwen4 abliterated SC117 256K BasinKV (obligatorio --ple-direct para su tabla PLE BF16)
strata-poly --serve --model <swift-iq3_xxs-abliterated-00001-of-00002.gguf> --max-context 262144 \
  --expert-profile <packs>/qwen4-swift-iq3_xxs-abliterated/expert-profile.txt \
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
- ~~Qwen4 32K/128K y UD-IQ2_XS~~: purgados el 2026-12-29; ficha histórica arriba.
- Inkling 512K: experimento opcional, no recomendado como default.
- Swift abliterated SC117: adoptada el 2026-12-29. Falta medir el rechazo
  residual en uso real (SC117 declara 24 % `off`, 10 % `high`, 5 % `xhigh`) y
  comparar el tono dentro del arnés con Dokimé.
- Puli 1.5: recuperado a **131K** con `-np 1 -b 512 -ub 128 -ctk q4_0 -ctv q4_0`
  (el OOM a 32K/65K venía del grafo de cómputo con `-b 2048 -ub 512`, no del
  KV). NIAH PASS hasta **101.287 tokens reales** (target 122.880, 512 tok de salida, 237,7 s); VRAM 7,28 GB tras carga a 131K.
- Dory 2.0 (4,1 GB) y Zaya 1.5 (5,3 GB): medidos (Dory 3/5 benchset y 11/15
  Dokimé; Zaya 3/5 y 14/15, 1,4 s/prueba); decisión de conservar o purgar
  pendiente del Operador.
- Neutrino-2 vs producción: en BENCHSET v1 empata 5/5 con Bonsai 2.5 distill
  (síntesis 6/8 ambos) siendo ~2,5× más rápido; en `bench_annotate` es más
  lento que Horizon 7B (115,5 s/9 notas vs 40,6 s/10 notas/1 JSON inválido).
  Antes de cambiar titulares de `distill`/`annotate`, probar con el flujo real
  de producción (notas/calidad, no solo coste).
- Swift Qwen4 abliterated — opciones revisadas (2026-12-28): había varias
  opciones de terceros, todas Apache 2.0 y experimentales; la adoptada es SC117:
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
