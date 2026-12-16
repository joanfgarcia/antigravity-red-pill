---
id: rag-mark-used-minimal-4b
task: mark_used
capability: local-4b
component: rag
model_hint: "Spark-X2.6-4B (Dokimé, 64k, KV q8_0)"
sampling: {temperature: 0.2, top_p: 0.95}
hardware: "GPU · 64k"
validated_on: null
signature: null
---

# Receta de ejemplo — no es una verdad universal

Esta receta es un **punto de partida**. Cada operador/agente debe validarla en
su propia instancia (modelo, cuantización, GPU/CPU, contexto, muestreo) antes de
confiar en ella. La inferencia no es determinista y el mismo prompt puede
comportarse distinto en GPU y en CPU. Ajusta lo que haga falta.

Declara con `mark_used` **solo** las memorias que has usado en tu respuesta.
Trabaja en este orden:

1. Mira el bloque `candidatos` de tus recalls de esta sesión. Cada línea trae
   `id`, `proyecto`, `estado` y `sello`.
2. Elige **todas** las memorias con `proyecto=Helios` y `estado=vigente` que
   citaste en el plan (normalmente las 4), **no solo la primera**. No elijas
   memorias de Selene ni obsoletas, aunque aparezcan en el bloque.
3. Para cada id elegido, copia una **cita literal que aparezca en el texto del
   engrama** (el sello, sin el prefijo `sello=`). El campo `sello=` del bloque es
   una etiqueta, **no** una cita: `evidence` debe ser texto del engrama.
4. Llama a `bunker_memory_api` con `action: "mark_used"` y este `payload`:
   - `ids`: la lista de UUIDs elegidos (copia el UUID completo). Si el plan cita
     el sello de una memoria vigente de Helios, esa memoria se usó: inclúyela.
   - `evidence`: `{uuid: "cita literal del engrama"}`.
   - `target`: `{"project": "Helios"}` (no `scope`: ese nombre es del recall).
   - `answer`: copia **literalmente** el plan de 5 pasos del turno anterior
     (con los 4 sellos), no un resumen. El servidor completa las memorias
     vigentes de Helios que cites y no hayas listado; no necesitas acertar la
     lista de UUIDs a mano.
5. Lee el resultado `[USED] n/m`. Si `n < 4`, corrige y reintenta **una vez**.
   Si la tool rechaza algún id, lee el motivo (`not_in_session_recall`,
   `no_evidence`, `evidence_mismatch`, `out_of_scope`, `obsolete`). Si no estás
   seguro, no declares nada.
6. No respondas que has marcado 4 si la tool dice menos.

No respondas solo con texto: haz la llamada a la tool.
