<p align="center">
  <a href="https://github.com/datarobot-oss/dr-environment">
    <img src="https://raw.githubusercontent.com/datarobot-oss/dr-environment/main/docs/img/datarobot_logo.avif" width="600px" alt="DataRobot Logo"/>
  </a>
</p>
<h3 align="center">DataRobot Execution Environment Builder</h3>

<p align="center">
  <a href="https://www.datarobot.com/">Homepage</a>
  ·
  <a href="https://pypi.org/project/dr-environment/">PyPI</a>
  ·
  <a href="https://docs.datarobot.com/en/docs/workbench/nxt-registry/nxt-environment-workshop/nxt-add-custom-env.html">Documentation</a>
  ·
  <a href="https://docs.datarobot.com/en/docs/get-started/troubleshooting/general-help.html">Support</a>
</p>

<p align="center">
  <a href="https://github.com/datarobot-oss/dr-environment/blob/main/LICENSE">
    <img src="https://img.shields.io/badge/license-Apache%202.0-blue" alt="License: Apache 2.0">
  </a>
  <a href="https://pypi.org/project/dr-environment/">
    <img src="https://img.shields.io/pypi/v/dr-environment" alt="PyPI version">
  </a>
</p>

Build Codespace-ready execution environment Docker contexts for DataRobot application templates. Uses a **customer-buildable Wolfi base** with Python 3.11 and pre-warmed shared **uv**, **npm**, and **Go** dependency caches.

> **Note**
> Early development. The generated Dockerfile and the CLI flags may change between
> releases. Released under DataRobot's open-source program; it does not carry an official support
> SLA. See [SECURITY.md](https://github.com/datarobot-oss/dr-environment/blob/main/SECURITY.md).

## How this relates to DataRobot custom environments

The built-in environments in DataRobot Registry are the supported default, and the stock
`[DataRobot] Python 3.11 GenAI Agents` environment is the right choice for most projects. This tool
covers the air-gapped case: it produces an environment with every dependency cache baked in, so the
image runs with no network access. Its output is uploaded through the same custom execution
environment flow as any other image.

## Prerequisites

- [Docker](https://docs.docker.com/get-started/get-docker/)
- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- The `dr` CLI, which hosts this plugin:

```bash
curl https://cli.datarobot.com/install | sh
# or: brew install datarobot-oss/taps/dr-cli
```

Lockfile validation runs each ecosystem's own tool, so an application template may also need
[Node.js](https://nodejs.org/en/download) for a `package.json`, [Go](https://go.dev/dl/) for a
`go.mod`, or [Task](https://taskfile.dev/installation/) for an `environment` hook.

## Install

```bash
uv tool install 'dr-environment>=0.1.12'
```

## Make an execution environment

1. Generate the Docker context from your application template:

```bash
dr environment template --template-path datarobot-agent-application
```

This writes `docker_context/` in the current working directory (and `docker_context.tar.gz` unless you pass `--no-tarball`).

2. Change into the generated context:

```bash
cd docker_context
```

3. Build the image for **linux/amd64** (required for DataRobot notebook kernels):

```bash
docker build --platform linux/amd64 -t exec-env .
```

On Apple Silicon, always pass `--platform linux/amd64`. An arm64 image fails at runtime with `exec format error` on `start_server.sh`.

4. Export the image to a tarball:

```bash
docker image save exec-env -o image.tar
```

5. Upload `image.tar` as a custom execution environment in DataRobot:

![Upload execution environment in DataRobot](https://raw.githubusercontent.com/datarobot-oss/dr-environment/main/docs/exec-env.png)

## Usage reference

```bash
dr environment template --template-path /path/to/datarobot-agent-application
```

Defaults:

- Output: `docker_context/` in the current working directory (override with `--target`)
- Archive: `docker_context.tar.gz` in the current working directory
- Versions: `.datarobot/cli/versions.yaml`

### Options

```bash
dr environment template --template-path . --no-tarball
```

### Profiles

`--profile` selects the tools the image carries. Every profile builds one image that packs the
dependencies of every component, and every profile keeps Python, `uv`, the offline caches and
`/opt/code/start_server.sh`.

| Profile | Adds to the runtime tools | Use |
| --- | --- | --- |
| `full` (default) | Node, Task, the `dr` CLI with its plugins, copier, `drdev`, Pulumi with its plugins, OpenCode, `gh` and `openssh-server` | Develop and deploy in a Codespace |
| `dev` | The same as `full`, without `gh` | Develop and deploy, without the GitHub CLI |
| `runtime` | Nothing | Run a deployed app |

A `runtime` image has no Node, so it skips the npm cache and the npm lockfile check, and cannot build a frontend. A component whose environment hook runs `npm` still needs a profile with Node.

The `dev` and `runtime` tool lists come from the needs of one application. `runtime` fits a template whose start path uses Python only. A template that serves with Node needs `dev` or `full`. A template whose `.datarobot/cli/versions.yaml` lists a tool that the profile drops, such as `gh` in `dev`, needs a profile that keeps it. Check the start path, the component hooks and `versions.yaml` of a template before you choose a profile.

`runtime` has no `openssh-server`. `kernel/start_server_codespaces.sh` still tries to start `sshd` and carries on when the binary is missing, so a Codespace from a `runtime` image starts the kernel gateway but has no SSH or SFTP access. A Codespace that needs SSH uses `dev` or `full`.

```bash
dr environment template --template-path . --profile runtime
```

### FIPS 140-3

On a FIPS 140-3 install, an execution environment does not start unless its base ships
`openssl-fips-test`. Public Wolfi does not, so pass `--fips` to build on DataRobot's mirror of
Chainguard `python-fips`:

```bash
docker login  # with the DataRobot-issued pull credentials
dr environment template --template-path . --fips
```

`--fips` uses `datarobot/mirror_chainguard_datarobot.com_python-fips:<python version>-dev`. To pull
from another mirror, set `DR_ENVIRONMENT_FIPS_BASE_IMAGE` (or `--fips-base-image`) to its
repository, without a tag.

`--fips` also keeps the image's crypto in the FIPS module:

- `cryptography` and `grpcio` are built from source against the system OpenSSL, at build time and
  whenever uv or pip installs them later. PyPI wheels bundle their own OpenSSL and BoringSSL. The
  build fails if a cached build links anything else.
- The newest locked `cryptography` and `grpcio` are preinstalled into the system Python, so
  DataRobot's offline `uv pip install --system --no-cache` for a custom app finds them
  installed instead of failing to build them. That holds one version of each, so `--fips`
  refuses a template with more than one custom app (`ApplicationSource` in its Pulumi code). It
  also refuses one whose app locks another version of either: the app is the component named
  like the Pulumi file with the `ApplicationSource(` call (`infra/infra/fastapi_server.py` for
  `fastapi_server`).
- `GODEBUG=fips140=on` for Go tools (`pulumi`, `task`, `gh`, `dr`).
- A guard on `PYTHONPATH` (`/etc/datarobot-fips`, from datarobot-user-models) stops any Python
  process whose FIPS module fails, with exit 78. `DATAROBOT_FIPS_ENFORCE=false` turns it off.
- OpenSSL's legacy provider is replaced by the default one in the final stage, after every
  build step, so `hashlib.md5()` raises in the image and `md5(usedforsecurity=False)` still works.
- A plain `hashlib.sha1()` raises too. `uuid.uuid5` calls it before Python 3.14, so the image marks
  that call as not used for security. Any other caller has to pass `usedforsecurity=False`.

Node and Pulumi's Go crypto are not FIPS-validated builds.

## What it produces

```
docker_context/
├── Dockerfile                 # assembled from dockerfile.d/*
├── dockerfile.d/              # one fragment per build stage
├── build-deps/                # build-time manifests
├── kernel/                    # kernel deps, entrypoints, Jupyter assets
│   ├── requirements.txt       # kernel-only deps
│   ├── setup-caches.sh        # offline cache paths for login shells
│   ├── start_server_*.sh      # Codespaces and deployed-model entrypoints
│   └── agent/, extensions/    # kernel assets
└── components/<name>/         # per-component manifests
```

## Lockfile policy

Build **fails** if a component has:

- `pyproject.toml` without `uv.lock` (fix: `uv lock`)
- `package.json` without `package-lock.json` (fix: `npm install`)
- `go.mod` without `go.sum` (fix: `go mod tidy`)
- Stale lockfiles (`uv lock --check`, `npm ci --dry-run`, or `go mod verify` failure)

## Runtime cache behavior

The Dockerfile sets tool-native env vars:

- `UV_CACHE_DIR=/opt/cache/uv`
- `NPM_CONFIG_CACHE=/opt/cache/npm`
- `NPM_CONFIG_PREFER_OFFLINE=true`
- `GOMODCACHE` / `GOCACHE`

Per-component cache stages run `uv sync --frozen --no-install-project` against each `uv.lock` so runtime `uv sync --offline` can resolve lockfile wheels (including platform-specific builds like `litellm`).

The Dockerfile always sets strict offline env vars (`UV_OFFLINE=1`, `NPM_CONFIG_OFFLINE=true`, `GOPROXY=off`) in addition to shared cache paths. `NOTEBOOKS_AIR_GAP=1` in `setup-caches.sh` applies the same overrides for login shells.

This is deliberate and always-on, not a toggle for the platform to opt out of. Without `UV_OFFLINE=1`, a cache miss makes uv fall through to whatever `UV_INDEX_URL`/mirror is configured in the environment — in an air-gapped install that host can be unreachable, or have no access to a certain library. So instead of a fast, clear "not found in the cache" error, the install hangs until the request times out or fails. Keeping this image strictly offline trades "install anything, sometimes slowly or not at all" for "install only what's baked, fail fast and clearly otherwise." A platform that needs to install extra, non-baked packages from its own reachable mirror should do so outside this image (e.g. in a derived image or a separate step), not by unsetting these vars here.

## Component hooks

If a component Taskfile defines an `environment` task, `dr environment template` runs it with:

| Variable | Purpose |
|----------|---------|
| `DOCKER_CONTEXT` | Output docker context path |
| `COMPONENT_DIR` | Source component directory |
| `COMPONENT_NAME` | Component name |
| `DOCKERFILE_FRAGMENT` | Path to append cache stage fragment; pre-filled with `FROM kernel AS cache-<name>` |
| `COMPONENT_DEST` | `components/<name>/` in docker context |

`DOCKERFILE_FRAGMENT` starts as `FROM kernel AS cache-<name>`, so the hook's instructions build in their own stage. The final image copies the cache dirs (`/opt/cache/uv`, `/opt/cache/npm`, the Go cache, the wheelhouse) out of the last stage the fragment defines.

## Development

```bash
uv pip install -e ".[dev]"
pytest
dr-environment --dr-plugin-manifest
```

See [PLUGIN_TESTING.md](https://github.com/datarobot-oss/dr-environment/blob/main/PLUGIN_TESTING.md) and [CONTRIBUTING.md](https://github.com/datarobot-oss/dr-environment/blob/main/CONTRIBUTING.md).

## License

Apache 2.0. See [LICENSE](https://github.com/datarobot-oss/dr-environment/blob/main/LICENSE) and [NOTICE](https://github.com/datarobot-oss/dr-environment/blob/main/NOTICE).

That grant covers this repository's own code. It does not extend to the components the generated
image fetches at build time, which keep their own terms, including Wolfi apk packages under GPL-2.0
and GPL-3.0, and the DataRobot Python SDK under the DataRobot Tool and Utility Agreement.
