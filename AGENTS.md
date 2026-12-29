# dr-environment — Agent Guide

> Contributor documentation: this describes working **on** this repo, not using the environment it builds.

DataRobot CLI plugin that builds **Codespace-ready execution environment Docker contexts** for application templates (e.g. `datarobot-agent-application`). Output is a customer-buildable Wolfi image with pre-warmed **uv**, **npm**, and **Go** caches for offline use in DataRobot notebooks.

## Quick commands

```bash
# Dev setup
uv pip install -e ".[dev]"
pytest

# Plugin manifest (required for dr CLI discovery)
dr-environment --dr-plugin-manifest

# Generate docker context from an application template
dr environment template --template-path /path/to/datarobot-agent-application

# Build the image (always amd64)
cd docker_context
docker build --platform linux/amd64 -t exec-env .
```

## What this repo does

`dr environment template` takes an application template and writes a `docker_context/` directory:

1. Discovers components from the application template's root `Taskfile.yml` `includes`
2. Validates lockfiles (fail-fast on missing/stale)
3. Copies per-component manifests into `components/<name>/` (no dependency merging)
4. Renders Dockerfile fragments (base → user → versions → build-deps → kernel → per-component cache stages → offline)
5. Assembles `Dockerfile` from sorted `dockerfile.d/*.fragment`
6. Optionally creates `docker_context.tar.gz` in the CWD

The generated image runs as the `notebooks` user, boots Jupyter Kernel Gateway, and sets strict offline env vars so `uv sync`, `npm ci`, and `go mod download` work from baked caches.

## Repository layout

```
src/dr_environment/
├── cli.py              # Click CLI; handles --dr-plugin-manifest before Click
└── template/
    ├── build.py        # Orchestrates the full docker context build
    ├── discover.py     # Parse application template Taskfile includes → Component list
    ├── validate.py     # Lockfile checks (uv lock --check, npm ci --dry-run, go mod verify)
    ├── layout.py       # Copy manifests; strip local `core` package from pyproject.toml
    ├── hooks.py        # Run component `task environment` hooks
    ├── render.py       # Jinja templates + asset copy + Dockerfile assembly
    ├── versions.py     # Read application template versions.yaml; defaults for unlisted tools
    ├── manifests.py    # Locate a component's manifest files
    ├── models.py       # Component, Ecosystem, ComponentStrategy enums
    └── cache/
        └── stages.py   # Generate per-component Dockerfile cache fragments

src/dr_environment/template/docker_context/
├── 00-base.fragment.j2       # Wolfi base (digest-pinned) + CPython apk layers
├── 01-user.fragment.j2       # `notebooks` user, uid/gid 10101
├── 02-versions.fragment.j2   # uv, task, node, dr CLI, Pulumi, opencode, Agent Assist
├── 03-build-deps.fragment.j2 # Build-time dependency manifests
├── 04-kernel.fragment.j2     # Kernel venv, Jupyter assets, runtime scripts
├── 99-offline.fragment.j2    # merges cache stages, offline env vars, model entrypoint
├── kernel/requirements.txt   # Kernel-only deps (NOT application template component deps)
└── build-deps/, kernel/      # render.py:FRAGMENT_ASSET_DIRS, copied in as directories

tests/                  # pytest; builds a context from tests/fixtures/template, no docker build
```

## Build pipeline

```mermaid
flowchart TD
    A[application template Taskfile includes] --> B[discover_components]
    B --> C[validate_all lockfiles]
    C --> D[copy_fragment_assets]
    D --> E[render base/user/versions/build-deps/kernel fragments]
    E --> F{per component}
    F -->|HOOK| G[task environment]
    F -->|DEFAULT| H[layout_components copy manifests]
    G --> I[write_component_cache_fragments]
    H --> I
    I --> J[render_offline_fragment]
    J --> K[assemble_dockerfile]
```

### Component strategies

| Strategy | When | Behavior |
|----------|------|----------|
| `DEFAULT` | Has `pyproject.toml`, `package.json`, or `go.mod` | Copy manifests + generate cache stage |
| `HOOK` | Component Taskfile defines `environment` task | Skip default copy/cache; hook writes fragment |
| `SKIP` | No manifests and no hook | Ignored |

### Dockerfile stage chain

```
wolfi_python_dev → base → user → versions → build-deps → kernel
  kernel → cache-<component1>
  kernel → cache-<component2>   (independent, so BuildKit builds them in parallel)
  merged-caches is FROM scratch + COPY --from=cache-<each component> of its cache dirs
  offline is FROM kernel + COPY --from=merged-caches of each cache dir, once
```

Each cache stage starts `FROM kernel`. Python and hook stages make their uv files world-writable in the RUN that wrote them, so no stage depends on another and there is no separate chmod pass over a merged multi-GB cache. `99-offline` gathers the stages' cache dirs in a `FROM scratch` merge stage with one `COPY --from` per stage and path (COPY into an existing dir merges, and the last stage to carry a path wins). The offline stage then copies each dir from the merge stage once, so the shared copy of the kernel's own uv cache is added to the image once and not once per stage (the kernel layers still hold the original). It resets `/opt/cache/uv` itself to `0777` when a stage copied it (COPY creates the top-level dir `0755`). npm/go stages do not copy `/opt/cache/uv`; for those application templates `99-offline` runs `chmod -R a+rwX` on the kernel tools cache the image still inherits, so the uid-1000 model can write it.

Fragments are named `{component.fragment_order:02d}-cache-{name}.fragment` and concatenated in sorted order between `04-kernel` and `99-offline`.

## Design constraints (do not violate)

### No dependency merging

Never parse or merge component `pyproject.toml` files. Each component's manifests are copied verbatim into `docker_context/components/<name>/`. Conflicting pins across components are fine — each gets its own venv at runtime; the shared cache holds all needed wheels.

### Kernel vs component deps

- **Kernel**: `kernel/requirements.txt`, a flat pinned list for Jupyter/Kernel Gateway only. Installed in the `kernel` stage (`04-kernel.fragment.j2`) into `/etc/system/kernel/.venv`. No root `pyproject.toml` in docker context.
- **Components**: each has its own `pyproject.toml` + `uv.lock` under `components/<name>/`.

### Local `core` package convention

Application templates symlink a shared `core/` Python package. When copying non-`core` components:

- `layout.strip_local_shared_python_package()` removes `"core"` from dependencies and `core = { path = "core" }` from `[tool.uv.sources]`
- Cache stages use `--no-install-package core` so the local editable package is not built during cache warm (only third-party deps are cached)

The `core` component itself is copied and cached normally.

### Cache warming must use `uv sync`, not `uv pip install`

**Critical:** `uv export` + `uv pip install` populates wheels but **does not** satisfy `uv sync --offline` at runtime (lockfile-specific platform wheels like `litellm` cp311-manylinux fail).

Cache stages must use:

```dockerfile
uv sync --frozen --no-install-project --all-extras --all-groups \
    --python ${VENV_PATH}/bin/python
```

With `--no-install-package core` for non-core components. Do **not** use `uv pip download` (does not exist). Do **not** add `--python-platform`.

### Platform: always linux/amd64

DataRobot notebook kernels run on **linux/amd64**. The `00-base` fragment builds `FROM --platform=${TARGETPLATFORM}`, which `render.py` sets to `linux/amd64`. Users on Apple Silicon must pass `--platform linux/amd64` when building. An arm64 image fails with `exec format error` on `start_server.sh`.

### Offline runtime

The final `offline` stage (`99-offline.fragment.j2`) sets:

```
UV_OFFLINE=1
NPM_CONFIG_OFFLINE=true
GOPROXY=off
```

Caches live at `/opt/cache/uv`, `/opt/cache/npm`, `/opt/cache/go/`. `setup-caches.sh` re-exports these for login shells; `NOTEBOOKS_AIR_GAP=1` applies the same offline overrides.

`TIKTOKEN_CACHE_DIR=/opt/cache/tiktoken` holds four encodings, downloaded at build time under the SHA-1 of each encoding's URL, the name tiktoken looks up. When a component needs another encoding, add its `name:sha256` pair to the loop in `99-offline`. The hash is in tiktoken's `tiktoken_ext/openai_public.py`. Under `--fips`, tiktoken's own SHA-1 call for that name fails on the image's OpenSSL config, so the files load only once the caller passes `usedforsecurity=False` for it.

`/opt/code/start_server.sh` picks the entry point from the uploaded files: `workflow.yaml` (agent), `custom.py` (DRUM custom model), then `app/` (MCP server).

### Profiles

`--profile full|dev|runtime` only removes tools; it never changes what the caches hold for a Python component. `render.py:_profile_tools` turns the profile into two flags for the `00-base` and `02-versions` fragments: `dev_tools` (Node, Task, `dr` CLI and plugins, copier, `drdev`, Pulumi and plugins, OpenCode, `openssh-server`; off for `runtime`) and `full_tools` (`gh`; on only for `full`). A new tool goes behind one of them unless every profile needs it. `runtime` has no Node, so `build.py` passes `skip={Ecosystem.NPM}` to `validate_all` and `inspect_component`: an npm cache stage runs `npm ci` and would fail, and the host needs no `npm` for the lock check. A hook component writes its own cache stage, which the skip does not reach. The tool lists of `dev` and `runtime` come from the needs of one application, so name the template that needs a tool before you move it between profiles.

### versions.yaml integration

The application template's `.datarobot/cli/versions.yaml` drives:

- `dr` CLI version (`02-versions.fragment.j2` → `CLI_VERSION`)
- `pulumi` version (the `versions` stage installs via `get.pulumi.com`)
- `python` version (`00-base.fragment.j2` base image), via `python.version` (not
  `minimum-version` — see `SUPPORTED_PYTHON_VERSIONS` in `versions.py`), default `3.11`

`versions.py` falls back to `_DEFAULTS` for anything an application template does not list. The `versions` stage installs `uv` and `task` from their upstream install scripts and `node` and the `dr` CLI from release tarballs; of these tools only `git` comes from a Wolfi apk (`02-versions`; the `00-base` toolchain layer already pulls it in).

### COPY ownership in cache stages

Cache stage `COPY` uses `--chown=notebooks:notebooks` because cache stages build `FROM kernel`, and the `kernel` stage ends with `USER $UNAME` (`notebooks`). Without this, cache writes fail with permission denied.

## Key files to edit

| Change | File(s) |
|--------|---------|
| CLI options / entrypoint | `src/dr_environment/cli.py` |
| Build orchestration | `template/build.py` |
| Python/npm/go cache Dockerfile lines | `template/cache/stages.py` |
| Wolfi base image, apk layers | `template/docker_context/00-base.fragment.j2` |
| dr CLI, Pulumi, tool versions | `template/docker_context/02-versions.fragment.j2` |
| Kernel venv, Jupyter assets | `template/docker_context/04-kernel.fragment.j2` |
| Offline env, cache perms, model entrypoint | `template/docker_context/99-offline.fragment.j2` |
| Kernel Jupyter deps | `template/docker_context/kernel/requirements.txt` |
| Runtime shell scripts | `template/docker_context/kernel/` |
| `core` stripping logic | `template/layout.py` |
| Lockfile validation rules | `template/validate.py` |
| Component discovery | `template/discover.py` |
| Hook env contract | `template/hooks.py` |

## Testing

```bash
uv pip install -e ".[dev]"
pytest
dr-environment --dr-plugin-manifest
```

Test against a real application template:

```bash
cd /path/to/datarobot-agent-application
uv run dr-environment template --template-path . --no-tarball
ls docker_context/dockerfile.d/
grep -E "uv sync|UV_OFFLINE" docker_context/Dockerfile
```

CI generates a context from `tests/fixtures/template`, lints it with hadolint and resolves its
stage graph with `docker buildx build --check`. A real `docker build` is still manual:
`docker build --platform linux/amd64`.

## Common pitfalls

| Symptom | Cause | Fix |
|---------|-------|-----|
| `exec format error` on `start_server.sh` | arm64 image on amd64 cluster | Rebuild with `--platform linux/amd64` |
| `Missing required tools: Pulumi` | Pulumi not in image | Ensure `versions.yaml` has `pulumi.minimum-version`; the `versions` stage installs it |
| `Failed to download litellm` with `UV_OFFLINE=1` | Cache warmed with `uv pip install` instead of `uv sync` | Use `uv sync --frozen --no-install-project` in cache stages |
| `sed: setup-ssh.sh: No such file` in Docker build | CRLF `sed` runs before scripts are COPY'd | Run `sed` after all shell script COPYs |
| Cache permission denied | COPY as root, RUN as notebooks | Use `COPY --chown=notebooks:notebooks` |
| `-e ./core` breaks pip install | Workspace `core` in exported requirements | Strip `core` from copied pyproject + `--no-install-package core` |

## Component hook contract

When a component Taskfile defines `environment`, `hooks.py` runs `task environment` with:

| Variable | Purpose |
|----------|---------|
| `DOCKER_CONTEXT` | Output docker context path |
| `COMPONENT_DIR` | Source component directory |
| `COMPONENT_NAME` | Component name |
| `DOCKERFILE_FRAGMENT` | Path to append cache stage fragment; pre-filled with `FROM kernel AS cache-<name>` |
| `COMPONENT_DEST` | `components/<name>/` in docker context |

The hook is responsible for copying files and appending its Dockerfile fragment. The fragment starts as `FROM kernel AS cache-<name>`, so the hook's instructions run in their own stage, in parallel with the others. A hook may add its own `FROM … AS <stage>` lines; the merge stage copies the cache dirs out of the last stage the fragment defines, after `dr environment template` appends a `chmod` of the uv cache to it.

## Reference implementations

- **Base image**: public `cgr.dev/chainguard/wolfi-base`
- **Wolfi apk layers**: [datarobot-user-models](https://github.com/datarobot/datarobot-user-models) `public_dropin_notebook_environments/python313_notebook/Dockerfile`
- **Vendored `kernel/` scripts**: same repo, `public_dropin_environments/python311_genai_agents/`
- **Application devcontainer** (Pulumi, `dr` CLI patterns): [datarobot-agent-application](https://github.com/datarobot-community/datarobot-agent-application) `.devcontainer/Dockerfile`
- **versions.yaml tool checks**: the application's `.datarobot/cli/versions.yaml`

## Coding style

- Keep changes minimal and focused; match existing module boundaries
- Add tests in `tests/` for new logic (render output, layout transforms, cache fragment content)
- Do not add a root `pyproject.toml` to docker context output
- Do not merge or parse component dependencies across components
- Comments only for non-obvious business logic
- Bump `[project].version` in `pyproject.toml` when changing what ships, run `uv lock`, and file the `CHANGELOG.md` entry under that version
- Run `pytest` before finishing

## Plugin integration

Registered as DataRobot CLI plugin `environment`:

```bash
uv tool install .
dr plugin list          # should show environment
dr environment template --template-path .
```

Manifest is emitted via `dr-environment --dr-plugin-manifest` (handled in `cli.main()` before Click parses args).
