---
type: Note
---
# GitHub Repository Structure

### GitHub Automation

`.github/workflows/ci.yml`: Runs tests, linting, formatting checks, type checks, and builds on every pull request and every push to `main`. A passing same-repository pull request records its merge tree for landing verification. Self-hosted pushes reuse matching evidence through `scripts/ci-tested`. Hosted runners cache hook environments by OS, architecture, Python version, pre-commit version and hook configuration.

`.github/workflows/release.yml`: Validates a tagged release and publishes it, both through `scripts/release`. In a public repository it then attests build provenance and the SBOM for the files the release attached; the steps are guarded on visibility, so a private repository skips them and its release notes say the files are unattested.

`.github/workflows/security.yml`: Runs dependency audits and, when a scanner is present, a secret scan. Its weekly scheduled run ends in a job that opens, updates or closes one issue through `scripts/scheduled-run-issue`.

`.github/workflows/codeql.yml`: Runs GitHub's CodeQL static analysis on pull requests, on `main`, and on a weekly schedule. Its first job reads the repository's visibility and, where the repository is not public, stands the analysis down with a warning rather than failing, so the workflow starts scanning by itself if the repository goes public. Its `init` step carries a commented-out `config-file:` line — uncomment it, and add the file it names, to scope which paths are analyzed or run a broader query suite than the default. Its weekly scheduled run ends in the same issue job as `security.yml`'s.

`.github/workflows/scorecard.yml`: Runs OpenSSF Scorecard on pushes to `main` and on a weekly schedule, and uploads the results to code scanning as SARIF. Its first job reads the repository's visibility and, where the repository is not public, skips the analysis, since the action covers public repositories; the workflow starts measuring by itself if the repository goes public. Results are not published to the Scorecard API (`publish_results: false`), and none of its jobs is a required check. Its weekly scheduled run ends in the same issue job as `security.yml`'s.

Every job in all five workflows takes its runner from a `RUNNER` repository variable and falls back to `ubuntu-latest` when it is unset, so a repository redirects its own CI with `gh variable set RUNNER --body self-hosted` rather than by editing a workflow the template owns and colliding with it on the next update. Hosted is the default deliberately: a self-hosted runner on a public repository lets any fork's pull request run arbitrary code on the host, so the configuration that carries that exposure is never one a repository gets by accident. `codeql.yml`'s `analyze` job reads the variable only where its matrix asked for Linux, leaving Swift's `macos-latest` entry alone, and a self-hosted machine is not a drop-in for the hosted image — `docs/adrs/0004-select-the-runner-through-a-repository-variable.md` has the costs.

`.github/actions/setup-toolchains/action.yml`: Installs a toolchain for each language manifest present in the repository, and runs `scripts/system-packages install` ahead of all of them. Neither step decides anything here: each calls a script, so the same reading of the repository happens locally and in CI.

`.github/zizmor.yml`: Configuration for zizmor, a GitHub Actions workflow security linter run through pre-commit.

`.github/dependabot.yml`: Opens one grouped weekly pull request per ecosystem — the pinned action versions in `.github/`, the hook revisions in `.pre-commit-config.yaml`, one entry per language manifest the repository tracks, and one per directory holding a Dockerfile or Containerfile, which every `/repo-builder` flow derives rather than shipping.

`.github/ISSUE_TEMPLATE/`: Structured issue forms. `bug_report.yml` requires the observed and expected behavior; `feature_request.yml` requires the user need and an observable desired outcome. Each issue covers one change. Supporting evidence is optional, and reporters distinguish proposed checks from observed results. For a CLI or API body, use the form's field labels as Markdown headings. `config.yml` disables blank issues in the chooser and carries a commented-out `contact_links` block for a support destination.

`.github/PULL_REQUEST_TEMPLATE.md`: Structures a pull request description for a reviewer agent: intent, where to read first, decisions, what is out of scope, what was and was not verified, and merge danger. Every heading stays, with "None" where a section is empty, so an absent section is never mistaken for one with nothing to say. This is the one a pull request gets by default, and the only body shape: agent tooling checks a body against this file rather than carrying its own. It ships a commented-out line of links to the named templates under `.github/PULL_REQUEST_TEMPLATE/`, which are addons: nothing in GitHub's interface offers a named template, so uncommenting that line is what makes them reachable once the directory is adopted.

### AI Directives

The specific operating parameters for the AI agent.

`.claude/rules/`: Behavioral rules the AI follows — loaded at session start, or only when a matching file enters context if scoped with `paths:` frontmatter. Ships empty.

`.claude/skills/`: Reusable, multi-step prompts invocable by name as `/name`. Ships empty.

`.claude/output-styles/`: Templates controlling the format of the AI's output. Ships empty.

`.claude/agents/`: Specialized subagents with their own scoped context for isolated tasks.

`.claude/workflows/`: Scripts that orchestrate multiple subagents in sequence.

`.claude/agent-memory/`: Subagent persistent memory across sessions. Not shipped; created automatically on first use.

`.claude/hooks/`: Shell scripts wired to tool events by `.claude/settings.json`. Ships empty.

`.claude/settings.json`: Permission and tool configuration for this project. Ships with empty policy sections.

`.mcp.json`: Configures Model Context Protocol servers for this project. Ships empty.

`AGENTS.md`: The project's six-section work contract. It ships the shared Layout under Contracts and Commands under Commands & Verification. The first session fills the repository's Child Index. Run `scripts/structure --guide` for detailed placement rules.

`CLAUDE.local.md`: Personal, per-machine instructions, excluded by `.gitignore`. Not shipped. Claude Code reads `AGENTS.md` only when no `CLAUDE.md`, `.claude/CLAUDE.md`, or `CLAUDE.local.md` exists in the working directory or above, so a personal `CLAUDE.local.md` hides the project contract from Claude Code.

### Source Code, Tests & Infrastructure

`apps/<name>/`: One deployable service or durable domain boundary, owning its own dependencies, tests, and specs.

`apps/<name>/.unit.json`: How that unit runs and what it ships, as two independent facts — `run` (`oneshot`, `longlived`, `none`) and `ships` (`kind` of `executable`, `quadlet`, or `none`, carrying `targets` exactly when the kind is `executable`). Neither fact is detectable from the source, and `scripts/structure` requires the file on every unit and checks each value against a fixed enum. The skeleton ships `run: none, ships: none`, so adopting it is a value to change rather than a file to discover.

`apps/<name>/src/`: Source code for that unit.

`apps/<name>/tests/`: Convention (not a shipped directory) for tests of that unit that don't touch other units.

`apps/<name>/docs/specs/`: Convention (not a shipped directory) for specs describing that unit's own behavior and acceptance criteria.

`libs/`: Convention (not a shipped directory) for shared internal libraries, schemas, and utilities used by several apps. Definitionally empty until a second app exists to share them.

`tests/`: Convention (not a shipped directory) for repo-level tests spanning multiple apps or libraries. Definitionally empty until a second app exists to span.

`scripts/`: Portable shell scripts, run locally or in CI, covering checks, releases, security audits, and branch protection.

`scripts/libs/`: Shared shell libraries used by the `scripts/` entry points.

`scripts/libs/pytest_sandbox.py`: The pytest plugin the gate's Python test step loads with `-p`, beside running the suite in parallel under `pytest-xdist` and shuffled under `pytest-randomly`. For each test it points `HOME`, the XDG directories and `TMPDIR` into the test's `tmp_path`, and an audit hook fails any write outside that `tmp_path` and the paths `tempfile.mkdtemp` or `mkstemp` made, so a fixed-path collision between workers fails every run rather than now and then. `@pytest.mark.shared_state("reason")` runs a test outside it, and the gate's Result row lists each one. The audit hook sees the test's own process only.

`scripts/libs/sandbox_literal_paths.py`: The `sandbox-literal-paths` pre-commit hook's checker, the other half of the sandbox: it rejects, in test files and `conftest.py`, a fixed absolute or `~` path that reaches the filesystem (an `open`, `os`, `shutil` or `subprocess` call, `setenv`, a writing `Path` method) and any `Path.home()` or `expanduser`, since a child process writing one escapes the audit hook. A literal never sent to the filesystem passes, and so do `/usr/`, `/etc/`, `/bin/`, `/proc/` and `/dev/null`; any other line takes `# sandbox: allow-literal-path <reason>`. Stdlib only.

`scripts/detect`: Reports which languages are present in the repository and which capability adapters are wired, for use by scripts and workflows.

`scripts/system-packages`: Installs the apt packages `.github/system-packages.txt` names, ahead of every toolchain, and lists them without installing when asked to. That file is an addition by occasion rather than a shipped one, so the normal state is a repository where this installs nothing; the script exists shipped anyway because the occasion is a dependency that links against a system library, which is not something a generated repository can be asked to build the plumbing for at the moment it discovers it. Refuses a line naming two packages and a name beginning with `-`, since both would otherwise reach `apt-get` as a guess. Installs only what `dpkg-query` does not already report installed, so a runner that keeps its state between jobs reaches `apt-get` once rather than every run, and where something is genuinely missing and root cannot be reached it fails naming the packages rather than hanging on a password prompt.

`scripts/tests/`: Tests for the scripts themselves.

`scripts/script-tests`: Runs every `scripts/tests/*-test` concurrently, one per CPU, and prints each one's output whole once all have finished, naming every test that failed. Called by `scripts/check` and by `ci.yml`, so both run the suites the same way. The suites spend their time waiting on git and child processes, so running them side by side cuts the wall time several-fold.

`scripts/check`: The full local gate. By default it prints the Result table, findings under any check that failed, and a separate elapsed wall-time summary, by running itself under `scripts/summarize`, and it writes the complete run to `tmp/check.log` every time, passing or failing, since a pre-commit fixer repairs the file and a re-run no longer reproduces the failure. Timings name each stage and applicable language runner that ran; total is measured independently, and overlapping script-tests and CI durations are not additive. `--verbose` streams the whole run live, still writing the log. `--fast` is the commit-time gate: every step but `build`, which CI runs on the same commit before it can land. Exits with the gate's status either way. `scripts/script-tests` runs beside `scripts/ci`, since neither fills the CPUs, with its output printed once `ci` ends; the pre-commit sweep runs last, because its fixers rewrite files the other two read, and skips the hooks that repeat a step the gate already ran over the whole tree. When the Node lane runs and a root `package-lock.json` exists but `node_modules` does not, the lane runs `npm ci` once first (`node_install_deps` in `scripts/libs/detect.sh`), so a fresh checkout does not fail with `tsc: not found`; an existing `node_modules` is never reinstalled, a failed install is a `FAIL` on each Node row, and CI, which installs before any check, finds nothing to do.

`scripts/ci-tested`: Called by `ci.yml` on a push to `main` on a self-hosted runner, and nowhere else, since it reads hosted run state. Prints `skip=true` when an unexpired `ci-tested-tree-<tree>` artifact from a same-repository pull request run names the push's tree: a merge, squash or fast-forward onto a base that has not moved since that run. Anything else, including a failed query, prints `skip=false` and the checks run.

`scripts/summarize`: Runs a check command and prints its Result table — one line per check, the findings under any that failed — and the elapsed summary from `scripts/check`, dropping other output. Exits with that command's status, so it can stand in for the command rather than only report on it, and ends with a verdict line naming that status and a count per state. `scripts/check` is its first caller; it stays the way to read `scripts/ci` and any other command. It is the one consumer of the printed layout `scripts/libs/result.sh` documents, which is where a change to the column widths has to be reflected.

`scripts/run`: Starts a unit, dispatching on the `run` fact its `.unit.json` declares — a one-shot runs the program's own entry point, a long-lived one runs the dev server, `none` exits saying there is nothing to run. Names the unit when `apps/` holds several, since a run is one foreground process; `--entry <name>` names one of the programs the unit's own language manifest declares, required for the same reason when it declares several; everything after `--` reaches the program unchanged.

`scripts/package`: Delivers what a unit declared it ships. For `executable`, builds one binary per declared target into that unit's `dist/`, reporting a target the toolchain cannot reach as `not-applicable` with the reason named. For `quadlet`, validates the unit's `deploy/quadlet/` files instead — each `.build` names a Containerfile that exists, and each `.container`'s `Image=` is something a `.build` there produces or a fully qualified registry reference — and builds nothing, because systemd and podman build or pull on the deploy host. It never invokes a container runtime, so the full gate still passes on a machine with none. For `none`, says so and exits. Nothing in the gate calls it — packaging is not a check.

`scripts/fix`: The write half of what `scripts/check` checks, for every detected stack — the linter's own autofix, then the formatting, so what a lint rule rewrites is laid out by the formatter that follows it. Neither half is behind a flag: every autofix reached here is one the tool itself considers safe, withholding the rest as ruff does behind `--unsafe-fixes`, and it is a rewrite the linter would have demanded at the gate anyway. Go, Swift and Kotlin have no lint autofix distinct from their formatter, so `lint-fix` reports those three `not-applicable` rather than `unavailable`: there is no tool to install, and an `unavailable` would fail this command on every Go repository over a gap nothing can close. A `lint-fix` FAIL means findings remain that the tool could not fix itself, which is what every such linter exits non-zero for.

`scripts/integration`: Runs the integration tier — every `tests/integration/` directory in the repository, at whatever scope holder it sits under. The tier is a path the layout owns rather than a marker each language spells its own way, so where an integration test goes is read off the layout rules and not off seven idioms. It takes no unit name and discovers tests from the repository root, even when invoked from inside a unit. Nothing in the gate calls it, and the `test` capability excludes the tier for the two runners that discover tests by walking the tree, pytest and `go test ./...`. `integration` reports `not-applicable` for every language in a repository that has no tier, and for Rust, Swift, Kotlin, and C and C++ whether or not one exists — each names its integration tests somewhere its own build file decides, so `tests/integration/` is not a place any of the four looks and there is no runner for one to be missing.

`scripts/release`: `scripts/release prepare` reports whether a release is due, computes the next version from the commit types since the highest `v*` tag (breaking is a major, `feat` a minor, `fix` a patch), and retitles the changelog's Unreleased section where a changelog exists; it reaches neither GitHub nor the tag. `scripts/release due` is the `release` schedule's precheck: it asks origin for its default branch and tags, fetches that branch, asks the same question of it and changes nothing, exiting 0 when a release is due and its pull request is still to be opened, 1 when there is nothing to open (no release due, no changelog, a release pull request already open, or one landed and waiting for its tag), and 2 when the fetch or `gh` failed. With a tag, it validates the version tag against the changelog, packages every unit under `apps/`, and cuts a GitHub release with whatever those units produced attached. Packaging runs before the tag, so a build that cannot be made publishes nothing; a repository where no unit ships a file still releases. When a unit ships a file, the release also attaches `SHA256SUMS` and an SPDX SBOM written by Trivy, both under `tmp/release/`, and stops before the tag when either cannot be written; with no file to ship both report `not-applicable`.

`scripts/structure`: Audits where files sit against the Layout rules it holds as code — the root folder and file allowlists, the `apps/` unit-and-domain shape, the closed folder vocabulary under a domain, `src/` placement, and the Markdown-only rule for `docs/`. Called by `scripts/check` and by pre-commit on every commit. It reads each unit's `.unit.json`, whose whole purpose is to state what a tree cannot show; the three rules that turn on what other files contain are reported `not-applicable` rather than guessed. Reading a declaration needs `jq`, and its absence is reported `unavailable` rather than passed over.

`scripts/payload-parity`: Refuses a divergence between a repository's own `.github/` or `scripts/` and the copy a template payload ships to generated repositories, reading both which paths exist and what each one holds from the Git index, since it runs at pre-commit and the index is the tree being committed. `scripts/AGENTS.md` is the one root-only path, since it documents this repository's scripts. The shellcheck hook skips the payload's `scripts/` because this check holds it identical to the root's. `.github/dependabot.yml` is the one named content exception, and it differs twice. Its language entries are derived per repository from the manifests that repository tracks, so the payload copy must not carry an entry for a manifest it does not ship while the root copy carries the entry its own `pyproject.toml` earns. And where a repository tracks a `.pre-commit-config.yaml` under a payload, its `pre-commit` entry names that second directory so a hook bump reaches both copies; a repository with no payload has no such directory to name. Both differences are by design rather than by drift. Presence is still checked, so neither copy may go missing; a payload file the root deliberately dropped is excused only where `generation.features` in `.repo-template.json` records the omission, which needs `jq` and is reported `unavailable` without it; a divergence the record cannot excuse is still named on a host without `jq`. Where exactly one copy of a pair changed since `HEAD`, its finding ends with the `cp` and `git add` that mirror it, or the `git rm` that mirrors a deletion; where both or neither did, it names no direction. Reports `not-applicable` in a repository with no payload, which is every repository generated from one. Called by `scripts/check` and by pre-commit on every commit.

`scripts/schedules`: Registers the schedules `schedules.json` declares with Orca. `apply` creates, edits or removes automations named `<owner>/<repo>:<job>` until the host matches the file, each run in a new worktree from the default branch, and a second `apply` changes nothing. `check` reports per job whether the host matches and changes nothing. A host without the Orca CLI reports `unavailable`. The automation belongs to the checkout Orca has registered for the repository, whichever clone or worktree the command runs in; with none registered, `apply` fails naming it. `pause` disables this repository's automations and `resume` re-enables them, without reading `schedules.json`; `--all` covers every repository's schedules on the host, one row per repository. `check` reports a paused schedule as `not-applicable`, never `pass`, and `apply` leaves it paused.

`scripts/scheduled-run-issue`: Keeps one issue per workflow for a scheduled run nobody watched. Called by the closing job of `security.yml`, `codeql.yml` and `scorecard.yml` with the workflow's name and each earlier job's result: a failed scheduled run opens the issue titled `Scheduled <workflow> run failed`, labelled `needs-triage`, or comments on the one already open; a green one closes it; a cancelled run, or one no schedule started, changes nothing. That job is the only one in each workflow with `issues: write`.

`scripts/repo-settings-issue`: Keeps one issue for drifted hosted settings. Runs `scripts/repo-settings check` and reads its table: a `FAIL` row opens the issue titled `Hosted settings have drifted`, labelled `needs-triage`, or rewrites the one already open with each drifted setting as it stands and what restores it; a check with no `FAIL` and nothing unread closes it. A setting the check could not read closes nothing and the command exits non-zero. It writes issues and never a hosted setting. The `repo-settings` job in `schedules.json` runs it as its precheck, so a scheduled run starts an agent session only when the command failed.

`.structure-allow`: Convention (not a shipped file) for the permission the Layout rules refer to — one path per line to allow a named exception, a trailing `/` to stop the audit descending into a tracked fixture tree, save for one lookup that keeps a prefix over a domain's `src/` from failing the domain it defines. Absent until a repository needs one.

`tools/`: Convention (not a shipped directory) for helpers that must be built before they run, one directory per program.

`deploy/`: Convention (not a shipped directory) for deployment definitions, holding only `compose/`, `containerfile/`, `env/`, `quadlet/`, and `systemd/`. Valid at the repository root and beside a unit's `src/`.

`assets/`: Convention (not a shipped directory) for static assets — images, fonts, fixtures — at the root or scoped to the unit that uses them. Only what a program reads; a file it writes while it runs goes in its unit's `state/`.

`config/`: Convention (not a shipped directory) for the settings a program reads, its defaults, at the root or scoped to the unit that reads them. Values that differ per environment go in `deploy/env/` instead, so a default and its override are never the same file.

`examples/`: Convention (not a shipped directory) for runnable programs that show how the code is used — a client calling a library, a minimal app on a framework — and assert nothing, which is what tells one from a test. Opaque to `scripts/structure`, since an example is laid out the way its language lays out a program, `src/` included; still linted and formatted, since an example that does not build teaches the wrong thing.

`vendor/`: Convention (not a shipped directory) for third-party code kept verbatim, at the root or scoped to the unit that builds it; Go requires the name beside `go.mod`. Opaque to `scripts/structure`, and left out of every check and fix: `scripts/libs/detect.sh` excludes it from ruff, ty, pytest, and gofmt, and `.pre-commit-config.yaml` excludes it from every fixer and lint while its secret and large-file hooks still read it, so `scripts/fix` cannot turn the next re-vendor into a diff. A copy patched in place is a fork the repository maintains, and belongs in `libs/`.

Toolchain folders: `scripts/structure`'s `toolchain_folders` pairs a file with the folder its tool fixes beside it and cannot be told to move — `gradle/` beside `gradlew`, `public/` beside `package.json`. The folder is permitted only in that file's directory, at the root, a unit, or a domain, and is opaque. A framework that needs another entry gets it in the payload's table, so every repository carries the same one rather than its own `.structure-allow` line.

`state/`: Convention (not a shipped directory) for the files a unit's program writes while it runs, at the unit's root and excluded by `.gitignore` as `/apps/*/state/`.

`tmp/`: Git-ignored scratch space for temporary files, holding a `.gitkeep` so it survives being empty.

### Documentation & Knowledge Base

`docs/adrs/`: Architectural Decision Records — why past decisions were made.

`docs/specs/`: Convention (not a shipped directory) for specs of contracts spanning multiple apps. The default tracker, GitHub Issues, holds specs as issues instead, so a repository keeping them as files creates this directory itself.

`docs/plans/`: Convention (not a shipped directory) for plans written in plan mode, tracked so they land in the diff with the code they describe. Plan mode creates it on its first plan.

### Root Configuration Files

`.worktreeinclude`: Lists git-ignored files to copy into new Claude Code worktrees.

`.env`: Git-ignored file for local secrets and environment variables.

`schedules.json`: The repository's schedules — per job a name, a weekly trigger as an RRULE, the prompt its scheduled run starts with, and a precheck command that exits non-zero when there is nothing to do. Template-managed; `scripts/schedules` registers it. It ships three jobs: `repo-settings` on Monday keeps the drifted-settings issue, `land` on Tuesday, the day after Dependabot's weekly run, starts `/ship land --scheduled` when a Dependabot or `repo-builder/` pull request is open, and `release` on Wednesday starts `/ship release --scheduled` when `scripts/release due` exits 0, which ends at an open release pull request and never at a tag. Orca gives a precheck 60 seconds by default and skips the run when it ends one. The `land` and `release` prechecks end themselves at 45 seconds with `timeout`, which `scripts/doctor` requires, so a precheck that hung or could not read its answer starts the run, which reports the failure.

`.gitignore`: Specifies intentionally untracked files and directories.

`.gitattributes`: Git behavior for line endings, diffs, and language classification.

`.pre-commit-config.yaml`: Local checks that run automatically before a commit.

`.commitlintrc.yaml`: Commit message rules (Conventional Commits), plus a required `Generated-By:` trailer naming the model that wrote the commit. `scripts/attribute-commit` writes that trailer at `prepare-commit-msg` from `CLAUDE_COMMIT_MODEL`, the model ID an agent's user-level hook exports, or else from the entry that hook writes under `${XDG_CACHE_HOME:-~/.cache}/claude-commit-model/<session id>/` naming the exact command running, or else from the entry Codex's hook writes under `${XDG_CACHE_HOME:-~/.cache}/codex-commit-model/<thread id>/<call id>` for the running tool call (used instead when both agents are above the commit and Claude Code's shell does not hold that call's ID, so Codex is the nearer agent), or by rewriting an agent's `Co-Authored-By` line; the rule is what makes a commit fail when the hook is not installed rather than land unattributed, and a commit written by hand adds the trailer itself or is refused. `attribute-commit --check` at `commit-msg` refuses a trailer value that is not a model ID, such as a display name.

### Additions by Occasion

These live in `src/repository-addons/` and are never copied during generation — added by hand when the occasion arrives. `src/addon-adoption.json` lists what must be edited in each before it's safe to ship.

#### When someone else will use it

`README.md`: The public orientation page — what the project does, how to install it, and how to use it.

`CHANGELOG.md`: A per-version record of what changed, in Keep a Changelog format.

`.claude/rules/changelog.md`: Teaches the agent when a changelog entry is owed and how to write one, loading only when `CHANGELOG.md` enters context. Adopted together with `CHANGELOG.md` — one without the other is a defect, not a lighter choice.

`LICENSE`: The terms under which others may use, modify, and distribute the work. Ships as GNU GPL-3.0-or-later.

`AUTHORS`: The copyright holders — not the contributor list, which is `CONTRIBUTORS.md`. It exists so notices in the source tree can read `Copyright (C) <year> The <project> Authors` and be updated in one place instead of file by file. Adopted only with `LICENSE`, and only when copyright is held by more than one party; it does not change `LICENSE`, which ships verbatim.

`SECURITY.md`: The private channel for reporting a vulnerability, and what to expect after.

`SUPPORT.md`: Routes users to help, separate from the issue tracker. Uncomment the `contact_links` block in the payload's `.github/ISSUE_TEMPLATE/config.yml` to name the same destination on the template chooser.

`.env.example`: A sanitized template of `.env` listing required variables without exposing secrets. Ships as a commented scaffold — what the file is for, why every value in it is published, and example shapes to replace with this project's own variables.

#### When someone else will contribute code

`CONTRIBUTING.md`: How a change reaches the default branch — reporting a bug, proposing an enhancement, and opening a pull request.

`.github/PULL_REQUEST_TEMPLATE/release.md`: A pull request form for cutting a release — the version and range, what is shipping, breaking changes, migrations, and what publishing cannot undo.

`.github/PULL_REQUEST_TEMPLATE/hotfix.md`: A pull request form for a production emergency. Shorter than the default on purpose, and the shortening is the point: it asks what is broken, why it cannot wait, and — the section the default does not have — which parts of the normal process were skipped. Both are reachable only through a `?expand=1&template=<name>.md` URL, so adopting either means uncommenting the line of links the payload's `.github/PULL_REQUEST_TEMPLATE.md` already carries.

`CODE_OF_CONDUCT.md`: Baseline rules for community behavior. Ships as Contributor Covenant 3.0.

`CODEOWNERS`: Which accounts GitHub requests for review when a pull request touches a given path.

#### When the project outlives a single maintainer

`GOVERNANCE.md`: Who has final say, how routine decisions get made, and how disputes are resolved. Ships as a single-maintainer template.

`CONTRIBUTORS.md`: A public ledger crediting contributors, maintained by the All Contributors bot.

`.all-contributorsrc`: The All Contributors bot's configuration and contributor state.

#### When the repository has Discussions

`.github/DISCUSSION_TEMPLATE/<category-slug>.yml`: A discussion form, one file per category. The file name has to be the slug of a real category or the form is silently never shown. Two ship:

`.github/DISCUSSION_TEMPLATE/general.yml`: For the question documentation could not have anticipated — whether the project handles a situation, which of two approaches fits. It routes anything the documentation *should* have answered to the issue tracker as a defect, which is a decision about this project rather than a neutral default.

`.github/DISCUSSION_TEMPLATE/ideas.yml`: For working out whether something is worth building before anyone builds it. Asks for the problem before the solution, and sits upstream of the payload's `feature_request.yml` rather than duplicating it.

#### When releases are published from GitHub

`.github/release.yml`: Groups and filters the pull requests in GitHub's generated release notes. Read whenever those notes are generated — from the web UI, from the API, and from `scripts/release`, which generates them only for a repository with no `CHANGELOG.md`. A repository publishing from its changelog still reaches this file by the first two routes.

#### When the project publishes a site

`_config.yml`: Jekyll's configuration, read when the Pages source is "Deploy from a branch".

`404.html`: The page GitHub Pages serves for any path under the site that does not exist. Served by the Pages web server rather than built, so it works whichever way the site is published — Jekyll or not. One self-contained file with nothing linked out: every stylesheet or script an error page references is another path that can fail.

`.nojekyll`: Turns Jekyll off, for a site that is already built HTML or has a path starting with an underscore. Exactly one of these two is adopted: `.nojekyll` disables the processor `_config.yml` configures. It ships carrying a note explaining that choice, which is safe because Pages reads only whether the file exists and never what is in it.

#### When the development environment ships with the repository

`.devcontainer/devcontainer.json`: The container Codespaces and the editors' dev-container support build for this repository. Ships as a bare Debian image with no features, because the toolchains are what the template cannot know. Written as JSON with comments, which the dev container schema allows and `check-json` does not — both `.pre-commit-config.yaml` copies exclude the path for that reason.

#### When the work is academically valuable

`CITATION.cff`: Machine-readable citation metadata, which GitHub surfaces as a "Cite this repository" button. Root only.

#### When the project has gained traction

`.github/FUNDING.yml`: Displays a sponsor button on the repository. Read only from `.github/`.

#### When a helper needs to be built before it runs

`tools/AGENTS.md`: Creates `tools/` and owns it as a documented boundary — each helper gets its own `tools/<name>/` with its own manifest and source, and a helper that's just a shell script belongs in `scripts/` instead. Copied in only when the project needs a helper that must be built before it runs: a linter, a code generator, a protobuf plugin. Its sections ship seeded with what the template can know, including the trap: when a language requires a root workspace manifest, `scripts/check` cannot build or test its tools without that manifest. Swift is discovered from `Package.swift` files directly. Being a child document, it has to be added to the root `AGENTS.md`'s Child Index when adopted, or nothing walking the tree reaches it.

#### When a build links against a system library

`.github/system-packages.txt`: Names the apt packages CI installs before any toolchain is set up, one per line. Copied in when a dependency resolves its headers through pkg-config — a Rust `-sys` crate, a wheel built from source, a node-gyp module — and the runner image ships neither the headers nor the `.pc` file. That build passes on a developer machine that happens to have the library and fails in CI with a message about a build script rather than about a missing package, which is why the file ships carrying the guidance for finding the right name. Every line ships commented, so adopting the file is not itself the fix.

### Program Language Metadata

These languages have built-in or universally accepted package managers, meaning they have strict, required root-level files and app-level files

#### Python

**Root-level:** `pyproject.toml` workspace config via uv

**App-level:** `pyproject.toml`

#### Go

**Root-level:** `go.work`: Go will automatically create the lockfile, `go.work.sum`

**App-level:** `go.mod`: Go will automatically create the lockfile, `go.sum`

#### Typescript

**Root-level:** `tsconfig.json`. Defines workspaces `package.json`

**App-level:** `tsconfig.json`. `package.json` extends root config

#### Rust

**Root-level:** `Cargo.toml` contains [workspace] Rust will automatically create the lockfile, `Cargo.lock`

**App-level:** `Cargo.toml` contains [package] Rust will automatically create the lockfile, `Cargo.lock`

#### Swift

**Root-level:** None. Swift Package Manager has no workspace manifest; multi-package repository support has been an open request since 2017, so no root file enumerates members or produces a shared lockfile. Apps reach each other with `.package(path: "../../libs/<name>")` instead. An `.xcworkspace` can group packages for Xcode, but it is an IDE convenience, not a build contract, and command-line builds ignore it.

**App-level:** `Package.swift`: Swift will automatically create the lockfile, `Package.resolved`. Because there is no workspace, every app resolves independently and versions can drift between apps; pin shared dependencies deliberately.

#### Kotlin

**Root-level:** `settings.gradle.kts` defines the workspace via `include(":app")`, and each path must match a real directory. `build.gradle.kts` shared plugin and config applied to subprojects. `gradle/libs.versions.toml` version catalog holding the single source of dependency versions. `gradle/wrapper/` and `gradlew` pin the Gradle version itself; commit them.

**App-level:** `build.gradle.kts`

Unlike the package managers above, Gradle writes no lockfile by default. Dependency locking is opt-in and produces `gradle.lockfile` per project only after it is enabled and written. Without it, builds are not reproducible across time.

#### C, C++ and assembly

One language, `cpp`, built by CMake: a single build file compiles all three.

**Root-level:** `CMakeLists.txt` with `project()` and `enable_testing()`, reaching each unit through `add_subdirectory()`. CMake has no workspace file, so this file is the workspace. `.clang-format` and `.clang-tidy` sit beside it: neither tool reads a manifest, and each finds its file by walking up from the source. The binary directory is the gitignored root `build/`.

**App-level:** `CMakeLists.txt`

CMake writes no lockfile and Dependabot has no CMake ecosystem, so a `FetchContent` pin is one nothing bumps. clang-tidy and clang-format skip assembly, which neither can parse; CodeQL scans C and C++ without a build. A firmware unit's ship targets are not yet in the target vocabulary.
