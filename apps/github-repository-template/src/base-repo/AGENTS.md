## Purpose & Tradeoffs

## Ownership

## Child Index

This project is not yet indexed. Before continuing you must scan the repository, create an `AGENTS.md` in every child folder that is a durable boundary, and replace this message with one bullet per
child `AGENTS.md` — its path, then what that file owns. Go deep and scan files recursively to properly evaluate complexity. Do not create `AGENTS.md` files in dot folders. Never create a `CLAUDE.md`: Claude Code reads `AGENTS.md` only when no `CLAUDE.md` exists in the working directory or above.

## Contracts

### Layout

Add repository-specific contracts above this heading. Change shared layout rules in the template and carry them back with `/repo-builder`.

Put each independently delivered unit in `apps/<unit>/`. Keep code, tests and docs at the narrowest owning scope.
Before adding a unit, moving files, or changing an exception, run `scripts/structure --guide` for placement rules and the unit manifest.

## Execution & Escalation

## Commands & Verification

### Commands

Add repository-specific commands and checks above this heading. Change shared commands in the template and carry them back with `/repo-builder`.

Use these instead of per-language tools. `scripts/check` and `scripts/fix` run for every language present and report `pass`, `not-applicable`, `unavailable`, or `FAIL`.

- `scripts/check` — the full local gate, a superset of CI except the pull request's changelog check: doctor, structure, then lint, format, type check, test, and build with the script tests beside
  them, security audit, pre-commit over every file. Prints the Result table and elapsed wall times, with the full run in `tmp/check.log`; overlapping timings are not additive. `--verbose` streams everything;
  `--fast`, the commit-time gate, leaves `build` to CI and so is no superset of it.
- `scripts/fix` — lint autofix, then formatting.
- `scripts/summarize <command…>` — run a check and print its Result table, any elapsed summary, and a verdict line with its exit status and counts by state; read `ci` and other commands through
  this, since `scripts/check` already does.
- `scripts/run [unit] [--entry <name>] [-- args…]` — start a unit; the unit name is required when `apps/` holds several.

The Python test step runs the suite in parallel (`pytest-xdist`), in shuffled order (`pytest-randomly`, seed in its Result row), inside the sandbox plugin `pytest_sandbox.py`, which points `HOME`, the
XDG directories and `TMPDIR` into each test's `tmp_path`; the pre-commit, uv, Go, Cargo and npm caches stay shared. A test writes only under its `tmp_path` or a path `tempfile` created, never to a
fixed path, and does not depend on order; the `sandbox-literal-paths` hook rejects a fixed path a test file sends to the filesystem. `@pytest.mark.shared_state("reason")` exempts a test, which the
Result row then lists. `-n 0` runs serially and `-p no:randomly` unshuffled, for debugging only.

- `scripts/schedules check|apply|pause|resume` — `apply` registers each job in `schedules.json` as an Orca automation named `<owner>/<repo>:<job>`; `check` reports whether the host matches the file.
  `pause` disables this repository's schedules and `resume` re-enables them; `--all` covers every repository's on the host.

`ls scripts/` lists the rest, such as `doctor`, `integration`, and `package`.
