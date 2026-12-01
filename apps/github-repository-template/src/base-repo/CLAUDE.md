## Purpose & Tradeoffs

## Ownership

## Child Index

Read the instructions governing the paths you will touch. Add a child CLAUDE.md when an area has a durable rule its parent cannot express clearly. Build a repository-wide index during onboarding or when requested.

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

`ls scripts/` lists the rest, such as `doctor`, `integration`, and `package`.
