# Nanbeige4.3-3B — ficha y medidas

> **No admisible como sustituto de K2 en `annotate`**: mejora de voz con prompt
> limpio + recordatorio, pero falla dejixis en el contrato («brindo contigo»),
> rinde menos notas finales que K2 tras dedup y aún inventa sentimientos o
> meta-narra. **Pesos purgados el 2026-12-16**; esta ficha se conserva.

Modelo compacto de Nanbeige, orientado a agente/tool-calling (coding/SWE,
búsqueda web, oficina y razonamiento). **3B parámetros non-embedding** (4,17B
contando embeddings), **Looped Transformer** construido sobre Nanbeige4.2-3B
mediante On-Policy Distillation del Nanbeige4.3-33B. Contexto declarado 512K.

- Repo: <https://huggingface.co/Nanbeige/Nanbeige4.3-3B-GGUF> (SHA `fe50591c`)
- Quant evaluada: `Nanbeige4.3-3B-Q6_K.gguf` (3,46 GiB) — borrada el 2026-12-16
- Arquitectura GGUF: `nanbeige` (conocida por el build `llama.cpp-k2` b7df8b87)
- Licencia: **Apache-2.0** · idiomas declarados en card: **en, zh** (español no listado)
- Perfil de banco (temporal, retirado): `nanbeige_43_3b`

## Coste en este puesto (RTX 5070 Laptop 8 GB)

| Métrica | Valor | Cómo |
|---|---|---|
| Tamaño de pesos | 3,46 GiB | `llama-bench` |
| Params | 4,17 B (con embeddings) | `llama-bench` |
| Prefill `pp128` | 2.545 t/s | `llama-bench -ngl 99 -fa on` |
| Decode `tg16` | 58,3 t/s | mismo run |
| Contexto evaluado | 10.240 | perfil de banco |

## Benchset local (2026-12-16, 1 pasada por probe, `n_ctx` 10.240)

| Probe | Resultado |
|---|---|
| `contract_entidades` | ✗ **dejixis `no_2nd=false`** · relics 3/3 |
| `contract_decision` | ✓ 3/3 |
| `contract_genero` | ✓ 2/2 |
| `synthesis_es` | ✗ 6/8 hechos pero 6 frases y listas |

Dejixis literal en `contract_entidades`:

> «…le digo que **brindo contigo**, que esa build rc-2026.08.12 con los 42 tests
> verdes merecía algo mejor que un gin tonic…»

Es el mismo defecto clásico de la familia (K2-Horizon-3.7B lo tenía y se curaba
con bloque de recencia). En Nanbeige el recordatorio de recencia —tras el dato,
en system o con prompt limpio— **no lo cura**: las tres variantes mantienen
«brindo contigo» porque el modelo copia la segunda persona del fuente.

## A/B real de annotate (2026-12-16)

3 unidades reales en castellano de 5,7–7,8k chars (`ROCm/AVX-512`, `Nanbeige y
pausa de job`, `Mesa/RADV`), prompts v3, work+social, 2 reps. Agregado por
**notas finales tras dedup P1-A** (`dedup_annotations`, t=0,60):

| Variante | Llam. | JSON invál. | Crudas | **Finales dedup** | Tiempo | Lectura |
|---|---:|---:|---:|---:|---:|---|
| Raw v3 | 12 | 0 | 40 | **40** | 185 s | 3 notas «el asistente (me)», «Me expliqué», «e yo», emociones inventadas |
| Prompt v3 limpio + recordatorio (tras dato) | 12 | 0 | 42 | **40** | 190 s | Voz mucho más limpia; quedan 1 meta-narración, 1 sentimiento inventado y fallos gramaticales |
| Igual, recordatorio antes del fragmento | 12 | 0 | 39 | **38** | 185 s | Peor que tras el dato (4 flags de voz) |
| Thinking on 512 · salida 4.096 | 12 | 0 | 52 | **52** | 474 s | Voz más degradada (impersonal/3.ª, «Aleth implementó», «Me expliqué»), 2,5× más lento |
| Prompt v2 | 12 | 0 | 49 | **49** | 234 s | Voz mixta y notas inventadas; no arregla el veredicto |

Referencia K2 al mismo tiempo y mismas unidades: **81 crudas → 58 finales tras
dedup** (28% colapsado), 383 s, deixis/voz limpias. El dedup sí recorta a K2,
pero K2 sigue teniendo ~1,5× más notas finales que Nanbeige y mejor calidad por
nota.

## Veredicto

- **No admisible como sustituto de K2 en `annotate`** (2026-12-16): falla
  dejixis de contrato, rinde menos notas finales y aún mezcla meta-narración o
  sentimiento inventado.
- **Candidato razonable para banco de carriles agénticos** (tool-calling /
  agent): la card lo sitúa ahí, el JSON y la estructura son sólidos y es ~2× más
  rápido que K2. Antes de usarlo en cualquier carril, medir con la batería de
  `MODEL_ADMISSION.md` que corresponda.

## Licencia y procedencia

Apache-2.0. Card original: <https://huggingface.co/Nanbeige/Nanbeige4.3-3B>.
GGUF oficial: `Nanbeige/Nanbeige4.3-3B-GGUF`. Pesos borrados del puesto el
2026-12-16; para reproducir re-descargar `Nanbeige4.3-3B-Q6_K.gguf` y volver a
declarar perfil de banco.
