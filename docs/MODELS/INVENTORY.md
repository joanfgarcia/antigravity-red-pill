# Inventario de modelos

> Qué hay en disco, qué tiene ficha, qué tiene carril y qué se ha purgado.
> Regla del Operador: **mantener lo que se usa, y lo que tenga ficha y carril.**
> Distinción clave: **una cosa es la ficha y otra el modelo.** La ficha se queda
> aunque los pesos se purguen; el `.gguf` que no se usa, se va.

---

## Estado vigente — 2026-12-16

Comprobado contra disco, `model_profiles.yaml` + `task_profiles.yaml`,
`model_catalog.yaml`, `configs/jobs/`, `scripts/` (incluidos los bancos),
systemd y procesos vivos. **No hay modelos cargados ahora mismo**: el daemon
`redpill-llm` está activo pero con `loaded_profile=null`; `redpill-local-router`
está activo (sólo enruta, no carga pesos); los `polystrata-qwen4*.service` están
inactivos; la cola de jobs está vacía.

### LLM — pesos y uso

| Tamaño | Archivo / perfil | Uso verificado | Estado |
|---:|---|---|---|
| 6,02 GB | `opt/k2-bench/models/K2-Horizon-7B-Q5_K_M.gguf` · `k2_horizon_7b` | Tareas **annotate**, **minion_tool** y **hub**; catálogo; jobs/bench | **Activo — se queda** |
| 5,58 GB | `Ternary-Bonsai-2.5-27B-PTQ1_0.gguf` · `bonsai_25_27b` + `_distill` + `_instruct` | Tarea **distill** (`bonsai_25_27b_distill`); bench | **Activo — se queda** |
| 5,54 GB | `Ternary-Bonsai-2-27B-PTQ1_0.gguf` · `bonsai_2_27b` | Sin tarea de producción; **bench** (`bench_local` roster, `hub_bakeoff`, `bench_admission`, `bakeoff_bonsai_matrix`, `texture_probe`) y tests | **Sólo banco — revisar si se retira del banco** |
| 5,44 GB | `MiMo-V2.6-Distill-Qwen-9B-Q4_K_M.gguf` · `mimo_v26_9b` | Candidato de catálogo (`local/mimo-v26-9b`), **bench** (`bench_local` roster, `bench_admission`, `minion_ladder`), `scripts/dokime.py`, `voice_probe`, `kv_perplexity_probe` | **Candidato/banco — se queda** |
| 4,98 GB | `granite-4.2-8b-Q4_K_M.gguf` · `granite_4_2_8b` | Tareas **refine**, **validate**, **conversation**, **distill_low**; catálogo; `bench_local` roster | **Activo — se queda** |
| 3,30 GB | `opt/k2-bench/models/Spark-X2.6-4B-Q4_K_M.gguf` · `spark_x2_6_4b` / `_hub` | Cascada `conversational` del catálogo; **bench** por defecto en `bench_memory`/`bench_hard`/`bench_compare`/`bench_minion_runner`, `bench_admission`, `rag_uso`, jobs de bake-off | **Banco/cascada — se queda** |
| 1,86 GB | `Ternary-Bonsai-2-9B-PTQ1_0.gguf` · `bonsai_2_9b` / `_instruct` | Tarea **titles**; calibración de slots; `bonsai_eval` | **Activo — se queda** |
| 2,00 GB | `tiny-aya-water-q4_k_m.gguf` · `tiny_aya_water_chat` | Sin tarea: `titles` pasó a `bonsai_2_9b`; catálogo lo da por retirado; sólo receta vieja y tests históricos | **PURGADO 2026-12-16** (pesos + perfil retirado) |
| 5,80 GB | `Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf` | Cero referencias en perfiles/scripts/configs/jobs/bench | **PURGADO 2026-12-16** |
| 0,86 GB | `mmproj-MiMo-V2.6-Distill-Qwen-9B-f16.gguf` | Cero referencias; visión sin probar | **PURGADO 2026-12-16** |
| 0,59 GB | `Ternary-Bonsai-2.5-27B-mmproj-Q8_0.gguf` | Cero referencias salvo nota «visión, opcional» | **PURGADO 2026-12-16** |
| 0,41 GB | `Ternary-Bonsai-2-2B-PTQ1_0.gguf` | Cero referencias en perfiles/scripts/configs/docs | **PURGADO 2026-12-16** |

**Purga ejecutada el 2026-12-16 (orden del Operador): 9,65 GB liberados** —
4 huérfanos (7,65 GB) + `tiny-aya-water` (2,0 GB). Perfil
`tiny_aya_water_chat` retirado de `model_profiles.yaml`; la receta legacy
`memento_rescore.yaml` ya no lo referencia. El directorio de modelos queda en
~24 GB.

Otros elementos pequeños de `~/.local/share/red-pill/models/` que **se quedan**:
embeddings de Qdrant (393 MB, usados por la memoria), tokenizer `Qwen3-1.7B`
(16 MB, usado por `scripts/harness_cost.py`), licencias/readme/presets y
`mimo_chat_template.jinja` (4 KB, sin referencias; inocuo).

**Decisión del Operador (2026-12-16)**: los dos pesos de Qwen4 de
`PolyStrata-data/models` se quedan por ahora (prueba en curso; si se queda uno
será el abliterated), y `qwen-image-2.1` se queda porque es el generador de
imágenes activo. En la caché de Hugging Face se liberaron ~2,5 GB de dataset
duplicado/regenerable (`datasets/roneneldan___tiny_stories` y `datasets/json`);
se mantienen `hub/models--convaiinnovations--laya` (sidecar Laya activo),
`models--boltuix--bert-emotion` y `datasets--baartmar--nsm_dataset` (usado por
scripts de Frankenswarm).

**Limpieza ejecutada de Frankenswarm (2026-12-16)**: `storage/` pasó de 45 a
26 GB. Purgados: cuarentena `.pt` (2,66 GB), backup pre-BF16, EXP_005/005b,
optimizers/checkpoints duplicados de `nsm_lora` y `translator_lora`, modelos
antiguos `sovereign_school*`/`scale_c*` y todos los `.pt` de
`storage/experiments` (5,37 GB), conservando logs/métricas. Se mantienen intactos
los checkpoints y datasets del frente activo BIT-003/K65P. Neto de la limpieza
del día: **~31 GB** liberados entre modelos Red Pill, caché HF y Frankenswarm.

### Otros modelos fuera de `~/.local/share/red-pill/models/`

| Tamaño | Ubicación | Uso verificado | Estado |
|---:|---|---|---|
| 46 GB | `Documents/IA/PolyStrata-data/models/qwen4-UD-IQ2_XS` (23 GB) + `qwen4-abliterated-UD-IQ2_XS` (23 GB) | `redpill-local-router` activo (puerto 8780) sirve ambos sabores: el **normal es `default_model`**; el **abliterado** es flavor configurado (y tiene receta/resultados de A/B del 13-dic). `polystrata-qwen4*.service` están `disabled`/inactivos, se arrancan bajo demanda | **Ambos se quedan** (decisión del Operador 2026-12-16; si algún día se queda uno, será el abliterated) |
| 56,5 GB | `Documents/IA/PolyStrata-data/models/swift-Qwen4-35B-A3B-IQ3_XXS` (15,54 GB pesos + 40,96 GB tabla PLE BF16 por hardlink) | Servido por `redpill-local-router` como `qwen4-35b-a3b-swift-gsq-rco-iq3_xxs` (unidad `polystrata-qwen4-swift.service`, puerto 8089, `--ple-direct`); NIAH 32K/128K/256K PASS y benchset 5/5 (2026-12-28); ficha en `docs/TECHNICAL/LOCAL_MODELS_RECIPE.md` Ficha 4 | **Se queda como candidato experimental** (no abliterado); IQ2_S (54,3 GB) descartado y borrado el 2026-12-28; Qwen4 normal pendiente de decisión de purga |
| 15 GB | `opt/red-pill-custom-image-models/qwen-image-2.1/` (4 componentes) | Único modelo de imagen de `media_profiles.yaml` (`qwen_image_2_1_turbo`), rutas y `model_manifest.json` activos; sin proceso cargado ahora | **Configurado; se queda** (decisión del Operador 2026-12-16) |
| 2,4 GB | `~/.cache/huggingface/` (hub 2,35 GB + 0,05 GB datasets) | Tras limpieza 2026-12-16: hub = `models--convaiinnovations--laya` (sidecar activo), `models--boltuix--bert-emotion` (Red Pill) y `datasets--baartmar--nsm_dataset` (scripts Frankenswarm); sin blobs huérfanos | **Se queda lo útil; datasets duplicados/regenerables purgados** |
| 26 GB | `Documents/IA/frankenswarm/storage/` | Limpieza 2026-12-16: 45→26 GB. Conserva `bit003_*`, `cata*`/`cont`/`div`/`lex*`/`stage0*`, datasets canónicos y adapters LoRA finales | **Fuera del elenco Red Pill; auditoría de BIT realizada** |

No hay duplicados reales detectados por `scripts/storage_check.py` en sus raíces
por defecto. Los servicios y procesos actuales no tienen ningún modelo LLM cargado
en VRAM (`nvidia-smi`: sólo 148 MiB del daemon).

---

## Histórico — estado 2026-10-29

> Lo que sigue es el inventario de octubre de 2026, conservado como histórico de
> las purgas de entonces. Las cifras y perfiles de esta sección están
> **desactualizados**; el estado vigente es el de arriba.

Ámbito histórico: modelos LLM en `~/.local/share/red-pill/models/`. Los de media
(`media_profiles.yaml`) quedaban pendientes de revisión.

---

## Purgado el 2026-10-29

| Modelo | GB | Motivo |
| --- | ---: | --- |
| `Falcon3-10B-Instruct-1.58b-i2_s` | 4,0 | Pruebas de NPU, obsoleto. Cero referencias en perfiles, carriles o systemd. Hay otros modelos que sí funcionan en la NPU |
| `Mistral-Nemo-Instruct-2407-Q3_K_M` | 6,1 | Modelo 2407 (>2 años), sin ficha ni carril, bajado para un test en agosto. **La ficha `mistral_nemo_12b` se conserva** con `weights_purged: 2026-10-29` |
| `falcon3-10b-instruct-1.58bit-V2.gguf` | 0 | Symlink colgando hacia `3rdparty/BitNet-1.58b/models/` (destino inexistente desde antes; rompía herramientas que hacían `stat`) |
| `Piaget-8B-Q4_K_M` | 5,0 | Probado como contraste de destilación; sin perfil, sin carril, sin job |
| `Beck-8B-Q4_K_M` | 5,0 | Íd., sólo citado por `distiller_bakeoff.py` |
| `qwen2.5-coder-7b-instruct` | 4,7 | Probado como contraste; modelo antiguo. **Ficha `coder_heavy` conservada** con `weights_purged` |
| `DeepSeek-R1-Distill-Qwen-7B` | 4,7 | Probado como contraste; sin perfil ni carril |
| `gemma-4-E4B-it-Q4_0` | 4,6 | Probado en bench de herramientas; sin perfil ni carril |

**Neto: −32,0 GB** (84 GB → 52 GB en el directorio de modelos).

Nota sobre reactivación: los perfiles conservados llevan `weights_purged` con el repo de
origen. Un modelo sin perfil se recupera re-descargando su GGUF; si vuelve a hacer falta
para un banco de pruebas, se le crea ficha **antes** de bajarlo.

**FastFlowLM ≠ Bonsai.** FastFlowLM es el backend NPU (AMD XDNA2) de los perfiles
`npu_qwen3_small` / `npu_qwen3_large`. `bonsai_2_27b` corre en GPU con el fork
`llama_cpp_prism`.


Reactivar Mistral: re-descargar `mradermacher/Mistral-Nemo-Instruct-2407-GGUF` (Q3_K_M);
el perfil ya está completo.

---

## Estado por modelo

`carril` = tarea que lo enruta en `task_profiles.yaml`. `uso` = citado por jobs o
scripts. `ficha` = `docs/MODELS/<perfil>/README.md`.

| MB | Perfil | Carril | Ficha | Uso | Veredicto |
| ---: | --- | --- | :-: | :-: | --- |
| 6.169 | `qwen35_9b` | — | no | sí | se queda (sin carril) |
| 5.947 | `bonsai_2_27b` | — | no | sí | **se queda — medido 2026-10-29, ver abajo** |
| 5.348 | `granite_4_2_8b` | distill, refine, converse | no | no | se queda (carril) |
| 5.348 | `granite_8b` | distill, annotate, refine | **sí** | sí | **se queda** (modelo de referencia) |
| 5.028 | — (sin perfil) | — | no | sí | citado por un bench; sin carril |
| 5.028 | — (sin perfil) | — | no | sí | citado por un bench; sin carril |
| 5.028 | `qwen3_8b` | — | no | sí | se queda (sin carril) |
| 4.921 | `hermes_8b` | — | no | sí | se queda (sin carril) |
| 4.683 | — (sin perfil) | — | no | sí | citado por un bench; sin carril |
| 4.683 | — (sin perfil) | — | no | sí | citado por un bench; sin carril |
| 4.591 | — (sin perfil) | — | no | sí | citado por un bench; sin carril |
| 4.368 | `samantha` | — | no | sí | se queda (sin carril) |
| 2.492 | `phi_mini` | — | no | sí | se queda (sin carril) |
| 2.490 | `gemma_3_4b` | — | no | sí | se queda (sin carril) |
| 2.244 | `granite_4_2_3b` | validate | no | no | se queda (carril) |
| 2.144 | `tiny_aya_water` | distill, refine | no | no | se queda (carril) |
| 2.144 | `tiny_aya_global` | — | no | sí | se queda (sin carril) |
| 2.100 | `granite_3b` | distill | no | sí | se queda (carril) |
| 2.019 | `llama_32_xdna` | — | no | sí | se queda (NPU/XDMA) |
| 1.915 | `smollm3_3b` | — | no | sí | se queda (sin carril) |

---

## Lo que el inventario deja al descubierto

1. **35 perfiles, 5 con carril.** La base de modelos es mucho más grande que la
   tabla de enrutado. Un perfil sin carril no se usa nunca: o se le asigna tarea,
   o su peso es disco parado.
2. **Cinco modelos sin perfil** (Piaget, Beck, qwen2.5-coder, DeepSeek-R1, gemma-4):
   sólo aparecen en scripts de bench como candidatos. Un banco de pruebas no es uso.
3. **Una sola ficha real**: `granite_8b`. La KB de `docs/MODELS/` nació hoy y cubre
   2 modelos de 35.
4. Los modelos de media están fuera de esta contabilidad a propósito.

## Pendiente de decisión

- `bonsai_2_27b` (5,9 GB) — sin uso, sin carril, sin ficha.
- Los cinco sin perfil (~24 GB) — ¿se les da ficha y carril, o se purgan?
- Revisión de media (~21,5 GB) cuando el Operador lo indique.
- Los dos K2 en staging (`opt/k2-bench`, 15 GB): se quedan mientras dure la
  evaluación del destilador; el 7B `Q4_K_M` se purgará si gana `Q5_K_M`.

---

## `bonsai_2_27b` — medido el 2026-10-29 (no se purga)

Ternario 27B (PTQ1_0), GPU con el fork `llama_cpp_prism`. **Estaba marcado como
candidato a purga por no tener carril**; la medición dice lo contrario.

**Límites** (RTX 5070 8 GB, 5.536 MiB de pesos):

| KV | `n_ctx` máximo | Predicho por perfil |
| --- | ---: | --- |
| f16 | 24.576 (32.768 OOM) | 64 KiB/token → confirma el techo del perfil |
| q8_0 | **49.152** | 34 KiB/token |
| q4_0 | **65.536** (98.304 OOM) | 18 KiB/token |

**BENCHSET** (n=3, mismos prompts y validadores):

| Probe | reasoning off | thinking on (budget 4096) |
| --- | :-: | :-: |
| `contract_entidades` | **3/3** | **3/3** |
| `contract_decision` | 3/3 | 3/3 |
| `contract_genero` | 3/3 | 3/3 |
| `needle_8k` | 3/3 | 3/3 |
| `synthesis_es` | 2/3 | 2/3 |
| **Total** | **14/15** | **14/15** |
| Latencia (`entidades`) | **7,4 s** | 51,0 s (**6,9×**) |

**Hallazgo:** el razonamiento **no paga** en esta tarea — misma puntuación, 7× más
lento. Para el ciclo de sueño (cientos de sesiones) es la diferencia entre horas y
una noche entera. Carril del destilador: `reasoning off`.

**Posición en el elenco** (mismo BENCHSET):

| Modelo | Puntuación | Deixis | Ventana `q4_0` |
| --- | :-: | :-: | ---: |
| K2-Horizon-7B `Q5_K_M` | 15/15 | 3/3 | 40.960 |
| **`bonsai_2_27b`** | **14/15** | **3/3** | **65.536** |
| K2-Horizon-3.7B | 13/15 | 1/3 | 98.304 |
| `granite_8b` (titular) | 12/15 | 3/3 | 49.152 |

Es el único del elenco con **deixis perfecta y 65K de ventana a la vez**, y el
candidato más fuerte para sustituir a granite como destilador. Ficha:
[`bonsai_2_27b`](bonsai_2_27b/README.md).

---

## Fichas retiradas del registro (2026-11-23)

Regla aplicada: **la información se queda en el repo; la ficha muerta sale del
registro.** Una ficha que apunta a pesos inexistentes y no aporta medidas ni
notas solo ensucia `model_profiles.yaml`. Lo que valía se documenta aquí.

| Ficha | Modelo / base | Licencia | Por qué sale | Qué se conserva |
| --- | --- | --- | --- | --- |
| `mistral_nemo_12b` | Mistral-Nemo-2407 Q3_K_M | Apache-2.0 | Pesos purgados 2026-10-29; sin carril | Bake-off de prompts y trampa de plantilla (abajo) |
| `falcon` | Falcon3-10B-Instruct-1.58bit | Apache-2.0 | Pesos no presentes; sin carril | Medidas por backend en `runtimes.yaml → llama_cpp_bitnet.variants` |
| `coder_heavy` | Qwen2.5-Coder-7B Q4 | Apache-2.0 | Pesos purgados 2026-10-29; contraste sin uso | Solo el motivo y el repo de origen |
| `coder_light` | Qwen2.5-Coder-1.5B Q4 | Apache-2.0 | Sin pesos, sin notas | — |
| `telemetry` | BitNet-2B-4T | MIT | Sin pesos, sin carril | — |
| `npu_qwen3_small` | Qwen3-0.6B-NPU2 | Apache-2.0 | Modelo no instalado | — |
| `npu_qwen38_27b` | Qwen3.8-27B-NPU2 | Apache-2.0 | Modelo no instalado | Medida NPU del bloque 35B (abajo) |
| `npu_gpt_oss_20b` + `_ctx16k`, `_low`, `_low16k`, `_t02_lowbig`, `_t02_medbig`, `_t02_lowsmall`, `_2phase` | gpt-oss-20B-NPU2 | Apache-2.0 | Modelo no instalado | Solo los nombres de las variantes probadas |
| `npu_gemma4_12b` | Gemma4-12B-IT-NPU2 | sin declarar | Modelo no instalado | Capacidad declarada: vision + audio |

### Detalle que valía la pena

**`mistral_nemo_12b`** — bake-off de prompts 2026-08-13: **MODE B 3/3**, sin la
fuga a primera persona en inglés del MODE A. El GGUF de `mradermacher` trae una
plantilla Jinja con `selectattr("tool_calls")` que hay que respetar. Para
reactivarlo: re-descargar `mradermacher/Mistral-Nemo-Instruct-2407-GGUF` (Q3_K_M);
la ficha que había aquí era la fuente de esta nota.

**`falcon`** — las medidas viven en el registro de runtimes (RFC-HARNESS-003),
no en la ficha: `llama_cpp_bitnet.variants` → `cuda` 23,0 tok/s · `vulkan_radeon`
4,83 · `cpu` 12,87 · `npu` **incompatible** (XDNA2 no soporta ternario 1.58-bit).
El build BitNet sigue en `3rdparty/BitNet-1.58b/`.

**`npu_qwen38_27b` y familia NPU** — nota del barrido 2026-10-08: el bloque
`Qwen3.6-35B-A3B MoE` (35B totales / 3B activos) ocupa **20,6 GB de RAM** y da
**14,5-17,6 t/s** de decode tras un re-pull limpio; su uso habitual queda
**diferido a ampliación a 64/128 GB**. Los tres perfiles NPU que sí tienen pesos
(`npu_qwen3_large`, `npu_qwen35_9b`, `npu_qwen36_moe_35b`) se mantienen.

**`npu_gpt_oss_20b*`** — las ocho variantes (`ctx16k`, `low`, `t02_*`, `2phase`)
eran configuraciones de tuning de FLM; **no hay medidas registradas** de ninguna,
así que no hay nada que preservar salvo la constancia de que se probaron.

### Pesos purgados el 2026-11-23

- `K2-Horizon-7B-Q4_K_M.gguf` (5,6 G) y `K2-Horizon-3.7B-Q4_K_M.gguf` (3,2 G):
  quants sin ficha ni uso (el titular del carril es el Q5). Se recuperan del
  repo de IFM si hiciera falta.
- **NPU**: `Qwen3.6-35B-A3B-NPU2` (21 G), `Qwen3.5-9B-NPU2` (7,7 G) y
  `Qwen3-8B-NPU2` (5,6 G). Sus tres fichas (`npu_qwen36_moe_35b`,
  `npu_qwen35_9b`, `npu_qwen3_large`) se retiran del registro; la medida del
  bloque 35B queda conservada arriba. El backend `flm` y el provider NPU siguen
  instalados: solo se han ido los pesos.
- Embedder inglés antiguo `sentence-transformers/all-MiniLM-L6-v2` (el activo es
  el ONNX multilingüe de Qdrant).

**Neto: −42,8 G** (274 → 316 G libres). El registro queda con **6 perfiles**,
todos con pesos: `granite_4_2_8b`, `k2_horizon_7b`, `spark_x2_6_4b(_hub)`,
`bonsai_2_27b`, `mimo_v26_9b`.
