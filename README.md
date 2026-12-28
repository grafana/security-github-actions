# Security GitHub-Actions
Repository for Security related GitHub Actions CI automation

Based on work from: https://github.com/grafana/grafana-github-actions

## Releases

Actions and workflows share one repository-wide version, starting with `v1.0.0`.
Use exact `vMAJOR.MINOR.PATCH` versions. Do not create moving `v1` or `v1.0` aliases,
reuse a version, or move an existing tag. Publish a new patch version for a fix.

### Enable immutable releases before the first publication

A repository administrator must enable **Enable release immutability** in the
repository settings under **Releases**. This protects the tags and assets of
future published releases. Drafts are not immutable.

Before each publication, an administrator must verify the setting:

```sh
gh api repos/grafana/security-github-actions/immutable-releases
```

Proceed only when the request succeeds and `enabled` is `true`. Stop if it is
`false` or the request fails. This endpoint requires repository Administration
read access, which the workflow's standard `GITHUB_TOKEN` does not have.
The workflow does not use an administrator credential or change this setting.

See [GitHub's immutable release documentation](https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases).

### Prepare a draft

1. Merge the reviewed changes into `main`.
2. Wait for **Release tooling tests** and all other checks on that exact `main`
   commit to finish successfully. Neutral or skipped ancillary checks are allowed.
   A green check does not replace inspecting scanner jobs that allow failures.
3. Open **Actions > Prepare release > Run workflow**. Select `main`, enter an
   unused version such as `v1.0.0`, and supply the full 40-character SHA of the
   current `main` commit.
4. Follow the draft link in the workflow summary.

The workflow refuses existing tags and releases, incomplete or failed checks,
and a target that differs from current `main` or the workflow's own commit.
If `main` advances during preparation, start a new run for the new commit.
The workflow only creates a draft. It never publishes a release, moves a tag,
or updates organization rulesets.

### Review and publish

1. Verify immutable releases are enabled using the administrator check above.
2. Review the draft's generated notes, target SHA, and successful checks.
   Confirm that its target SHA still matches the reviewed commit and no tag
   already exists for this version. Drafts can be edited after preparation.
3. Attach any release assets before publishing. These actions and workflows are
   consumed from the repository source and do not need additional build assets.
4. Publish the draft in GitHub.
5. Confirm the published release shows **Immutable** and that its tag resolves
   to the reviewed SHA. You can check the release flag with:

   ```sh
   gh api repos/grafana/security-github-actions/releases/tags/v1.0.0 --jq '{tag_name, immutable, target_commitish}'
   gh api repos/grafana/security-github-actions/git/ref/tags/v1.0.0 --jq .object
   ```

   If the tag object has type `tag`, retrieve
   `repos/grafana/security-github-actions/git/tags/<object-sha>` and follow its
   `object` to the commit. Compare that commit SHA, not just `target_commitish`.

Published release tags and assets are locked. Release titles and notes remain
editable. Fix a bad release with a new version rather than replacing its tag.

### Consumption and organization rollout

Prefer a full commit SHA with an exact release-version comment for action and
reusable-workflow references. Keep nested dependencies pinned as well.

Publishing a release does not promote it to organization-required workflows.
Rulesets that still reference `main` continue to pick up merges immediately.
Moving those rulesets to an approved release SHA, pilot testing, promotion,
and rollback are separate administrator operations tracked by
[#157](https://github.com/grafana/security-github-actions/issues/157).
The release workflow does not perform them.

### Test release tooling locally

Run the dependency-free safeguard tests with Node.js 22 or later:

```sh
node --test .github/scripts/prepare-release.test.mjs
```

The tests use mocked GitHub APIs and do not create releases or tags.
