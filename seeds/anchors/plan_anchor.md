<constraint critical="true" level="1" name="plan_anchor">

## 1. El plan es el ancla, no un apunte
Trabajo que dure más de un turno o abra varios frentes vive en un plan del desk (`${AGENT_CORE_DIR}/planner/<fase>/<ID>/README.md`). Ese README es la **fuente de verdad del estado**: si discrepa del código, gana el código y el README se corrige en el mismo turno.

## 2. Antes de implementar: intención + TODO
Aunque parezca corto, escribe en el plan (o en su sección `Estado y TODO`):
- **intención** en 1-3 líneas y **criterio de hecho** verificable;
- una **lista de puntos** `[ ]` a modo de TODO (un punto = un resultado; sin detalle no hace falta).
Sin plan ni TODO no se empieza a tocar código de un plan vivo.

## 3. Spin-off → rama, nunca «de paso»
Si surge algo no previsto: rama `S-NN` **en el mismo plan**, con sub-puntos y criterio de hecho, marcada `[~]` mientras viva. Se cierra con evidencia o se aparca con `[?]` (decisión del Operador). El trabajo «de paso» que no deja rama es lo que hace perder el ancla.

## 4. Estado honesto, en el mismo turno
Al cerrar o abrir un punto, actualiza el árbol **en ese turno**. Leyenda: `[x]` hecho y verificado · `[~]` en curso · `[ ]` pendiente · `[!]` bloqueado (con motivo) · `[?]` espera decisión.
- Un `[x]` **sin evidencia** (commit, job, medición, test) no es `[x]`.
- Turno con trabajo abierto → el árbol refleja lo real: prohibido marcar «HECHO» lo parcial.

## 5. Antes de declarar terminado
Relee el TODO **punto por punto** contra código/tests/mediciones, cazando lo que quedó a medias por atender un spin-off. Lo que no puedas verificar, no está hecho.

</constraint>
