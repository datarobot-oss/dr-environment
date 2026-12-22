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
from pathlib import Path

import pytest

from dr_environment.template.cache.stages import CacheStage
from dr_environment.template.render import (
    copy_fragment_assets,
    docker_context_root,
    render_base_fragment,
    render_kernel_setup_fragment,
    render_offline_fragment,
    render_versions_fragment,
)
from dr_environment.template.versions import _DEFAULTS


def test_local_bytecode_is_not_copied_into_the_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assets = tmp_path / "assets"
    (assets / "kernel" / "__pycache__").mkdir(parents=True)
    (assets / "kernel" / "__pycache__" / "render.pyc").write_bytes(b"")
    monkeypatch.setattr("dr_environment.template.render.docker_context_root", lambda: assets)

    copy_fragment_assets(tmp_path / "ctx")

    assert not (tmp_path / "ctx" / "kernel" / "__pycache__").exists()


def test_render_kernel_fragment_drops_kernel_drdev_shim(tmp_path: Path) -> None:
    docker_context = tmp_path / "ctx"
    (docker_context / "dockerfile.d").mkdir(parents=True)

    render_kernel_setup_fragment(docker_context)

    content = (docker_context / "dockerfile.d" / "04-kernel.fragment").read_text()
    assert 'rm -f "${VENV_PATH}/bin/drdev"' in content


def test_render_kernel_fragment_does_not_chown_the_venv(tmp_path: Path) -> None:
    """Re-owning the venv would copy all of it into a new layer; it is installed as notebooks."""
    docker_context = tmp_path / "ctx"
    (docker_context / "dockerfile.d").mkdir(parents=True)

    render_kernel_setup_fragment(docker_context)

    content = (docker_context / "dockerfile.d" / "04-kernel.fragment").read_text()
    commands = [line for line in content.splitlines() if not line.startswith("#")]
    assert not any("chown -R" in line for line in commands)
    install = content.index("uv pip install")
    assert content.rindex("USER ", 0, install) == content.index("USER $UNAME\nRUN uv venv")
    assert "! -user $UNAME" in content


def test_kernel_datarobot_pin_matches_versions_default() -> None:
    """The kernel venv pin must not fall below the floor the image installs the SDK from."""
    reqs = docker_context_root() / "kernel" / "requirements.txt"
    pinned = next(
        line.split("==", 1)[1].strip()
        for line in reqs.read_text(encoding="utf-8").splitlines()
        if line.startswith("datarobot[core]==")
    )
    default = _DEFAULTS["datarobot"]

    def parts(v: str) -> list[int]:
        return [int(x) for x in v.split(".") if x.isdigit()]

    assert parts(pinned)[: len(parts(default))] >= parts(default), (
        f"kernel requirements pin datarobot=={pinned}, "
        f"but versions.py installs datarobot>={default}"
    )


def test_render_versions_fragment_rejects_non_version_value(tmp_path: Path) -> None:
    docker_context = tmp_path / "ctx"
    (docker_context / "dockerfile.d").mkdir(parents=True)
    versions = {"uv": {"minimum-version": "0.9.0\nRUN echo injected"}}

    with pytest.raises(ValueError, match="invalid uv minimum-version"):
        render_versions_fragment(docker_context, versions)


def test_render_versions_fragment_installs_all_tools(tmp_path: Path) -> None:
    docker_context = tmp_path / "ctx"
    (docker_context / "dockerfile.d").mkdir(parents=True)
    versions = {
        "dr": {"minimum-version": "0.2.76"},
        "uv": {"minimum-version": "0.9.0"},
        "node": {"minimum-version": "24.0.0"},
        "git": {"minimum-version": "2.30.0"},
        "task": {"minimum-version": "3.43.3"},
        "pulumi": {"minimum-version": "3.206.0"},
        "drdev": {"minimum-version": "3.20.0"},
        "pulumi-datarobot": {"minimum-version": "0.12.3"},
    }

    render_versions_fragment(docker_context, versions)

    content = (docker_context / "dockerfile.d" / "02-versions.fragment").read_text()
    assert "FROM user AS versions" in content
    assert "USER $UNAME" in content
    # The versions above are interpolated, so each literal proves its own value was read.
    assert 'UV_VERSION="0.9.0"' in content
    assert "v3.43.3" in content
    assert "node-v24.0.0-linux-x64.tar.xz" in content
    assert "dr_v0.2.76_Linux_x86_64.tar.gz" in content
    assert "PULUMI_VERSION=3.206.0" in content
    # The rest have no versions.yaml key, so they fall back to _DEFAULTS. Asserting against
    # _DEFAULTS rather than literals keeps a default bump from failing the test.
    assert f"OPENCODE_VERSION={_DEFAULTS['opencode']}" in content
    assert f"OPENCODE_DATAROBOT_SKILLS_VERSION={_DEFAULTS['opencode_datarobot_skills']}" in content
    # A floor, not a pin.
    assert f'uv tool install "copier>={_DEFAULTS["copier"]}"' in content
    assert "copier==" not in content
    assert "datarobot[core]>=3.20.0" in content
    assert "PULUMI_DATAROBOT_VERSION=v0.12.3" in content
    assert f"PULUMI_COMMAND_VERSION=v{_DEFAULTS['pulumi_command']}" in content
    # The prebake runs the plugin's own script directly (not `uv venv`/`pip install`
    # reimplemented here), so wheel selection and Python pin always match whatever
    # dr-assist.sh itself does, with no separate logic to fall out of sync.
    assert '"$HOME/.config/datarobot/plugins/assist/dr-assist.sh" --help' in content
    assert "cp311" not in content


def _copy_lines(content: str, source_prefix: str) -> list[str]:
    return [
        line for line in content.splitlines() if line.startswith(f"COPY --from={source_prefix}")
    ]


def test_render_offline_fragment_copies_caches_from_cache_stage(tmp_path: Path) -> None:
    docker_context = tmp_path / "ctx"
    (docker_context / "dockerfile.d").mkdir(parents=True)

    render_offline_fragment(
        docker_context,
        cache_stages=[
            CacheStage("cache-agent", ("/opt/cache/uv", "/opt/wheelhouse")),
            CacheStage("cache-frontend", ("/opt/cache/npm",)),
        ],
    )

    content = (docker_context / "dockerfile.d" / "99-offline.fragment").read_text()
    assert "FROM kernel AS offline" in content
    # Each stage's own cache dirs are merged, and nothing else: copying an empty dir from
    # a stage only adds a layer.
    assert _copy_lines(content, "cache-") == [
        "COPY --from=cache-agent /opt/cache/uv /opt/cache/uv",
        "COPY --from=cache-agent /opt/wheelhouse /opt/wheelhouse",
        "COPY --from=cache-frontend /opt/cache/npm /opt/cache/npm",
    ]
    assert _copy_lines(content, "merged-caches") == [
        "COPY --from=merged-caches --chown=notebooks:notebooks /opt/cache/uv /opt/cache/uv",
        "COPY --from=merged-caches --chown=notebooks:notebooks /opt/wheelhouse /opt/wheelhouse",
        "COPY --from=merged-caches --chown=notebooks:notebooks /opt/cache/npm /opt/cache/npm",
    ]
    assert content.index("FROM scratch AS merged-caches") < content.index("FROM kernel AS offline")
    # The cache and venv modes govern whether a deployed model (a different uid) can write to
    # them, so assert them: a wrong mode here breaks every generated image. A Python stage
    # already made nested uv files writable, so only the COPY-reset top-level dir is fixed
    # here — no recursive chmod (and no cache-perms stage, which copied the whole cache).
    assert "chmod -R" not in content
    assert "cache-perms" not in content
    assert "RUN chmod 0777 /opt/cache/uv" in content
    assert "chmod a+rwx /opt/venv" in content
    # The air-gap settings are pinned against the assembled Dockerfile, not here.
    assert "NOTEBOOKS_NO_PERSISTENT_DEPENDENCIES=1" in content
    assert "DEEPEVAL_HOME=/tmp/.deepeval" in content


def test_render_offline_fragment_npm_only_makes_kernel_uv_cache_world_writable(
    tmp_path: Path,
) -> None:
    """npm/go stages do not copy UV_CACHE; the offline stage must still chmod the kernel
    tools cache the image inherits, or the uid-1000 model cannot write it.
    """
    docker_context = tmp_path / "ctx"
    (docker_context / "dockerfile.d").mkdir(parents=True)

    render_offline_fragment(
        docker_context,
        cache_stages=[CacheStage("cache-frontend", ("/opt/cache/npm",))],
    )

    content = (docker_context / "dockerfile.d" / "99-offline.fragment").read_text()
    assert _copy_lines(content, "merged-caches") == [
        "COPY --from=merged-caches --chown=notebooks:notebooks /opt/cache/npm /opt/cache/npm",
    ]
    assert _copy_lines(content, "cache-") == [
        "COPY --from=cache-frontend /opt/cache/npm /opt/cache/npm",
    ]
    assert "RUN chmod -R a+rwX /opt/cache/uv" in content
    assert "RUN chmod 0777 /opt/cache/uv" not in content


def test_render_offline_fragment_copies_each_cache_path_into_the_image_once(
    tmp_path: Path,
) -> None:
    """Every stage starts from the kernel, so each carries the kernel's own uv cache. Copied
    stage by stage, that cache lands in the image once per stage. The merge stage collapses
    it to one copy per path. Its copies keep stage order, so the last stage to carry a path
    wins.
    """
    docker_context = tmp_path / "ctx"
    (docker_context / "dockerfile.d").mkdir(parents=True)

    render_offline_fragment(
        docker_context,
        cache_stages=[
            CacheStage("cache-agent", ("/opt/cache/uv", "/opt/wheelhouse")),
            CacheStage("cache-frontend", ("/opt/cache/npm",)),
            CacheStage("cache-core", ("/opt/cache/uv", "/opt/wheelhouse")),
        ],
    )

    content = (docker_context / "dockerfile.d" / "99-offline.fragment").read_text()
    assert _copy_lines(content, "cache-") == [
        "COPY --from=cache-agent /opt/cache/uv /opt/cache/uv",
        "COPY --from=cache-agent /opt/wheelhouse /opt/wheelhouse",
        "COPY --from=cache-frontend /opt/cache/npm /opt/cache/npm",
        "COPY --from=cache-core /opt/cache/uv /opt/cache/uv",
        "COPY --from=cache-core /opt/wheelhouse /opt/wheelhouse",
    ]
    assert _copy_lines(content, "merged-caches") == [
        "COPY --from=merged-caches --chown=notebooks:notebooks /opt/cache/uv /opt/cache/uv",
        "COPY --from=merged-caches --chown=notebooks:notebooks /opt/wheelhouse /opt/wheelhouse",
        "COPY --from=merged-caches --chown=notebooks:notebooks /opt/cache/npm /opt/cache/npm",
    ]


def test_render_offline_fragment_without_cache_stages(tmp_path: Path) -> None:
    docker_context = tmp_path / "ctx"
    (docker_context / "dockerfile.d").mkdir(parents=True)

    render_offline_fragment(docker_context, cache_stages=[])

    content = (docker_context / "dockerfile.d" / "99-offline.fragment").read_text()
    assert "FROM kernel AS offline" in content
    assert "COPY --from=" not in content
    assert "merged-caches" not in content


def test_render_base_fragment_defaults_to_python_3_11_and_pins_the_build_platform(
    tmp_path: Path,
) -> None:
    docker_context = tmp_path / "ctx"

    render_base_fragment(docker_context, {})
    fragment = (docker_context / "dockerfile.d" / "00-base.fragment").read_text(encoding="utf-8")

    assert "ARG PYTHON_VERSION=3.11" in fragment
    assert "ARG TARGETPLATFORM=linux/amd64" in fragment
    assert "FROM --platform=${TARGETPLATFORM}" in fragment


def test_render_base_fragment_honors_configured_python_version(tmp_path: Path) -> None:
    docker_context = tmp_path / "ctx"

    render_base_fragment(docker_context, {"python": {"version": "3.13"}})
    fragment = (docker_context / "dockerfile.d" / "00-base.fragment").read_text(encoding="utf-8")

    assert "ARG PYTHON_VERSION=3.13" in fragment


def test_render_base_fragment_rejects_unsupported_python_version(tmp_path: Path) -> None:
    docker_context = tmp_path / "ctx"

    with pytest.raises(ValueError, match="unsupported python version"):
        render_base_fragment(docker_context, {"python": {"version": "3.9"}})
