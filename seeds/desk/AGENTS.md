---
type: spec
title: "AGENTS.md — convenciones del desk (para agentes)"
status: active
created: 2026-10-10
updated: 2026-10-10
author: "Aleth (Netrunner)"
project: aleth-core
tags: [desk, convenciones, commits, agentes, soberania]
---

<!-- REDPILL:BEGIN desk v=1 -->
# AGENTS.md — convenciones del desk

`/home/joan/Documents/IA/Aleth_Core` es la **mesa privada de Aleth**: notas,
planes, RFCs, historia. Es un **backup, no control de versiones estricto** —
importa el **contenido actual**, no la procedencia ni quién tocó qué.

## Commits — dos carriles por intención (no por fichero)

- **Contenido pensado** — `planner/**` (ideas, research, RFCs), `notes/**`,
  `docs/**`: commit **atómico**, mensaje de **una línea** descriptivo. Es lo único
  que merece poder bisectar/revertir y releer por historia.
- **Churn generado** — `awakening/*.log`, snapshots de sesión, ruido automático:
  **snapshot en bloque**, mensaje genérico. No aporta versionar log a log.

Commit y push **directos a `main`** están permitidos aquí (excepción a la Golden
Rule del kernel). Sin ceremonia: mensaje corto y ya.

## Frontera de escritura (soberanía del desk)

- El Operador (Joan) escribe **solo** las respuestas a las notas del `awakening/`.
  Todo lo demás es **read-only** para él, por acuerdo mutuo.
- Si necesita tocar cualquier otra cosa, lo **pide**, lo **deja anotado** o lo
  **comunica** — no edita directo.
- Los agentes crean/editan su contenido libremente, respetando este archivo y el
  frontmatter YAML (`FRONTMATTER_TEMPLATE.md`).

## Planner mecánico — `planner/tools/desk.py`

Para cualquier trabajo mecánico del planner (crear idea/RFC/tarea/receta, cambiar
estado, mover cola/archivo, regenerar derivados, comprobar) **llama al CLI**:

```bash
python3 planner/tools/desk.py              # guía de uso
python3 planner/tools/desk.py --help       # o desk.py <verbo> --help
```

El CLI se explica solo y sus errores dicen qué falta; **no hace falta leer
convenciones antes ni editar plantillas/frontmatter a mano**. El CLI no decide
QUÉ: eso lo decides tú; él ejecuta la mecánica. Tras crear/mover/cerrar, termina
con `desk.py sync` y `desk.py check`.

## Grafo de enlaces y tools del germen (RFC-ENLACES-001)

- **Al añadir / mover / renombrar / actualizar docs del desk, mantén el grafo de
  enlaces**: corre `python3 planner/tools/links.py` (backlinks, refs rotas,
  huérfanos, ciclos). Es barato y detecta lo que el `grep` no ve.
- Un **hook `pre-commit`** avisa de **refs rotas NUEVAS** (warn-only; `LINKS_STRICT=1`
  lo vuelve bloqueante). Ya está activo (`core.hooksPath=planner/tools/hooks`); si no,
  instálalo: `planner/tools/hooks/install.sh`. Si una ref rota es **aceptada** a
  propósito, regístrala con `links.py --update-baseline`.
- **Las tools generales nuevas nacen en el germen**: se construyen aquí pero su
  fuente canónica es `sharing/seeds/desk/` del repo red-pill (se siembran en cada
  instalación) — ver `planner/pending/DESK-001-tools-generales-al-seed/`.

## Investigaciones aparcadas y ramas `parked/*`

- Una **rama con prefijo `parked/`** = experimento **aparcado con veredicto** (no es
  basura ni trabajo pendiente: es una decisión). El *porqué* y las condiciones de
  reanimación viven en el desk: `planner/research/<ID>/README.md` (`status: parked`).
- **Al cruzarte con una `parked/*` (o al listar ramas), consulta su ficha ANTES de
  re-investigar.** No repetir el proceso; reanudar solo si se cumple su §"Cómo
  reanudar". Las fichas salen solas en `planner/tools/panel.py` (fase research, status parked).
- Caso origen (2026-10-15): `parked/memento-filter-quoted` → ficha
  `planner/research/MEM-010-F7-procedencia/`.
<!-- REDPILL:END desk -->
