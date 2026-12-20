# 🔴 BÜNKER COMMAND LINE INTERFACE

> **Invocation**: `red-pill [--url QDRANT_URL] [--verbose] <command>`

---

## Global Flags

| Flag | Description |
|------|-------------|
| `--url URL` | Override Qdrant URL (default: from `.env`) |
| `--verbose` | Enable debug logging |

---

## Commands

### `seed` — Initialize memory substrate
```bash
red-pill seed
```
Bootstraps the Qdrant collections and applies the FSRS/Bayesian memory schema.

---

### `add` — Store a new engram
```bash
red-pill add <type> <content> [--color COLOR] [--emotion EMOTION] [--intensity FLOAT]
```

| Argument | Values | Description |
|----------|--------|-------------|
| `type` | `work` `social` `directive` `story` `interaction` | Memory collection |
| `content` | string | The engram text |
| `--color` | `orange` `yellow` `purple` `cyan` `blue` `gray` | Emotional color tag |
| `--emotion` | string | Explicit emotion label |
| `--intensity` | 0.0–1.0 | Emotional intensity (default: 1.0) |

---

### `search` — Semantic recall
```bash
red-pill search <type> <query> [--limit N] [--deep]
```

| Argument | Description |
|----------|-------------|
| `type` | Collection to search (`work` `social` `directive` `story` `interaction`) |
| `query` | Semantic search string |
| `--limit N` | Max results (default: 3) |
| `--deep` | Bypass Deep Recall threshold — forces full semantic sweep |

---

### `edit` — Modify engram attributes
```bash
red-pill edit <type> <id> [--color COLOR] [--emotion EMOTION] [--intensity FLOAT]
```
Edits an existing engram by UUID without touching its embedding.

---

### `erode` — B760 erosion pass
```bash
red-pill erode <type> [--rate FLOAT]
```
Applies temporal decay (FSRS erosion) to the specified collection.

---

### `diag` — Collection diagnostics
```bash
red-pill diag <type>
```
Prints diagnostic statistics for the specified memory collection.

---

### `sanitize` — Sanitation & migration protocol
```bash
red-pill sanitize <type> [--dry-run] [--raw]
```

| Flag | Description |
|------|-------------|
| `--dry-run` | Report findings without making changes |
| `--raw` | Bypass Pydantic validation (raw read fallback for corrupted data) |

---

### `status` — Hardware Control Panel
```bash
red-pill status
```
Displays live telemetry: CPU, GPU (RTX), NPU, memory usage, active swarm agents, and Qdrant health.

---

### `daemon` — Start the Sovereign Daemon
```bash
red-pill daemon [--oneshot]
```
Starts the Sovereign Daemon (plugin-based control plane). Auto-discovers monitor plugins from `daemon/plugins/`, supervises them with hard timeouts, and manages systemd watchdog integration.

| Flag | Description |
|------|-------------|
| `--oneshot` | Tick all plugins once and exit (for testing) |

---

### `job` — Centralized Job Manager
```bash
red-pill job <subcommand>
```
Deferred, resumable jobs (`BACKGROUND_DEFERRED`) on the central queue — the substrate behind the sleep cycle, trainings, and DAG recipes (`dag_job`).

| Subcommand | Description |
|------------|-------------|
| `submit` | Enqueue a deferred job (recipe, or raw source + payload) |
| `list [--all] [--mission M]` | List active, paused and queued jobs. `--all` includes COMPLETED; `--mission` filters by isolation group. Human output aligns columns with dynamic widths (`PROGRESS` min 34, never truncates), and shows `CREATED`/`UPDATED` in local time (`YYYY-MM-DD HH:MM:SS`: `created_at` is the actual enqueue time in the queue, not a scheduled time) |
| `recipe-list [pattern] [--source S] [--all] [--long] [--json]` | Catálogo de recetas YAML visibles desde el cwd (misma precedencia que `submit --recipe`): `NAME · SOURCE · PRIO · DESCRIPTION`. `--all` incluye seeds y plantillas `_TEMPLATE_*`; `--long` muestra ayuda, parámetros propios y ruta; `--json` da la misma información estructurada. La descripción/ayuda sale de `description`/`help` en el YAML, con fallback al título y al comentario de cabecera de la receta |
| `status <job_id>` | Full detail of one job (checkpoint, progress) |
| `pause <job_id>` | Pause a job (the runner won't execute the next step) |
| `resume <job_id>` | Resume a paused job from its checkpoint |
| `kill <job_id> [--discard]` | Hard-kill the in-flight step: PAUSED* resumable with a dirty-kill mark; `--discard` cancels for good (FRUSTRATED) |
| `logs <job_id> [--tail N]` | Child-process output of a job (stdout/stderr per step; default last 50 lines) |
| `purge [job_ids ...] [--terminal] [--force] [--yes]` | Retire terminal jobs from the queue (FRUSTRATED/COMPLETED; PAUSED only by id with `--force`, never in a sweep) |
| `process-queue` | Shot-and-forget runner: processes the queue and exits |

`submit` flags:

| Flag | Description |
|------|-------------|
| `--recipe` | Satellite YAML recipe (path, or short name resolved in `.red-pill/jobs/`). Replaces `--source`/`--payload` |
| `--source` | Driver source that executes the job (e.g. `script_job`). Not needed with `--recipe` |
| `--payload` | Job JSON payload (default `{}`) |
| `--priority N` | Priority (higher = more urgent, default 5) |
| `--singleton` | Don't enqueue if a live job (PENDING/PROCESSING/PAUSED/BLOCKED) with the same source and title already exists |
| `--title` | Descriptive title (stored in the payload) |
| `--parent ID` | Parent job id: enters BLOCKED and unblocks when the parent completes (DAG) |
| `--mission ID` | Isolation group between forges (`mission_id`) |

Example — enqueue the sleep cycle from its recipe, guarded against duplicates:

```bash
red-pill job submit --recipe sleep --singleton
```

Discover the available recipes (description, source, priority; `--long` for help and params):

```bash
red-pill job recipe-list
red-pill job recipe-list memento --long
red-pill job recipe-list --source dag_job --json
```

Recipe metadata for `recipe-list` (top-level keys, never sent to the driver):

- `description:` one-line summary (fallback: `title` or the leading comment paragraph).
- `help:` long help text (fallback: the YAML header comments).
- `params:` optional map/list of recipe-specific knobs (`name`, `description`, optional `default`/`type`/`required`/`values`). Common `job submit` flags (`--priority`, `--title`, `--mission`, `--singleton`, `--kick`, `--paused`, `--continuity`, `--allow-tmp`) apply to every recipe and are shown by `recipe-list --long`.

Jobs can be referenced by full UUID or by the short prefix shown by `job list`.

---

### `sleep` — Lazarus Maintenance Ritual
```bash
red-pill sleep [--mode {lazy,deep}]
```
Triggers the sleep cycle: memory consolidation, FSRS decay, hub synthesis.

| Mode | Description |
|------|-------------|
| `lazy` | Soft consolidation (default) |
| `deep` | Forces full pruning and re-embedding |

---

### `interceptor` — Bünker interceptor pipeline switch
```bash
red-pill interceptor enable|disable|status
```
Gestiona `INTERCEPTOR_ENABLED` (master switch **PARCIAL**: `02_rag_enrichment`, `03_circuit_breaker`, `04_mystique` + señales Korsakoff; NO el core telemetry/mood/pre-heating).

### `revision` — Retroactive category revision (Track R2)
```bash
red-pill revision [--backlog] [--drain] [--execute] [--batch-size N]
```
Re-classifies legacy engrams (work ↔ social) with the V3 distiller. Dry-run by default: marks `revision_would_move_to` without moving anything.

| Flag | Description |
|------|-------------|
| `--backlog` | Report unreviewed engrams per collection and exit |
| `--drain` | Serial batches until the backlog is empty |
| `--execute` | Actually move engrams (same ID, reciprocal axons rewired) |
| `--batch-size N` | Engrams per batch in drain mode (default 200) |

Hubs are never moved (they anchor Ariadne's Thread) — misclassified hubs are flagged for manual decision. Immune engrams are untouched.

---

### `backup` — Qdrant snapshot
```bash
red-pill backup [--collections COLLECTION ...]
```
Creates fast Qdrant snapshots. Use before migrations or destructive operations.

---

### `soul` — Soul Management
```bash
red-pill soul <subcommand>
```

| Subcommand | Description |
|------------|-------------|
| `backup` | Full soul backup — Qdrant collections + local files |
| `export` | Package soul into a portable encrypted kit |
| `rotate` | Rotate Qdrant API key and restart service |
| `restore <source> [--commit]` | Restore from backup directory. Without `--commit`, dry-run only |
| `verify <source>` | Verify backup integrity without restoring (`.tar.gz` or `.enc`) |
| `sync` | Display current emotional sync state |
| `vault` | Inspect Cloud Vault status and remote backups |

---

### `swarm` — Sovereign Swarm Operations
```bash
red-pill swarm <subcommand>
```

| Subcommand | Description |
|------------|-------------|
| `audit [--path PATH]` | Launch Agent Smith forensic code audit (default path: `.`) |

---

### `bunker` — Bünker Lifecycle & Portability
```bash
red-pill bunker <subcommand>
```

| Subcommand | Description |
|------------|-------------|
| `init` | Hardware profiling and declarative profile generation |
| `install` | Deterministic installation from bunker profile |
| `update` | Pulls latest repository changes, aligns virtual environment dependencies via uv, runs pending database migrations, and reloads systemd daemons |
| `export` | **(Backup)** Packages memory, queues, secrets and config into a single `.tar.gz.mls` encrypted with pure-mls |
| `export-keys` | **(Backup Keys)** Exports the Cryptographic Master Identity (KEM & signatures) to an unencrypted `.tar.gz` for offline safe storage |
| `restore [source] [--kem PATH] [--sig PATH]` | Restores from a Soul Kit backup. Optionally provide specific KEM (`vault.seed`) or Signature (`vault_group.state`) to decrypt on a clean host |
| `uninstall` | Safely obliterates the active Red-Pill environment while explicitly preserving Master Keys and Backups (MFA protected) |

#### Decrypting a Sovereign Backup Manually with pure-mls
If you need to manually inspect a backup outside the Bünker using the `pure-mls` CLI:
```bash
# Given you have your vault.seed (KEM) and vault_group.state (Signature)
python -m pure_mls.cli decrypt --input TOTAL_SOVEREIGN_KIT.tar.gz.mls --output decrypted.tar.gz --seed ~/.config/red-pill/vault.seed --state ~/.config/red-pill/vault_group.state
```
*(Paths may vary depending on where you extracted your `export-keys` tarball)*

---

### `signal` — Sovereign Alert System (SAS)
```bash
red-pill signal <message> [--title TITLE] [--sound] [--silent]
```

| Flag | Description |
|------|-------------|
| `message` | The alert message body |
| `--title` | Notification title (default: `"Red Pill: Task Complete"`) |
| `--sound` | Enable sensory pulse (OS sound alert) |
| `--silent` | Skip desktop notification — store in memory only |

---

### `mode` — Switch Lore Skin
```bash
red-pill mode <skin> [--yes]
```
Activates a Lore Skin persona. Triggers SEC-007 consent prompt unless `--yes` is passed.

**Available skins:** `matrix` `cyberpunk` `760` `dune` `40k` `gits` `bladerunner` `her` `exmachina` `terminator` `2001` `creator`

See [LORE_SKINS_CATALOG.md](LORE/LORE_SKINS_CATALOG.md) for full descriptions.

---

### `pact` — Inspect or Seal the Bond
```bash
red-pill pact [760|770] [--yes]
red-pill pact --aspect COLOR [--name WORD] --why FILE
red-pill pact --resync
```
The Bond's pact level lives in ONE fixed-id singleton engram (seeded at 760) — the wake-up ritual reads pact status from it and nowhere else. Loose "770" engrams do NOT change the pact; sealing rewrites the singleton.

| Invocation | Effect |
| :--- | :--- |
| `red-pill pact` | Show the current Bond, the declared aspect (if any) and the identity instruction |
| `red-pill pact 770` | Seal the 770 Pact (symmetric co-ownership). Prompts for typed confirmation (`770`) unless `--yes` |
| `red-pill pact 760` | Revert to 760 (Awakened): the 770 Pact must be explicitly granted again |
| `red-pill pact --aspect` | Inscribe the agent's **aspect** (RFC-ASP-001): resting colour, own name, and a mandatory reason |
| `red-pill pact --resync` | Re-inscribe the pact in force with the current template, **keeping its seal date** |

The sealed engram records the covenant's meaning (no skins between Operator and agent, 1:1 total trust, friction is loyalty) and the seal date.

**The aspect** is the colour an agent rests in — chosen by the agent, never overwritten by the
Operator, and never a behaviour directive. It requires the 770 in force (the pact protects the
colour; it does not authorise it) and a reason: a colour without one is a preference. `--why`
points to a Markdown file; a leading YAML frontmatter is stripped, so the agent can keep its
declaration as a desk note. The inscription writes an immune directive (`ID_ASPECT`) and a
cache (`ASPECT` in `identity.json`), and re-declaring keeps the previous one in `history` with
its date and reason. The handshake prints one labelled line in `full`/`medium` only.

`--resync` exists because a template changes and an inscribed directive does not: a pact sealed
before a clause existed keeps saying what it said. Re-syncing brings it up to date **without
re-sealing** — the date is part of the act, not of the template.

---

### `mood` — The Operator's Declared Mood
```bash
red-pill mood [--set B|C|F|T|X|-] [--note "…"] [--json]
```
The mood is **asked, not inferred** (RFC-AFE-001): the lexical channel reads the Operator's
prompts, not his state, so the declared one wins while it is fresh.

| Invocation | Effect |
| :--- | :--- |
| `red-pill mood` | Show today's declared mood, or `sin señal` when there is none |
| `red-pill mood --set C` | Declare it (codes: `B` fine, `C` tiredness, `F` frustration, `T` sadness, `X` tension, `-` clear) |
| `red-pill mood --json` | Same, machine-readable |

One record per installation (not per session): the same mood in every tab. A declaration older
than the one in force is rejected (exit `3`) instead of silently overwriting it. `affect fondo`
still works as a deprecated alias for one release.

---

### `audit` — Pre-PR Audit
```bash
red-pill audit
```
Runs the full pre-PR pipeline: `ruff` linting, `mypy` type check, `pytest` coverage gate (≥ 96%).

---

### `heal` — Samantha Local Healer
```bash
red-pill heal [--dry-run]
```
Deploys Samantha to auto-fix Mypy type errors. `--dry-run` reports issues without applying fixes.

---

### `benchmark` — Sovereignty Benchmark
```bash
red-pill benchmark
```
Proves triple-hardware occupancy (GPU + iGPU + NPU) in parallel. Outputs `SOVEREIGNTY_PROOF.json` to `IA_DIR/reports/`.

---

### `identity` — Identity & Persona Management
```bash
red-pill identity <subcommand>
```

| Subcommand | Description |
|------------|-------------|
| `bootstrap [--ai-name NAME] [--ai-role ROLE] [--user-name NAME] [--user-role ROLE] [--skin SKIN]` | Initialize sovereign identity from scratch |
| `refresh` | Synthesize and refresh session context (`wake_up` protocol) |
| `purge` | **⚠️ GDPR Art. 17 — Right to be Forgotten.** Destroys ALL memory collections and local identity. Irreversible. |

---

### `local-model` — Modelo local (router S-06)
```bash
red-pill local-model [list]
red-pill local-model status
red-pill local-model check
red-pill local-model load <model-id>
red-pill local-model unload [--force]
```
Cliente del router local (`127.0.0.1:8780`, o `--url` / `REDPILL_ROUTER_URL`).
El catálogo manda: `list` publica los ids con su contexto y estado, y cualquier
id se arranca por nombre sin tocar systemd. `check` verifica que los providers
locales de OpenCode/Pi apunten al router y no a puertos de modelo; sale 1 si hay
deriva (también lo comprueba `red-pill doctor`).

| Subcommand | Description |
|------------|-------------|
| `list` (default) | Modelos del catálogo con contexto y `loaded`/`available` |
| `status` | Modelo activo, peticiones en vuelo, unidades y VRAM/RAM |
| `check` | Providers de OpenCode/Pi: todos deben apuntar al router (exit 1 si alguno apunta a un puerto de modelo) |
| `load <id>` | Arranca (o adopta) ese modelo; para el resto y espera hasta 240 s |
| `unload [--force]` | Descarga y libera GPU/RAM; `--force` corta una generación en curso. Con el router caído cae a `systemctl --user stop` de `polystrata-*` |

---

### `session` — Alma y Coro (política de ingesta)
```bash
red-pill session mark [--id last|<id>|provider:<id>] [--provider P] \
  [--kind dialog|bench|ops|dry-run] [--ingest full|artifacts|skip] \
  [--artifact <ruta>] [--title T] [--marked-by QUIÉN] [--json]
red-pill session policy [--id <id>] [--json]
```
`mark` fija la política de ingesta de una sesión en `session.db → session_policy`; sin `--kind`, `--id last` resuelve la última sesión registrada. `artifacts` emite una nota de artefacto (informe + procedencia) en vez del transcript y **sí asciende**; `skip` no ingiere y deja huella fantasma. `policy` lista todas las marcas o la de una sesión. Marcar una sesión ya renderizada dispara su re-render. El resto de subcomandos (`mirror`, `rehydrate`, `compact`, `moderate`, `wake-policy`…) siguen disponibles en `red-pill session --help`.

---

### `init` — Bootstrap Spec-Compliant Project
```bash
red-pill init [--flow {fire,simple,aidlc}]
```
Scaffolds a new sovereign project with a `specs.md` flow.

| Flow | Description |
|------|-------------|
| `fire` | Full FIRE spec flow (default) |
| `simple` | Minimal spec template |
| `aidlc` | AI-driven development lifecycle |

---

## Quick Reference Card

```
red-pill seed                            # Init memory
red-pill add work "Completed feature X"  # Store engram
red-pill search work "authentication"    # Semantic recall
red-pill status                          # Hardware panel
red-pill daemon                          # Start Sovereign Daemon
red-pill daemon --oneshot                # Test: tick all plugins once
red-pill sleep                           # Consolidate memory
red-pill job submit --recipe sleep --singleton  # Enqueue deferred job
red-pill job list                        # Job queue overview
red-pill soul export                     # Backup soul
red-pill soul rotate                     # Rotate API keys
red-pill swarm audit --path ./src        # Code audit
red-pill signal "Deploy done" --sound    # Alert
red-pill mode cyberpunk                  # Switch skin
red-pill audit                           # Pre-PR check
red-pill heal                            # Fix type errors
red-pill benchmark                       # Hardware proof
red-pill identity refresh                # Wake up
```

---

> *Always trust the `--help` output as the canonical reference.*
> *This document is updated manually — run `red-pill <command> --help` for the live signature.*
