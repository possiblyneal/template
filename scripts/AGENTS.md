# Scripts

## Purpose

Keep portable shell logic here so local runs and GitHub Actions use the same implementation. Put helpers that must be built before use in `tools/`.

## Ownership

Keep scripts in one directory regardless of caller. Read the script or suite header before editing it; this contract covers rules shared across scripts.

| Caller | Entry points |
|---|---|
| Operator | `doctor`, `check`, `fix`, `clean`, `run`, `integration`, `package`, `summarize`, `repo-settings check`, `schedules check`, `schedules apply`, `schedules pause`, `schedules resume`, `release prepare` |
| `.github/` | `ci`, `ci-tested`, `security`, `release`, `detect`, `changelog-check`, `system-packages`, `script-tests`, `scheduled-run-issue` |
| Schedules | `repo-settings-issue` (the `repo-settings` job's precheck and prompt in `schedules.json`), `release due` (the `release` job's precheck). The `land` job's precheck is a `gh pr list` in `schedules.json` itself, held by `tests/land-schedule-test` |
| Pre-commit | `adr-index`, `structure`, `payload-parity`, `attribute-commit` (with `--check` at `commit-msg`), `changelog-check` and `protect-branch` (`pre-push`), `worktree-cleanup` (`post-checkout`, `post-merge`) |
| Other hooks | `attribute-commit` (`prepare-commit-msg`), `worktree-cleanup --report` (SessionStart) |

## Local Contracts

- **Detection:** `libs/detect.sh` owns language decisions. Commands name a capability, not an adapter. `DETECT_LANGUAGES` and `DETECT_PRUNE_DIRS` control discovery.
- **Toolchains:** `check` uses the machine's versions; `.github/actions/setup-toolchains/action.yml` installs fresh versions in CI, except that the host must already have `rustup`.
  The setup action and `security.yml`'s cargo audit report a missing `rustup`. Check versions first when CI and local results differ. Pre-commit pins its tools by `rev`.
  The Go audit reads the local standard library and names the release that clears a finding.
  Pin versions in repositories that use the language, not in the shared payload: Dependabot cannot maintain those toolchain pins.
- **Node dependencies:** Node adapters call `node_install_deps` after `has_npm_script`: with a root `package-lock.json` and no `node_modules` it runs `npm ci` once per run, never on a stale lockfile (`npm ci` deletes `node_modules`, which a concurrent run may be using).
  A failed install is remembered and fails each Node adapter with its status; no npm stays `unavailable`. `tests/node-deps-test` covers it.
- **Adapters:** Capture exit status as well as output. Leave missing adapters absent so the probe reports `absent` and dispatch reports `unavailable`.
  An expected check that is unavailable fails the run. See the `libs/detect.sh` header for translation of nonzero statuses that do not indicate real failures.
- **Result output:** `summarize` parses `libs/result.sh`'s layout. Keep `tally` as the exit status.
  After at least one result row, the default EXIT trap prints `<command as invoked> exited <status>: <count per state>`; do not print a second verdict.
  Emit results in the shell that exits; a subshell's counts cannot reach its trap. A custom EXIT trap calls `result_exit_verdict`. `summarize` ends with the verdict of the command it ran.
- **Elapsed time:** `check` reports wall time separately from Result rows, for each stage and each language runner that ran. Stages and runners overlap; use the measured total instead of adding rows.
- **Stdin:** `script-tests` closes fd 0 for suites, `check` closes it for `structure`, and dispatch closes it except for `run`. `*_each` reads its list on fd 3.
  Capture pipeline output in a variable rather than using a reader that exits early: under `pipefail`, SIGPIPE becomes 141 and can be read as absent.
- **File mode:** Source `libs/*.sh` and `tests/libs/harness.sh`; omit the shebang and executable bit. Other scripts are executable and extensionless, so pre-commit can identify them by shebang.
- **Hooks:** `adr-index` and `structure` are hooks, not capabilities. Use `always_run` with no `files:` filter because staged path lists omit deletions.
- **Hosted state:** Only `repo-settings check`, `ci-tested` (called only by `ci.yml`) and `release due`, which lists the open pull requests, inspect hosted GitHub state, and only three commands write it. Two write one issue each and nothing else: `scheduled-run-issue` (called only by `security.yml`, `codeql.yml` and `scorecard.yml`, on scheduled runs), one per workflow, and `repo-settings-issue`, for the settings `repo-settings check` reports as `FAIL`. The tag form of `release` creates the GitHub release and its files; `release prepare` writes only the changelog, locally. No command writes a hosted setting. Other commands may still need network access. `schedules` reads and writes Orca automations on the local host and never GitHub.

## Work Guidance

**Adding a language:**

1. Add it to `DETECT_LANGUAGES`. Write `has_<lang>` and each supported `_capability_<check>_<lang>`; leave unsupported adapters absent.
2. Add a `_codeql_entry` row and the toolchain setup in `.github/actions/setup-toolchains/action.yml`.
3. Add its column to `tests/capabilities-test` against `language_capabilities probe`, marking intentionally `absent` cells.
   This suite detects a dropped language even if the gate stays green.
4. Add root manifests and lockfiles to `scripts/structure`'s `root_files`. Add the nested/root pair to `detect_orphan_manifests`'s `pairs`.
5. Add the manifest to `libs/dependabot.sh`'s `dependabot_ecosystem_of` if Dependabot supports it (it does not for C or C++).

**Adding a check:** Add it to `DETECT_CAPABILITIES`. Write adapters per language or declare inapplicability in `_capability_is_not_applicable`.

**Adding a suite:** Name it `tests/<name>-test`, report through `tests/libs/harness.sh`, test the public surface, and state coverage in the header.
Suites run concurrently: use private scratch repositories or write only paths the suite owns outright.
Each scratch repository has its own pre-commit store, since suites sharing one fail each other's `pre-commit` commands. A suite whose hook needs an environment from the operator's store exports `PRE_COMMIT_HOME="$harness_pre_commit_home"` after `scratch_repo`, as `commitlint-test` does.

**Mirroring edits:** Apply changes under `scripts/` to `apps/github-repository-template/src/base-repo/scripts/` as well. `payload-parity` exempts this contract only.

## Verification

`scripts/check` runs `structure` and `payload-parity`, runs `script-tests` beside `ci` (holding suite output until `ci` ends), then sweeps pre-commit, skipping hooks that duplicate gate steps.

`ci.yml` runs suites before toolchain setup but after installing pre-commit so `adr-index-test` and `commitlint-test` exercise hook wiring.
Pre-commit runs ShellCheck with `-x` against live scripts; payload parity covers the copies.

## Child Index

None.
