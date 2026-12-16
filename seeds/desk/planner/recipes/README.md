---
type: index
title: "Recetas — hogar único de procedimientos reutilizables"
status: active
created: 2026-12-16
updated: 2026-12-16
author: "Aleth (Netrunner) / Joan García"
project: aleth-core
tags: [recipes, recetas, indice, host]
---

<!-- REDPILL:BEGIN desk v=1 -->
# Recetas — hogar único

Una **receta** es un procedimiento reutilizable con condiciones de activación
explícitas: cuándo aplica, cuándo **no** aplica, pasos, validación y evidencia.
El agente decide si la aplica; el CLI (`planner/tools/desk.py`) ejecuta lo
mecánico.

- **Hogar**: `planner/recipes/<slug>.md` (D-REC-01, 2026-12-16).
- **Índice perezoso**: [`INDEX.md`](INDEX.md) — generado por `desk.py sync`;
  muestra disparadores, anti-casos, status y fecha de verificación. El cuerpo de
  la receta se lee **solo** cuando el trigger aplica; no se inyecta todo.
- **Ciclo**: `draft` → `active` (tras uso real) → `deprecated` / `superseded`.
  `draft` no se ofrece; `deprecated`/`superseded` quedan por trazabilidad.
- **Anti-casos**: cada receta declara `verified:` (fecha) para que se note
  cuándo caducan (lección de la receta #3).
- **Alcance**: nace local del puesto; promover a proyecto/arnés/skill es acto
  editorial del Operador.
- **Añadir**: `python3 planner/tools/desk.py new recipe <slug> --title "..."` y
  completar el bloque `recipe:`; después `desk.py sync` actualiza el índice.

No crear `planner/recipes/INDEX.md` a mano: es derivado.
<!-- REDPILL:END desk -->
