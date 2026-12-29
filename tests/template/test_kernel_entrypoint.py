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
"""The entrypoint DataRobot runs for every deployed model, COPY'd to /opt/code/start_server.sh.

CI shellchecks its syntax; this runs it, with `uv`, `nat` and `python` stubbed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from dr_environment.template.render import docker_context_root

ENTRYPOINT = docker_context_root() / "kernel" / "start_server_custom_model.sh"

STUBS = {
    # `uv venv` has to leave behind the activate script the entrypoint sources next.
    "uv": """#!/bin/sh
case "$1" in
  venv) mkdir -p "$2/bin"; : > "$2/bin/activate" ;;
  sync) echo "sync UV_NO_CACHE=${UV_NO_CACHE-unset}" >> "$RECORD" ;;
esac
exit 0
""",
    "nat": """#!/bin/sh
echo "HOME=$HOME" >> "$RECORD"
echo "nat $*" >> "$RECORD"
exit 0
""",
    "drum": """#!/bin/sh
echo "drum $*" >> "$RECORD"
echo "drum CODE_DIR=${CODE_DIR-unset} ADDRESS=${ADDRESS-unset}" >> "$RECORD"
exit 0
""",
    # `-c` is the worker-count probe. Anything else is the MCP dispatch.
    "python": """#!/bin/sh
if [ "$1" = "-c" ]; then echo 3; else echo "HOME=$HOME" >> "$RECORD"; echo "python $* PYTHONPATH=$PYTHONPATH" >> "$RECORD"; fi
exit 0
""",
}


def _run(  # noqa: PLR0913 - one keyword per environment knob the entrypoint reads
    tmp_path: Path,
    *,
    entry: str | None,
    offline: bool,
    url_prefix: str = "",
    pythonpath: str = "",
    home: Path | None = None,
    unset_home: bool = False,
    platform_env: dict[str, str] | None = None,
    expect_exit: int = 0,
    args: tuple[str, ...] = (),
) -> tuple[str, str]:
    code_dir = tmp_path / "code"
    code_dir.mkdir()
    script = code_dir / "start_server.sh"
    shutil.copy(ENTRYPOINT, script)
    script.chmod(0o755)
    if entry in ("workflow", "workflow+custom"):
        (code_dir / "workflow.yaml").write_text("workflow: {}\n", encoding="utf-8")
    elif entry in ("app", "app+custom"):
        (code_dir / "app").mkdir()
    if entry in ("custom", "workflow+custom", "app+custom"):
        (code_dir / "custom.py").write_text("", encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in STUBS.items():
        stub = bin_dir / name
        stub.write_text(body, encoding="utf-8")
        stub.chmod(0o755)

    record = tmp_path / "record"
    env = os.environ.copy()
    for name in ("UV_NO_CACHE", "UV_OFFLINE", "URL_PREFIX", "CODE_DIR", "ADDRESS"):
        env.pop(name, None)
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "RECORD": str(record),
            "VENV_DIR": str(tmp_path / "venv"),
            "UV_CACHE_DIR": str(tmp_path / "cache"),
        }
    )
    if offline:
        env["UV_OFFLINE"] = "1"
    if url_prefix:
        env["URL_PREFIX"] = url_prefix
    env.update(platform_env or {})
    env.pop("PYTHONPATH", None)
    if pythonpath:
        env["PYTHONPATH"] = pythonpath
    env["TMPDIR"] = str(tmp_path)
    if unset_home:
        env.pop("HOME", None)
    else:
        home = home or tmp_path / "default-home"
        home.mkdir(exist_ok=True)
        env["HOME"] = str(home)

    # The script runs by path rather than `sh <script>`, because the image chmods and execs
    # it, so the shebang selects the interpreter in production.
    result = subprocess.run(
        [str(script), *args], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == expect_exit, result.stderr
    return result.stdout, record.read_text(encoding="utf-8") if record.is_file() else ""


@pytest.mark.parametrize(
    ("offline", "expected"),
    [(True, "sync UV_NO_CACHE=unset"), (False, "sync UV_NO_CACHE=1")],
)
def test_the_baked_cache_is_used_only_in_an_air_gapped_image(
    tmp_path: Path, offline: bool, expected: str
) -> None:
    """`UV_NO_CACHE=1` would make `uv sync` ignore the wheels baked into the image, and under
    UV_OFFLINE there is no index for a boot-time install to fall back to.
    """
    _, recorded = _run(tmp_path, entry="workflow", offline=offline)

    assert expected in recorded


def test_a_workflow_yaml_starts_the_agent_under_gunicorn(tmp_path: Path) -> None:
    _, recorded = _run(tmp_path, entry="workflow", offline=True)

    assert "nat dragent serve" in recorded
    assert "--use_gunicorn true" in recorded
    # DataRobot health-checks this address, and binding elsewhere fails every deployment.
    assert "--host 0.0.0.0 --port 8080" in recorded
    # The stub answers 3 where the script's own default is 1, so a hardcoded count fails.
    assert "--workers 3" in recorded
    assert "workflow.yaml" in recorded
    assert "--root_path" not in recorded, "an unset URL_PREFIX must not reach the server"


def test_a_url_prefix_reaches_the_agent_as_its_root_path(tmp_path: Path) -> None:
    """A DataRobot deployment mounts every route below URL_PREFIX; without it they all 404."""
    _, recorded = _run(tmp_path, entry="workflow", offline=True, url_prefix="/deploy/abc")

    assert "--root_path /deploy/abc" in recorded


def test_an_app_directory_starts_the_mcp_server(tmp_path: Path) -> None:
    _, recorded = _run(tmp_path, entry="app", offline=True)

    assert "python -m app.main" in recorded
    assert "nat dragent serve" not in recorded


def test_a_custom_py_starts_the_drum_server_with_the_platforms_arguments(tmp_path: Path) -> None:
    """A DRUM custom model (a `custom.py` and no `workflow.yaml`) is served by `drum server`,
    which DataRobot configures through the arguments it passes to the entrypoint.
    """
    _, recorded = _run(tmp_path, entry="custom", offline=True, args=("--address", "0.0.0.0:8080"))

    assert "drum server --address 0.0.0.0:8080" in recorded
    assert "nat dragent serve" not in recorded


def test_the_drum_server_gets_the_code_directory_and_the_port_datarobot_probes(
    tmp_path: Path,
) -> None:
    """`drum server` stops without both, and DataRobot passes neither as an argument."""
    _, recorded = _run(tmp_path, entry="custom", offline=True)

    assert f"drum CODE_DIR={tmp_path / 'code'} ADDRESS=0.0.0.0:8080" in recorded


def test_the_platforms_code_directory_and_address_reach_the_drum_server(tmp_path: Path) -> None:
    _, recorded = _run(
        tmp_path,
        entry="custom",
        offline=True,
        platform_env={"CODE_DIR": "/mnt/model", "ADDRESS": "0.0.0.0:9000"},
    )

    assert "drum CODE_DIR=/mnt/model ADDRESS=0.0.0.0:9000" in recorded


def test_a_workflow_yaml_wins_over_a_custom_py(tmp_path: Path) -> None:
    """An agent directory may ship a `custom.py` beside its `workflow.yaml`."""
    _, recorded = _run(tmp_path, entry="workflow+custom", offline=True)

    assert "nat dragent serve" in recorded
    assert "drum server" not in recorded


def test_a_custom_py_wins_over_an_app_directory(tmp_path: Path) -> None:
    """A DRUM custom model may carry an `app/` package of helpers beside its `custom.py`."""
    _, recorded = _run(tmp_path, entry="app+custom", offline=True)

    assert "drum server" in recorded
    assert "python -m app.main" not in recorded


def test_the_mcp_server_keeps_the_image_pythonpath(tmp_path: Path) -> None:
    """The FIPS image puts its guard on PYTHONPATH; replacing it would start the server unguarded."""
    _, recorded = _run(tmp_path, entry="app", offline=True, pythonpath="/etc/datarobot-fips")

    assert f"PYTHONPATH={tmp_path / 'code'}:/etc/datarobot-fips" in recorded


@pytest.mark.parametrize("entry", ["workflow", "app"])
def test_an_unwritable_home_is_replaced_before_the_server_starts(
    tmp_path: Path, entry: str
) -> None:
    """A deployed model runs as uid 1000, so the image's HOME is read-only to it, and crewai
    fails creating its storage directory there on import.
    """
    home = tmp_path / "notebooks-home"
    home.mkdir()
    home.chmod(0o555)

    _, recorded = _run(tmp_path, entry=entry, offline=True, home=home)

    assert f"HOME={tmp_path / 'home'}" in recorded
    assert (tmp_path / "home").is_dir()


def test_an_unset_home_is_replaced_before_the_agent_starts(tmp_path: Path) -> None:
    _, recorded = _run(tmp_path, entry="workflow", offline=True, unset_home=True)

    assert f"HOME={tmp_path / 'home'}" in recorded


def test_a_writable_home_is_kept(tmp_path: Path) -> None:
    home = tmp_path / "own-home"
    home.mkdir()

    _, recorded = _run(tmp_path, entry="workflow", offline=True, home=home)

    assert f"HOME={home}" in recorded


def test_neither_entry_point_fails_with_a_readable_error(tmp_path: Path) -> None:
    stdout, _ = _run(tmp_path, entry=None, offline=True, expect_exit=1)

    assert "No valid entry point found" in stdout
    assert "custom.py" in stdout
