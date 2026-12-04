# What provenance, SBOM and Scorecard support these repositories can use

Research for [issue #361](https://github.com/possiblyneal/template/issues/361), under the map at
[#358](https://github.com/possiblyneal/template/issues/358). Facts only.

**Probe environment.** Account `possiblyneal` on the free plan, 2026-12-04; 22 of its 31 non-archived
repositories are private (`gh repo list`). Nothing was run; every claim below is from the cited page.

## Build provenance and SBOM attestation

- `actions/attest@v4` produces SLSA build provenance when given only a subject, and an SBOM
  attestation when `sbom-path` names an SPDX or CycloneDX file. It needs the job permissions
  `id-token: write`, `attestations: write` and `artifact-metadata: write`.
  ([actions/attest](https://github.com/actions/attest))
- "To use artifact attestations in private or internal repositories, you must be on a GitHub
  Enterprise Cloud plan." (same page) On this account that leaves the public repositories only.
- An attestation alone gives SLSA v1.0 Build Level 2; Level 3 needs the build in a shared reusable
  workflow. Public repositories sign through the Sigstore Public Good Instance and its public
  transparency log. `gh attestation verify <file> -R <owner>/<repo>` checks one.
  ([Artifact attestations](https://docs.github.com/en/actions/concepts/security/artifact-attestations),
  [Using artifact attestations](https://docs.github.com/en/actions/security-for-github-actions/using-artifact-attestations/using-artifact-attestations-to-establish-provenance-for-builds))
- Whether attestation works from a self-hosted runner is **unverified**: the pages read do not say.
- The action attests a file. In this template only a unit whose ship kind is `executable` promises a
  file; `scripts/release` notes that a `quadlet` unit is validated and produces none, and a unit
  shipping nothing produces none.
- Which tool writes the SBOM file was not researched. `security.yml` already installs Trivy; that
  Trivy can emit SPDX or CycloneDX is **unverified** this session.

## OpenSSF Scorecard

- "The Scorecard GitHub Action is free for all public repositories. Private repositories are
  supported if they have GitHub Advanced Security. Private repositories without GitHub Advanced
  Security can run Scorecard from the command line."
  ([ossf/scorecard-action](https://github.com/ossf/scorecard-action))
- Supported triggers are `push` and `schedule`, on the default branch only; `pull_request` and
  `workflow_dispatch` are experimental. Forks are not supported. Publishing results, which the badge
  and the REST API need, takes `publish_results: true` and `id-token: write`. (same page)
- Scorecard's checks include `Branch-Protection`, `Code-Review`, `Dependency-Update-Tool`,
  `Pinned-Dependencies`, `SAST`, `SBOM`, `Signed-Releases`, `Token-Permissions` and `Vulnerabilities`.
  ([Check documentation](https://github.com/ossf/scorecard/blob/main/docs/checks.md))
