# frozen-installs

These rules flag CI steps that decide at run time what code to install or run. A lockfile pins every version, and often a hash of every file. Most install commands can still ignore the lockfile, re-resolve versions, or fetch a tool that was never locked. When that happens, a newly published release, including a compromised one, can reach your CI the next time it runs, with no change in your repository.

Most fixes switch to the install command that uses the lockfile, or move a tool into the lockfile. To keep the pins current afterwards, see [Keeping pins up to date](keeping-pins-updated.md).

See the [CI policy overview](README.md) for how findings block, and for how waivers work.

| Rule | Severity |
| --- | --- |
| [npm-install](#npm-install) | HIGH |
| [yarn-install](#yarn-install) | HIGH |
| [js-add](#js-add) | HIGH |
| [pnpm-install](#pnpm-install) | HIGH |
| [bun-install](#bun-install) | HIGH |
| [npx](#npx) | HIGH |
| [npx-local-bin](#npx-local-bin) | MEDIUM |
| [js-dlx](#js-dlx) | HIGH |
| [pip-install](#pip-install) | HIGH |
| [uv-pip](#uv-pip) | HIGH |
| [uv-sync](#uv-sync) | HIGH |
| [uvx-pipx](#uvx-pipx) | HIGH |
| [pipenv-install](#pipenv-install) | HIGH |
| [pdm-install](#pdm-install) | HIGH |
| [go-mutable-ref](#go-mutable-ref) | HIGH |
| [go-mod-mod](#go-mod-mod) | HIGH |
| [go-sumdb-bypass](#go-sumdb-bypass) | HIGH |
| [go-proxy-bypass](#go-proxy-bypass) | MEDIUM |
| [go-nosumdb-wide](#go-nosumdb-wide) | HIGH |

## JavaScript

### npm-install

**Flags:** `npm install`, and its aliases such as `npm i`, `npm add` and `npm install-test`.

**Why:** when `package-lock.json` matches `package.json`, `npm install` installs what the lockfile records. When they disagree, for example after someone edits `package.json` without updating the lockfile, it resolves new versions and rewrites the lockfile with no error. With a package name, or `-g`, it installs whatever version the registry serves at that moment.

**Fix:** use `npm ci` for project dependencies. It installs exactly what `package-lock.json` records, and fails if the lockfile and `package.json` disagree.

```yaml
- run: npm ci
```

For a CLI tool (`npm install -g some-tool`), add it to `devDependencies` instead, and run the locked copy with `npx --no some-tool`.

If the repository has no `package.json`, keep one for CI tools in its own directory, such as `.github/tools/`, with its own `package-lock.json`, and run both steps there:

```yaml
- run: npm ci
  working-directory: .github/tools
- run: npx --no some-tool --some-flag
  working-directory: .github/tools
```

For a package manager (`npm install -g pnpm`), use the package manager's setup action, pinned to a commit SHA, with an exact version, such as `pnpm/action-setup` with `version:`. Node.js 25 and later no longer include Corepack, so don't rely on `corepack enable`.

**Docs:** [npm ci](https://docs.npmjs.com/cli/commands/npm-ci), [npm install](https://docs.npmjs.com/cli/commands/npm-install), [package-lock.json](https://docs.npmjs.com/cli/configuring-npm/package-lock-json).

### yarn-install

**Flags:** `yarn install`, or a bare `yarn`, without `--immutable` (Yarn 2+) or `--frozen-lockfile` (Yarn 1).

**Why:** Yarn 1 can resolve new versions and rewrite `yarn.lock` unless the flag is set. Yarn 2+ turns on `--immutable` by default when it detects CI, but `enableImmutableInstalls: false` in `.yarnrc.yml` turns it off, and the check can't see that file. Putting the flag on the command makes the step safe either way.

**Fix:** add the flag for your Yarn version.

```yaml
- run: yarn install --immutable        # Yarn 2+
- run: yarn install --frozen-lockfile  # Yarn 1
```

**Docs:** [Yarn 1 `--frozen-lockfile`](https://classic.yarnpkg.com/en/docs/cli/install), [Yarn 2+ `--immutable`](https://yarnpkg.com/cli/install).

### js-add

**Flags:** `yarn add`, `yarn global add`, `pnpm add` and `bun add`.

**Why:** these resolve a new dependency at run time and rewrite the lockfile.

**Fix:** add the dependency in a commit, so it's in the lockfile, and install with the frozen install command for your package manager.

**Docs:** [yarn add](https://yarnpkg.com/cli/add), [pnpm add](https://pnpm.io/cli/add), [bun add](https://bun.sh/docs/pm/cli/add).

### pnpm-install

**Flags:** `pnpm install` with `--no-frozen-lockfile` or `--frozen-lockfile=false`.

**Why:** pnpm installs from the lockfile by default in CI. These flags turn that off, so pnpm can resolve new versions and rewrite `pnpm-lock.yaml`.

**Fix:** remove the flag, or use `--frozen-lockfile`. You can apply it with an [automatic fix](README.md#applying-automatic-fixes).

**Docs:** [pnpm install `--frozen-lockfile`](https://pnpm.io/cli/install).

### bun-install

**Flags:** `bun install` without `--frozen-lockfile`.

**Why:** bun can resolve new versions and rewrite its lockfile.

**Fix:** add `--frozen-lockfile`, or use `bun ci`. You can apply it with an [automatic fix](README.md#applying-automatic-fixes).

```yaml
- run: bun install --frozen-lockfile
```

**Docs:** [bun install](https://bun.sh/docs/pm/cli/install).

### npx

**Flags:** `npx`, `npm exec` or `npm x` with any of:
- a version on the package, such as `pkg@1.2.3` or `pkg@latest`
- `--yes` or `-y`
- `--package` or `-p`

**Why:** these download and run a package that isn't in your lockfile. An exact version on the registry can't be changed after it's published, but the package's own dependencies are resolved fresh on every run, so a new release of any of them is picked up.

**Fix:** add the tool to `devDependencies`, install with `npm ci`, and run it with `npx --no`.

```yaml
- run: npm ci
- run: npx --no some-tool --some-flag
```

**Not flagged:** a command with `--no` or `--no-install`, which only runs a tool that's already installed.

**Docs:** [npm exec and npx](https://docs.npmjs.com/cli/commands/npm-exec).

### npx-local-bin

**Severity:** MEDIUM. This rule warns but doesn't block.

**Flags:** `npx`, `npm exec` or `npm x` without `--no`, for a tool with no version, such as `npx eslint`.

**Why:** this usually runs a tool already installed from your lockfile. But if the tool is missing from `node_modules`, npm downloads its latest version and runs it, with no prompt, because CI implies `--yes`.

**Fix:** add `--no` before the package name, so a missing tool fails the build instead of being downloaded. Flags after the package name go to the tool, not to npm. Make sure the tool is installed from the lockfile with `npm ci`. You can add `--no` with an [automatic fix](README.md#applying-automatic-fixes).

```yaml
- run: npx --no eslint .
```

**Docs:** [npm exec and npx](https://docs.npmjs.com/cli/commands/npm-exec), including how `--yes` and `--no` behave.

### js-dlx

**Flags:** `yarn dlx`, `pnpm dlx`, `pnpx`, `bunx` and `bun x`.

**Why:** these download and run a package at run time, with no lockfile.

**Fix:** add the tool to `devDependencies`, and run the locked copy with `yarn run`, `pnpm exec` or `bun run`.

**Docs:** [yarn dlx](https://yarnpkg.com/cli/dlx), [pnpm dlx](https://pnpm.io/cli/dlx), [bunx](https://bun.sh/docs/pm/bunx).

## Python

### pip-install

**Flags:** `pip install` without `--require-hashes`.

**Why:** without hashes, pip installs whatever file the package index serves. A `==` pin fixes the version, not the file: a maintainer, or anyone who takes over their account, can upload new files to an existing release, such as a wheel for another platform. With `--require-hashes`, pip refuses any file whose hash isn't in the requirements file.

**Fix:** there are two ways, depending on what you're installing.

For your project's own dependencies, especially in a new project, use a package manager with a lockfile. [uv](https://docs.astral.sh/uv/guides/projects/) records a hash for every package in `uv.lock` and checks them on install. Run `uv lock` once, commit `uv.lock`, and install with `uv sync --locked`, as in [uv-sync](#uv-sync). Renovate updates `uv.lock` with no extra setup.

For plain pip, such as CI tools or a repository with no Python project, list the packages in `requirements.in`, compile them into a hashed `requirements.txt`, and install with `--require-hashes`.

```sh
uv pip compile --generate-hashes --python-version=3.12 requirements.in --output-file=requirements.txt
```

Set `--python-version` to the version your CI uses, or use `--universal` to compile one file that works on every Python version and platform.

```yaml
- run: pip install --require-hashes -r requirements.txt
```

**Not flagged:** installing your own project with `--no-deps`, such as `pip install --no-deps -e .`, after its dependencies are installed with hashes. The command may only name local paths (`.`, `./path` or `../path`) and the options `-e`, `-q`, `-v` (or their long forms), `--user` and `--no-build-isolation`. Without `--no-build-isolation`, pip still downloads the project's build backend, such as `setuptools`, without hashes.

```yaml
- run: pip install --require-hashes -r requirements.txt
- run: pip install --no-deps -e .
```

If you stay on pip and your dependencies are only in `pyproject.toml`, compile from it with `uv pip compile --generate-hashes pyproject.toml --output-file=requirements.txt`.

To upgrade pip itself, drop `pip install --upgrade pip`, or add `pip` to `requirements.in` so it's hashed with everything else.

Packages that only publish source distributions are built in an isolated environment, and pip installs the build tools for that environment, such as `setuptools`, without hashes. Add `--only-binary :all:` to refuse source distributions where you can.

Setting `PIP_REQUIRE_HASHES: 1` in the `env:` of the step, its job or the workflow also works. For the cases the check can't see, see [What the check can't see](README.md#what-the-check-cant-see). To have Renovate keep the hashes current, see [Hashed Python requirements](keeping-pins-updated.md#hashed-python-requirements).

**Docs:** [pip secure installs and hash-checking mode](https://pip.pypa.io/en/stable/topics/secure-installs/), [uv: working on projects](https://docs.astral.sh/uv/guides/projects/).

### uv-pip

**Flags:** `uv pip install` and `uv pip sync` without `--require-hashes`.

**Why:** the same as [pip-install](#pip-install). Without hashes, uv installs whatever file the package index serves.

**Fix:** for a project, use a lockfile with `uv sync --locked`, as in [uv-sync](#uv-sync). Otherwise compile a hashed `requirements.txt` as described under [pip-install](#pip-install), and install it with `--require-hashes`.

```yaml
- run: uv pip install --require-hashes -r requirements.txt
- run: uv pip sync --require-hashes requirements.txt
```

Installing your own project with `--no-deps` isn't flagged, under the same conditions as for pip. Setting `UV_REQUIRE_HASHES: 1` in the `env:` of the step, its job or the workflow also works. uv ignores `PIP_REQUIRE_HASHES`.

**Docs:** [uv: the pip interface](https://docs.astral.sh/uv/pip/), [uv: environment variables](https://docs.astral.sh/uv/reference/environment/).

### uv-sync

**Flags:** `uv sync` and `uv run` without `--locked` or `--frozen`.

**Why:** without either flag, uv can re-resolve and rewrite `uv.lock` before installing.

**Fix:** add `--locked`, which fails if `uv.lock` is out of date, or `--frozen`, which uses `uv.lock` as it is. `uv run --no-project`, which runs without the project's environment, isn't flagged. Setting `UV_LOCKED: 1` or `UV_FROZEN: 1` in the `env:` of the step, its job or the workflow also works.

```yaml
- run: uv sync --locked
- run: uv run --locked pytest
```

**Docs:** [uv: syncing and locking](https://docs.astral.sh/uv/concepts/projects/sync/).

### uvx-pipx

**Flags:** `uvx`, `uv tool run`, `uv tool install`, `uv run --with`, `uv run --with-requirements`, and `pipx`.

**Why:** these install a Python tool and its dependencies at run time, with no lockfile and no hashes.

**Fix:** add the tool to a locked dependency group and run it with `uv run --locked`, or install it from a hashed requirements file with `pip install --require-hashes`.

**Docs:** [uv: using tools](https://docs.astral.sh/uv/guides/tools/), [pipx](https://pipx.pypa.io/stable/).

### pipenv-install

**Flags:** `pipenv install` without `--deploy`.

**Why:** pipenv can re-lock instead of failing when `Pipfile.lock` is out of date.

**Fix:** add `--deploy`, or use `pipenv sync`.

**Docs:** [pipenv command reference](https://pipenv.pypa.io/en/latest/cli.html).

### pdm-install

**Flags:** `pdm install` without `--check`.

**Why:** when `pdm.lock` is out of date, `pdm install` resolves new versions and installs them. `--frozen-lockfile` doesn't prevent this: it only stops pdm from writing the new lockfile.

**Fix:** add `--check`, which fails if `pdm.lock` is out of date, or use `pdm sync`, which installs from `pdm.lock` as it is. `pdm sync` doesn't resolve, but it also doesn't check that `pdm.lock` is up to date: it only warns, and installs the versions the lockfile lists. `PDM_FROZEN_LOCKFILE` isn't enough, for the same reason as `--frozen-lockfile`.

**Docs:** [pdm: lockfile](https://pdm-project.org/latest/usage/lockfile/), [pdm in CI](https://pdm-project.org/latest/usage/advanced/).

## Go

### go-mutable-ref

**Flags:** `go install` or `go run` of a module at a ref that isn't an exact version, such as `@latest`, `@main`, `@v1` or `@v1.2`.

**Why:** a moving ref can point to different code on every run. The Go checksum database only pins exact versions.

**Fix:** use a full version, such as `@v1.2.3`, or a full commit hash. To have Renovate bump it, see [Versions in run: steps](keeping-pins-updated.md#versions-in-run-steps).

```yaml
- run: go install example.com/some/tool/cmd/tool@v1.2.3
```

With Go 1.24 or later, you can record the tool in `go.mod` instead, with `go get -tool example.com/some/tool/cmd/tool@v1.2.3`, and run it with `go tool tool`. The version and checksums then live in `go.mod` and `go.sum`, and Renovate updates them like any other dependency.

**Docs:** [go install](https://go.dev/ref/mod#go-install), [Go tool dependencies](https://go.dev/doc/modules/managing-dependencies#tools), [Go checksum database](https://go.dev/ref/mod#checksum-database).

### go-mod-mod

**Flags:** `-mod=mod`, in a command or in `GOFLAGS`.

**Why:** it lets the go command update `go.mod` and `go.sum` while it builds.

**Fix:** remove it. The default is `-mod=readonly`, which fails if `go.mod` needs changes, or `-mod=vendor` when the module has a `vendor` directory.

**Docs:** [Go build commands and `-mod`](https://go.dev/ref/mod#build-commands).

### go-sumdb-bypass

**Flags:** `GOSUMDB=off`.

**Why:** it turns off the checksum database, which verifies that every module version contains exactly the code it did when it was first published.

**Fix:** remove the setting. For private modules, set `GOPRIVATE` to their `github.com/grafana` paths instead.

**Docs:** [Go checksum database](https://go.dev/ref/mod#checksum-database), [Module mirror and checksum database launch](https://go.dev/blog/module-mirror-launch).

### go-proxy-bypass

**Severity:** MEDIUM. This rule warns but doesn't block.

**Flags:** `GOPROXY=direct`, and `GONOPROXY` set to cover any module outside `github.com/grafana`.

**Why:** these fetch modules straight from their source repositories instead of the Go module proxy. The checksum database still verifies them, so the code is the same. The risk is availability: builds break when a source host is down or a repository is deleted.

**Fix:** use the default `GOPROXY`, which tries the proxy first and then the source, and limit `GONOPROXY` to `github.com/grafana` paths.

**Docs:** [GOPROXY and related variables](https://go.dev/ref/mod#environment-variables), [Module mirror and checksum database launch](https://go.dev/blog/module-mirror-launch).

### go-nosumdb-wide

**Flags:** `GONOSUMDB`, `GOPRIVATE` or `GOINSECURE` set to cover any module outside `github.com/grafana`.

**Why:** these skip checksum verification for every module they match. `GOPRIVATE` does this too, because it sets `GONOSUMDB` by default. `GOINSECURE` also allows fetching over plain HTTP.

**Fix:** limit the value to `github.com/grafana` paths.

**Docs:** [Private modules, GOPRIVATE and GONOSUMDB](https://go.dev/ref/mod#private-modules).

