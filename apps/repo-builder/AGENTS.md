# Repo Builder

## Purpose

Develops `/repo-builder`, which builds repositories from `apps/github-repository-template/src/base-repo/` and carries later template deltas into generated repositories.
The skill is a product under `apps/`; the tracked `.claude/skills/repo-builder` symlink exposes it without a second copy.

## Ownership

### Entry point and flow references

- `src/SKILL.md` — the entry point, and the only file Claude Code reads to decide the skill applies.

- `src/references/` — the flows the entry point routes to:
  - `lifecycle.md` — read whole only by an adopt.
  - `generate.md` with `generate-into-content.md`.
  - `update.md`, `adopt.md`, `retrofit.md`, `wayfinding.md`, `addon-adoption.md`.
  - `reporting.md` — at the end of any of them.

  `retrofit.md` indexes `retrofit-step-1-preflight.md` through `retrofit-step-9-publish.md`, each read at its named step. It states the records convention once and inlines the lifecycle rules
  needed throughout, each linked to its reasoning; a retrofit never opens the whole `lifecycle.md`.
  - `retrofit-unmet-bar.md` — read from step 7 only when the bar is unmet.
  - `retrofit-report.md` — read once the flow ends or stops.

  The reasoning behind the flow's shape is `docs/adrs/0005-stage-a-retrofit-locally-and-write-the-host-last.md`, which step files link rather than restate.

  `update.md` opens with its always-needed lifecycle rules, each anchor-linked, and places conditional rules at their triggering steps. It omits the first manifest's tools, hooks after a merge,
  ruleset satisfiability, and architecture records, which updates never read.

  `generate.md` inlines its eight lifecycle rules and links `### Working hooks in a candidate` at step 9. Step 1 reads `generate-into-content.md` only for a destination with content. Steps link
  `docs/adrs/0010-run-generates-fixed-steps-as-commands.md` for the fixed steps' reasoning.

  Add any newly needed lifecycle rule to the generate, retrofit, or update flow's list, or link its anchor at the step that needs it; the flow otherwise never reads it.

  `choosing_a_language.md` is the method behind wayfinding's short path.

### preflight.py and retrofit.py

- `src/scripts/preflight.py` — validates and describes inputs before a flow acts. Retrofit shares its git helpers and addon manifest reader, not its record helpers: every `load_provenance` check
  reads a `.repo-template.json` retrofit has not written yet. It reads a folder's deleted `CLAUDE.md` and added `AGENTS.md` in the update delta as one rename, status `R000`: git stops
  pairing them once the payload's text changes enough, and read apart the destination's file would be deleted unmerged.

- `src/scripts/retrofit.py` — runs a retrofit's fixed steps and reports each as JSON. Subcommands:
  - `instructions` — renames each tracked `CLAUDE.md` to `AGENTS.md` through `update.py`'s `rename_legacy_instruction_files`, imported inside the handler because `update.py` imports
    this module.
  - `proofs`, `normalize`, `facts`.
  - `references` — tracked lines naming a moved path or a script that now has a console script, read from the proofs record and each unit's `[project.scripts]`. It skips ADRs and plans at any depth,
    changelogs, and the proofs record's `copy.identical_paths`, and marks a basename or console-script stem several moves or units share as ambiguous with its candidates.

    Its record keeps the `moves` it searched so a rerun after repairs still searches a move the new proofs lost, and a mention resolving to a tracked file from its own directory or unit root is no hit
    unless that file sits at a move's old path.
  - `autofix`, `hooks`.
  - `sync` — fast-forwards the operator's clone onto a taken merge where it is clean on the default branch, and deletes each `emptied` directory the pulled tree leaves untracked unless it holds a
    file the proofs record's residue did not name.
  - `sweep`, `hosted read`, `hosted apply`.
  - `resume` — merges the default branch into a standing candidate, taking the default branch's side of a conflicted lockfile.
  - `report` — renders the final report from the records the others wrote; its Orca line read from the record `orca_icon.py` writes.
  - `pr-body` — renders the pull-request body from the records the others wrote.
  - `decide` — records the judgements both leave as slots.

  `SLOTS` keys each judgement once for both renderers; record-settled lines are not slots. `Report` accepts the slot table so `generate.py` uses its own keys.

  Unlike the read-only `preflight.py`, this file writes; it imports preflight's git helpers rather than copying them.

### update.py

- `src/scripts/update.py` — runs an update's mechanical steps and reports each as JSON. Subcommands:
  - `apply` — runs `update_preflight` and lands every delta path that needs no judgment, staged, at the payload's mode read from the target commit. A delta adding
    `scripts/libs/pytest_sandbox.py` to a destination whose root `pyproject.toml` does not declare both `pytest-xdist` and `pytest-randomly` is refused before any write. It lands:
    - an unmodified path;
    - a `current` path the destination already holds at the target, including a rename it already made, read at the new name when the old is gone (its old name reported `already-absent`);
    - an absent add;
    - an expired override;
    - a deletion the destination already made;
    - a `modified` path whose status is a modification or a rename and whose three-way merge is clean, written as action `merge` (a rename also in `removed` as a move);
    - every other tracked `CLAUDE.md`, renamed to `AGENTS.md` in place as a move (`vendor/` trees and dot folders excepted), with the manifest's `CLAUDE.md` ownership and override entries following;
    - every `.github/` path in the delta, plus `codeql.yml` unless the record omitted it by choice;
    - `dependabot.yml` — as the payload's file with the ecosystem entries derived from the destination's tracked manifests appended, staged.

    It skips overridden paths except under `.github/`, whose entry it lands over, counts as discarded, and reports under `refused_overrides` with the path the entry records (a `.github/` entry outside
    the delta is reported there too, not under `unmatched_overrides`). It lists the rest under `left` with a reason for the flow to reconcile by hand:
    - `conflicted` — a merge with overlapping edits;
    - `modified` — a deletion, a symlink, a rename whose new name the destination already holds, or a file `git merge-file` cannot run;
    - `absent`;
    - `product-owned` — including a rename whose old path is product-owned, a `CLAUDE.md` one still renamed in place;
    - `agents-md-exists` — a tracked `CLAUDE.md` whose folder already holds `AGENTS.md`;
    - `dot-folder` — a tracked `CLAUDE.md` inside a dot folder, where no `AGENTS.md` belongs, whose text the flow merges into the nearest `AGENTS.md` outside it;
    - `manifest-entries-differ` — a `CLAUDE.md` whose ownership or override entry says otherwise than the `AGENTS.md` entry already in the same list, reported beside the file's own rename or `left` entry;
    - `codeql-omitted-by-choice`.

    The manifest's `CLAUDE.md` entries follow a `CLAUDE.md` rename it leaves as well as one it lands, since the hand reconcile ends under `AGENTS.md`. Where the list already names `AGENTS.md`, an agreeing `CLAUDE.md` entry is dropped; a disagreeing one keeps every entry as it is and is `left` as `manifest-entries-differ`.

    A path the ignore file excludes is written to disk and not staged.

    Its output:
    - `applied` — counts by action (`write`, `merge`, `already-current`, `move`, `delete`, `already-absent`);
    - `applied_paths` — the same actions mapped to their paths, for `report`;
    - `removed` — each `delete`, `move` with its `old_path`, and `already-absent`, for step 6's grep;
    - `discarded` — each `.github/` path it overwrote, deleted, or moved over destination edits or a refused override, for the loss report;
    - `left`;
    - `dependabot` — null unless the delta holds `dependabot.yml`; `watched` the `[ecosystem, directory]` pairs parsed from the written file, `dropped` every pair the old file watched that it lacks;
    - `pruned` — each `apps/<unit>/src/.gitkeep` or `apps/<unit>/<domain>/src/.gitkeep` it deleted and staged because that `src/` tracks another file, a domain being any folder but `src/`, a scoped
      folder, or a toolchain folder, which `NOT_DOMAINS` lists and `test_update.py` holds to `scripts/structure`; `pr-body` lists them in the blast radius and `report` under Renamed/deleted;
    - `overridden` and `refused_overrides` as `{path, reason}`;
    - `unmatched_overrides`.

    The derivation reads the mapping and the YAML reader from the payload's `scripts/libs/dependabot.sh` at the target commit through bash and keeps no copy in Python; it reads workspace members
    itself, since the library has no reader for them, and a payload without the library fails the run.
  - `proof` — the copy proof of `references/reporting.md`'s "Reviewing the pull request", stateless and run before `advance`: `identical`, `total`, and the `authored` surface, with
    `.repo-template.json` always authored. Ignored payload paths count only where they are in the delta from the recorded commit to the target; the split itself is `copy_proof`, which takes the
    ignored paths from its caller so `generate.py filelist` shares it.
  - `pr-body` — renders the pull-request body from four records the flow saves beside the clone, named by appending to the destination path (`<destination>.apply.json`, `.proof.json`, `.check.txt`
    for the `scripts/check` table, `.settings.txt` for `scripts/repo-settings check`), and writes `<destination>.pr-body.md`.

    One section per `## ` heading of the destination's `.github/PULL_REQUEST_TEMPLATE.md` (its blast radius the delta without renames folded and without overridden paths), rendered from the records
    where they settle it, else a `[[FILL: <name>]]` slot (Decisions names each merged path when `left` is empty and is one otherwise), with the slot names under `slots`; a missing record fails naming
    it.
  - `advance` — rewrites `template.commit` textually so the file's formatting survives, refuses unless the `"commit": "<old>"` pair occurs exactly once, revalidates the manifest, and stages it.
  - `eligible --owner --template-repo --target [--clone <dir>]` — the several-destinations start. It lists the owner's non-archived repositories, reads each `.repo-template.json` through `gh api` (a
    repository without one, a 404, is omitted; any other read failure stops it), and reports `{repository, commit, verdict}` with `current`, `eligible` (a strict ancestor of the target) or
    `not-ancestor`. With `--clone` it writes an empty `<dir>/pytest.ini` and clones each eligible one to `<dir>/<name>` unless that exists, adding `cloned`.
  - `run` — the several-destinations path. For each clone passed to `--destination`, in order, it:
    - applies (record `.apply.json`; a non-empty `left` stops it as `reconcile`);
    - runs `npm ci` for a root `package-lock.json` (`install-failed`);
    - installs hooks through `retrofit.py`'s `hook_types`, `prior_hooks` and `install_hooks` where `.pre-commit-config.yaml` exists;
    - proves, advances;
    - runs `scripts/check` (on failure, or when it cannot run, the prior manifest text is restored and staged, `check-failed` or `stopped`);
    - runs `scripts/repo-settings check` (its `FAIL` rows are `drift` and its `unavailable` rows, or why it could not run, `settings_unavailable`, never a stop; that reason is also written to
      `.settings.txt` as a `settings unavailable <reason>` row so `report` reads it);
    - branches `repo-builder/<first 12 of target>`, commits with `--generated-by` as the `Generated-By` trailer, and renders the body.

    It reports `{destination, status, detail, drift, settings_unavailable}` per clone with `ready` for a finished one; a `PreflightError` or failed subprocess is `stopped`, and the next destination
    still runs.

    Each entry is also written to `<destination>.run.json` with the `target` and the `schedule`. `--schedule <job name>` marks a scheduled run: the body's Intent names the schedule and its Not
    verified section says the review was still to come, where an attended body says the review was skipped.
  - `publish` — pushes each destination's branch and opens its pull request with `<destination>.pr-body.md`, refusing one off a `repo-builder/` branch, with nothing ahead of the origin default
    branch, or whose body holds a `[[FILL:` slot. It is separate from `run` so the remote gate stays the parent's, and records each result as `<destination>.publish.json`; a destination whose record
    already says `published` keeps it and is not pushed again. A branch already on origin with an open pull request is recorded as `published` with that pull request and is not pushed over. One there at another commit with no open pull request is `refused`. A published destination then has `scripts/schedules apply` run in it, a host write under no remote gate, and its rows kept in the
    record as `schedules`; a host without Orca or a missing command is a row there and never fails the publish.
  - `verify` — reads each published pull request back, as step 9 of `references/update.md` describes. It waits on `gh pr checks`, and records `{destination, status, pull_request, base, head, files,
    template_commit, checks}` in `<destination>.verify.json`, with `not-published` for a destination whose `.publish.json` is missing or not `published`.
  - `issue` — for each destination, from `<destination>.run.json` (a missing one fails naming it) and `.publish.json`, keeps one open issue titled `Template update needs a hand` while the
    destination has no `published` record or its `drift` is not empty: it creates it with the destination's `needs-triage` label (respelled by `generation.features.triage_labels`), rewrites the open
    one with that exact title on a repeat run, and closes it once neither holds. The body carries the run's status and detail or the pull request, and each drift row with its command. It sends only
    `gh issue` calls, reports `{destination, status, detail}` with `opened`, `rewritten`, `closed`, `none` or `failed`, and records each in `<destination>.issue.json`.
  - `due --template-repo` — the `template-update` job's precheck. It reads the default branch's tip from `origin` with `git ls-remote`, compares it with the ref `refs/repo-builder/batch-update`,
    and exits 1 when they match, 0 when they differ or the ref is absent, and 2 when `origin` cannot be read. It writes nothing.
  - `mark --template-repo --target` — sets that ref to the target, which every worktree of the checkout shares, once a scheduled run has finished with no `failed` entry.
  - `report` — renders the Final report for several destinations from the six records beside each clone (`.apply.json`, `.proof.json`, `.check.txt`, `.settings.txt`, `.publish.json`, `.verify.json`;
    a missing one fails naming it) into `<first destination's parent>/report.md`, aggregating reconciliation and the authored surface by path with the destinations each applies to, and returns
    `{operation, path, slots}`.

    Preserved/Merged/Conflicted aggregates the merged paths, `none` when there are none; a line the records cannot settle (status when a destination is unverified, has no checks, or has a failing
    check conclusion, `left`, cleanup for an unpublished destination, pending action) is a `[[FILL: <name>]]` slot. Its Schedules section reads each publish record's `schedules`.

  Unlike the read-only `preflight.py`, this file writes; it imports preflight's helpers rather than copying them.

### generate.py

- `src/scripts/generate.py` — runs a generate's mechanical steps and reports each as JSON under the retrofit records convention. Subcommands:
  - `materialize` — archives the payload subtree at the exact source commit into `tmp/<repository-name>/` under the template checkout (`--template-repo`, default the working directory), runs `git
    init -b <default-branch>` there with no remote, and records `candidate`, `commit`, `subtree`, `head` and `payload_paths`. It refuses a candidate directory that already holds files, and fails when
    the archive leaves out a payload path, as an `export-ignore` attribute would.
  - `settings` — reads the candidate from `<records>.materialize.json` and sends step 5's writes through `retrofit.py`'s writers and `WriteLog`: the merge settings, Dependabot alerts and security
    updates, push protection, and the ruleset body `ruleset.json` beside the payload subtree, read at the materialize record's commit (`--template-repo`), recording each outcome, a 403 or 422 on push
    protection or the ruleset as `not offered`.

    Only where the ruleset was created, by this run or one the write log records, does it probe, pushing an empty `commit-tree` commit on the remote tip straight to the default branch and requiring
    `GH013`, and an accepted push exits non-zero naming the commit. `test_generate.py` holds the ruleset's required contexts to the payload workflows' job `name:` values.
  - `bootstrap` — reads the candidate from `<records>.materialize.json`, pushes a parentless empty-tree commit built with `commit-tree` to `origin`'s default branch, and records it as `root`. It
    refuses a default branch already on `origin` or one in the candidate that is not an empty root, and pushes an empty root already there, which is a push that failed.
  - `labels` — creates the sixteen triage roles (respelled by the candidate manifest's `generation.features.triage_labels`, which also turns case-variant renames off) and the five `wayfinder:`
    labels through `retrofit.py`'s `write_labels` and `WriteLog`, recording `created`, `renamed`, `existing` and `kept`, and fails on a refused write.
  - `hooks --tree <candidate>` — installs the candidate's hooks through `retrofit.py`'s `hook_types`, `prior_hooks` and `install_hooks` into its own `.git/hooks` at local scope, records
    `not-applicable` without a `.pre-commit-config.yaml`, and exits 1 unless every configured type resolves where git will consult it.
  - `filelist --tree <candidate> --commit <sha>` — reads the subtree and `generation.applications` from the candidate's `.repo-template.json`, maps the payload's `apps/app-name/` onto the first
    application, and records `missing`, `additions` and `strays` (the allowed candidate-only set is `.repo-template.json`, `docs/adrs/NNNN-*.md`, `docs/adrs/index.md`, every later application, and
    `.scratch/` where `generation.features.issue_tracker` is recorded), `ignored_present`, `ignored_tracked` (from `git check-ignore --no-index`), and `copy` from `update.py`'s `copy_proof`.

    It exits 1 on a missing path, a stray or an ignored-but-tracked path.
  - `manifest` — writes the candidate's `.repo-template.json` from `apps/github-repository-template/src/ownership.json` at the source commit, `--application` and `--feature`
    (`triage_labels.<role>=<label>` for a role, merged into the roles step 6 recorded; `codeql` and `prs_are_requests` take only their one word), keeping the `generation` step 6 wrote. It validates
    the file with `validate_manifest`, refuses a payload path no rule reaches, restores the earlier file on any refusal, and stages it.
  - `pr-body --tree <candidate>` — writes `<records>.pr-body.md`, one section per `## ` heading of the candidate's `.github/PULL_REQUEST_TEMPLATE.md`, from the materialize, manifest, settings, hooks
    and filelist records and `<records>.check.txt`, a heading it has no section for becoming a slot.
  - `publish` — refuses a body holding `update.py`'s `[[FILL:` marker or a candidate on its default branch, pushes the branch, opens the pull request with `gh pr create --body-file`, and records
    `pull_request`.
  - `report --repository --visibility [--stopped]` — renders `<records>.report.md`, reporting.md's Final report less Reconciliation, the drift and merge-settings-overwritten lines and Resumption,
    then step 14's First prompt unless stopped.

    It requires the materialize, bootstrap, settings, manifest, hooks, filelist and orca records, labels unless an issue tracker is recorded, and `check.txt`, failing on a missing one by name, reads
    `publish.json` where it exists, and reads the workflows no `pull_request` trigger reaches from the template at the filelist record's commit, since the candidate is swept by then.

  A step that ran and found defects writes its record with `ok` false and exits 1; a refusal writes none and exits 2.

  Both renderers use `retrofit.py`'s `Report` with generate's own `SLOTS`, write no JSON record, and return `path` and `slots`; generate has no `decide`, so every slot is filled by hand.

  It imports `preflight.py`'s git helpers, `retrofit.py`'s `record_path`, `load_required`, label, settings and ruleset writers, hook installer and report machinery, and `update.py`'s copy proof and
  slot marker rather than copying them.

### orca_icon.py, tests, and evals

- `src/scripts/orca_icon.py` — registers a clone in Orca and sets its emoji icon, for `references/generate.md` step 13 and retrofit step 9; an emoji icon already there is kept, any other replaced.
  `--records` writes the result to `<records>.orca.json`, which `retrofit.py report` renders as the Orca line.

  The orca CLI has no icon flag, so it sends the runtime's `repo.show`, `repo.add` and `repo.update` requests over the unix socket named in `orca-runtime.json`, resolved as the CLI resolves it
  (`ORCA_USER_DATA_PATH`, else the platform's user-data directory), and fails unless the icon the runtime stores is the one sent. Exit 3 is an unreachable runtime, which the flow reports rather than
  stops on; exit 2 is a refusal.

- `src/scripts/tests/` — the pytest suite over `preflight.py`, `retrofit.py`, `update.py`, `generate.py`, `orca_icon.py` (against a fake runtime socket) and `src/evals/verify_fixture.py`'s retrofit
  grading and handover tool check, plus four checks that are not about this unit's code:
  - `test_addon_adoption.py` — on the template payload.
  - `test_template_contract.py` — on whether the payload `AGENTS.md`'s Template Contract lists what the payload's `scripts/structure` enforces and names scripts the payload ships.
  - `test_reference_assertions.py` — on whether `src/references/` still describes a payload that exists and whether every payload path is reached by an ownership rule.
  - `test_pytest_sandbox.py` — on whether the payload's `scripts/libs/pytest_sandbox.py` fails a fixed-path write and passes `tmp_path`, `tempfile` and `shared_state` ones, serially and under xdist.

- `src/evals/` — `evals.json` and the fixture helpers the skill-eval tooling runs it against. `verify_fixture.py` grades a retrofit fixture (`retrofit`, `retrofit-red`) against the candidate
  worktree it finds on the destination clone's `retrofit/<first 12 of the target commit>` branch; it grades the candidate and the clone, not the chat report, which has no fixed path.

  The shape of a retrofit fixture (unit path, moved hashes, destination-only paths, the destination's original `main` and the remote's refs, the behavior the red scenario must leave alone) is written
  once into `fixture.json` by `setup_fixture.py`, and `verify_fixture.py` and its tests read it from there rather than hardcoding it.

## Local Contracts

**The link is the install.** `.claude/skills/repo-builder` is a tracked symlink to `../../apps/repo-builder/src`, delivered to every clone and worktree. Never ignore it or replace it with a copy:
an ignored link is missing from fresh worktrees; a copy goes stale. It targets `src/`, not the unit root: a skill directory is `SKILL.md` and its neighbors, not `.unit.json` or this file.

**Run the skill from this repository.** Its paths, including `apps/github-repository-template/src/base-repo` and `src/addon-adoption.json`, are repository-root-relative; pass the destination as an
argument, not the working directory. Elsewhere they resolve against the wrong tree.

A generate candidate is also root-relative, under gitignored `tmp/`: it cannot be committed here, and materializing it needs no outside-repository approval. `generate.py materialize` builds it;
`references/generate.md` step 3 and `SKILL.md` name it. Avoid further copies of the path.

**`ships.kind` is `none`.** The allowed kinds are `executable`, `quadlet`, and `none`; none describes a symlinked skill. Here `none` means the packaging adapters build nothing; the tracked link
provides delivery. A fourth kind requires changing `scripts/structure`, mirrored to every generated repository. `docs/adrs/0001-declare-unit-delivery-as-two-facts.md` gates the declaration's shape.

**Retrofit fixtures use the real layout audit.** `src/evals/setup_fixture.py` copies `scripts/structure` and `scripts/libs/result.sh` from `apps/github-repository-template/src/base-repo/`, so
scoring uses the destination's actual check surface. Moving either payload path breaks both retrofit scenarios.

**Two root-level checks name unit paths:** the `addon-adoption` pre-commit hook's `entry` and root `pyproject.toml`'s `testpaths`. Moving a file can break them silently. The Python manifest exists
for this unit and is never mirrored into the payload.

**A generate records its fresh clone for the operator's hooks.** `references/generate.md` step 13 appends the clone's real path, one per line, to
`${XDG_CACHE_HOME:-~/.cache}/claude-generated-repos/<session id>`, chained onto the `gh repo clone` so a reused or operator clone is never recorded. The operator's user-level hooks
(`shellscan.generated_repos` in `possiblyneal/devex`) read it and let that session write the clone as its own checkout; the path, the key and the one-root-per-line format are that reader's contract,
so changing any of them silently brings the prompts back.

**A retrofit's records sit at one prefix.** `<records>` is `tmp/<repository-name>.<first 12 of the payload commit>` under this repository.

Every `retrofit.py` subcommand requires `--records <records>` and writes its JSON to `<records>.<name>.json`, unlinking the earlier one first so a failed run leaves no stale record — `hosted apply`,
`references` and `decide` alone read it before the unlink, `hosted apply` keeping the writes a later call does not approve and `references` the moves it searched, unless a sweep has run since it was
written, and `decide` every earlier decision regardless, since judgements are recorded up to the report, after the sweep, until `resume` removes them for a run that judges again.

The write log `hosted apply` keeps and `sweep` removes is `<records>.writes.json`, derived rather than passed; `orca_icon.py --records` writes `<records>.orca.json` under the same convention, which
`report` renders as its Orca line; `report` and `pr-body` take no per-record flags and read them by name, so a missing record means its subcommand did not run.

A new subcommand whose output the report or the body needs writes a record under this convention rather than adding a flag to either renderer. `references/retrofit.md` states the convention for the
flow; this is its home for the code. `generate.py` follows it at the same prefix, `tmp/<repository-name>.<first 12 of the payload commit>`.

## Work Guidance

Keep `test_addon_adoption.py` and `test_reference_assertions.py` stdlib-only: both run under pytest and standalone in dependency-free pre-commit hooks. Pytest-only idioms break the latter.

`test_reference_assertions.py` checks mechanical claims:

- A destination path named by a reference exists in the payload or `repository-addons/`, and a cited decision record exists under `docs/adrs/`.
- A quoted Markdown heading exists in the payload or `src/references/`: it names either payload content a flow acts on or an address another reference cites, such as `generate.md`'s `### Step N`
  headings.
- A heading link resolves in its target, including `file.md#anchor`, a relative path such as `../x.md#anchor` resolved from the linking file's directory, and a bare `#anchor`. Retrofits read lifecycle
  sections through these links alone. Anchors follow GitHub's: retain non-ASCII letters, suffix repeated headings with `-1`/`-2`, and skip fenced code, including indented fences.
- A code span in a `generate.md`, `retrofit.md` or `update.md` bullet linking `lifecycle.md#<anchor>` appears verbatim in that section. Correct a drifting extract to quote its source; do not loosen
  the check.

The check cannot judge whether a sentence about a named file is correct. Extend it with mechanically decidable claims, without weakening these checks.

It also checks that every shipped payload path is reached separately by both this repository's `.repo-template.json` and the canonical `apps/github-repository-template/src/ownership.json` written
by every generate. Unmatched paths are product-owned and would escape updates. The lists may diverge: this repository's manifest adds its own merges to the payload's shape. Keep both complete.

For stdlib-only execution, `reaches()` copies `preflight.py`'s `path_matches` for the two list shapes. It is strictly narrower, so it can only false-alarm.

Run every hand-written git command in `test_preflight.py` through its `git` or `git_output` helper, never `subprocess.run` directly. Each call supplies `-c user.name`/`-c user.email`: hand commits
otherwise fall back to ambient git config, absent on the CI runner with its empty gecos field, and fail with "empty ident name". `test_retrofit.py` imports both helpers rather than copying them.

`src/scripts/tests/conftest.py` sets `GIT_CONFIG_GLOBAL` and `GIT_CONFIG_SYSTEM` to `/dev/null` for pytest, as `scripts/tests/libs/harness.sh` does for shell suites. Bypassing the helper then fails
locally as in CI, and test commits do not run the operator's global hooks. Fixture commits are exempt: `src/evals/setup_fixture.py` supplies its own `GIT_ENV`.

For a subcommand that commits itself, such as `hooks` in its throwaway worktree, provide the identity through `GIT_AUTHOR_*`/`GIT_COMMITTER_*` in its test environment. A case needing global config
supplies its own `GIT_CONFIG_GLOBAL`, overriding the suite's.

`HooksTests` run the payload's real hooks and skip, naming why, where pre-commit cannot build their environments. They copy the payload over the fixture rather than building a retrofit's real layout,
and set a prior `core.hooksPath` per case through that isolated config — none, global, or local — since which directory git was running decides what gets chained. The host is the one thing the
suite stands in for:

`stub_gh` in `test_retrofit.py` puts a `gh` first on `PATH` that replays recorded responses and logs every call, so a test asserts both what the host answered and which writes were sent.

## Verification

- `uv run pytest` — the suite, bounded here by the root `testpaths`. Runs inside `scripts/check` as the Python test capability.
- `pre-commit run addon-adoption --all-files` — the payload manifest check, at this unit's path. Runs on every commit.
- `pre-commit run reference-assertions --all-files` — the references-against-payload check. Runs on every commit.
- `src/evals/` is run by the skill-eval tooling against the fixtures its helpers build. It is not part of `scripts/check`: an eval invokes the skill, which is a model run rather than a check.

## Child Index

None.
