# What an Orca automation can start on, run as and write

Research for [issue #359](https://github.com/possiblyneal/template/issues/359), under the map at
[#358](https://github.com/possiblyneal/template/issues/358). Facts only; the decisions that consume
them are separate tickets.

**Probe environment.** Orca CLI 1.4.287 on the Operator's Linux host, 2026-12-04. Sources are the
CLI's own help (`orca automations create --help`, `orca automations cancel-run --help`), the output of
`orca automations trigger-options --json`, and one trial automation created, run twice and removed in
this repository's `sanddollar` workspace.

## What starts a run

- **A schedule.** `--trigger` takes a preset (`hourly`, `daily`, `weekdays`, `weekly`), a 5-field
  cron expression, or an RRULE. A trigger always repeats. Times are the host's local time unless
  `--timezone` names a zone. (`create --help`)
- **A precheck.** `--precheck <command>` runs before each scheduled run; exit 0 continues, anything
  else skips the run and records `skipped_precheck`. The default time limit is 60 seconds. A manual
  `orca automations run` bypasses the precheck. (`create --help`)
- **An event, for a bot only.** `--on "<source>.<event>"` takes the place of `--trigger` and requires
  `--bot`. The GitHub events listed include `ci_failed`, `ci_passed`, `pr_opened`, `pr_merged`,
  `labeled`, `security_alert` and `workflow_finished`, and they fire only in repositories where the
  Orca GitHub app is installed. (`trigger-options`) `orca bot list` printed `No bots.` on this host,
  so no event trigger is usable today.

## Where a run happens

- `--workspace` runs in an existing worktree. `--repo` or a project target creates a new worktree per
  run, from `--base-branch`. With neither, the automation runs in the worktree it was created from.
  (`create --help`)
- The trial, created with `--workspace`, ran in that worktree on the branch already checked out
  there. Its run records carried `sessionKind: terminal`.
- `--setup run|skip` decides whether repository setup hooks run in a new worktree; omitted, current
  Orca skips setup. (`create --help`)

## What the agent session may do

The trial's agent was started as `claude --dangerously-skip-permissions --chrome`, read from its own
parent process's command line. A scheduled run on this host therefore prompts for nothing.
`--extra-agent-args` adds arguments after the host's default agent arguments and accepts only model,
effort and "a few safe options". (`create --help`)

## Overlap and missed runs

- Two manual runs started 1.7 seconds apart (start times 1796421554585 and 1796421556301) both ran,
  in the same worktree, and both completed. Nothing stopped the second while the first was going.
  Whether a scheduled run behaves the same was not observed.
- The trial was created with `missedRunPolicy: run_once_within_grace` and
  `missedRunGraceMinutes: 720` without either being asked for. `--missed-run-grace-minutes` sets the
  window. (`create --help`, the create reply) What happens to a run missed by more than the window
  was not observed.
- `orca automations cancel-run` marks a started run failed so it stops counting as running; it does
  not stop the agent. (`cancel-run --help`)
- The one earlier automation on this host has a run recorded `dispatch_failed` with the error "Orca
  stopped watching this run before it reported completion".

## Where a schedule lives

An automation is host state, created and edited through the CLI; `schedulerOwner` read
`local_host_service` on the existing one. No file in a repository declares it.

## Disabling an automation

`automations edit <id> --disabled` disables an automation and `--enabled` re-enables it.
Probed on 2026-12-04 with `orca-ide` on a throwaway automation created `--disabled`: the
record's `enabled` read `true` after `edit --enabled` and `false` after `edit --disabled`,
and the automation was then removed. `automations disable`, `enable`, `pause` and `update`
are not subcommands. `scripts/schedules pause` and `resume` use the `edit` form.
