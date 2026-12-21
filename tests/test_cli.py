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
import json
from importlib.metadata import version
from pathlib import Path

import pytest
from click.testing import CliRunner

from dr_environment.cli import cli, main


def test_plugin_manifest_matches_the_dr_cli_contract(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The `dr` CLI reads this to register the plugin, ahead of any click parsing."""
    monkeypatch.setattr("sys.argv", ["dr-environment", "--dr-plugin-manifest"])

    main()

    assert json.loads(capsys.readouterr().out) == {
        "name": "environment",
        "version": version("dr-environment"),
        "description": (
            "Build execution environment Docker contexts with offline dependency caches"
        ),
        "authentication": False,
    }


def test_template_command_writes_the_context_and_the_archive(
    template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(cli, ["template", "--template-path", str(template)])

    assert result.exit_code == 0, result.output
    assert "Built docker context:" in result.output
    assert "Archive:" in result.output
    assert Path("docker_context/Dockerfile").is_file()
    assert Path("docker_context.tar.gz").is_file()


def test_template_command_skips_the_archive_when_asked(
    template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reported path used to be gated on the file existing rather than on the flag.

    A --no-tarball run in a reused directory then announced the previous run's stale archive.
    """
    monkeypatch.chdir(tmp_path)
    # A sentinel is planted because a previous run's archive legitimately stays on disk,
    # and its survival proves this run neither wrote nor reported one.
    archive = Path("docker_context.tar.gz")
    archive.write_bytes(b"sentinel")

    result = CliRunner().invoke(cli, ["template", "--template-path", str(template), "--no-tarball"])

    assert result.exit_code == 0, result.output
    assert "Archive:" not in result.output
    assert archive.read_bytes() == b"sentinel", "--no-tarball still wrote an archive"


def test_template_command_python_version_overrides_versions_yaml(
    template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(
        cli, ["template", "--template-path", str(template), "--python-version", "3.13"]
    )

    assert result.exit_code == 0, result.output
    fragment = Path("docker_context/dockerfile.d/00-base.fragment").read_text(encoding="utf-8")
    assert "ARG PYTHON_VERSION=3.13" in fragment


@pytest.mark.parametrize(
    ("profile_args", "opencode", "pulumi", "gh"),
    [
        ([], True, True, True),
        (["--profile", "full"], True, True, True),
        (["--profile", "dev"], True, True, False),
        (["--profile", "runtime"], False, False, False),
    ],
)
def test_template_command_profile_selects_the_tools(
    template: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile_args: list[str],
    opencode: bool,
    pulumi: bool,
    gh: bool,
) -> None:
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(
        cli, ["template", "--template-path", str(template), "--no-tarball", *profile_args]
    )

    assert result.exit_code == 0, result.output
    dockerfile = Path("docker_context/Dockerfile").read_text(encoding="utf-8")
    assert ("anomalyco/opencode/releases" in dockerfile) == opencode
    assert ("get.pulumi.com" in dockerfile) == pulumi
    assert ("apk add --no-cache gh" in dockerfile) == gh


def test_template_command_rejects_an_unknown_profile(
    template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(
        cli, ["template", "--template-path", str(template), "--profile", "lean"]
    )

    assert result.exit_code == 2
    assert "'full', 'dev', 'runtime'" in result.output
    assert not Path("docker_context").exists()


def test_template_command_fips_uses_the_python_fips_base_and_the_env_override(
    template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    fragment = Path("docker_context/dockerfile.d/00-base.fragment")
    args = ["template", "--template-path", str(template), "--no-tarball"]

    dockerfile = Path("docker_context/Dockerfile")
    fips_lines = (
        'UV_NO_BINARY_PACKAGE="cryptography grpcio"',
        "GODEBUG=fips140=on",
        "COPY kernel/fips /etc/datarobot-fips/",
        'PYTHONPATH="/etc/datarobot-fips:',
        "default = default_sect",
        "readelf -d",
    )

    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    assert "cgr.dev/chainguard/wolfi-base" in fragment.read_text(encoding="utf-8")
    content = dockerfile.read_text(encoding="utf-8")
    assert not [line for line in fips_lines if line in content]

    result = CliRunner().invoke(cli, [*args, "--fips"])
    assert result.exit_code == 0, result.output
    assert (
        "FROM --platform=${TARGETPLATFORM} "
        "datarobot/mirror_chainguard_datarobot.com_python-fips:${PYTHON_VERSION}-dev "
        "AS wolfi_python_dev"
    ) in fragment.read_text(encoding="utf-8")
    content = dockerfile.read_text(encoding="utf-8")
    assert [line for line in fips_lines if line not in content] == []

    result = CliRunner().invoke(
        cli, [*args, "--fips"], env={"DR_ENVIRONMENT_FIPS_BASE_IMAGE": "example/python-fips"}
    )
    assert result.exit_code == 0, result.output
    content = fragment.read_text(encoding="utf-8")
    assert "FROM --platform=${TARGETPLATFORM} example/python-fips:${PYTHON_VERSION}-dev" in content
    assert "cgr.dev/chainguard/wolfi-base" not in content


def test_fips_refuses_a_template_with_more_than_one_custom_app(
    template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The --fips image preinstalls one version of cryptography and grpcio, enough for one app."""
    monkeypatch.chdir(tmp_path)
    for name in ("one", "two"):
        (template / f"{name}.py").write_text(
            f"pulumi_datarobot.ApplicationSource(resource_name='{name}')\n", encoding="utf-8"
        )
    args = ["template", "--template-path", str(template), "--no-tarball"]

    result = CliRunner().invoke(cli, [*args, "--fips"])
    assert result.exit_code != 0
    assert "one custom app; found 2" in str(result.exception)

    assert CliRunner().invoke(cli, args).exit_code == 0


def test_template_command_rejects_an_unsupported_python_version(
    template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(
        cli, ["template", "--template-path", str(template), "--python-version", "3.9"]
    )

    assert result.exit_code != 0
    assert "3.9" in result.output


def test_a_template_without_a_taskfile_exits_nonzero_with_a_readable_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "sys.argv", ["dr-environment", "template", "--template-path", str(tmp_path)]
    )

    with pytest.raises(SystemExit) as exit_info:
        main()

    assert exit_info.value.code == 1
    assert "No Taskfile.yml found" in capsys.readouterr().err
