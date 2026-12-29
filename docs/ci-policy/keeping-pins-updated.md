# Keeping pins up to date

Pinned versions need regular updates to pick up bug and security fixes. This page shows how to set up [Renovate](https://docs.renovatebot.com/) to open PRs that bump them. Each section is independent, so set up only the ones your repository needs. Add the JSON keys to your repository's Renovate config, next to its existing `extends`. Lists such as `packageRules` and `customManagers` are added to the ones from your presets, not replaced. So if a shared preset already defines a custom manager, don't add it again, or Renovate finds each version twice.

See the [CI policy overview](README.md) for what the check flags. To check a config change before you merge it, run Renovate's [config validator](https://docs.renovatebot.com/config-validation/).

## Lockfiles

Renovate updates `package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `bun.lock`, `uv.lock`, `poetry.lock`, `Pipfile.lock`, `pdm.lock`, and `go.mod` with `go.sum`, with no extra configuration. It updates a lockfile when it bumps a direct dependency. To also refresh indirect dependencies that nothing else bumps, turn on `lockFileMaintenance`. If your config extends Renovate's built-in [`config:best-practices`](https://docs.renovatebot.com/presets-config/#configbest-practices) preset, directly or through a shared preset, it's already on, weekly. Otherwise:

```json
{ "lockFileMaintenance": { "enabled": true } }
```

These PRs skip the release delay. See [Delay new releases](#delay-new-releases) for the tradeoff.

Go is the exception: `lockFileMaintenance` doesn't cover `go.mod`, and Renovate skips `// indirect` requirements by default. To update indirect Go modules only when they have a known vulnerability, extend Renovate's [`security:gomodIndirectSecurityUpdates`](https://docs.renovatebot.com/presets-security/#securitygomodindirectsecurityupdates) preset.

**Docs:** [lockFileMaintenance](https://docs.renovatebot.com/configuration-options/#lockfilemaintenance), [Shareable config presets](https://docs.renovatebot.com/key-concepts/presets/).

## Hashed Python requirements

This section is only for installing with plain pip from a requirements file. If your project uses uv, Poetry, PDM or Pipenv, its lockfile already records hashes, and Renovate updates it with no extra setup, as described in [Lockfiles](#lockfiles). For new projects, that's the simpler choice.

For plain pip, list the packages in `requirements.in`, and compile them into a hashed `requirements.txt`. The command below uses uv only as the compiler, and CI still installs with `pip install --require-hashes`:

```sh
uv pip compile --generate-hashes --python-version=3.12 requirements.in --output-file=requirements.txt
```

Renovate's `pip-compile` manager bumps each package listed in `requirements.in`, whether it's pinned there or only locked in `requirements.txt`, then reruns that command to regenerate `requirements.txt` with new hashes. Indirect dependencies only move with `lockFileMaintenance`. It reads the command from the header of `requirements.txt`, and only understands long options written with `=`, such as `--output-file=requirements.txt`. With `-o requirements.txt`, or with `--python-version 3.12`, it fails. Don't compile with `--no-header`, because Renovate needs the header.

The manager is off by default. Turn it on for each compiled file, and stop the plain `pip_requirements` manager from bumping those files by itself, which would leave their hashes stale. List only compiled files, so any plain requirements file keeps the default manager. For a compiled file at `.github/requirements.txt`:

```json
{
  "pip-compile": { "managerFilePatterns": ["/^\\.github/requirements\\.txt$/"] },
  "packageRules": [
    { "matchManagers": ["pip_requirements"], "matchFileNames": [".github/requirements.txt"], "enabled": false }
  ]
}
```

Renovate's hosted app has uv installed. A self-hosted Renovate needs uv on its image, or `binarySource: install`.

**Docs:** [pip-compile manager](https://docs.renovatebot.com/modules/manager/pip-compile/).

## Versions in `run:` steps

Renovate doesn't find versions inside shell commands by default, such as `go install example.com/tool@v1.2.3`. Mark each one with a comment on the line directly above the command:

```yaml
# renovate: datasource=go depName=example.com/tool
- run: go install example.com/tool/cmd/tool@v1.2.3
- run: |
    make setup
    # renovate: datasource=go depName=github.com/golangci/golangci-lint/v2
    go install github.com/golangci/golangci-lint/v2/cmd/golangci-lint@v2.1.0
```

Then add a custom manager that reads those comments:

```json
{
  "customManagers": [
    {
      "customType": "regex",
      "description": "Versions pinned in workflow run steps",
      "managerFilePatterns": ["/(^|/)\\.github/.+\\.ya?ml$/", "/(^|/)action\\.ya?ml$/"],
      "matchStrings": [
        "# renovate: datasource=(?<datasource>[a-z-]+) depName=(?<depName>\\S+)[^\\n]*\\n[^\\n]*?@(?<currentValue>v?[0-9][^\\s\"']*)"
      ]
    }
  ]
}
```

- `datasource` is `go`, or `npm` for an `npx pkg@1.2.3` command that has a waiver.
- The version must follow an `@`, on the line right after the comment.
- `depName` is the module or package name. For Go, that's the module path, not the path of the command inside it. For a module at v2 or later, include the major version suffix, such as `/v2`, in both `depName` and the `go install` path. Without it, Renovate proposes the next major version on the old path, and `go install` fails.

JavaScript and Python tools don't need this, because the check flags version pins in their `run:` steps anyway. Put JavaScript tools in `devDependencies` and run them with `npx --no`. For a repository with no `package.json`, see the [`.github/tools` setup](frozen-installs.md#npm-install). Put Python tools in a hashed requirements file. Renovate then updates them through the lockfile or requirements file, as described above.

**Docs:** [Custom regex manager](https://docs.renovatebot.com/modules/manager/regex/), [customManagers](https://docs.renovatebot.com/configuration-options/#custommanagers), [Go datasource](https://docs.renovatebot.com/modules/datasource/go/).

## Delay new releases

Compromised package versions are usually found and removed within a few days of publication. `minimumReleaseAge` waits until a release is at least that old before Renovate proposes it:

```json
{ "minimumReleaseAge": "3 days" }
```

`config:best-practices` already applies this to npm packages, through `security:minimumReleaseAgeNpm`. A shared preset may change it for some packages, so check what your config inherits. Because `internalChecksFilter` defaults to `strict`, Renovate skips releases that are too new. It can still propose an older release that's old enough, and the Dependency Dashboard lists the newer one as pending.

Some datasources, such as `git-tags`, don't publish release dates. With `minimumReleaseAge` set, Renovate never proposes their updates, and they stay pending in the Dependency Dashboard. Check the dashboard after you turn the setting on. For those datasources only, set `minimumReleaseAgeBehaviour` to `timestamp-optional` in a `packageRules` entry.

Security fixes skip the delay. Renovate opens them right away, but only when the repository has Dependabot alerts turned on, since that's where Renovate reads vulnerabilities from. Versions in `run:` steps aren't in GitHub's dependency graph, so they get no alerts.

`minimumReleaseAge` doesn't apply to `lockFileMaintenance` PRs. Those PRs let the package manager pick the newest versions of indirect dependencies, however recent. If you'd rather keep the delay everywhere, leave `lockFileMaintenance` off. Indirect dependencies then move only when a direct dependency update changes them, or for a security fix.

**Docs:** [Minimum release age](https://docs.renovatebot.com/key-concepts/minimum-release-age/), [minimumReleaseAgeBehaviour](https://docs.renovatebot.com/configuration-options/#minimumreleaseagebehaviour), [vulnerabilityAlerts](https://docs.renovatebot.com/configuration-options/#vulnerabilityalerts), [Dependency Dashboard](https://docs.renovatebot.com/key-concepts/dashboard/).

## Dependabot

Dependabot updates most of the same lockfiles; check its supported ecosystems for yours. It has no equivalent to the custom manager, so it can't bump versions inside `run:` steps. Move those tools into the lockfile instead, for example as `devDependencies`. Its equivalent of `minimumReleaseAge` is `cooldown`. Dependabot applies a 3-day cooldown to version updates by default, and never delays security updates.

**Docs:** [Supported ecosystems](https://docs.github.com/en/code-security/dependabot/ecosystems-supported-by-dependabot/supported-ecosystems-and-repositories), [cooldown](https://docs.github.com/en/code-security/dependabot/working-with-dependabot/dependabot-options-reference#cooldown-).
