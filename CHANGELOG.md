# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## 0.1.23
- On a `--fips` image, `uuid.uuid5` works on Python 3.11 to 3.13. It marks its SHA-1 call as not used for security, as Python 3.14 does. Before, the image's OpenSSL config rejected the call, and `nat` (NeMo Agent Toolkit) stopped at import.
- Start a DRUM custom model from `/opt/code/start_server.sh`: a `custom.py` in the uploaded code now runs `drum server` with the platform's arguments. `CODE_DIR` is the code directory and `ADDRESS` is `0.0.0.0:8080`, unless already set. A `workflow.yaml` still wins, then `custom.py`, then `app/`. Before, such a model stopped at "No valid entry point found".
- Bake the `cl100k_base`, `o200k_base`, `p50k_base` and `r50k_base` encodings into the image and set `TIKTOKEN_CACHE_DIR` to them, so tiktoken (used by litellm and langchain-openai) reads its encodings from the image instead of downloading them on first use. The build fails if a downloaded file does not match the SHA-256 tiktoken expects. On a `--fips` image, tiktoken also needs `usedforsecurity=False` on the SHA-1 that names its cache files, which the image's OpenSSL config rejects. Until tiktoken passes it, the baked files do not load there.
- Set `PULUMI_DATAROBOT_PLUGIN_VERSION` in the `full` and `dev` images to the version of the baked plugin, so a Taskfile that reads it uses the baked plugin and does not try to download another one.

## 0.1.22
- `--fips` refuses a template whose custom app locks another `cryptography` or `grpcio` than the image preinstalls. The error names both versions and the `uv lock --upgrade-package` command. Before, the image built and the app failed at deploy. The app is the component named like the Pulumi file with the `ApplicationSource(` call.

## 0.1.21
- Install OpenCode from its GitHub release (`opencode-linux-x64.tar.gz`). `https://opencode.ai/install` now installs OpenCode 2.x only, so the image build failed with `Version 1.19.4 is not available for linux-x64`.

## 0.1.20
- Keep OpenCode and `openssh-server` in the `dev` profile, so `dev` is `full` without `gh`. A Codespace from `dev` has SSH and SFTP access again. Only `runtime` drops both.

## 0.1.19
- Add `--profile full|dev|runtime` to `dr environment template`. `full` is the default and keeps today's output. `dev` drops OpenCode, `gh` and `openssh-server`. `runtime` keeps Python, `uv`, the offline caches and `/opt/code/start_server.sh`, and drops Node, Task, the `dr` CLI and its plugins, copier, `drdev`, Pulumi and its plugins as well. A `runtime` image skips the npm cache and the npm lockfile check, since it has no Node to build a frontend. `dev` and `runtime` have no `openssh-server`, so a Codespace from either has no SSH or SFTP access. `runtime` fits a template that serves with Python only.

## 0.1.18
- Fix the `--fips` image build on the current Chainguard base, which failed at `apk add openssl-dev`. The `openssl.cnf` patch leaves OpenSSL without sha1, sha224 and md5, so `apk` and `pip` fail after it. It now runs as the last build step of the final stage, followed by a check that `hashlib` still imports. The build and cache stages no longer run under the patched config, so a build-time use of md5, sha1 or sha224 passes there and fails at runtime.

## 0.1.17
- Give a deployed model a writable `HOME` when the image's is read-only to it. Models run as uid 1000, and crewai failed on import creating its storage directory under the `notebooks` home.
- Set `LITELLM_LOCAL_MODEL_COST_MAP=True` in the offline stage, so litellm reads its bundled model cost map on import instead of fetching one from GitHub.

## 0.1.16
- Copy the component caches into the image through one merge stage. Every cache stage starts from the kernel, so each held the kernel's own uv cache, and the image stored it once per stage. For the agent application template the image shrinks from 7.77 GB to 6.61 GB, and the gzipped image archive from 3.35 GB to 2.88 GB. The cache files are unchanged.

## 0.1.15
- Install OpenCode 1.19.4 by default, the version the `opencode` plugin requires. With 1.17.11, `dr opencode` tried to download the newer version at start, which fails on an air-gapped install.

## 0.1.14
- Add `--fips` to `dr environment template`: build on DataRobot's mirror of Chainguard `python-fips` instead of public Wolfi, so the image passes the FIPS 140-3 self-test. `DR_ENVIRONMENT_FIPS_BASE_IMAGE` (or `--fips-base-image`) points it at another mirror.
- `--fips` builds `cryptography` and `grpcio` from source against the system OpenSSL, sets `GODEBUG=fips140=on`, adds the FIPS guard from datarobot-user-models and drops OpenSSL's legacy provider.
- `--fips` preinstalls the newest locked `cryptography` and `grpcio` into the system Python, so custom app builds on the image install offline. `--fips` refuses a template with more than one custom app.
- The custom-model MCP start script keeps the image's `PYTHONPATH` instead of replacing it.

## 0.1.13
- Drop SHA-1 key exchange (`diffie-hellman-group-exchange-sha1`, `diffie-hellman-group14-sha1`) and the `hmac-sha1` MAC from the kernel `sshd_config`. SHA-1 is not allowed under FIPS 140-3, and the comment above the list called it FIPS compliant.

## 0.1.12
- Rename `dr environment recipe --recipe-path` to `dr environment template --template-path`; the old command and flag are removed.
- Rename the internal package `dr_environment.recipe` to `dr_environment.template`.

## 0.1.11
- Build the component cache stages in parallel: each now starts `FROM kernel` instead of from the previous component's stage, and the offline stage copies the cache dirs out of each one.
- Drop the `cache-perms` stage. Python and hook cache stages make the uv cache world-writable in the same RUN that fills it, so the image no longer carries a second full copy of the cache in a chmod layer. npm/go-only recipes still get a recursive chmod in the offline stage on the inherited kernel tools cache, so the uid-1000 model can write it.
- Component hooks: `DOCKERFILE_FRAGMENT` is now pre-filled with `FROM kernel AS cache-<name>`, so hook instructions run in their own stage rather than extending the previous component's.
- Install the kernel venv as `notebooks` and only re-own the files that are not already `notebooks`'s, instead of a `chown -R` over the kernel workdir that copied the whole venv into a second layer.

## 0.1.10
- Fix the image build when a component excludes `pip` in its `[tool.uv]`: the wheelhouse step's `uv pip install pip` honoured the exclusion and installed nothing.

## 0.1.9
- Add `--python-version` to `dr environment recipe`, overriding `versions.yaml`'s `python.version` and its default.
- Allowlist Python `3.14` as a Wolfi base, alongside `3.11`/`3.12`/`3.13`.
- Pre-create the Agent Assist venv by running `dr-assist.sh --help` instead of hand-picking a cp311 wheel, so wheel selection follows the plugin and works on non-3.11 bases.
- Install `datarobot[core]` into the kernel venv and drop its `drdev` shim. The bare wheel's `drdev` and `datarobot.core` import pydantic, which only the `core` extra brings, and the kernel venv shadows the `uv tool` install on `PATH`.
- Read `pulumi-datarobot` and `drdev` from `versions.yaml`; the lookup used the underscored field names, so recipe minimums were silently replaced by the built-in defaults.

## 0.1.8
- Install copier as `>=` the recipe's minimum instead of pinning it.
- Default the base Python back to `3.11`: `datarobot-moderations` requires `<3.13`.

## 0.1.7
- Make the base-image Python version configurable via `python.version` in `versions.yaml` (allowlisted to `3.11`/`3.12`/`3.13`), and default it to `3.13` (was pinned to `3.11`). The pin existed only to dodge a dragent crash-loop on 3.12+: uvicorn aliases its `asyncio_run` to `asyncio.run`, which NAT patches via `nest_asyncio2`, and that patch can't touch a uvloop event loop (`Can't patch loop of type uvloop.Loop`). `datarobot-genai` 0.29.45 fixes this at the source by forcing the gunicorn path onto the standard asyncio loop instead of uvloop, so 3.13 is safe to default to. Recipes pinned to an older `datarobot-genai` can opt back into 3.11 with `python: {version: "3.11"}` in `versions.yaml`.

## 0.1.6
- Pre-install DataRobot Skills for Opencode coding agent.

## 0.1.5
- Test the context build end to end in tests and CI; fix the bugs found along the way.

## 0.1.4
- Bump the default `datarobot` version from `3.18` to `3.19.0`, the first release with the `dr-dev` shim that lets `dr` discover drdev as the `dev` plugin.

## 0.1.3
- Pin `datarobot-oss/github-actions` at `0.0.25`, which tags the built commit rather than main's tip. Releases no longer need serialising, so the `Release` concurrency group is gone.

## 0.1.2
- Bump kernel `ecs-logging` from 2.2.0 to 2.3.0.
- Bump kernel `gunicorn` from 26.0.0 to 26.1.0.
- Bump kernel `ipykernel` from 6.28.0 to 7.3.0.
- Bump kernel `jupyter-client` from 8.6.3 to 8.9.1.
- Bump `ruff` from 0.16.3 to 0.16.4.
- Label Dependabot pull requests `00 - Ready for Review` so they reach the review digest.

## 0.1.1
- Bump CI GitHub Actions: `actions/checkout` to 7.0.1, `actions/setup-python` to 7.0.0, `astral-sh/setup-uv` to 10.0.1, `actions/cache` to 6.1.0, `actions/upload-artifact` to 7.0.1, `actions/download-artifact` to 8.0.1.

## 0.1.0
- Publish to PyPI on merge to `main`. Install with `uv tool install dr-environment`.
- Require a version bump and a changelog entry on any pull request that changes what ships, bot authors included (previously exempt).
- Announce pull requests awaiting review in Slack.
- Adopt the shared `datarobot-oss/github-actions` pull-request automation, pinned at `0.0.24`: every pull request must record what changed in this file (waivable with the `skip-changelog` label, and skipped for bot authors so weekly Dependabot bumps do not each need one), approved pull requests are labelled `00 - Reviewed`, and a Jira ticket named in the title or branch is linked as a comment.
- Prepare for the first public release: correct the third-party notices, pin the base image and build-time dependencies, and harden the build.
- Host deployed agent and MCP custom models. DataRobot builds each deployed model FROM this image and runs `/opt/code/start_server.sh`; provide that entrypoint (a dispatcher: `workflow.yaml` → agent via `nat dragent serve`, `app/` → MCP server via `python -m app.main`), matching the stock GenAI Agents execution environment. Without it the model image build failed at `chmod /opt/code/start_server.sh`. For air-gapped deployments, models install their dependencies from the baked cache: uv's cache stays enabled under `UV_OFFLINE=1` (instead of the default reproducible-but-online `UV_NO_CACHE`), `/opt/venv` is pre-created writable, and the baked uv cache is made writable by the model's runtime user (uid 1000).
- Bundle the GitHub CLI (`gh`) via Wolfi apk for offline use. A stopgap: not version-managed through `versions.yaml` like the other tools, so drop it when unused.
- Add a security policy, Dependabot version updates, and a `pip-audit` CI job.
- Bake a find-links wheelhouse at `/opt/wheelhouse` (the exact published wheels/sdists of every Python component) and point `UV_FIND_LINKS` at it. DataRobot builds the FastAPI custom application FROM this image with `uv pip install --system --no-cache`, and `--no-cache` makes uv ignore the baked uv cache — so in an air-gapped install the build had no wheels to read and failed (e.g. `ag-ui-protocol was not found in the cache`). `--no-cache` does not disable find-links, and `pip download` fetches the exact published artifacts so their hashes match the deploy-time requirements. No `--only-binary=:all:` here: components pull in arbitrary packages we don't control, and legitimate pure-Python packages regularly stop publishing wheels without being any less safe to build offline (e.g. `rouge-score` is sdist-only since `0.0.7` but pure Python, needing only the `setuptools` this repo already bakes in) — rejecting all sdists would fail builds over packages that build fine.
- Build the execution environment on Python 3.11 (was 3.12) to match the stock `[DataRobot] Python 3.11 GenAI Agents` environment. On 3.12, deployed DRAgent agents crash-loop on boot: uvicorn aliases its `asyncio_run` to `asyncio.run`, which NAT patches via `nest_asyncio` and cannot patch a uvloop event loop (`Can't patch loop of type uvloop.Loop`). On 3.11 uvicorn uses its own `asyncio.Runner`-based path that bypasses the patch, so agents start under multi-worker gunicorn. All component lockfiles already allow 3.11 (`requires-python >=3.11`) and resolve unchanged.
- Pre-create the Agent Assist plugin venv at build time so Agent Assist launches in the offline image; it otherwise fails building the venv on first launch.
- Pin uv to the system CPython (`UV_PYTHON_PREFERENCE=system`) and pre-warm `uvx copier` into the baked offline cache so `dr start` (which runs `uvx copier recopy`) resolves copier offline. The Agent Assist step installs a managed CPython 3.11 that uv would otherwise prefer at runtime, making offline `uvx copier` resolve against an interpreter with no cached wheels and fail.
- Source `setup-caches.sh` from `setup-venv.sh` via the script's own directory instead of `${WORKDIR}`. `WORKDIR` is a build-time ARG and is empty at runtime, so the baked Pulumi provider plugins were never seeded into the platform's `PULUMI_HOME` (mounted persistent storage), and `pulumi up` tried to download them — failing offline.
- Download copier's dependency closure into the `/opt/wheelhouse` find-links directory at build time, with `pip download --only-binary=:all:` so a future copier release pulling in a transitive dep with no published wheel fails this build step loudly instead of baking an sdist that would need a compiler toolchain to build offline at the customer's runtime. uv keys cached registry metadata by index URL, so an offline install that points `UV_INDEX_URL` at its own private mirror couldn't see anything cached under `pypi.org` — including the baked `uvx copier` warm-up — and `uvx copier` (run by `dr start`) failed with "packages must be downloaded from a registry". Find-links reads wheels straight off disk with no index/URL/network involved, so it resolves regardless of what `UV_INDEX_URL` is set to.
- Bake `UV_FROZEN=1` into the offline image env and `setup-caches.sh`. Plain `uv sync` (no `--frozen`) checks the lock against the currently configured uv index before installing; an air-gapped install that points `UV_INDEX_URL` at its own mirror fails that check (wrong index recorded in the lock, not just unreachable) and re-resolves from scratch, which fails offline — e.g. a component's `uv sync --extra dev` task failed with "ecs-logging was not found in the cache" purely because of the mirror override, even though its lockfile hadn't changed. `UV_FROZEN=1` makes every `uv sync` in the image skip that check and install straight from `uv.lock`, without having to add `--frozen` to every component Taskfile individually.
- Download the PEP 517 build backends (`hatchling`, `editables`, `setuptools`, `pip`) into the `/opt/wheelhouse` find-links directory at build time (also with `pip download --only-binary=:all:`), alongside the existing uv-cache warm-up. `uv sync` on a local/editable component (e.g. `core`) builds it via its `build-system.requires`, which uv resolves against whatever index is currently configured regardless of `UV_FROZEN`/`--frozen` — so an install pointing `UV_INDEX_URL` at its own mirror couldn't see `hatchling` cached under `pypi.org` and failed with "hatchling was not found in the cache".
- `dr-environment plan` — inspect recipe components, lockfile status, and strategies
- `dr-environment build` — assemble execution environment docker context with:
  - Per-component manifest copy under `components/<name>/`
  - Per-component Dockerfile cache stages (`uv pip install` cache warm, `npm ci`, `go mod download`)
  - Kernel-only `kernel/requirements.txt` (no root `pyproject.toml`)
  - Tool-native cache env vars in final image (`UV_CACHE_DIR`, `NPM_CONFIG_*`, `GOMODCACHE`)
  - `dockerfile.d/*.fragment` assembly into `Dockerfile`
  - Optional `docker_context.tar.gz`
- Lockfile validation (missing/stale) with remediation messages
- Component `environment` Taskfile hook support
- Codespaces-only kernel stage (no custom model `start_server` wiring)
- Strict offline Dockerfile env vars always baked in (`UV_OFFLINE`, `NPM_CONFIG_OFFLINE`, `GOPROXY=off`)
- Tests for discovery, validation, and Dockerfile assembly
