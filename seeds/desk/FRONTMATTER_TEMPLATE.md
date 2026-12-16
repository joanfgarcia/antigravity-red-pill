
<!-- REDPILL:BEGIN desk v=1 -->
# Frontmatter Template — Desk & Memory Banks

Every Markdown document in the desk (`${AGENT_CORE_DIR}`) or in a memory bank
(`.red-pill/memory/`, distilled memory docs) starts with a YAML metadata header
(Obsidian-compatible), delimited by `---` at the top of the file. It lets a
newcomer (or the Operator after months away) know at a glance **what the doc is,
its state, which project owns it, and where its source of truth lives**.

> **Scope**: the desk + memory banks only. **Project documentation is governed
> by each project's own conventions** — do not impose this header there.

> **Source of truth**: this file is seeded from `seeds/desk/FRONTMATTER_TEMPLATE.md`
> in the red-pill repo. The desk copy is the live instance; the seed is canonical
> and propagates convention updates on install (copy-if-absent / merge).

## Fields

```yaml
---
type: rfc|plan|note|research|audit|log|lore|spec|index|task
id: RFC-XXX                     # optional: formal identifier if it has one
title: Document title
codename: Internal name         # optional
status: draft                   # see status list below
priority: Medium                # optional: High | Medium | Low (planner items)
depends_on:                     # optional: relative paths of items that must close first
  - ../pending/OTHER.md
created: 2026-08-06
updated: 2026-09-04
author: <Author Name(s)>            # fill with the real author(s); see note below
project: aleth-core|red-pill|neon-link|frankenswarm|obsidian|personal
related:                        # optional: relative paths to connected docs
  - design/governance/RFC_ORGANIZACION_DOCUMENTAL.md
decisions:                      # optional: ledger de decisiones de diseño (ver §Decisiones)
  - id: D-01
    question: "¿Qué pasa si falta la config?"
    status: open                # open | closed | accepted_default
    chosen: ""                  # si closed
    default: "abortar con exit 2"   # qué hará el implementor si nadie decide
    blast_radius: high          # low | medium | high
    reversible: true
    owner: operator             # operator | agent
    evidence: ""
assumptions:                    # optional: supuestos técnicos y su estado
  - id: A-01
    claim: "El campo existe en esta versión"
    status: ASSUMED             # VERIFIED | ASSUMED | DISPROVEN | INVESTIGATING
    evidence: ""
production_claim:               # REQUIRED para `in-observation` (ver §Observación en producción)
  id: PC-01
  claim: "Una sesión nueva y sin fila puede nacer con el canal ambiguo"
  signal: "fila en session_registry con birth=bridge · handshake identity_source=declared"
observation_started: 2026-11-15  # fecha del primer uso REAL en producción
observed_window: "1 ciclo nocturno"   # caduca: sin evidencia no se sale de aquí
observed_evidence:              # REQUIRED para `closed`: el DATO, no la palabra
  - claim: PC-01
    evidence: "session.db · originator=opencode:ses_… · birth=bridge @ 10:54"
    observed_at: 2026-11-15
reason:                         # mandatory when status is paused|blocked: why, and what unblocks it
superseded_by:                  # optional: path of the doc that supersedes it
archived: 2026-09-04            # optional: archive date (see archive/)
archive_reason:                 # optional: why it was archived
tags: []
---
```

## Valid `type` values

`rfc | plan | note | research | audit | log | lore | spec | index | task`

(`bitacora` → `log`; `spec` for versioned specs; `index` for navigation docs;
`task` for planner items in `planner/`.)

## Valid `status` values

El vocabulario de estados depende de la **fase** del ítem en el planner
(ver `planner/README.md`). Estados generales:

| Status | Meaning |
|---|---|
| `draft` | Born in the desk, decisions open (see `planner/README.md`) |
| `ratified` | Business decisions closed, ready to implement |
| `in-design` | Design in progress, iterating with the Operator |
| `in-progress` | Work started (branch/commit/file in flight), not yet merged |
| `implemented` | Code merged in the target project. **No significa «hecho»**: solo que el código está en el árbol |
| `in-observation` | Mergeado **y corriendo en producción**, con una `production_claim` falsable declarada **antes** de mergear. Requiere `observation_started` + `observed_window`; sale con evidencia, no con opinión |
| `closed` | Verified live (**con `observed_evidence`, no con la palabra**) + PRs merged + dependencies released |
| `active` | Living document (index, log, research notebook) |
| `paused` | Stopped on purpose, resumable. **Requires `reason:`** (e.g. waiting for opencode v2 to leave beta) |
| `blocked` | Cannot advance until something external closes. **Requires `reason:`** (e.g. waiting for another RFC) |
| `archived` | Lifecycle over; lives in `archive/` (see `archive/README.md`) |

> `ready` is **not** a status: "decisions closed, ready to implement" is `ratified`
> (AWAKEN-002 §4.2 A-3, 2026-09-25).

### Estados por fase del planner

| Fase (carpeta) | Status válidos | RFC de referencia |
|---|---|---|
| `planner/ideas/` | `spark`, `llama` | `RFC_DOSSIER_IDEACION.md` §3.1 |
| `planner/research/` | `maturing`, `awaiting_operator`, `parked`, `dead`, `superseded` | `RFC_DOSSIER_IDEACION.md` §3.2 |
| `planner/design/` | `draft`, `in-design`, `ratified` | `RFC_FLUJO_RFCS.md` §2.2 |
| `planner/pending/` | `pending` | (equivalente a cola PENDING) |
| `planner/in_progress/` | `in-progress`, `implemented`, `in-observation` | `RFC_FLUJO_RFCS.md` §2.2 |
| `archive/` | `archived`, `closed` | `RFC_FLUJO_RFCS.md` §2.2 |

> **La bandeja es residencia, no estado** (`planner/tools/panel.py`, decisión del
> 2026-10-29): un documento se queda donde entró —`design/` incluido— y el `status`
> es el que dice en qué punto está. Solo `pending/` e `in_progress/` se mantienen al
> día, porque son cola de trabajo. De ahí que un plan `in-observation` viva en
> `design/`: se diseñó ahí y ahí se queda hasta archivarse.

## Observación en producción (`in-observation`) — la última milla

`implemented` no miente: significa «el código está mergeado». La mentira está en
**leerlo como «hecho»**. Entre mergear y saber que funciona hay un tramo que no
cubre ningún gate de los que tenemos, y lo hemos pagado tres veces en un solo día
(2026-11-15):

| fallo real | lo que lo habría cazado |
|---|---|
| `PLAN-NB-001` afirma `A-01 VERIFIED`; `_budget_spent` no cierra nada. 21 hallazgos adversariales OPEN y el plan pasó a `implemented` | **Disposición de hallazgos** (gate del IC). Ninguna QA en producción habría vuelto verdadera una suposición falsa: ya estaba medida |
| El test del afecto pasaba porque el día era el mismo en que se escribió; y `pip-audit` abortaba la pipeline **antes** de los tests | Que un test **falle al revertir el arreglo**, y que **cada gate se ejecute** |
| `leg=unknown` 11 min; el ánimo inferido en vez de preguntado; `peak_mb` siempre 0.0 | **Esto**: uso real, con la promesa escrita de antemano |

La diferencia entre «pasa los tests» y «hace lo que se espera» no es de rigor: es
de **frontera**. Los tests miran piezas; el fallo vive entre ellas y solo aparece
cuando alguien las usa de verdad.

### Cómo se entra

Antes de mergear, el ítem declara su **`production_claim`**: la frase falsable
—«si esto es mentira, se verá así»— y la `signal` que lo probaría. Se escribe
**antes** a propósito: después siempre se encuentra una historia que encaja, y ese
autoengaño no es del modelo, es de cualquiera que mire su propio trabajo.

Ejemplos reales de este repo (escritos, aquí, después — que es justo el error):

- «una sesión nueva sin fila puede nacer con el canal ambiguo» → `session_registry`
  con `birth: bridge` + `identity_source=declared` en un handshake real.
- «el ánimo se pregunta, no se infiere» → un despertar con `ÁNIMO — declarado ayer`
  y sin `chroma` del léxico.
- «el pico de VRAM no miente» → `peak_mb > 0.0` en un job real.

### Cómo se sale

- **Con `observed_evidence`**: fichero+línea, fila de tabla, contador con valor y
  fecha. Un tercero tiene que poder comprobarlo. «Lo he probado y va» no es
  evidencia: es una palabra, y las palabras no son un estado.
- **O con el motivo escrito** de por qué no era observable — pero entonces el ítem
  se queda en `implemented` con `reason:`. Se puede saltar la espera; no se puede
  saltar la verdad.
- **Caduca** (`observed_window`: un ciclo nocturno, una semana de uso). Si al
  cerrar la ventana no hay dato, no se asciende por inercia.

### Quién mira

El agente recoge el dato de lo que ya escribe el sistema (registro de sesiones,
jobs, señales, estado en disco, logs); el Operador confirma la mitad subjetiva
—«el ánimo decía la verdad», «el aviso se entendía»—. Si esto se convierte en un
checklist que él rellena, muere en dos semanas: la fase tiene que costar menos que
la funcionalidad que vigila.

## Decisiones y supuestos (`decisions:` / `assumptions:`)


Un diseño está **maduro cuando un modelo menos capaz puede programarlo sin tomar
ninguna decisión de diseño o negocio** (ver `planner/design/governance/RFC_DOSSIER_IDEACION.md`
§3.2). Estos dos campos hacen explícito lo que falta decidir, para que el modelo
lo **identifique** en vez de rellenarlo en silencio:

- `decisions[]` — ledger de decisiones. `status`: `open` (sin cerrar),
  `closed` (decidida, con `chosen`), `accepted_default` (se acepta el `default`
  a sabiendas). `blast_radius` y `reversible` permiten priorizar; `default` es lo
  que hará el implementor **si nadie decide** (nunca inventa).
- `assumptions[]` — supuestos técnicos con el mismo vocabulario que el
  *Assumption Registry* de Forge (`VERIFIED|ASSUMED|DISPROVEN|INVESTIGATING`).

**Regla de ratificación (intención; el gate mecánico llega en P1):** un ítem
`ratified` no puede tener decisiones `open` con `blast_radius >= medium`; los
`accepted_default` se permiten pero se listan. Es la regla de `RFC_FLUJO_RFCS`
§2.1 ("no se toca código si queda un fleco abierto") hecha comprobable.

## Rules

- Mandatory fields: `type`, `status`, `created`, `author`, `project`.
- `priority` and `depends_on` are optional but **recommended** for planner items
  (see `planner/README.md`): `priority` in `High | Medium | Low`;
  `depends_on` lists relative paths that must close first (topological order in the panel).
- `author` holds the **actual author(s) of the document** — write the real name(s),
  e.g. `Aleth (Netrunner)`, `Joan García`, or both `Aleth (Netrunner) / Joan García`.
  **Never copy a placeholder**: if you are not one of the listed names, replace it.
- `project` names the canonical source of truth: if it is `red-pill`, the code
  wins; the `.md` is only a design record.
- `related` entries are relative paths from the desk root (`${AGENT_CORE_DIR}`).
- An archived document must have `status: archived` plus `archived:`/`archive_reason:`.
- Personal `.md` in the Vault (novels, finances, employment) may omit `project`;
  they use `type` if the template is applied.
- Project docs (`sharing/docs/`, `frankenswarm/docs/`, ...) are **out of scope**:
  they follow each project's own conventions (e.g. DMN-770).
- **Project ↔ desk separation**: the desk is private; the project repos are public.
  The desk may reference the project (mirror), but the project NEVER references the
  desk — no desk paths, no desk RFCs, no desk TODO. When a design is
  implemented, its essence lives in the project's own docs (`DECISION_LOG.md`, repo
  docs) with its conventions. See `sharing/docs/CORE/CONVENTIONS.md` §10.6.
- YAML requires spaces for indentation (tabs are invalid); the rest of the
  document keeps the tabs mandated by the Protocol of Silence.
<!-- REDPILL:END desk -->
