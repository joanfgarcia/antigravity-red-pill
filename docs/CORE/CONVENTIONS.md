# Red Pill Protocol — Naming & Structure Conventions

**Status:** Enforced | **Scope:** All agents, contributors, and AI assistants working on this codebase

---

## 1. File Naming

### 1.1 Documentation Files (`docs/`)

All documentation files and directories use **UPPERCASE** names.

```
docs/
├── CORE/
│   ├── PROTOCOL_OF_SILENCE.md    ✅
│   ├── CONVENTIONS.md            ✅
│   └── DOCUMENTATION_MANUAL.md  ✅
├── TECHNICAL/
│   └── ARCHITECTURE.md           ✅
├── CERTIFICATION/
│   └── REPORT_CLAUDE_4.6_20260322.md  ✅
└── LORE/
    └── PHILOSOPHY.md             ✅
```

**No exceptions** for `docs/` directories or their contents.

### 1.2 Agent Runtime Files (`seeds/`, `.agent/rules/`)

Files consumed as **agent runtime code** (seeds, rules, directives) use **lowercase** names with underscores.

```
seeds/
├── snapshot_rule.md              ✅
├── cognitive_integrity_protocol.md  ✅
└── skin_personality_migration.md    ✅
```

These files are **never moved to** `docs/` — they are code, not documentation.

### 1.3 Root-Level Canonical Files

Standard root-level files keep their traditional casing:

```
README.md         ✅
CHANGELOG.md      ✅
CONTRIBUTING.md   ✅
LICENSE           ✅
NOTICE            ✅
SECURITY.md       ✅
QUICKSTART.md     ✅
```

### 1.4 Python Source Files

All Python files use **lowercase_with_underscores** (PEP 8):

```
src/red_pill/memory.py     ✅
src/red_pill/config.py     ✅
src/red_pill/soul.py       ✅
```

### 1.5 Scripts

All scripts use **lowercase_with_underscores**:

```
scripts/install_neo.sh             ✅
scripts/sovereignty_benchmark.py   ✅
scripts/bunker_telemetry.py           ✅
```

### 1.6 Test Files

All test files use the `test_` prefix followed by **lowercase_with_underscores**:

```
tests/test_memory.py                      ✅  (unit — mirrors src/red_pill/memory.py)
tests/test_swarm_mls_integration.py       ✅  (integration — suffix _integration)
tests/test_sound_of_silence.py            ✅  (governance test)
tests/test_coverage_gaps.py               ✅  (targeted coverage)
```

### 1.7 Agent Skills (Agent Skills standard)

**Skills are NOT `snake_case`.** They follow the [Agent Skills standard](https://agentskills.io/specification),
consumed by opencode, Pi, Claude Code, Antigravity… — the dir name MUST equal the
frontmatter `name`, in **kebab-case**:

- **kebab-case only**: lowercase `a-z`, digits `0-9`, hyphens `-`. Underscores (`_`),
  uppercase and spaces are FORBIDDEN.
- **Length**: 1–64 chars; no leading/trailing/double hyphens.
- **`description`**: required, non-empty, ≤1024 chars (drives progressive disclosure).
- **Location**: generic skills in `skills/`; IDE-specific overrides in `seeds/<ide>/skills/`.
  A skill lives in only ONE layer unless an IDE genuinely needs an override (the
  IDE-specific copy wins in that harness — single merged dir per harness, no collisions).
- **red-pill CLI**: never reference bare `red-pill` (NOT on the PATH). Use the
  `${RED_PILL_CMD}` placeholder, resolved at seeding to
  `uv run --no-sync --project <repo> red-pill`.

```
skills/workspace-memory/SKILL.md   ✅  (dir == name == workspace-memory)
skills/workspace_memory/SKILL.md   ✗  (snake_case — PI warns, opencode rejects)
```

Validators: `tests/test_skill_convention.py` (repo) and Pi's own loader
(`loadSkillsFromDir`, zero warnings).

---

## 2. Directory Naming

### 2.1 Documentation Directories

All directories under `docs/` use **UPPERCASE**:

```
docs/CORE/          ✅
docs/TECHNICAL/     ✅
docs/GUIDES/        ✅
docs/LORE/          ✅
docs/CERTIFICATION/ ✅   ← not docs/certification/
docs/COMMUNITY/     ✅
```

### 2.2 Source Directories

All directories under `src/` use **lowercase_with_underscores**:

```
src/red_pill/swarm/
src/red_pill/metabolism/
src/red_pill/core/
src/red_pill/utils/
```

### 2.3 Test Directory

```
tests/    ✅  (lowercase)
```

---

## 3. The Quick Decision Rule

| Content type | Naming | Location |
|---|---|---|
| Human-readable documentation | `UPPERCASE.md` | `docs/` |
| Agent runtime code / seeds / rules | `lowercase.md` | `seeds/`, `.agent/rules/` |
| Agent Skills | `kebab-case` dir == `name`, `SKILL.md` | `skills/`, `seeds/<ide>/skills/` |
| Python source / scripts | `lowercase.py` / `lowercase.sh` | `src/`, `scripts/` |
| Unit tests | `test_lowercase.py` | `tests/` |
| Integration tests | `test_lowercase_integration.py` | `tests/` |
| Root canonical files | `UPPERCASE.md` | project root |

---

## 4. Commit Message Format

All commits follow the **Conventional Commits** pattern:

```
<type>: <short description in lowercase>

[optional body]
```

### Allowed Types

| Type | When to use |
|------|------------|
| `feat` | New feature or capability |
| `fix` | Bug fix |
| `docs` | Documentation only changes |
| `test` | Adding or fixing tests |
| `chore` | Maintenance, tooling, dependencies |
| `cert` | Certification-related commits (reports, fixes from audits) |
| `refactor` | Code restructuring with no behavior change |
| `perf` | Performance improvements |
| `ci` | CI/CD changes |

### Examples

```
feat: add purge confirmation to identity command
fix: write SOVEREIGNTY_PROOF.json to IA_DIR/reports/ not CWD
docs: add CONVENTIONS.md to CORE section
test: mark test_distill_engram as xfail (pre-existing urllib mock issue)
cert: save and act on Claude Sonnet 4.6 certification report [6.1.5]
chore: ruff clean — fix all 61 lint errors
```

---

## 5. Branch Naming

```
feat/<short-hyphenated-description>    ✅  feat/enterprise-foundation-split
fix/<short-hyphenated-description>     ✅  fix/samantha-dead-except
chore/<short-hyphenated-description>   ✅  chore/ruff-cleanup
docs/<short-hyphenated-description>    ✅  docs/conventions
```

Main branches: `main` (stable, PR-only) and `next` (the living integration branch of the
`solo` profile — optional, fixed name). Work branches and RFC worktrees are cut from `next`
and land on it by squash; `next` lands on `main` through one release PR. The active profile
is `GIT_WORKFLOW` in `.env`; the seeder renders only the active profile into
`~/.agent/rules/git_workflow.md`. The full model lives in [`WORKFLOWS.md`](WORKFLOWS.md) §0.

---

## 6. CHANGELOG Entry Format

Changelog entries use `[TYPE]` prefixes in **bold**:

| Prefix | Meaning |
|--------|---------|
| `[ARCH]` | Architectural change or major structural decision |
| `[NEW]` | New file, feature, or capability |
| `[FEAT]` | Enhancement to existing feature |
| `[FIX]` | Bug fix |
| `[QA]` | Test, coverage, or code quality improvement |
| `[DOCS]` | Documentation addition or correction |
| `[CERT]` | Certification report or audit action |
| `[LICENSE]` | Licensing change |
| `[DELETE]` | Deliberate removal of files or functionality |
| `[PERF]` | Performance improvement |
| `[SECURITY]` | Security fix or posture change |

### Version Format

```
## [MAJOR.MINOR.PATCH] - YYYY-MM-DD
```

Versions follow semver. Patch bumps for fixes/docs, minor for features, major for breaking changes.

---

## 7. Runtime Artifact Locations

Runtime-generated files **must not** be written to `docs/` or the repo root.

| Artifact | Correct location |
|---------|-----------------|
| Sovereignty proofs | `IA_DIR/reports/SOVEREIGNTY_PROOF.json` |
| Samantha analysis reports | `IA_DIR/reports/SAMANTHA_REPORT_*.md` |
| Telemetry files | `IA_DIR/.bunker_telemetry.md` |
| MLS group state | `~/.config/red_pill/swarm_groups/` |
| Keystores | `~/.agent/` |
| Media generation **staging** | `${RP_MEDIA_STAGING:-$RP_TMP_DIR/red-pill/media/staging}` (promote via `red-pill media promote`) |
| Harness temporaries root | `${RP_TMP_DIR:-~/tmp}` (created by install/update; prefer `~/tmp` over `/tmp`) |

All runtime artifact paths are gitignored. **Never** commit a runtime output to `docs/CERTIFICATION/` or any `docs/` subdirectory unless it is a human-curated audit report (Section 8).

> **Path resolution**: **every** filesystem path resolves through `core/paths.py`
> — the sole owner of the XDG/config/data/state/tmp/forge roots. Modules must **not**
> hardcode `Path.home()`/`~/…` or expand XDG themselves. **Exception**: standalone
> `scripts/**` tools that must not import `red_pill` resolve XDG by hand
> (e.g. `scripts/_config_common.py`; `platformdirs` is banned there — §see tests).

---

## 8. Certification Report Naming

Certification reports (human-curated audit documents) are stored in `docs/CERTIFICATION/`:

```
REPORT_{AUDITOR}_{YYYYMMDD}.md
```

Examples:
```
REPORT_CLAUDE_4.6_20260322.md    ✅
REPORT_GEMINI_PRO_20260401.md    ✅
REPORT_DEEPSEEK_R1_20260501.md   ✅
```

---

## 9. Language Conventions

This project is deliberately **bilingual**:

| Language | Domain |
|----------|--------|
| **English** | All technical documentation, code comments, identifiers, ARCHITECTURE.md |
| **Spanish** | Lore, identity layer, emotional resonance (`docs/LORE/`), agent-facing seeds, philosophical assertions, git history (`CHANGELOG.md`, commit messages) |

Mixed-language is acceptable in seeds and lore when the emotional register requires it. In production code and documentation, prefer English for consistency.

The full rule lives in [`LANGUAGE_POLICY.md`](LANGUAGE_POLICY.md): three layers decided by
**who reads the string** (scaffold → English, interface → the operator's language, personal
text → its author's, never machine-translated). Vocabulary and renames are in
[`GLOSSARY.md`](GLOSSARY.md). Two consequences that are reviewed, not suggested:

- **No half-breed identifiers.** `affect_fondo` (English `affect` + Spanish `fondo`) is the
  precedent this rule exists to prevent. An identifier is entirely English or it is the
  term of a layer-3 text — never a weld of both.
- **Labels localize; codes do not.** Mood letters are opaque keys (`B`, `C`), not mnemonics:
  `B` was *bien*, and no translation keeps the initial.

---

## 10. Code Style — Protocol of Silence Summary

The full standard is in [`docs/CORE/PROTOCOL_OF_SILENCE.md`](PROTOCOL_OF_SILENCE.md). Key rules:

| Rule | Standard |
|------|----------|
| **Indentation** | **Tabs only** — never spaces (YAML: spaces are standard exception) |
| **Dead code** | **Forbidden** — no commented-out blocks, no unreachable `except`, no separator lines |
| **Comments** | Only *why*, never *what*. Decision rationale → `DECISION_LOG.md`, not inline |
| **Imports** | Group: stdlib → third-party → local. No mid-file module-level imports (E402) |
| **Docstrings** | Required for public functions, classes, and modules. Use tab indentation inside |
| **File length** | If a file grows beyond 500 lines, consider decomposition |

The Sound of Silence protocol is enforced automatically by `test_sound_of_silence.py` and `ruff check`.

---

## 10.5 Markdown Metadata — Frontmatter (Desk & Workspace Docs)

Repo `docs/` is reference (bilingual, ALL-CAPS, no frontmatter required). **Desk and
memory-bank `.md`** (Agent_Core `${AGENT_CORE_DIR}/`, `.red-pill/memory/`) MUST start with a
YAML frontmatter header. Project docs follow each project's own conventions (out of scope):

```yaml
---
type: rfc|plan|note|research|audit|log|lore|spec|index
id: RFC-XXX            # optional
title: "..."
status: draft|ratified|in-design|implemented|closed|active|paused|archived
created: YYYY-MM-DD
updated: YYYY-MM-DD
author: <Author Name(s)>  # actual author(s); e.g. `<Agent name>`, `<Operator name>` — never copy a placeholder
project: aleth-core|red-pill|neon-link|frankenswarm|obsidian|personal
related: [...]        # optional
superseded_by:        # optional
archived:             # optional
archive_reason:       # optional
tags: []
---
```

Values are canonical **English** (metadata is machine-consumed). Full template &
lifecycle: `docs/CORE/DOCUMENTATION_MANUAL.md` (frontmatter spec resolved from the
desk via `${AGENT_CORE_DIR}/FRONTMATTER_TEMPLATE.md`).
Lifecycle: born `draft` in the desk → implemented (source of truth moves to the
project) → `archive/<project>/` with `status: archived`.

---

## 10.6 Project ↔ Desk Separation (public project hygiene)

The desk (`${AGENT_CORE_DIR}`) is **private**: the operator's workbench (design
notes, RFCs, state tracking). This repo is **public**: anyone can clone and read
it. Therefore:

1. **Never reference the desk in project docs, code, comments, or skills** — no
   `Agent_Core/...` paths, no RFCs that live only in the desk, no `TODO.md` of the
   desk. A reader of this repo cannot resolve those references.
2. **The project is self-documenting.** When a design is implemented, its essence
   is captured here with the project's own conventions (`DECISION_LOG.md` AD entries,
   repo docs, code docstrings). The desk RFC was the scaffolding; the project is the
   finished house.
3. The desk **may** reference the project (it is the private mirror). Never the other
   way.
4. `AGENT_CORE_DIR` as a *runtime mechanism* (paths, env, atlas) is legitimately
   part of the harness and stays. What is forbidden is pointing at desk *documents*.

---

## 10.7 Repo ↔ Installed Configuration (calibration)

This repo carries **conventions, schema and examples**; each machine carries its own
**calibrated values**. The failure mode this rule prevents: committing one box's
numbers (paths, context ranges, VRAM footprints) as if they were universal.

1. **Examples are seeds with reference-post values — calibrate per machine.** Files in
   `examples/` (`runtimes.yaml`, `model_profiles.yaml`, `task_profiles.yaml`…) ship
   real-looking values from the reference post: binary paths, engine versions, build
   flags, measured costs (`kv_cache.bytes_per_token_kib`, `vram_footprint`, context
   ranges). Every installation MUST adjust paths/versions to its own setup and
   **re-measure** costs on its own hardware. A measurement is only valid for the
   machine it was taken on.
2. **Live configuration lives in the installation**, following the seed schema:
   `~/.config/red-pill/` (model profiles, runtimes registry, task curation) and
   `~/.local/share/red-pill/` (models, state, engine logs). It is **never committed**
   to this repo; the copy-if-absent seed mechanism covers fresh installs.
3. **No machine-measured values in code.** If a number depends on the hardware (VRAM
   footprint, tok/s, safe context), it belongs in the installation profile — or in
   docs/examples only when explicitly marked as a *reference-post* measurement.
4. **Runtime affinity is a declared field, not an assumption.** A profile anchors its
   engine with `runtime: <id>` (see `examples/runtimes.yaml.example`; profiles without
   the field use the default). A declared runtime that is missing or broken **fails
   clean** — never a silent fallback to another engine (`Q2_0` ternary on stock
   llama.cpp loads without warning and produces garbage).

---

## 10.8 Extensibility & Harness Utilities — General Rules

General behaviour rules for harness/utility code (drivers, adapters, plugins,
integrators), **independent of any single feature**:

1. **No hardcoded values.** A value that varies **between invocations** is a
   **parameter**; a value set **once** (a root, a home, a mode) is an
   **environment variable** documented in `.env.example` — never a literal in code.
2. **Data over branches.** Behaviour that varies by a **key** (model, engine, role,
   backend, kind, …) is expressed as **declarative metadata** + a registry, not as
   `if key == "…":` ladders. A new variant must be addable **without editing the
   caller**.
3. **One pattern for extension: registry + module-per-implementation (+ cascade).**
   When a problem is a **family of interchangeable implementations selected at
   runtime by a key**, model it as: (a) a **registry** where each implementation
   **registers itself** (decorator / entry-point / discovery); (b) each
   implementation in its **own module** that carries its own particularities;
   (c) optionally an ordered **fallback chain** for a capability. The caller knows
   only the **key**. Adding an implementation = **write its module + register it**;
   nothing else changes — not even the call site. *Adapter / Strategy / Registry /
   Chain-of-responsibility* are its well-known names. It is already the backbone of
   this repo (job drivers, interceptor plugins, pulse strategies, bridge cascades,
   model roles, runtime variants) — one pattern, uniform handling, particulars
   resolved inside each implementation.
4. **Fail clean, never silent fallback.** Check premises and raise with a reason;
   never a silent swap to another implementation (cf. §10.7.4).
5. **Validate at the earliest boundary; warn vs error.** A predictable impossibility
   fails at the first boundary (submit/preflight), not deep in execution; an
   automatic adaptation is a **warning**; uncontrollable failures are the job's own
   fail-soft concern.
6. **Separate transient from permanent.** Generated/transient artifacts go to a
   **configured** staging/temp location (see §7) — never to a repo/`docs/` path or
   the desk; moving something to its permanent home is an **explicit** action.
7. **De quién es un proceso compartido: por su unit, no por `pgrep`.** Un
   binario puede tener instancias de **otro producto** en el mismo host
   (`llama-server`, servidores, daemons). La identidad de la instancia propia se
   resuelve por su **unit systemd** (`MainPID` + hijos directos), nunca por la
   primera coincidencia del barrido del host; si no se puede identificar, el dato
   es **desconocido** (no bloquea, no alarma), no «el del primero que aparezca».
   Un resolver, muchos consumidores: `core/llama_identity.py` (AD-127, AD-128).

> **When NOT to use #3**: a **single** implementation, or a value that is just
> **data**. Wrapping those in a registry is over-abstraction. The pattern pays off
> only with **≥2 interchangeable implementations chosen at runtime by a key**.

---

## 10.9 Optional & Customizable Harness Parts

Parts of the harness that are **optional**, **depend on the IDE/provider**, or have
**operator-customizable paths** (personal taste, hardware/OS constraints) follow one
declarative pattern — never an assumption baked into code:

1. **Ship a recipe** to create/configure them (e.g. `scripts/<area>/bootstrap.sh`),
   readable by the agent when the operator asks to install/enable it.
2. **Declare a documented default** as an environment variable, listed in
   `.env.example` (e.g. `IMAGE_FORGE_HOME=~/opt/image-forge`).
3. The operator may **override** it in `.env` (another directory, another provider);
   the default is a **suggestion**, never an assumption.
4. Templates that reference it (skills, seeds, config) use a **`${PLACEHOLDER}`**,
   resolved **at seed time** (`scripts/_config_common.build_vars` + `subst` —
   `${RED_PILL_CMD}`, `${AGENT_CORE_DIR}`, `${IMAGE_FORGE_HOME}`, `${HOME}`…).
   `safe_substitute` leaves unknown placeholders literal — author against the known set.
5. **Never assume presence**: if it is not configured the capability is *inactive*
   (its skills are not seeded, cf. §10.8.3) and the agent falls back to the recipe.

---

## 10.10 Artifacts with a Lifecycle — TTL *and* Monitoring

Any artifact that **accumulates** (session mirror, events, logs, staging, claims,
queues, caches) is designed with **both** a retention policy and a way to **measure
it**. A TTL without telemetry is a blind purge: it can grow forever or delete data
that is still needed.

1. **Declare, per artifact:** (a) retention/TTL, (b) who purges it (janitor plugin
   or owner), (c) what is *live* and must never be purged, (d) grace semantics for
   dead/ambiguous rows, (e) where the value is configured (config/`janitor.yaml`,
   never a literal).
2. **Conservative first.** Keep live data untouched; purge only dead/expired
   artifacts after a generous margin. Tighten only with measurements, never by
   guess. If age is unknown (`ts=0`, missing metadata), keep and report it — do not
   delete on an assumption.
3. **Every purge reports metrics.** The task returns counts before/after, bytes,
   dead/orphan/unknown-age items and the cutoff used. The janitor logs them and
   emits a **status signal** (e.g. `session_mirror_stats`).
4. **Pain only on real risk.** Emit a pain signal when growth or un-purged
   candidates cross configured thresholds (e.g. rows/bytes), not on every sweep.
5. **Measure, then adjust.** Retention values are hypotheses until the operator has
   monitoring data; the review trigger is the metric, not a calendar.
6. **Idempotent and fail-closed.** Re-running a purge is safe; if the owner/index
   cannot be read (registry down), the purge **does not** delete (safety over space).
7. **Hard budget + degradation order.** Declare a maximum size and an ordered
   degradation (e.g. stub old payloads → purge dead owners → trim oldest live
   items down to a floor). Alert at 80 % and 95 %; never destroy recent/essential
   data just to hit the number.

Reference implementation: `session/mirror.py` (`stats`/`purge`) +
`swarm/agents/janitor_plugins/session_mirror.py` (AD-060).

---

## 10.11 Deprecations — one release, then removal

A deprecated symbol is **debt with a date**. It survives one release, not
forever:

1. **Register it** in `docs/CORE/DEPRECATIONS.md` (`## Active`) with
   `Deprecated in`, `Remove in` (the next release) and the **replacement**. A
   deprecation without a removal release is not allowed.
2. **Mark the code** next to the symbol:
   `# DEPRECATED(<version>): <reason> — remove in <version> (docs/CORE/DEPRECATIONS.md)`.
3. **The release bump is the trigger.** `tests/test_deprecations.py` fails when a
   row's `Remove in` is at or below `__version__`; in that same release commit you
   remove the symbol and move the row to `## Removed`. The failure is the reminder.
4. **If it can be removed now, remove it now.** No alias "just in case": the
   operator's `.env` is `extra="ignore"`-tolerant, and a dead field is a future
   surprise.
5. **Pinned consumers are compatibility shims, not deprecations.** When an older
   image/kernel still reads the old key, the shim lives where that consumer is
   configured, names the consumer, and has no removal date; it must not appear in
   the register.

---

## 11. Why This Matters for Agents

An AI agent working on this codebase without this document would likely:

- Create `docs/certification/` (lowercase) instead of `docs/CERTIFICATION/`
- Move `seeds/snapshot_rule.md` into `docs/CORE/` (it's not documentation)
- Write runtime output files inside `docs/` directories
- Use inconsistent commit prefixes or changelog entry types
- Add separator comment lines (`# ===`) violating the Protocol of Silence

This document exists to prevent exactly those mistakes. **When in doubt: UPPERCASE for docs, lowercase for code.**

> *"The convention is the memory we don't have to carry."*
