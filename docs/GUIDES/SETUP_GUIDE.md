# Setup Guide — Workspaces & Agent Access

How red-pill is wired into your machine after install, and how you grant the agent access
to your project workspaces. For the update flow see [`AGENT_UPDATE_GUIDE.md`](AGENT_UPDATE_GUIDE.md);
for day-to-day CLI/lore see [`OPERATOR_MANUAL.md`](OPERATOR_MANUAL.md).

## The model in one minute

red-pill is **the agent** — identity, Bünker memory, and a single **GLOBAL Agent_Core** desk
(your transversal scratch space, shared across everything). On top of it you work in **N project
workspaces that are PEERS** — independent repos with no parent/child relationship (e.g. a legacy
monolith and a new-architecture monorepo). Each project declares its own rules via the **`.agent`
convention** (a dir or symlink at/above its root), discovered at runtime — never hardcoded.

These workspaces live in the **registry**: `~/.config/red-pill/workspaces.yaml`
(template: `examples/workspaces.yaml`, seeded on install/update if absent).

The **desk scaffold** (`seeds/desk/` → `AGENT_CORE_DIR`) is seeded on install —
copy-if-absent: `FRONTMATTER_TEMPLATE.md`, `INDEX.md`, the `planner/` phase tree
(ideas/research/design/pending/in_progress), `planner/recipes/` (hogar e índice) and
`planner/tools/` (`panel.py`, `desk.py`, `decisions.py`, `state.py`, `links.py`).
`desk.py` is the deterministic mechanics CLI for the desk (templates, status gates,
queue/archive moves, sync and checks) and explains itself with no arguments or
`--help`. It never overwrites what the operator already touched; convention updates
travel in `seeds/desk/` and propagate on the next install or update (`red-pill bunker
update`, `scripts/upgrade.sh`).

```yaml
version: 1
agent_core: ~/Documents/IA/Titanium_Core          # your GLOBAL desk (transversal)
workspaces:
  - { name: legacy-app, root: ~/work/legacy-app, atlas: ~/work/legacy-app/atlas, graphify: false, access: false }
  - { name: next-app, root: ~/work/next-app, atlas: ~/work/next-app/atlas,  graphify: true,  access: true  }
```

| Field | Meaning |
|-------|---------|
| `root`     | the unit root — normally the project repo root. It MAY be a container dir holding several projects (each with its own git repo); inner projects are NOT separate registry entries. |
| `atlas`    | optional explicit standards path (`null` = auto-discover via `.agent`). **Not** the map of inner projects — that lives in manifests (see below). |
| `graphify` | whether the AST-refresh timer indexes this workspace. |
| `access`   | **the switch** — grant the agent filesystem access to this workspace. |
| `track`    | include this workspace in Pre-Heating `PROJECT_STATUS` (opt-in, default `false`). |
| `worktrees`| optional dir whose subtree belongs to this workspace — where its `git worktree`s live (e.g. `~/worktrees/next-app`). Paths touched there are attributed to this project (session board, `infer_workspaces`) even after the worktree is deleted; without it only a *live* worktree (its `.git` file) resolves to its main repo. |

### Monorepo pattern: one peer entry per architecture

Workspaces are peers with no parent/child relationship — a legacy monorepo and a
new-architecture repo are simply two entries (like `legacy-app` / `next-app` above, each
pointing at its own standards `atlas`). When `root` is a container of several git
repos, the **project map** is not the `atlas:` field: it lives in
**`.graphify-projects.yaml`** (which repos to index, `enabled` per repo) for the
graph, and **`.agent/ATLAS.md`** per repo for the cognitive map and rules. The
memory bank stays one per workspace root (`root/.red-pill/memory/`). Work setup
reference: the new-arch standards repo (`atlas/`) additionally carries a TOML
manifest listing every project (own git repo each) with its properties — that
manifest, not `atlas:`, is the fleet map.

## What install wires up

1. **Identity & anchors** — the Sovereign Handshake + Agent_Core blocks are merged (never
   overwritten) into your IDE anchors (`~/.gemini/GEMINI.md`, `~/.claude/CLAUDE.md`,
   `~/.config/opencode/AGENTS.md`, and Pi's `<workspace>/AGENTS.override.md`) via
   `inject_anchor.py`.
2. **Transversal access** — Claude Code's `settings.json` gets `permissions.additionalDirectories`
   for Agent_Core + the red-pill XDG dirs (`~/.local/share`, `~/.config`, `~/.cache`), via
   `inject_settings.py`. This is granted automatically; it is **outside** any project.
3. **Workspace access (the consent gate)** — an interactive install then asks which **project
   workspaces** to grant access to (see below). Nothing project-level is granted silently.

## Granting & revoking workspace access

One switch per workspace (`access: true/false`). Underneath, a per-surface **adapter** translates
it (today: Claude Code → `additionalDirectories`; new IDE/CLI surfaces are drop-in). Toggle it via:

```bash
# Grant access — sequential prompt, add as MANY as you want (Enter on a blank line to finish):
uv run python scripts/manage_workspaces.py enable

# Revoke access for one workspace (surgical: removes only its dirs, leaves the rest intact):
uv run python scripts/manage_workspaces.py disable <name|path>

# See what's registered and its access state:
uv run python scripts/manage_workspaces.py list
```

`enable` runs automatically (interactive) during install and is offered again on `update`.
You can also edit `workspaces.yaml` by hand — but note: editing the file regenerates its
documented header (inline comments are not preserved).

> [!IMPORTANT]
> **`access: false` is a real limitation.** In **autonomous mode**, the agent only has filesystem
> access to dirs you've granted. If a workspace is `false`, an autonomous run **cannot operate in
> it** (no access outside the current project). Grant exactly what you need — no more, no less.

### What gets removed on `disable`

`disable` is surgical: it removes only that workspace's `root` (+ `atlas`) from
`additionalDirectories`. The transversal grants (Agent_Core, XDG) and every other still-enabled
workspace are left untouched. A `.bak` of `settings.json` is written before any change. If the
workspace's directory no longer exists on disk, `disable` offers to drop the dead entry from the
registry entirely.

## Files at a glance

| Path | Role |
|------|------|
| `~/.config/red-pill/workspaces.yaml` | the registry (source of truth; the `access` switch). |
| `~/.claude/settings.json`            | Claude Code permissions (`.bak` on every change). |
| `~/.claude/CLAUDE.md`, `~/.gemini/GEMINI.md`, `~/.config/opencode/AGENTS.md`, `<ws>/AGENTS.override.md` | IDE anchors (Sovereign Handshake + Agent_Core; Pi's override shadows `CLAUDE.md` for Pi only). |
| `examples/workspaces.yaml`           | the seeded template. |

> **OpenCode V2 anchors live in `AGENTS.md`.** V2 loads natively, in **any**
> workspace, the global `~/.config/opencode/AGENTS.md` plus every `AGENTS.md`
> from the workspace up the tree. Any other file only enters through the
> `instructions` config key, and a **relative** path there is resolved from the
> workspace — so it is silently skipped outside the config directory. That is
> why the OpenCode anchor is `AGENTS.md` and `instructions` stays free of it.
