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
  `scripts/repo-settings` does not read that field.
- Whether a private repository on the free plan can allow auto-merge is **unverified**: neither page
  read states plan availability.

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
