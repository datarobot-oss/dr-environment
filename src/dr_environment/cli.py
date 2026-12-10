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
"""CLI entrypoint for dr-environment plugin."""

from __future__ import annotations

import json
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import click

from dr_environment.template import build
from dr_environment.template.models import Profile
from dr_environment.template.versions import SUPPORTED_PYTHON_VERSIONS

# Customer-facing mirror of Chainguard's python-fips (FLEET-1060). Pulling it needs
# DataRobot-issued Docker Hub credentials.
DEFAULT_FIPS_BASE_IMAGE = "datarobot/mirror_chainguard_datarobot.com_python-fips"


def _package_version() -> str:
    try:
        return version("dr-environment")
    except PackageNotFoundError:
        return "0.0.0"


def print_manifest() -> None:
    manifest = {
        "name": "environment",
        "version": _package_version(),
        "description": "Build execution environment Docker contexts with offline dependency caches",
        "authentication": False,
    }
    print(json.dumps(manifest, indent=2))


@click.group()
@click.version_option(_package_version(), "--version")
def cli() -> None:
    """Build DataRobot execution environment Docker contexts."""


@cli.command("template")
@click.option(
    "--template-path",
    default=".",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Application template root directory, defaults to the current working directory",
)
@click.option(
    "--target",
    default="docker_context",
    help="Output directory relative to the current working directory, defaults to docker_context",
)
@click.option("--no-tarball", is_flag=True, help="Skip docker_context.tar.gz creation")
@click.option(
    "--python-version",
    type=click.Choice(SUPPORTED_PYTHON_VERSIONS),
    default=None,
    help="Override the base image's Python version, taking precedence over versions.yaml's "
    "python.version (and its default) if set.",
)
@click.option(
    "--profile",
    type=click.Choice([profile.value for profile in Profile]),
    default=Profile.FULL.value,
    show_default=True,
    help="Which tools the image carries. full: everything. dev: no OpenCode, gh or "
    "openssh-server. runtime: Python, uv and the offline caches only, for deployed apps.",
)
@click.option(
    "--fips",
    is_flag=True,
    help="Build on Chainguard python-fips instead of public Wolfi, for FIPS 140-3 installs.",
)
@click.option(
    "--fips-base-image",
    envvar="DR_ENVIRONMENT_FIPS_BASE_IMAGE",
    show_envvar=True,
    default=DEFAULT_FIPS_BASE_IMAGE,
    show_default=True,
    help="python-fips repository used with --fips, without a tag; the tag is <python version>-dev.",
)
def template_cmd(
    template_path: Path,
    target: str,
    no_tarball: bool,
    python_version: str | None,
    profile: str,
    fips: bool,
    fips_base_image: str,
) -> None:
    """Build a Codespace docker context from an application template."""
    docker_context = build(
        template_path.resolve(),
        Path(target),
        python_version=python_version,
        profile=Profile(profile),
        fips_base_image=fips_base_image if fips else None,
        tarball=not no_tarball,
    )
    click.echo(f"Built docker context: {docker_context}")
    if not no_tarball:
        click.echo(f"Archive: {docker_context.parent / 'docker_context.tar.gz'}")


def main() -> None:
    if "--dr-plugin-manifest" in sys.argv:
        print_manifest()
        return

    try:
        cli(prog_name="dr-environment")
    except Exception as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
