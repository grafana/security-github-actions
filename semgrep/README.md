# Semgrep CI policy rules

Static checks on GitHub Actions workflows and composite actions, run on every
PR in the grafana org by [`org-required-ci-policy.yml`](../.github/workflows/org-required-ci-policy.yml).
This page is for **maintainers**: people who write or change the rules, or run the check.

**Users**, whose PRs the check runs on, should start with the [CI policy docs](../docs/ci-policy/README.md). They explain what each rule flags, how to fix it, and how to request a waiver.

## Layout

| Path | What |
| --- | --- |
| `rules/<pack>.yaml` | One rule pack per file. Every file here runs org-wide. |
| `tests/<pack>.yaml` | `# ruleid:` / `# ok:` test cases for the pack. |
| `tests/<pack>.fixed.yaml` | Expected output after autofix, if the pack has `fix:` rules. |
| `ci/ci_policy.py` | Diffs findings against the base commit, applies waivers, reports. |
| `custom-rules.yaml` | Older rules for this repo's own scan (`semgrep.yaml`); not org-wide. |

## How the org-wide check behaves

- One job, `Supply chain (frozen installs)`, runs every file in `rules/` against the calling repo.
- A change fails only when it adds a `HIGH` finding. `MEDIUM` findings show as warnings. (`CRITICAL` and `ERROR` would also block, and `LOW` would warn, but the rules don't use them.)
- Rules always come from `main` of this repo. Merging a rule change here changes the check for every repo on its next PR run.
- `# nosemgrep` comments and repo `.semgrepignore` files are ignored. Exceptions go in waivers.
- If `ci_policy.py` raises an error, including a Semgrep failure, the check passes with a `CI policy couldn't run` warning, says so in the job summary, and logs an `error` event. A bug in the check shouldn't block merges org-wide while it's new. Failures in earlier steps, such as checkout, still fail the job.

For how findings are compared with the base commit, and the waiver format, see the [user docs](../docs/ci-policy/README.md).

## Log events

The check prints one line per event, `ci-policy {json}`, inside a collapsed `CI policy details` group in the job log. Event types are `finding`, `waiver`, `env`, `summary`, `skipped` (the repo has no workflow or action files), `unchecked` (a file Semgrep would skip silently: a symlink, larger than 1 MB, or not UTF-8), `scan_errors` and `error`.

Every event has the same context fields, set to `null` when unknown: `schema`, `repo`, `pr`, `sha`, `run_id`, `run_attempt`, `gh_actor`, `gh_event` and `policy_sha` (the commit of this repo's rules and script that ran). `schema` is the format version (`LOG_SCHEMA` in `ci_policy.py`). Bump it when you rename or remove a field, since dashboards depend on the names.

A run that gets as far as the script logs exactly one of `summary`, `skipped` or `error`. A run with none of them failed before or during the script, for example at checkout or by the timeout.

For log queries, only `event`, `rule`, `severity`, `gh_event` and `schema` are safe to use as labels or `by()` keys. The others, such as `repo`, `path`, `reason` and `detail`, have too many distinct values or are free text. Filter on them instead.

## Waiver design

Waivers are our own mechanism, built in `ci/ci_policy.py`. Semgrep's own suppressions, `# nosemgrep` comments and `.semgrepignore` files, live in the repository being scanned, so a PR could silence its own findings. The check turns both off, and waivers take their place. These properties keep exceptions possible without letting a change approve itself:

- **Separate review.** Waivers are read from the base commit, so the PR they cover can't add them. Each waiver goes through its own PR, under the target branch's protection rules. A repository whose branch protection requires code owner review can add a `CODEOWNERS` entry for `.github/ci-policy-waivers.yaml`, to require a specific team's approval.
- **Accountability.** Every waiver has an `owner` and a `reason`.
- **Short life.** Every waiver expires within 90 days. Expiry doesn't re-block findings that already merged, because findings on the base branch never block. An expired waiver stops covering new findings, and shows as an ignored-waiver warning on the repository's next PR.
- **Narrow scope.** A waiver covers one rule in one file, and optionally only lines that contain its `match` text.
- **Fail closed.** A waiver with a missing or unknown field, a short reason, or a bad date is ignored, and its findings are reported as if it weren't there.
- **Visibility.** Each use is logged as a `ci-policy` `waiver` event with the rule, path, owner, reason and expiry.

Other checks that need exceptions can follow the same pattern.

## Changing rules and packs

A pack is one file of rules, `rules/<pack>.yaml`, with its tests in `tests/<pack>.yaml` and its user docs in `docs/ci-policy/<pack>.md`. A change to what a rule matches touches all three files in the same PR.

Rules always run from `main`. Merging changes the check for every repository on its next PR run, so use a `MEDIUM` severity first for anything new or wider.

The `ci-policy` log lines only show findings that PRs add. They don't show findings already on base branches, or what a rule would find before it ships. To measure a rule before shipping it, scan a sample of repositories locally, as in [Running the check locally](../docs/ci-policy/README.md#running-the-check-locally).

### Rule conventions

- **Ids** are `<pack>.<rule>`, in lowercase letters, digits and dashes. Treat an id as permanent. If you rename a rule, waivers that name the old id stop applying, links in old annotations break, and the `ci-policy` logs split across both ids. Findings already on base branches don't become new, because both sides of the diff use the same rules.
- **Metadata:** every rule sets `metadata.pack` and `metadata.doc_url`. Set `doc_url` to `https://github.com/grafana/security-github-actions/blob/main/docs/ci-policy/<pack>.md#<short-id>`. A unit test checks that every `doc_url` has this form and that the heading exists.
- **Severity:** `HIGH` blocks and `MEDIUM` warns. Don't use `CRITICAL`, `ERROR` or `LOW`.
- **Env settings:** if an env var has the same effect as the flag the rule looks for, list it in `metadata.env_flags`, such as `env_flags: [UV_LOCKED, UV_FROZEN]`. `ci_policy.py` then drops the finding when the step's, job's or workflow's `env:` sets one of them to `1` or `true`. Only list a variable that makes the command fail when it can't be safe, as `UV_LOCKED` does, and test that the tool really reads it. If two tools share a command but read different variables, give each its own rule, as pip-install and uv-pip do.
- **Paths:** keep `paths.include` to workflow and action files, and exclude the waiver files, as the existing rules do.
- **Regexes:** the comment at the top of `rules/frozen-installs.yaml` explains the building blocks the rules share.
- **Autofix:** a rule's `fix:` is the text that replaces each match when someone runs a scan with `--autofix`. Users run that locally; the check in CI never changes files. In `generic` rules:
  - `fix:` replaces exactly the matched text, which starts where the regex's `\K` is. Named groups in the regex can be used in it, as `$CMD --no` does in `npx-local-bin`.
  - `fix-regex:` has no effect, so use `fix:`.
  - Add a `fix:` only when the replacement is correct for every possible match. Adding `--frozen-lockfile` to `pnpm install` always is. Replacing `npm install` with `npm ci` isn't, because `npm ci` can't install a named package.
  - Opengrep reads the same `fix:` syntax, and CI runs the rule tests on both engines.

### Add a rule

1. Add the rule to `rules/<pack>.yaml` at `MEDIUM`.
2. Add `# ruleid:` and `# ok:` cases to `tests/<pack>.yaml`, including the false positives you're avoiding.
3. If the rule has a `fix:`, regenerate `tests/<pack>.fixed.yaml`, as shown in [Running the tests](#running-the-tests).
4. Add a section to `docs/ci-policy/<pack>.md` with the rule's short id as its heading, and add a row to the page's rule table.
5. After it has run for a while, check the warnings it raised in the `ci-policy` log lines. Then raise it to `HIGH` in a separate PR, and update the rule table.

### Change a rule

- **Widening a rule,** so it flags more, can turn edits that passed into blocking findings. Ship the wider version at `MEDIUM` first, or scan a sample of repositories locally with it.
- **Narrowing a rule,** so it flags less, removes findings. Add an `# ok:` case for the command it now accepts.
- **Any change to what a rule matches** needs test cases for the new behavior, a regenerated `fixed.yaml` if the rule has a `fix:`, and an updated docs section.
- **The message or `doc_url`** can change without new tests. Findings are keyed on the rule id, path and command, so they stay the same. A new `doc_url` still needs its heading in the docs.

### Remove a rule

1. Delete the rule from `rules/<pack>.yaml`, and its cases from `tests/<pack>.yaml`.
2. Regenerate `tests/<pack>.fixed.yaml` if the pack has `fix:` rules. The rule tests fail in CI when it's out of date.
3. Delete its section and table row from `docs/ci-policy/<pack>.md`.

Waivers for a removed rule stop matching anything. They do no harm, and repositories can delete them when they like.

### Add a pack

1. Add `rules/<pack>.yaml`, `tests/<pack>.yaml` and `docs/ci-policy/<pack>.md`, following the rule steps above.
2. Add a row for it to the pack table in `docs/ci-policy/README.md`.
3. Pick the job that runs it. The existing job, `Supply chain (frozen installs)`, passes the whole `rules/` directory to Semgrep, so a new pack runs there without changes. If the pack isn't about the supply chain, give it its own job in `org-required-ci-policy.yml`, so its check name says what it covers. Then point each job's `--config` at its own pack files, so no pack runs twice.

The org rulesets require the workflow as a whole, so adding a job needs no ruleset change. The workflow fails if any of its jobs fails.

### Remove a pack

1. Delete `rules/<pack>.yaml`, `tests/<pack>.yaml`, `tests/<pack>.fixed.yaml` and `docs/ci-policy/<pack>.md`.
2. Remove its row from the pack table in `docs/ci-policy/README.md`.
3. If the pack had its own job, remove the job from `org-required-ci-policy.yml`. Keep the workflow file itself: the org rulesets require it, and deleting it would block PRs across the org.

## Running the tests

From the repository root, in the same image the check uses:

```sh
IMG=semgrep/semgrep:1.190.0@sha256:7addb2e70ff1a67e571b3b5ace219c6148b3cb0ba533008a6e1cf5d6ef164402
for rules in semgrep/rules/*.yaml; do
  docker run --rm -v "$PWD:/src" -w /src $IMG semgrep --test --metrics off --config "$rules" "semgrep/tests/$(basename "$rules")"
done
docker run --rm -v "$PWD:/src" -w /src/semgrep/ci $IMG python3 -m unittest -v
```

`semgrep --test` ignores `paths.include`, but a real scan only looks at workflow and action files. So to regenerate `semgrep/tests/<pack>.fixed.yaml`, scan a copy of the test file at `.github/workflows/` in a scratch git repository:

```sh
PACK=frozen-installs
mkdir -p "$HOME/.cache" && TMP=$(mktemp -d "$HOME/.cache/ci-policy-regen.XXXXXX") && mkdir -p "$TMP/.github/workflows"
cp "semgrep/tests/$PACK.yaml" "$TMP/.github/workflows/t.yaml"
git -C "$TMP" init -q && git -C "$TMP" add -A && git -C "$TMP" -c user.name=x -c user.email=x@x commit -qm x
docker run --rm -v "$TMP:/src" -v "$PWD/semgrep/rules:/rules:ro" -w /src $IMG \
  semgrep scan --metrics off --disable-nosem --x-ignore-semgrepignore-files --config "/rules/$PACK.yaml" --autofix -q .
cp "$TMP/.github/workflows/t.yaml" "semgrep/tests/$PACK.fixed.yaml"
rm -rf "$TMP"
```

The scratch repository is under your home folder because Colima, like Docker Desktop, only shares your home folder with containers by default.

CI also runs the rule tests on [Opengrep](https://github.com/opengrep/opengrep), so the rules stay portable if the engine changes.
