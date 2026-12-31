# CI policy

The CI policy check scans GitHub Actions workflows and composite actions on every pull request in the grafana organization. If a check named **CI policy / ...**, such as **CI policy / Supply chain (frozen installs)**, fails on your PR, this page explains why and what to do.

These pages are for **users**, whose PRs the check runs on. **Maintainers**, who write or change the rules, should see [`semgrep/README.md`](../../semgrep/README.md).

## What it checks

The check runs [Semgrep](https://semgrep.dev), an open-source code scanner, with rules from this repository. It scans:
- YAML files under the repository's root `.github/` directory, except the waiver file
- any `action.yml` or `action.yaml`, in any directory

It doesn't read application code, scripts or Makefiles.

Rules come in packs, with one page per pack:

| Pack | Check name | What it flags |
| --- | --- | --- |
| [frozen-installs](frozen-installs.md) | CI policy / Supply chain (frozen installs) | Package installs that resolve versions at run time, and tools downloaded at run time |

## How it decides

- **Only new findings count.** The check compares your PR, merged into the target branch, with the target branch itself.
  - A finding is identified by its rule, its file, and the flagged command, up to the next `;`, `&`, `|` or end of line (following `\` line continuations).
  - It's new if the target branch doesn't already have it the same number of times. That happens when your PR adds a flagged command, adds another copy of one, moves one to another file, or changes the flagged command, for example by adding a package or a flag to it. Removing an [env setting](#what-the-check-cant-see) that covered a command also makes its finding new.
  - Moving a line within the file, re-indenting it, editing a comment after it, or editing a different command on the same line doesn't make the finding new.
- **Severity decides blocking.**
  - A new `HIGH` or `CRITICAL` finding fails the check.
  - A new `MEDIUM` or `LOW` finding shows as a warning and doesn't block.
- **Errors in the check don't block.** If the check itself fails, it passes with a `CI policy couldn't run` warning, and the job summary says so. Your PR wasn't checked in that run.
- **Inline suppressions are ignored.** The check ignores Semgrep's `# nosemgrep` comments and `.semgrepignore` files. Exceptions go in a waiver file, described below.

Findings appear as annotations on their lines in the PR's **Files changed** tab. GitHub shows at most 10 error annotations per step, so with more findings the last annotation says how many were left out. The job summary lists all of them. The annotation's title shows the rule id, such as `frozen-installs.npx`, and its message links to the rule's section in these docs. The job summary lists every new finding, and counts the ones already on the target branch.

## Fixing a finding

Follow the fix in the rule's section of the pack page. Most fixes add one flag or switch to the locked install command. Push the fix, and the check runs again.

### Fixing findings already on your branch

Findings that were on the target branch before your PR don't block, and the job summary only counts them. They carry the same risk as new ones, and a later PR that changes one of those commands will block. To clear them:

1. [Run the check locally](#running-the-check-locally) to list every finding in the repository.
2. Fix each one as its rule's section describes. Three rules can [fix their findings automatically](#applying-automatic-fixes).
3. Set up Renovate for the new pins in the same PR, as described in [Keeping pins up to date](keeping-pins-updated.md), so they don't go out of date.

The PR that fixes them passes as long as it doesn't add a new `HIGH` finding.

## External contributors

If you don't work at Grafana Labs, fix the finding if you can, using the pack page. If you aren't sure the fix is right, ask a maintainer in a comment on your PR.

If it can't be fixed, propose a waiver:
1. Open a separate PR that adds the entry to `.github/ci-policy-waivers.yaml`, as described below, and link it from your blocked PR.
2. Explain the reason in the waiver PR, and leave `owner` for a maintainer to fill in.
3. Once a maintainer merges the waiver PR, update your blocked PR's branch so the check runs again.

Adding the waiver to your blocked PR won't work, because the check reads waivers from the target branch.

## Keeping pins up to date

Pinned versions need regular updates to pick up bug and security fixes. [Keeping pins up to date](keeping-pins-updated.md) shows how to set up Renovate to open PRs that bump them, including versions inside `run:` steps.

## Waivers

Waivers are specific to this check, not a Semgrep feature. They replace Semgrep's `# nosemgrep` comments, which a PR could add to silence its own findings. A waiver lives in a separate file that's read from the target branch, so it's reviewed in its own PR. It also names an owner and a reason, expires within 90 days, and is logged each time it's used.

If a finding can't be fixed yet, add a waiver to `.github/ci-policy-waivers.yaml` (`.yml` also works; if both exist, `.yaml` is used):

```yaml
waivers:
  - rule: frozen-installs.npx          # rule id from the annotation title
    path: .github/workflows/deploy.yml # exact path of the flagged file
    match: npx vercel@latest           # optional: text on the flagged line
    reason: Why this is needed and when it goes away.
    owner: "@grafana/some-team"        # team or person responsible for removing it
    expires: 2027-03-01                # YYYY-MM-DD, at most 90 days out
```

**How a waiver takes effect:**
- **The check reads waivers from the target branch, not from your PR.** Merge the waiver in its own PR first, into the same branch the blocked PR targets. If that's a release branch, the waiver goes there, not into the default branch.
- **Then update the blocked PR's branch,** with the **Update branch** button or a new push, so the check runs against the new target. Re-running the old check isn't enough, because it reuses the old target commit.
- **The check doesn't verify who approved a waiver.** Review depends on the target branch's protection rules and code owners, as for any other change.

**What a waiver covers:**
- **Without `match`, a waiver covers every finding of that rule in that file.**
- **With `match`, it covers only flagged lines that contain that text.** Spacing differences are ignored.
- **A waiver only matters when a finding first lands.** Once the covered PR merges, the finding is on the target branch and no longer blocks, even after the waiver expires. After expiry, the waiver stops covering new findings, such as another copy of the command, or a change to the flagged command.

**Invalid waivers are ignored.**
- That includes a missing field, an unknown field, a `reason` shorter than 10 characters, or an expiry in the past or more than 90 days out.
- The waiver PR doesn't check its own entry. Problems only show up after the waiver merges, as warnings on the repository's next PRs. Before merging, check `rule` and `path` against the annotation.

## What the check can't see

The check only reads the text of workflow and action files, so a passing check doesn't cover installs it can't see in that text. Known limits:

- **Files it can't read.** Symlinks, files larger than 1 MB and files that aren't valid UTF-8 aren't checked. The check warns about each one and lists it under "Not fully checked" in the job summary.
- **Commands inside quoted strings,** such as `bash -c "npm install"`.
- **Commands built from variables or expressions,** such as `$NPM install` or `${{ inputs.command }}`.
- **Scripts that a `run:` step calls,** such as `./scripts/setup.sh`, `make deps`, or `package.json` scripts.
- **Actions and reusable workflows from other repositories** that a workflow references with `uses:`. Only the repository's own files are scanned.
- **Some environment settings.** The check recognizes `PIP_REQUIRE_HASHES` (pip), `UV_REQUIRE_HASHES` (`uv pip`), `UV_LOCKED` and `UV_FROZEN` set to `1` or `true` in an `env:` block of the step, its job or the workflow. In a composite action, only the step's `env:` counts. It doesn't recognize them when they're set another way: through `$GITHUB_ENV`, in a container's or service's `env:`, with a `${{ }}` expression, or through a YAML merge key (`<<:`). It also ignores them if the file assigns or unsets the variable in a shell command. In those cases the command is still flagged, so put the flag on the command.
- **Vulnerabilities in versions pinned in `run:` steps.** The check accepts an exact pin, such as `go install example.com/tool@v1.2.3`. GitHub's dependency graph doesn't include those versions, so neither Dependabot alerts nor Renovate's security updates cover them. Renovate's regular updates still bump them if you set up the [custom manager](keeping-pins-updated.md#versions-in-run-steps). Where you can, move tools into a lockfile, such as `go.mod` with `go get -tool`.
- **[Poetry](https://python-poetry.org/),** a Python package manager with its own `poetry.lock`. No rule covers it yet.

## Running the check locally

The rules are in [`semgrep/rules/`](../../semgrep/rules/). To scan your repository's workflows and actions with the same rules and engine version as the check, run this from the root of your repository:

```sh
git clone --depth 1 https://github.com/grafana/security-github-actions "$HOME/.cache/ci-policy"
docker run --rm -v "$PWD:/src" -v "$HOME/.cache/ci-policy/semgrep/rules:/rules:ro" -w /src \
  semgrep/semgrep:1.190.0@sha256:7addb2e70ff1a67e571b3b5ace219c6148b3cb0ba533008a6e1cf5d6ef164402 \
  semgrep scan --metrics off --disable-nosem --x-ignore-semgrepignore-files --config /rules .
```

- **To pick up rule changes later,** run `git -C "$HOME/.cache/ci-policy" pull`.
- **The two extra flags** make the scan ignore `# nosemgrep` comments and `.semgrepignore` files, as the check does.

A local scan shows every finding in your files, including the ones already on your default branch. In CI, only new findings block.

### Applying automatic fixes

Three rules can fix their findings for you: [pnpm-install](frozen-installs.md#pnpm-install), [bun-install](frozen-installs.md#bun-install) and [npx-local-bin](frozen-installs.md#npx-local-bin). To apply the fixes, run the same command with `--autofix` added after `semgrep scan`:

```sh
docker run --rm -v "$PWD:/src" -v "$HOME/.cache/ci-policy/semgrep/rules:/rules:ro" -w /src \
  semgrep/semgrep:1.190.0@sha256:7addb2e70ff1a67e571b3b5ace219c6148b3cb0ba533008a6e1cf5d6ef164402 \
  semgrep scan --autofix --metrics off --disable-nosem --x-ignore-semgrepignore-files --config /rules .
```

This edits your workflow and action files in place, for every finding of those rules, including ones already on your default branch. Review the changes with `git diff` before you commit them. Findings from other rules are listed but not changed.
