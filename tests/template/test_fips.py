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
"""The `--fips` additions to the generated Dockerfile, run outside Docker where they can be."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from dr_environment.template.cache.stages import CacheStage
from dr_environment.template.models import Component, Ecosystem, ManifestInfo
from dr_environment.template.render import (
    custom_app_sources,
    docker_context_root,
    fips_app_lock_errors,
    fips_preinstall_specs,
    render_base_fragment,
    render_offline_fragment,
)
from dr_environment.template.versions import _DEFAULTS

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "fips"
GUARD_DIR = docker_context_root() / "kernel" / "fips"


def _base_fragment(tmp_path: Path) -> str:
    render_base_fragment(tmp_path, dict(_DEFAULTS), fips_base_image="example/python-fips")
    return (tmp_path / "dockerfile.d" / "00-base.fragment").read_text(encoding="utf-8")


def _offline_fragment(tmp_path: Path, *, fips: bool, preinstall: tuple[str, ...] = ()) -> str:
    (tmp_path / "dockerfile.d").mkdir(parents=True, exist_ok=True)
    stages = [CacheStage("cache-agent", ("/opt/cache/uv", "/opt/wheelhouse"))]
    render_offline_fragment(tmp_path, cache_stages=stages, fips=fips, fips_preinstall=preinstall)
    return (tmp_path / "dockerfile.d" / "99-offline.fragment").read_text(encoding="utf-8")


def _run_commands(fragment: str) -> list[str]:
    """Return the shell command of every RUN instruction, in order."""
    matches = re.finditer(r"^RUN (.*?)(?<!\\)\n", fragment, re.MULTILINE | re.DOTALL)
    return [match.group(1) for match in matches]


def _run_instruction(fragment: str, marker: str) -> str:
    """Return the shell command of the RUN instruction that contains *marker*."""
    for command in _run_commands(fragment):
        if marker in command:
            return command
    raise AssertionError(f"no RUN instruction contains {marker!r}")


def _gnu_sed() -> bool:
    return shutil.which("sed") is not None and (
        subprocess.run(["sed", "--version"], capture_output=True, check=False).returncode == 0
    )


@pytest.mark.skipif(not _gnu_sed(), reason="the instruction uses GNU sed's `-i`")
def test_the_openssl_cnf_patch_drops_the_legacy_provider(tmp_path: Path) -> None:
    """Chainguard's legacy provider lets plain hashlib.md5() through; the patch must remove it
    and keep the default provider (hashlib needs it at import) and the FIPS defaults.
    """
    cnf = tmp_path / "openssl.cnf"
    shutil.copy(FIXTURES / "chainguard-openssl.cnf", cnf)
    command = _run_instruction(_offline_fragment(tmp_path / "ctx", fips=True), "openssl.cnf")

    result = subprocess.run(
        ["bash", "-c", command.replace("/etc/ssl/openssl.cnf", str(cnf))],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    patched = cnf.read_text(encoding="utf-8")
    assert "legacy" not in patched
    assert "CHAINGUARD" not in patched
    assert "[default_sect]\nactivate = 1" in patched
    assert "default_properties = fips=yes" in patched


def test_the_base_stage_does_not_patch_openssl_cnf(tmp_path: Path) -> None:
    """The patch removes sha1, sha224 and md5 from OpenSSL. apk and pip need them, so every
    build step that runs either must come before the patch.
    """
    commands = _run_commands(_base_fragment(tmp_path))

    assert not any("openssl.cnf" in command for command in commands)


def test_the_openssl_cnf_patch_follows_the_preinstall_and_precedes_only_the_hashlib_check(
    tmp_path: Path,
) -> None:
    fragment = _offline_fragment(tmp_path, fips=True, preinstall=("example==1.0",))
    commands = _run_commands(fragment)
    patch = commands.index(_run_instruction(fragment, "openssl.cnf"))

    assert commands.index(_run_instruction(fragment, "uv pip install --system")) < patch
    assert commands[patch + 1 :] == [
        'python -c "import hashlib; hashlib.md5(usedforsecurity=False)"'
    ]


def test_the_plain_offline_stage_does_not_patch_openssl_cnf(tmp_path: Path) -> None:
    commands = _run_commands(_offline_fragment(tmp_path, fips=False))

    assert not any("openssl.cnf" in command for command in commands)


def test_the_fips_base_builds_crypto_from_source_and_turns_on_go_fips(tmp_path: Path) -> None:
    fragment = _base_fragment(tmp_path)

    assert 'UV_NO_BINARY_PACKAGE="cryptography grpcio"' in fragment
    assert 'PIP_NO_BINARY="cryptography,grpcio"' in fragment
    assert "GRPC_PYTHON_BUILD_SYSTEM_OPENSSL=1" in fragment
    assert "GODEBUG=fips140=on" in fragment
    assert "COPY kernel/fips /etc/datarobot-fips/" in fragment


def test_the_fips_offline_stage_puts_the_guard_on_pythonpath_and_checks_linkage(
    tmp_path: Path,
) -> None:
    fips = _offline_fragment(tmp_path / "fips", fips=True)
    plain = _offline_fragment(tmp_path / "plain", fips=False)

    assert 'PYTHONPATH="/etc/datarobot-fips:' in fips
    assert "readelf -d" in _run_instruction(fips, "libssl")
    assert "datarobot-fips" not in plain
    assert "readelf" not in plain


@pytest.mark.parametrize(
    ("enforce", "expected_exit"),
    [(None, 0), ("false", 0), ("true", 78)],
)
def test_the_guard_halts_only_when_fips_is_enforced_without_fips_mode(
    enforce: str | None, expected_exit: int
) -> None:
    """Outside FIPS mode the guard stays silent unless DATAROBOT_FIPS_ENFORCE=true, which must
    stop the process with exit 78 and the FATAL line the platform greps for.
    """
    env = {k: v for k, v in os.environ.items() if k != "DATAROBOT_FIPS_ENFORCE"}
    env["PYTHONPATH"] = str(GUARD_DIR)
    if enforce is not None:
        env["DATAROBOT_FIPS_ENFORCE"] = enforce
    probe = "import _hashlib; print(bool(getattr(_hashlib, 'get_fips_mode', lambda: 0)()))"
    in_fips_mode = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=False
    ).stdout
    if in_fips_mode == "True\n":
        pytest.skip("this interpreter's OpenSSL is in FIPS mode")

    result = subprocess.run(
        [sys.executable, "-c", "print('started')"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == expected_exit, result.stderr
    if expected_exit:
        assert "[datarobot-fips] FATAL" in result.stderr
        assert "started" not in result.stdout
    else:
        assert result.stdout == "started\n"
        assert result.stderr == ""


def _lock(path: Path, packages: dict[str, str]) -> Path:
    path.write_text(
        "".join(f'[[package]]\nname = "{n}"\nversion = "{v}"\n\n' for n, v in packages.items()),
        encoding="utf-8",
    )
    return path


def test_the_preinstall_takes_the_newest_locked_version_of_each_package(tmp_path: Path) -> None:
    locks = [
        _lock(tmp_path / "a.lock", {"cryptography": "50.0.0", "grpcio": "1.85.1", "httpx": "1"}),
        _lock(tmp_path / "b.lock", {"cryptography": "50.0.10"}),
        _lock(tmp_path / "c.lock", {"cryptography": "50.0.2"}),
    ]

    assert fips_preinstall_specs(locks) == ["cryptography==50.0.10", "grpcio==1.85.1"]
    assert fips_preinstall_specs([_lock(tmp_path / "d.lock", {"httpx": "1"})]) == []


def test_the_preinstall_passes_no_binary_because_uv_pip_ignores_the_env(tmp_path: Path) -> None:
    fragment = _offline_fragment(
        tmp_path, fips=True, preinstall=("cryptography==50.0.2", "grpcio==1.85.1")
    )

    command = _run_instruction(fragment, "uv pip install --system")
    assert "--no-binary cryptography --no-binary grpcio" in command
    assert command.endswith("cryptography==50.0.2 grpcio==1.85.1")
    assert "uv pip install" not in _offline_fragment(tmp_path / "none", fips=True)


def test_custom_apps_are_counted_by_their_application_source_calls(tmp_path: Path) -> None:
    infra = tmp_path / "infra" / "infra"
    infra.mkdir(parents=True)
    (infra / "app.py").write_text(
        "args = ApplicationSourceArgs(x=1)\n"
        "src = pulumi_datarobot.ApplicationSource(resource_name='a')\n",
        encoding="utf-8",
    )
    for skipped in ("infra/.venv/lib", "infra/tests", "frontend/node_modules/x"):
        (tmp_path / skipped).mkdir(parents=True)
        (tmp_path / skipped / "m.py").write_text("ApplicationSource(\n", encoding="utf-8")

    assert custom_app_sources(tmp_path) == [infra / "app.py"]

    (infra / "second.py").write_text("ApplicationSource(resource_name='b')\n", encoding="utf-8")
    assert len(custom_app_sources(tmp_path)) == 2


def test_the_app_lock_must_hold_the_preinstalled_versions(tmp_path: Path) -> None:
    def component(name: str, packages: dict[str, str]) -> Component:
        (tmp_path / name).mkdir(exist_ok=True)
        lock = _lock(tmp_path / name / "uv.lock", packages)
        manifest = ManifestInfo(Ecosystem.PYTHON, lock.with_name("pyproject.toml"), lock)
        return Component(name, lock.parent, manifests=[manifest])

    infra = component("infra", {"cryptography": "51.0.1"})
    app_source = tmp_path / "infra" / "infra" / "fastapi_server.py"

    def errors(app_packages: dict[str, str]) -> list[str]:
        components = [component("fastapi_server", app_packages), infra]
        locks = [c.manifests[0].lockfile for c in components]
        return fips_app_lock_errors(app_source, components, fips_preinstall_specs(locks))

    (drifted,) = errors({"cryptography": "50.0.2", "grpcio": "1.85.1"})
    assert "fastapi_server/uv.lock has cryptography 50.0.2" in drifted
    assert "preinstalls 51.0.1" in drifted
    assert "`uv lock --upgrade-package cryptography==51.0.1` in fastapi_server" in drifted

    assert errors({"cryptography": "51.0.1", "grpcio": "1.85.1"}) == []
    assert errors({"httpx": "1"}) == []
    assert fips_app_lock_errors(tmp_path / "other.py", [infra], ["cryptography==52.0.0"]) == []

    hyphenated = component("fastapi-server", {"cryptography": "50.0.2"})
    assert len(fips_app_lock_errors(app_source, [hyphenated], ["cryptography==51.0.1"])) == 1


@pytest.mark.parametrize("name", ["python.org", b"python.org"])
def test_uuid5_works_where_openssl_rejects_sha1_for_security(name: str | bytes) -> None:
    """The `--fips` image rejects a plain `hashlib.sha1`, which `uuid.uuid5` calls before
    Python 3.14. The expected UUID is the one in the Python documentation.
    """
    probe = f"""
import hashlib, uuid

real = hashlib.sha1

def strict(data=b"", *, usedforsecurity=True):
    if usedforsecurity:
        raise ValueError("unsupported")
    return real(data, usedforsecurity=False)

hashlib.sha1 = strict
print(uuid.uuid5(uuid.NAMESPACE_DNS, {name!r}))
"""
    env = {**os.environ, "PYTHONPATH": str(GUARD_DIR), "DATAROBOT_FIPS_ENFORCE": "false"}

    result = subprocess.run(
        [sys.executable, "-c", probe], env=env, capture_output=True, text=True, check=False
    )

    assert result.stdout.strip() == "886313e1-3b8a-5372-9b90-0c9aee199e5d", result.stderr
