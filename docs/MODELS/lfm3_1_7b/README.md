# LFM3-1.7B — ficha y medidas

> **No admisible para `annotate` en producción**: muy rápido (hasta ~6× K2) y
> ajustado con `top_k=50`/prompt limpio, pero rompe JSON (4/12 con v3, 2/12
> incluso con v2 limpio), copia instrucciones/placeholders como notas, inventa
> hechos y mezcla 2.ª/3.ª persona. **Pesos purgados el 2026-12-16**; esta ficha
> se conserva.

Modelo de Liquid AI para agentes locales y salidas estructuradas. **1,73B**,
arquitectura tri-híbrida `lfm3` (24 capas: 13 convoluciones cortas, 5 atención
slot y 6 atención global), contexto 256K, vocab 128k, 16 idiomas **incluido
español**. Post-entrenado para arneses como Hermes Agent, Pi y OpenClaw.

- Repo: <https://huggingface.co/LiquidAI/LFM3-1.7B> · GGUF:
  <https://huggingface.co/LiquidAI/LFM3-1.7B-GGUF> (SHA `cd0c74c5`)
- Quant evaluada: `LFM3-1.7B-QAD-Q4_0.gguf` (993 MiB) — borrada el 2026-12-16
- Arquitectura GGUF: `lfm3` (conocida por el build `llama.cpp-k2` b7df8b87)
- Licencia: **LFM Open License v1.0** (comercial permitido bajo umbral de
  $10M de ingresos anuales; redistribución con copia de licencia)
- Perfil de banco (temporal, retirado): `lfm3_1_7b`

## Coste en este puesto (RTX 5070 Laptop 8 GB)

| Métrica | Valor | Cómo |
|---|---|---|
| Tamaño de pesos | 993 MiB | `llama-bench` |
| Params | 1,73 B | `llama-bench` |
| Prefill `pp128` | 9.500 t/s | `llama-bench -ngl 99 -fa on` |
| Decode `tg16` | 273 t/s | mismo run |
| Sampling de card | temp 0.1, top_k 50, repeat_penalty 1.1 | probado en S-01 |

## Benchset local (2026-12-16, 1 pasada por probe, `n_ctx` 10.240)

| Probe | Resultado |
|---|---|
| `contract_entidades` | ✗ **relics 2/3** (parafraseados); dejixis OK |
| `contract_decision` | ✗ relics 0/0 (vacío) |
| `contract_genero` | ✓ 2/2 |
| `synthesis_es` | ✓ 6/8 hechos · 3 frases |

No falla la dejixis de segunda persona en contrato, pero sí la fidelidad
verbatim: parafrasea («la build… con sus 42 tests verdes **merece**…» donde la
fuente dice «esa build… **merecía**») y devuelve relics vacíos en otro probe.

## A/B real de annotate (2026-12-16)

3 unidades reales en castellano de 5,7–7,8k chars, work+social, 2 reps.
Agregado por **notas finales tras dedup P1-A** (`dedup_annotations`, t=0,60):

| Variante | Llam. | JSON invál. | Crudas | **Finales dedup** | Tiempo | Lectura |
|---|---:|---:|---:|---:|---:|---|
| Raw v3 | 12 | **4** | 69 | **67** | 55 s | Placeholders 6, `tú` 2, «el usuario» 1; JSON roto 4/12 |
| Prompt v3 limpio + recordatorio | 12 | **4** | 57 | **56** | 51 s | Sin placeholders literales, pero copia el recordatorio como nota y sigue inventando «el daemon perdía VRAM» (4) y «me dijo» (6) |
| Prompt v2 | 12 | 0 | 79 | **74** | 51 s | Formato válido, pero siguen placeholders («Creé la rama y generé el PR»), «Tu dGPU…», «El usuario…» |
| **v2 limpio + recordatorio** (mejor variante) | 12 | **2** | 74 | **62** | 65 s | Desaparecen placeholders; quedan errores factuales, typos, presente/2.ª persona y notas fragmentadas |
| v2 limpio + recordatorio · temp 0.0 | 12 | **2** | 79 | **71** | 64 s | Mismo patrón; temp 0 no arregla el contrato |
| v3 limpio · thinking on 512 · salida 4.096 | 12 | 2 | 82 | **81** | 168 s | Peor: fuga de identidad, notas fragmentadas y un truncado `length` aun a 4.096 |

Referencia K2: **81 crudas → 58 finales tras dedup**, 0 JSON inválido, 383 s.
Los JSON inválidos de LFM3 con thinking off no eran truncados: todos tenían
`finish_reason=stop` (errores de sintaxis/valores sin comillas, no presupuesto).
Subir el presupuesto no los arregla.

## Veredicto

- **No admisible para `annotate` en producción** (2026-12-16): velocidad
  excepcional, pero contrato JSON inestable, fuga de instrucciones/identidad,
  errores factuales y voz incorrecta en un carril que escribe memoria permanente.
- Thinking on/off con presupuesto 512 no mejora calidad y multiplica latencia.
- Si se retoma para otro rol (tool/agent/structured output), repetir la
  admisión del carril con su receta y no reutilizar estas conclusiones fuera
  de `annotate`.

## Licencia y procedencia

LFM Open License v1.0 (Liquid AI). Pesos borrados del puesto el 2026-12-16;
para reproducir re-descargar `LFM3-1.7B-QAD-Q4_0.gguf` y volver a declarar
perfil de banco.
