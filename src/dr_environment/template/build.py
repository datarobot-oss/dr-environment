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
"""Orchestrate docker context build."""

from __future__ import annotations

import shutil
import tarfile
from pathlib import Path

import yaml

from dr_environment.template.cache.stages import CacheStage, write_component_cache_fragments
from dr_environment.template.discover import discover_components
from dr_environment.template.hooks import run_environment_hook
from dr_environment.template.layout import layout_components
from dr_environment.template.models import ComponentStrategy, Ecosystem, Profile
from dr_environment.template.render import (
    assemble_dockerfile,
    copy_fragment_assets,
    custom_app_sources,
    fips_app_lock_errors,
    fips_preinstall_specs,
    render_base_fragment,
    render_build_deps_fragment,
    render_kernel_setup_fragment,
    render_offline_fragment,
    render_user_fragment,
    render_versions_fragment,
)
from dr_environment.template.validate import ValidationError, inspect_component, validate_all


def load_versions(versions_file: Path) -> dict:
    if not versions_file.is_file():
        return {}
    return yaml.safe_load(versions_file.read_text(encoding="utf-8")) or {}


def build(
    template_path: Path,
    target: Path,
    *,
    tarball: bool = True,
    python_version: str | None = None,
    profile: Profile = Profile.FULL,
    fips_base_image: str | None = None,
) -> Path:
    template_path = template_path.resolve()
    docker_context = target.resolve() if target.is_absolute() else (Path.cwd() / target).resolve()
    # The target is emptied before the build writes into it, so it may only be an empty
    # directory or a previously generated context: `--target .` would delete the template itself.
    if (
        docker_context.exists()
        and (not docker_context.is_dir() or any(docker_context.iterdir()))
        and not (docker_context / "dockerfile.d").is_dir()
    ):
        raise ValueError(
            f"refusing to build into {docker_context}: it already exists and was not generated "
            "by this tool"
        )
    versions_file = template_path / ".datarobot/cli/versions.yaml"

    # The runtime image has no Node, so an npm cache stage could not run `npm ci` and a deployed
    # app reads no npm cache. Skipping the ecosystem also spares the host `npm` for the lock check.
    skipped = frozenset({Ecosystem.NPM}) if profile == Profile.RUNTIME else frozenset()

    components = discover_components(template_path)
    validate_all(components, skipped)
    for component in components:
        inspect_component(component, skipped)

    python_lockfiles = [
        info.lockfile
        for component in components
        if component.strategy == ComponentStrategy.DEFAULT
        for info in component.manifests
        if info.ecosystem == Ecosystem.PYTHON and info.lockfile
    ]
    fips_preinstall: list[str] = []
    if fips_base_image:
        apps = custom_app_sources(template_path)
        if len(apps) > 1:
            raise ValidationError(
                [
                    f"--fips supports a template with one custom app; found {len(apps)}. The "
                    "image preinstalls one version of cryptography and grpcio for offline app "
                    "builds."
                ]
            )
        fips_preinstall = fips_preinstall_specs(python_lockfiles)
        if apps and (errors := fips_app_lock_errors(apps[0], components, fips_preinstall)):
            raise ValidationError(errors)

    if docker_context.exists():
        shutil.rmtree(docker_context)
    # The marker the guard above looks for, written before any other output so a build
    # interrupted mid-write leaves a context the next run replaces rather than refuses.
    (docker_context / "dockerfile.d").mkdir(parents=True)

    versions = load_versions(versions_file)
    if python_version is not None:
        # CLI override wins outright over whatever (if anything) versions.yaml states.
        versions = {**versions, "python": {"version": python_version}}
    copy_fragment_assets(docker_context)
    render_base_fragment(docker_context, versions, profile=profile, fips_base_image=fips_base_image)
    render_user_fragment(docker_context)
    render_versions_fragment(docker_context, versions, profile=profile)
    render_build_deps_fragment(docker_context)
    render_kernel_setup_fragment(docker_context)

    stages: dict[str, CacheStage] = {}
    for component in components:
        if component.strategy == ComponentStrategy.HOOK:
            stages[component.name] = run_environment_hook(component, docker_context)
        elif component.strategy == ComponentStrategy.DEFAULT:
            inspect_component(component, skipped)
            layout_components([component], docker_context)

    active = [c for c in components if c.strategy == ComponentStrategy.DEFAULT and c.manifests]
    for component, stage in zip(
        active, write_component_cache_fragments(active, docker_context), strict=True
    ):
        stages[component.name] = stage

    render_offline_fragment(
        docker_context,
        cache_stages=[stages[c.name] for c in components if c.name in stages],
        fips=fips_base_image is not None,
        fips_preinstall=fips_preinstall,
    )
    assemble_dockerfile(docker_context)

    if tarball:
        create_tarball(docker_context)

    return docker_context


def create_tarball(docker_context: Path) -> Path:
    archive = docker_context.parent / "docker_context.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(docker_context, arcname=".")
    return archive
