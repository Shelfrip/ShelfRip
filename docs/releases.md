# Release maintenance

Release-please proposes a version and changelog PR from Conventional Commits on `main`.
Review and squash merge that PR to create the version tag and GitHub release. The Windows
and Linux package workflows then build from the release tag and attach their artifacts.
They also build on ordinary PRs, so packaging failures can be found before release.

## One-time repository setup

These settings require a repository administrator; merging the workflow files alone does
not configure or enforce them.

In **Settings → General → Pull Requests**, choose exactly:

- **Allow squash merging:** on.
- **Default commit message:** **Pull request title and description**.
- **Allow merge commits:** off.
- **Allow rebase merging:** off.

Protect `main` with a branch rule or ruleset requiring pull requests and the
**Conventional PR title** check, alongside the existing tests and package checks. Require
branches to be up to date, and avoid bypasses or direct pushes that would skip these
checks. Each merged PR then becomes one commit with its validated title and description.
Check the final squash message before merging; GitHub still lets the merger edit it.
Working commits should follow the convention too, but the title check validates the
single subject that will enter `main`, not every intermediate commit.

In **Settings → Environments**, create an environment named **release** with no required
reviewers. Under **Deployment branches and tags**, select **Selected branches and tags**
and add only the branch **main** (not a tag rule). The workflow references this environment;
its settings must be configured separately. Release PRs go through normal PR review and
merge approval; environment approval would also gate routine release-PR updates on every push.

Create an environment secret named **RELEASE_PLEASE_TOKEN** inside **release**, removing
any repository-level copy. Use a fine-grained personal
access token restricted to this repository, granting **Contents**, **Pull requests** and
**Issues** read/write permissions. Use an account allowed to create release branches,
PRs, labels, tags and releases; it does not need to bypass review for merging. Follow
organization approval requirements and rotate the token before it expires. If repository
policy requires it, enable **Allow GitHub Actions to create and approve pull requests**.

If the token is missing, the workflow reports a notice and skips the release-please step
successfully, so pushes do not fail while release automation is unconfigured. The token
check runs inside the environment because environment secrets are only available there.
The workflow deliberately avoids falling back to
`GITHUB_TOKEN`: events created with the default token do not start subsequent CI and
release workflows. See the [release-please credential documentation](https://github.com/googleapis/release-please-action#github-credentials).
No token is used in PR validation or package build jobs. Release automation runs only
on `main` in `Shelfrip/ShelfRip`; manual dispatch uses the same restriction.
Other jobs on `main` that reference the environment can also access its secrets; the
environment restriction is not specific to this workflow.

## Versions and publishing

The initial manifest version is **1.2.0**, matching the existing **v1.2.0** release. The
bootstrap SHA points at that release's commit so the first changelog does not re-list
older history. Once release-please has created its first release, the bootstrap setting
is ignored. If another manual release lands before this setup, update the manifest,
`version.txt`, `paths.py` and bootstrap SHA to that release before enabling automation.

The `simple` strategy updates `version.txt`, `CHANGELOG.md` and the manifest. The annotated
`APP_VERSION` line in `paths.py` is updated by its generic extra-file updater. Keep the
annotation: both packagers and the application's update checks use `APP_VERSION`.
CI checks all three version values agree, and release builds require a matching `vX.Y.Z`
tag. Review the generated changelog and version bump before merging each release PR.

Windows packaging requires Inno Setup on the runner and produces both the Setup executable
and portable ZIP. Linux packaging produces its tarball and checksum. A GitHub release can
appear before its assets finish building; check both publishing jobs before announcing it.
There is no code-signing step added here.

If packaging fails, repair the failure and rerun the failed jobs for that release. If an
upload partly succeeded, remove only the affected assets before retrying; the upload jobs
do not silently overwrite existing release assets. Do not move an already published tag.
Manual **Release please** dispatch can retry a failed release-please run after fixing its
credentials or configuration. Package workflow dispatches build artifacts without publishing.

No release is published by running local tests or by opening a PR for these workflows.
