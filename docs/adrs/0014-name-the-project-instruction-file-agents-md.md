---
type: Architecture Decision Record
title: Name the Project Instruction File AGENTS.md
description: Generated repositories and this one keep project instructions in AGENTS.md at every scope, never CLAUDE.md, and updates and retrofits migrate the old name.
scope: [global]
tags: [documentation, tooling, repo-builder]
generated: { by: "agent/claude-sonnet-5-5", at: "2026-12-01T00:00:00Z" }
superseded_by:
status: proposed
---

# Name the Project Instruction File AGENTS.md

## Decision

The project-level instruction file is `AGENTS.md` at the root, in every child scope, and in addon folders, in this repository and in every generated one, but never in a dot folder, as the payload contract's Child Index rule states, although Claude Code also reads `.claude/AGENTS.md`. A repository never carries a `CLAUDE.md` beside it or in a dot folder; the text of a `.claude/CLAUDE.md` belongs in the nearest `AGENTS.md` outside the dot folder. The user-level `~/.claude/CLAUDE.md` is outside this decision: Claude Code has no user-level `AGENTS.md`. Earlier ADRs, plans, and research notes keep the old name as a record of what was true then.

## Context

Claude Code v2.1.277 and later reads `AGENTS.md` (and `.claude/AGENTS.md`) in the working directory and above only when no `CLAUDE.md`, `.claude/CLAUDE.md`, or `CLAUDE.local.md` exists in the working directory or above. A subdirectory `AGENTS.md` loads on demand when a file there is read and that subdirectory has no `CLAUDE.md` of its own (source: the "AGENTS.md" section of https://code.claude.com/docs/en/memory). A repository holding both names therefore loses `AGENTS.md` entirely. Other agents read `AGENTS.md` natively.

## Alternatives Considered

- **Keep `CLAUDE.md`.** No migration, but the contract stays readable by one tool only.
- **Ship both, one importing the other.** A `CLAUDE.md` anywhere at or above the launch directory hides `AGENTS.md`, so the second file would be the only one read and the first would drift.
- **Ship `AGENTS.md` and a `CLAUDE.md` symlink.** The symlink is a `CLAUDE.md` to Claude Code, so it also hides `AGENTS.md`.

## Consequences

- The payload, `scripts/structure`'s root allowlist, `.repo-template.json` ownership, `contract-eval`, and the `check-added-large-files` exclusion name `AGENTS.md`.
- `update.py apply` renames a destination's managed root `CLAUDE.md` through the delta's rename, which preflight pairs from a folder's deleted `CLAUDE.md` and added `AGENTS.md` where git's similarity detection reports them apart, merging the template's change into the destination's text, and renames every other tracked `CLAUDE.md` (not under `vendor/`) in place, except inside a dot folder: one there is reported as `dot-folder` for its text to be merged into the nearest `AGENTS.md` outside it. A rename into a path the destination's ownership rules do not reach keeps the old path's ownership. A folder holding both files is reported as `agents-md-exists` for a hand merge.
- `preflight.py retrofit` reports a destination's `CLAUDE.md` as the payload `AGENTS.md`'s collision, with `held_as`; step 7 of the retrofit renames the rest.
- A personal `CLAUDE.local.md` still hides the project `AGENTS.md` from Claude Code. The payload keeps ignoring it.
- `InstructionsLoaded` hooks do not fire for `AGENTS.md`.
- `scripts/structure` does not reject a nested `CLAUDE.md`; only the update and retrofit flows look for one.
