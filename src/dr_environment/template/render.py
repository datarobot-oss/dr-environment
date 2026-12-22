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
"""Render docker context from templates and fragments."""

from __future__ import annotations

import re
import shutil
import tomllib
from collections.abc import Iterable, Sequence
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from dr_environment.template.cache.stages import UV_CACHE, WHEELHOUSE, CacheStage
from dr_environment.template.models import Component, Ecosystem, Profile
from dr_environment.template.versions import parse_tool_versions, python_version

#: Packages the --fips image builds from source against the system OpenSSL. The base
#: fragment's UV_NO_BINARY_PACKAGE / PIP_NO_BINARY name the same two.
FIPS_SOURCE_BUILD_PACKAGES = ("cryptography", "grpcio")

# Asset directories copied into docker_context; names match Dockerfile fragment stages.
FRAGMENT_ASSET_DIRS = ("build-deps", "kernel")


def docker_context_root() -> Path:
    return Path(__file__).resolve().parent / "docker_context"


def copy_fragment_assets(docker_context: Path) -> None:
    """Copy per-fragment asset trees into the generated docker context."""
    root = docker_context_root()
    for name in FRAGMENT_ASSET_DIRS:
        src = root / name
        if not src.is_dir():
            continue
        # Byte-code left behind by a local lint run must not be baked into the image.
        shutil.copytree(src, docker_context / name, ignore=shutil.ignore_patterns("__pycache__"))


def _profile_tools(profile: Profile) -> dict[str, bool]:
    """Return the fragment flags for *profile*.

    ``dev_tools`` covers what a Codespace needs to develop and deploy an app: Node, Task, the
    dr CLI, Pulumi, OpenCode and openssh-server. ``full_tools`` covers the extra only the full
    image has: gh.
    """
    return {"dev_tools": profile != Profile.RUNTIME, "full_tools": profile == Profile.FULL}


def render_base_fragment(
    docker_context: Path,
    versions: dict,
    *,
    profile: Profile = Profile.FULL,
    fips_base_image: str | None = None,
) -> None:
    """Render the base stage; ``fips_base_image`` (repository, no tag) swaps Wolfi for it."""
    env = _jinja_env()
    template = env.get_template("00-base.fragment.j2")
    content = template.render(
        uv_cache_dir="/opt/cache/uv",
        python_version=python_version(versions),
        target_platform="linux/amd64",
        fips_base_image=fips_base_image,
        **_profile_tools(profile),
    )
    dockerfile_d = docker_context / "dockerfile.d"
    dockerfile_d.mkdir(parents=True, exist_ok=True)
    (dockerfile_d / "00-base.fragment").write_text(content, encoding="utf-8")


def render_user_fragment(docker_context: Path) -> None:
    env = _jinja_env()
    template = env.get_template("01-user.fragment.j2")
    content = template.render()
    dockerfile_d = docker_context / "dockerfile.d"
    (dockerfile_d / "01-user.fragment").write_text(content, encoding="utf-8")


def render_versions_fragment(
    docker_context: Path, versions: dict, *, profile: Profile = Profile.FULL
) -> None:
    env = _jinja_env()
    template = env.get_template("02-versions.fragment.j2")
    tools = parse_tool_versions(versions)
    content = template.render(
        dr_version=tools.dr,
        uv_version=tools.uv,
        node_version=tools.node,
        git_version=tools.git,
        task_version=tools.task,
        pulumi_version=tools.pulumi,
        opencode_version=tools.opencode,
        opencode_datarobot_skills_version=tools.opencode_datarobot_skills,
        copier_version=tools.copier,
        datarobot_version=tools.datarobot,
        pulumi_datarobot_version=tools.pulumi_datarobot,
        pulumi_command_version=tools.pulumi_command,
        **_profile_tools(profile),
    )
    dockerfile_d = docker_context / "dockerfile.d"
    (dockerfile_d / "02-versions.fragment").write_text(content, encoding="utf-8")


def render_build_deps_fragment(docker_context: Path) -> None:
    env = _jinja_env()
    template = env.get_template("03-build-deps.fragment.j2")
    content = template.render()
    dockerfile_d = docker_context / "dockerfile.d"
    (dockerfile_d / "03-build-deps.fragment").write_text(content, encoding="utf-8")


def render_kernel_setup_fragment(docker_context: Path) -> None:
    env = _jinja_env()
    template = env.get_template("04-kernel.fragment.j2")
    content = template.render()
    dockerfile_d = docker_context / "dockerfile.d"
    (dockerfile_d / "04-kernel.fragment").write_text(content, encoding="utf-8")


def fips_preinstall_specs(lockfiles: Iterable[Path]) -> list[str]:
    """Return ``name==version`` for the newest locked version of each source-built package.

    App builds on a --fips image run ``uv pip install --system --no-cache`` offline. That
    cannot build these packages (no maturin, no crates.io), so the image preinstalls them
    into the system Python and the install finds them already satisfied.

    A stopgap: the system Python holds one version per package, so it only works for a
    template with one app, whose lock has the newest versions (``fips_app_lock_errors``). It can
    go once app builds reuse the image's uv cache instead of ``--no-cache``, or apps are retired.
    """
    newest: dict[str, str] = {}
    for lockfile in lockfiles:
        for package in tomllib.loads(lockfile.read_text(encoding="utf-8")).get("package", []):
            name, version = package.get("name"), package.get("version")
            if name not in FIPS_SOURCE_BUILD_PACKAGES or not version:
                continue
            # ponytail: numeric X.Y.Z compare; a pre-release suffix is ignored.
            if name not in newest or _version_key(version) > _version_key(newest[name]):
                newest[name] = version
    return [f"{name}=={newest[name]}" for name in FIPS_SOURCE_BUILD_PACKAGES if name in newest]


#: Directories that hold no template code: virtualenvs, node packages, VCS data, tests.
_NON_TEMPLATE_DIRS = {".venv", "venv", "node_modules", ".git", "tests"}


def custom_app_sources(template_path: Path) -> list[Path]:
    """Return the Pulumi file of each ``ApplicationSource(`` call in the template: one per app."""
    return [
        source
        for source in sorted(template_path.rglob("*.py"))
        if _NON_TEMPLATE_DIRS.isdisjoint(source.relative_to(template_path).parts)
        for _ in re.findall(r"\bApplicationSource\(", source.read_text(encoding="utf-8"))
    ]


def fips_app_lock_errors(
    app_source: Path, components: Iterable[Component], specs: Sequence[str]
) -> list[str]:
    """Return one message per ``specs`` package the app's lock holds at another version.

    The app is the component named like ``app_source``, the Pulumi file that declares it
    (``infra/infra/fastapi_server.py`` for ``fastapi_server``), ``-`` and ``_`` alike. No
    such component: no check.
    """
    stem = app_source.stem.replace("-", "_")
    lock = next(
        (
            info.lockfile
            for component in components
            if stem
            in (component.name.replace("-", "_"), component.source_dir.name.replace("-", "_"))
            for info in component.manifests
            if info.ecosystem == Ecosystem.PYTHON and info.lockfile
        ),
        None,
    )
    if lock is None:
        return []
    app = lock.parent.name
    errors = []
    for package in tomllib.loads(lock.read_text(encoding="utf-8")).get("package", []):
        for spec in specs:
            name, version = spec.split("==")
            if package.get("name") == name and package.get("version") != version:
                errors.append(
                    f"{app}/{lock.name} has {name} {package.get('version')}, but the --fips "
                    f"image preinstalls {version} and the offline app build cannot compile "
                    f"another. Run `uv lock --upgrade-package {name}=={version}` in {app}."
                )
    return errors


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version))


def render_offline_fragment(
    docker_context: Path,
    *,
    cache_stages: Sequence[CacheStage],
    fips: bool = False,
    fips_preinstall: Sequence[str] = (),
) -> None:
    env = _jinja_env()
    template = env.get_template("99-offline.fragment.j2")
    content = template.render(
        cache_stages=cache_stages,
        cache_paths=list(dict.fromkeys(path for stage in cache_stages for path in stage.paths)),
        uv_cache=UV_CACHE,
        wheelhouse=WHEELHOUSE,
        fips=fips,
        fips_preinstall=fips_preinstall,
        fips_source_build_packages=FIPS_SOURCE_BUILD_PACKAGES,
        # Python/hook stages copy UV_CACHE with nested modes already world-writable;
        # npm/go-only application templates do not, so 99-offline falls back to a recursive chmod.
        uv_cache_copied=any(UV_CACHE in stage.paths for stage in cache_stages),
    )
    dockerfile_d = docker_context / "dockerfile.d"
    (dockerfile_d / "99-offline.fragment").write_text(content, encoding="utf-8")


def _jinja_env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(docker_context_root())),
        autoescape=select_autoescape(enabled_extensions=()),
        keep_trailing_newline=True,
    )


def assemble_dockerfile(docker_context: Path) -> None:
    dockerfile_d = docker_context / "dockerfile.d"
    parts: list[str] = []
    for fragment in sorted(dockerfile_d.glob("*.fragment")):
        parts.append(fragment.read_text(encoding="utf-8").rstrip())
        parts.append("")
    (docker_context / "Dockerfile").write_text("\n".join(parts), encoding="utf-8")
