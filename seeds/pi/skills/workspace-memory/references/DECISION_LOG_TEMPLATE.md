# Template — Compacted Decision Log

> Reference for `workspace-memory` §1e. The **skeleton is fixed**; the content
> is what varies. Copy the block below into the bank file, fill it in, and keep
> the section order. Do not invent facts: if something is unclear, keep the
> original wording or mark it `[?]`.

## Skeleton

```markdown
---
type: note
status: active
created: AAAA-MM-DD
updated: AAAA-MM-DD
author: <agent>
project: <project>
tags: [decision-log, ...]
---

# Technical Decisions & Timeline: <workspace>

> **What**: one line about what this log covers.
> **Period**: date range and scope.
> **Compacted**: AAAA-MM-DD from <raw source>.
> **Original**: `archive/<name>_<date>_raw.md` (kept intact).
> **How to read**: summary → decisions → debt → timeline.

## Executive summary

| # | Decision / root cause | Result | Evidence |
|---|---|---|---|
| 1 | ... | ... | ... |

## Decisions

### D-01 · <short title>

- **Context**: what was happening / the symptom.
- **Decision**: what was decided or fixed.
- **Why**: the cause and the reasoning (numbers, measurements).
- **Where**: `path:line` (code, ADR, config).
- **Evidence**: tests, live measurements, commits.
- **Status**: current | superseded by D-XX | pending

## Debt & pending

- [ ] ...

## Timeline

| Date/time | Milestone |
|---|---|
| ... | ... |
```

## Compaction rules

1. **Archive first**: copy the original intact to
   `archive/<name>_<date>_raw.md` with `status: archived`, `archived` and
   `archive_reason` in the frontmatter. Never compact in place without a
   recoverable original.
2. **Drop noise**: transcript markers (`USER:`, `ASSISTANT:`, `TOOL`), omitted
   fragments, overlapping windows and exact/near duplicates.
3. **Preserve**: decisions, causes, numbers, file paths, commits/ADRs, dates and
   pending items. If a number or path is load-bearing, keep it exactly.
4. **Never invent**: uncertainty stays visible. Keep the original phrase or mark
   `[?]`; do not smooth over contradictions.
5. **Verify**: write atomically (`.tmp` + rename), run
   `scripts/bank_janitor.py`, confirm `thresholds_tripped` is empty, and register
   the compacted file in the `## Compaction Index` of `MEMORY.md` with an `@ref`.
