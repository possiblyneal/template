# What GitHub offers for merging a pull request with nobody present

Research for [issue #360](https://github.com/possiblyneal/template/issues/360), under the map at
[#358](https://github.com/possiblyneal/template/issues/358). Facts only.

**Probe environment.** Account `possiblyneal`, a personal account on the free plan
(`gh api user --jq .plan.name` → `free`), 2026-12-04. `possiblyneal/template` is public. Of the
account's 31 non-archived repositories, 22 are private and 9 public (`gh repo list`); how many of
those were generated from this template was not counted.

## Auto-merge

- Auto-merge merges a pull request "after all required reviews and status checks pass", and must
  first be allowed in the repository's settings. Anyone with write permission can enable it on a pull
  request. It is switched off again when someone without write permission pushes to the head branch.
  ([Automatically merging a pull request](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/incorporating-changes-from-a-pull-request/automatically-merging-a-pull-request))
- `possiblyneal/template` has `allow_auto_merge: false` today (`gh api repos/possiblyneal/template`).
  `scripts/repo-settings check` reads that field as its `auto-merge` row (since issue #380).
- Whether a private repository on the free plan can allow auto-merge is **unverified**: neither page
  read states plan availability.

## The API fields behind three hosted settings

Probed 2026-12-04 with an admin token, for [issue #380](https://github.com/possiblyneal/template/issues/380).
The documented statuses are from
[REST API endpoints for repositories](https://docs.github.com/en/rest/repos/repos?apiVersion=2022-11-28).

- **Auto-merge.** `allow_auto_merge` in `GET /repos/{owner}/{repo}`, a boolean documented with default
  `false`. It read `false` on `possiblyneal/template` (public) and on the three private repositories
  probed (`switchboard`, `nanokvm-boot-lab`, `devex`).
- **Dependabot alerts.** `GET /repos/{owner}/{repo}/vulnerability-alerts`, documented as 204 "if
  repository is enabled with vulnerability alerts" and 404 if not, needing admin read access. It
  answered `204 No Content` with no body on all four repositories. `PUT` on the same path enables them.
- **Dependabot security updates.** `GET /repos/{owner}/{repo}/automated-security-fixes`, documented as
  200 with `enabled` and `paused` booleans and 404 "if Dependabot is not enabled for the repository",
  needing admin read access. It answered `{"enabled":true,"paused":false}` on all four. `PUT` on the
  same path enables them.
- `security_and_analysis.dependabot_security_updates.status` in the repository view read `enabled`
  on the public repository and the whole `security_and_analysis` object read `null` on the three
  private ones, whose endpoint above still answered enabled. The view is therefore not a source for
  this setting.
- A 404 from either endpoint was not observed: no repository probed has the setting off. What either
  endpoint answers on a plan that does not offer the setting is **unverified**.

## Dependabot pull requests in a workflow

- A workflow run that Dependabot triggers from `push` or `pull_request` is treated as if it came from
  a fork: it gets a read-only `GITHUB_TOKEN` and only Dependabot secrets. The `permissions` key can
  raise the token's scope.
  ([Troubleshooting Dependabot on GitHub Actions](https://docs.github.com/en/code-security/dependabot/troubleshooting-dependabot/troubleshooting-dependabot-on-github-actions))
- GitHub documents a "Dependabot auto-merge" workflow that reads the update type with
  `dependabot/fetch-metadata` and enables auto-merge on a condition such as
  `update-type == 'version-update:semver-patch'`.
  ([Automating Dependabot with GitHub Actions](https://docs.github.com/en/code-security/dependabot/working-with-dependabot/automating-dependabot-with-github-actions))

## What already gates a merge here

- The `main` ruleset (`apps/github-repository-template/src/ruleset.json`) requires the checks `CI`,
  `Security` and `Code scanning enabled`, allows only merge commits, and requires zero approving
  reviews. The `code-reviewed` label is not in it.
- The label is enforced by `/ship land`. In `land/scripts/land.sh`: with no arguments the scope is
  "the label set union the dependabot set" (line 65); a pull request needs the `code-reviewed` label
  and a `Reviewed-Head:` line (lines 175 to 185); a Dependabot pull request is "exempt from label and
  signoff" (line 127); its version class is read from the commit trailer, patch and minor pass, and
  a major is sent to triage (lines 196 to 205).
- So a `/ship land` with no arguments already lands only signed-off pull requests and Dependabot
  ones, while `/ship all` reviews and lands every open pull request (`all.md`, step 2).
- `gh api repos/possiblyneal/template/actions/runners` returned no runners, although
  `.repo-template.json` records `self_hosted: true`.
