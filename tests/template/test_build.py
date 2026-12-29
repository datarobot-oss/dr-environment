#
# Copyright 2026 DataRobot, Inc. and its affiliates.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""End-to-end build of a docker context from an application template."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tarfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from dr_environment.template.build import build, create_tarball
from dr_environment.template.models import Profile
from dr_environment.template.render import docker_context_root
from dr_environment.template.validate import ValidationError

# Every way one instruction can name an earlier stage: `COPY|ADD --from=`, `RUN --mount=,from=`.
# Unanchored, so a line carrying two mounts has both of its references checked.
_STAGE_REF = re.compile(r"\bfrom=([A-Za-z0-9_.-]+)", re.I)
_STAGE_DEF = re.compile(r"^FROM\s+(?:--\S+\s+)*\S+\s+AS\s+(\S+)", re.MULTILINE | re.I)
# Flags and sources of one COPY. Every argument but the last is a source.
_COPY = re.compile(r"^COPY\s+((?:--\S+\s+)*)(.+)$", re.MULTILINE)

# Set in the offline stage's ENV block. UV_FROZEN and UV_FIND_LINKS are here because the
# wheelhouse and the frozen sync are what make an air-gapped install resolve at all.
OFFLINE_ENV = (
    "UV_CACHE_DIR=/opt/cache/uv",
    "UV_OFFLINE=1",
    "UV_FROZEN=1",
    "UV_FIND_LINKS=/opt/wheelhouse",
    "NPM_CONFIG_OFFLINE=true",
    "NPM_CONFIG_PREFER_OFFLINE=true",
    "GOPROXY=off",
    # litellm fetches its model cost map from GitHub on import, which fails with no network.
    "LITELLM_LOCAL_MODEL_COST_MAP=True",
    # tiktoken downloads an encoding on first use unless its file is in this directory.
    "TIKTOKEN_CACHE_DIR=/opt/cache/tiktoken",
)

# Encodings that litellm and langchain-openai load for the OpenAI model families.
# The SHA-256 of each file, from tiktoken's `tiktoken_ext/openai_public.py`.
TIKTOKEN_HASHES = {
    "cl100k_base": "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7",
    "o200k_base": "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d",
    "p50k_base": "94b5ca7dff4d00767bc256fdd1b27e5b17361d7b8a5f968547f9f23eb70d2069",
    "r50k_base": "306cd27f03c1a714eca7108e03d66b7dc042abe8c258b44c199a7ed9838dd930",
}
TIKTOKEN_ENCODINGS = tuple(TIKTOKEN_HASHES)


def _instructions(dockerfile: str) -> str:
    """Drop comment lines, so a setting named in prose cannot satisfy an assertion."""
    return "\n".join(line for line in dockerfile.splitlines() if not line.lstrip().startswith("#"))


def _merge_stage(dockerfile: str) -> str:
    """Return the stage that gathers the cache stages' dirs for the offline stage to copy."""
    assert "AS merged-caches" in dockerfile, "the Dockerfile has no merged-caches stage"
    return dockerfile.split("AS merged-caches", 1)[1].split("AS offline", 1)[0]


@pytest.fixture
def context(template: Path, tmp_path: Path) -> Path:
    return build(template, tmp_path / "ctx", tarball=False)


@pytest.fixture
def dockerfile(context: Path) -> str:
    return _instructions((context / "Dockerfile").read_text(encoding="utf-8"))


def test_the_image_is_built_from_the_offline_stage(dockerfile: str) -> None:
    """`docker build` with no `--target` builds the last stage, so an appended one becomes the
    image. Stage references are resolved by `docker buildx build --check` in CI.
    """
    stages = _STAGE_DEF.findall(dockerfile)

    assert stages[-1] == "offline", f"the image is built from {stages[-1]}, not offline"


def test_context_carries_the_entrypoints_datarobot_connects_to(
    context: Path, dockerfile: str
) -> None:
    # DataRobot builds each deployed model FROM this image and runs this exact path.
    assert "COPY kernel/start_server_custom_model.sh /opt/code/start_server.sh" in dockerfile
    # The port the notebook kernel gateway is reached on. A codespace connects to nothing else.
    assert "EXPOSE 8888" in dockerfile


def test_every_copy_source_exists_in_the_context(context: Path) -> None:
    """A COPY naming a source the build never laid out fails only at `docker build` time,
    which nothing in CI runs. Derived from the Dockerfile, so an asset added later is covered.
    """
    dockerfile = (context / "Dockerfile").read_text(encoding="utf-8")
    sources = {
        source
        for flags, arguments in _COPY.findall(dockerfile)
        if "--from=" not in flags
        for source in arguments.split()[:-1]
        if "$" not in source
    }

    assert sources, "no COPY sources found"
    assert [source for source in sorted(sources) if not (context / source).exists()] == []


def test_license_headers_never_reach_the_generated_dockerfile(context: Path) -> None:
    """Fragment headers are Jinja comments, stripped at render time. A plain `#` header would
    still satisfy license-eye while shipping 14 lines of boilerplate in every Dockerfile.
    """
    assert "Apache License" not in (context / "Dockerfile").read_text(encoding="utf-8")


def test_context_offline_stage_is_offline_and_not_root(dockerfile: str) -> None:
    """The builder stages end as root on purpose, so `.hadolint.yaml` ignores DL3002; only the
    stage the image is built from matters.
    """
    offline_stage = dockerfile.split("AS offline", 1)[1]

    for setting in OFFLINE_ENV:
        assert setting in offline_stage, f"{setting} is not set in the offline stage"

    users = re.findall(r"^USER\s+(\S+)\s*$", offline_stage, re.MULTILINE)
    assert users, "the offline stage sets no USER"
    assert users[-1] != "root"


def test_only_manifest_bearing_components_are_laid_out(context: Path) -> None:
    # The path uses the include name, not the directory basename, because the cache stage COPYs it.
    assert (context / "components" / "agent_app" / "pyproject.toml").is_file()
    assert (context / "components" / "agent_app" / "uv.lock").is_file()
    assert (context / "components" / "frontend" / "package.json").is_file()
    assert (context / "components" / "frontend" / "package-lock.json").is_file()
    # `docs` has no manifest, and `common` is an internal include, so neither is a component.
    assert not (context / "components" / "docs").exists()
    assert not (context / "components" / "common").exists()


def test_component_cache_stages_build_from_kernel_and_reach_the_image_through_the_merge_stage(
    dockerfile: str,
) -> None:
    """The stages are independent, so BuildKit warms them in parallel. A stage the merge
    stage does not copy drops that component's cache out of the image, which only shows up
    as a missing package at deploy time.
    """
    stages = re.findall(r"^FROM\s+(\S+)\s+AS\s+(cache-\S+)\s*$", dockerfile, re.MULTILINE | re.I)
    assert stages == [("kernel", "cache-agent_app"), ("kernel", "cache-frontend")]
    # The scan covers only the merge and offline stages, since a legal `--from=` in an earlier
    # fragment is not this test's business and would be blamed on them.
    assert set(_STAGE_REF.findall(_merge_stage(dockerfile))) == {
        "cache-agent_app",
        "cache-frontend",
    }
    assert set(_STAGE_REF.findall(dockerfile.split("AS offline", 1)[1])) == {"merged-caches"}


# The line only that tool's install carries, so a tool named in another instruction is not a hit.
TOOL_INSTALLS = {
    "node": "nodejs.org/dist",
    "task": "taskfile.dev/install.sh",
    "dr": "datarobot-oss/cli/releases",
    "copier": 'uv tool install "copier',
    "drdev": 'uv tool install --force "datarobot[core]',
    "pulumi": "get.pulumi.com",
    "pulumi-datarobot": "pulumi plugin install resource datarobot",
    "pulumi-command": "pulumi plugin install resource command",
    "opencode": "anomalyco/opencode/releases",
    "opencode-plugin": "dr plugin install opencode",
    "agent-skills": "ai-agent-skills install",
    "gh": "apk add --no-cache gh",
    "openssh-server": "openssh-server",
}
DEV_TOOLS = set(TOOL_INSTALLS) - {"gh"}


@pytest.mark.parametrize(
    ("profile", "tools"),
    [
        (Profile.FULL, set(TOOL_INSTALLS)),
        (Profile.DEV, DEV_TOOLS),
        (Profile.RUNTIME, set()),
    ],
)
def test_profile_installs_only_its_tools(
    template: Path, tmp_path: Path, profile: Profile, tools: set[str]
) -> None:
    context = build(template, tmp_path / "ctx", tarball=False, profile=profile)
    dockerfile = _instructions((context / "Dockerfile").read_text(encoding="utf-8"))

    installed = {tool for tool, marker in TOOL_INSTALLS.items() if marker in dockerfile}

    assert installed == tools


@pytest.mark.parametrize("profile", list(Profile))
def test_every_profile_bakes_the_tiktoken_encodings(
    template: Path, tmp_path: Path, profile: Profile
) -> None:
    """Tiktoken names each cache file with the SHA-1 of the encoding's URL, so the image
    computes the same name, and the files have to exist before the offline stage's user runs.
    """
    context = build(template, tmp_path / "ctx", tarball=False, profile=profile)
    dockerfile = _instructions((context / "Dockerfile").read_text(encoding="utf-8"))
    offline_stage = dockerfile.split("AS offline", 1)[1]

    assert "sha1sum" in offline_stage
    for name in TIKTOKEN_ENCODINGS:
        assert name in offline_stage, f"{name} is not baked into the offline stage"


def _tiktoken_bake_script(dockerfile: str, cache_dir: Path) -> str:
    """Return the offline stage's tiktoken RUN body, aimed at `cache_dir`."""
    lines = _instructions(dockerfile).splitlines()
    start = next(
        i for i, line in enumerate(lines) if line.startswith("RUN mkdir -p /opt/cache/tiktoken")
    )
    end = start
    while lines[end].endswith("\\"):
        end += 1
    body = " ".join(line.removesuffix("\\").strip() for line in lines[start : end + 1])
    return body.removeprefix("RUN ").replace("/opt/cache/tiktoken", str(cache_dir))


def _bake_tiktoken(
    context: Path, tmp_path: Path, failing: str = "", corrupted: str = ""
) -> tuple[int, list[str]]:
    """Run the tiktoken RUN body with a stub `curl` and portable checksum tools.

    The stub `curl` writes the URL it was given to the `-o` path and fails for the encoding
    named in `failing`, or writes a sign-in page for the one named in `corrupted`. Returns the
    exit code and the file names left in the cache dir.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stubs = {
        "curl": (
            "#!/bin/sh\n"
            'if [ -n "$FAIL_ENCODING" ]; then\n'
            '  case "$2" in *"$FAIL_ENCODING"*) exit 22;; esac\n'
            "fi\n"
            'if [ -n "$CORRUPT_ENCODING" ]; then\n'
            '  case "$2" in *"$CORRUPT_ENCODING"*) echo "<html>sign in</html>" > "$4"; exit 0;; esac\n'
            "fi\n"
            'printf \'%s\' "$2" > "$4"\n'
        ),
        "sha256sum": (
            "#!/bin/sh\n"
            "python3 -c 'import hashlib, sys; want, path = sys.stdin.read().split(); "
            'sys.exit(hashlib.sha256(open(path, "rb").read()).hexdigest() != want)\'\n'
        ),
        "sha1sum": (
            "#!/bin/sh\n"
            "python3 -c 'import hashlib, sys; "
            'print(hashlib.sha1(sys.stdin.buffer.read()).hexdigest() + "  -")\'\n'
        ),
    }
    for name, body in stubs.items():
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    cache_dir = tmp_path / "tiktoken"
    script = _tiktoken_bake_script((context / "Dockerfile").read_text(encoding="utf-8"), cache_dir)
    # The stub downloads the URL itself, so its hash stands in for the real file's.
    for name, pinned in TIKTOKEN_HASHES.items():
        url = f"https://openaipublic.blob.core.windows.net/encodings/{name}.tiktoken"
        script = script.replace(pinned, hashlib.sha256(url.encode()).hexdigest())
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAIL_ENCODING": failing,
        "CORRUPT_ENCODING": corrupted,
    }

    result = subprocess.run(
        ["bash", "-o", "pipefail", "-c", script], env=env, capture_output=True, check=False
    )

    return result.returncode, sorted(path.name for path in cache_dir.iterdir())


def test_the_tiktoken_files_are_named_by_the_sha1_of_their_urls(
    context: Path, tmp_path: Path
) -> None:
    """Tiktoken looks each encoding up by these names, taken from its `load.py` cache key."""
    code, names = _bake_tiktoken(context, tmp_path)

    assert code == 0
    assert names == [
        "0ea1e91bbb3a60f729a8dc8f777fd2fc07cd8df4",
        "9b5ad71b2ce5302211f9c61530b329a4922fc6a4",
        "ec7223a39ce59f226a68acc30dc1af2788490e15",
        "fb374d419588a4632f3f557e76b4b70aebbca790",
    ]


@pytest.mark.parametrize("failing", TIKTOKEN_ENCODINGS)
def test_a_failed_encoding_download_fails_the_build(
    context: Path, tmp_path: Path, failing: str
) -> None:
    """A missing file only shows at runtime, with no network to fetch it from."""
    code, _ = _bake_tiktoken(context, tmp_path, failing)

    assert code != 0


@pytest.mark.parametrize("corrupted", TIKTOKEN_ENCODINGS)
def test_a_download_with_the_wrong_content_fails_the_build(
    context: Path, tmp_path: Path, corrupted: str
) -> None:
    """A proxy page served with a 200 would only show at runtime, when tiktoken rejects it."""
    code, _ = _bake_tiktoken(context, tmp_path, corrupted=corrupted)

    assert code != 0


@pytest.mark.parametrize(("name", "sha256"), TIKTOKEN_HASHES.items())
def test_each_encoding_is_checked_against_the_hash_tiktoken_expects(
    context: Path, name: str, sha256: str
) -> None:
    dockerfile = _instructions((context / "Dockerfile").read_text(encoding="utf-8"))

    assert f"{name}:{sha256}" in dockerfile


@pytest.mark.parametrize(
    ("profile", "pinned"),
    [(Profile.FULL, True), (Profile.DEV, True), (Profile.RUNTIME, False)],
)
def test_pulumi_profiles_pin_the_plugin_version_the_deploy_task_asks_for(
    template: Path, tmp_path: Path, profile: Profile, pinned: bool
) -> None:
    """The template's Taskfile installs the plugin version it finds in this variable and falls
    back to a default of its own, which fetches a release from GitHub when the image has not
    baked that version.
    """
    context = build(template, tmp_path / "ctx", tarball=False, profile=profile)
    dockerfile = _instructions((context / "Dockerfile").read_text(encoding="utf-8"))

    assert (
        'ENV PULUMI_DATAROBOT_PLUGIN_VERSION="$PULUMI_DATAROBOT_VERSION"' in dockerfile
    ) is pinned


@pytest.mark.parametrize("profile", list(Profile))
def test_every_profile_keeps_uv_and_the_custom_model_entrypoint(
    template: Path, tmp_path: Path, profile: Profile
) -> None:
    """The deployed model starts from `/opt/code/start_server.sh`, which runs `uv sync` against
    the baked cache, so no profile may drop either.
    """
    context = build(template, tmp_path / "ctx", tarball=False, profile=profile)
    dockerfile = _instructions((context / "Dockerfile").read_text(encoding="utf-8"))

    assert "astral.sh/uv/install.sh" in dockerfile
    assert "COPY kernel/start_server_custom_model.sh /opt/code/start_server.sh" in dockerfile
    assert "UV_OFFLINE=1" in dockerfile.split("AS offline", 1)[1]


@pytest.mark.parametrize(
    ("profile", "stages"),
    [
        (Profile.FULL, ["cache-agent_app", "cache-frontend"]),
        (Profile.DEV, ["cache-agent_app", "cache-frontend"]),
        (Profile.RUNTIME, ["cache-agent_app"]),
    ],
)
def test_npm_cache_stage_is_built_only_where_the_image_has_node(
    template: Path, tmp_path: Path, profile: Profile, stages: list[str]
) -> None:
    """A cache stage builds `FROM kernel` and runs `npm ci`, so without Node it would fail."""
    context = build(template, tmp_path / "ctx", tarball=False, profile=profile)
    dockerfile = _instructions((context / "Dockerfile").read_text(encoding="utf-8"))

    assert re.findall(r"^FROM\s+kernel\s+AS\s+(cache-\S+)\s*$", dockerfile, re.M | re.I) == stages
    assert set(_STAGE_REF.findall(_merge_stage(dockerfile))) == set(stages)
    assert (context / "components" / "frontend").exists() == ("cache-frontend" in stages)


@pytest.fixture
def no_npm_on_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make `npm` missing as if the build host had no Node, and leave every other tool real."""
    real_run = subprocess.run

    def run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "npm":
            raise FileNotFoundError(cmd[0])
        return real_run(cmd, **kwargs)

    monkeypatch.setattr("dr_environment.template.validate.subprocess.run", run)


@pytest.mark.usefixtures("no_npm_on_the_host")
def test_runtime_build_needs_no_npm_on_the_host(template: Path, tmp_path: Path) -> None:
    context = build(template, tmp_path / "ctx", tarball=False, profile=Profile.RUNTIME)

    assert (context / "Dockerfile").is_file()


@pytest.mark.usefixtures("no_npm_on_the_host")
def test_dev_build_checks_npm_lockfiles_on_the_host(template: Path, tmp_path: Path) -> None:
    with pytest.raises(ValidationError) as exc:
        build(template, tmp_path / "ctx", tarball=False, profile=Profile.DEV)

    assert "'npm' is required" in "\n".join(exc.value.errors)


def test_template_versions_file_overrides_the_built_in_defaults(context: Path) -> None:
    versions = (context / "dockerfile.d" / "02-versions.fragment").read_text(encoding="utf-8")

    # Neither value is a built-in default, so both prove the template's own file was read.
    assert "ARG UV_VERSION=0.10.3" in versions
    assert "ARG TASK_VERSION=3.45.4" in versions


def test_the_context_never_uses_the_retired_term(context: Path) -> None:
    """Users know the input only as an application template, so the retired term must not ship."""
    # Also the packaged sources, since the fixture leaves some fragment branches unrendered.
    hits = [
        str(path)
        for root in (context, docker_context_root())
        for path in root.rglob("*")
        if path.is_file() and b"recipe" in path.read_bytes().lower()
    ]

    assert hits == []


def test_rebuild_replaces_the_target_rather_than_merging_into_it(
    template: Path, tmp_path: Path
) -> None:
    context = build(template, tmp_path / "ctx", tarball=False)
    stale = context / "dockerfile.d" / "50-stale.fragment"
    stale.write_text("FROM kernel AS stale\n", encoding="utf-8")

    build(template, tmp_path / "ctx", tarball=False)

    assert not stale.exists(), "a stale fragment survived a rebuild and would be assembled in"


# A regression here deletes the target, so each case gets its own template copy. `.` covers
# the non-empty-dir branch and an unset shell variable, since Path("") is Path(".").
@pytest.mark.parametrize("target", [".", "Taskfile.yml"], ids=["dot", "file"])
def test_build_refuses_a_target_that_already_holds_something_else(
    template: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    monkeypatch.chdir(template)

    with pytest.raises(ValueError, match="was not generated by this tool"):
        build(template, Path(target))

    assert (template / "Taskfile.yml").is_file(), "the template was deleted"
    assert (template / "agent" / "pyproject.toml").is_file(), "a component was deleted"


def test_tarball_holds_the_whole_context_and_nothing_outside_it(context: Path) -> None:
    archive = create_tarball(context)

    on_disk = {str(path.relative_to(context)) for path in context.rglob("*") if path.is_file()}
    with tarfile.open(archive) as tar:
        names = {m.name.removeprefix("./") for m in tar.getmembers() if m.isfile()}

    assert names == on_disk
    assert archive.parent == context.parent, "the archive must not sit inside the context"


def test_build_refuses_a_component_whose_lockfile_is_missing(
    template: Path, tmp_path: Path
) -> None:
    (template / "agent" / "uv.lock").unlink()

    with pytest.raises(ValidationError) as error_info:
        build(template, tmp_path / "ctx", tarball=False)

    message = str(error_info.value)
    # The error names the component but points at the directory a contributor has to cd into.
    assert "component 'agent_app' has pyproject.toml but uv.lock is missing" in message
    assert "cd agent && uv lock" in message, "the error has to say how to fix it"
    assert not (tmp_path / "ctx").exists(), "a rejected template must not leave a partial context"


def test_build_runs_a_component_environment_hook_and_assembles_its_fragment(
    template: Path, tmp_path: Path, stub_task: Callable[[str], None]
) -> None:
    """Bare instructions appended to $DOCKERFILE_FRAGMENT extend the preceding cache stage, so
    this asserts the fragment is reachable from the image rather than merely present.
    """
    hook_dir = template / "custom"
    hook_dir.mkdir()
    (hook_dir / "Taskfile.yml").write_text(
        "version: '3'\ntasks:\n  environment:\n    cmds:\n      - true\n", encoding="utf-8"
    )
    taskfile = template / "Taskfile.yml"
    # Appended last, so the hook's fragment sorts after every component cache stage.
    spec = yaml.safe_load(taskfile.read_text(encoding="utf-8"))
    spec["includes"]["custom"] = {"taskfile": "./custom/Taskfile.yml", "dir": "./custom"}
    taskfile.write_text(yaml.dump(spec, sort_keys=False), encoding="utf-8")

    stub_task('printf "RUN echo hooked\\n" >> "$DOCKERFILE_FRAGMENT"')

    context = build(template, tmp_path / "ctx", tarball=False)

    dockerfile = _instructions((context / "Dockerfile").read_text(encoding="utf-8"))
    assert "RUN echo hooked" in dockerfile

    # The stage the instructions landed in has to be one the caches are copied out of,
    # or whatever the hook warmed is discarded.
    hook_stage = _STAGE_DEF.findall(dockerfile.split("RUN echo hooked")[0])[-1]
    assert hook_stage == "cache-custom", "the hook's instructions need a stage of their own"
    refs = set(_STAGE_REF.findall(_merge_stage(dockerfile)))
    assert hook_stage in refs, (
        f"the hook's instructions landed in {hook_stage}, but the caches are copied out of "
        f"{sorted(refs)}"
    )
