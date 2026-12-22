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
"""Parse an application template's .datarobot/cli/versions.yaml for Dockerfile rendering."""

from __future__ import annotations

import re
from dataclasses import dataclass

# A version literal: optional leading `v`, then digits, dots, dashes, plus signs, alphanumerics.
_VERSION_RE = re.compile(r"v?[0-9][0-9A-Za-z.+-]*")


@dataclass(frozen=True)
class ToolVersions:
    """Pinned tool versions from versions.yaml minimum-version fields."""

    dr: str
    uv: str
    node: str
    git: str
    task: str
    pulumi: str
    opencode: str
    opencode_datarobot_skills: str
    copier: str
    datarobot: str
    pulumi_datarobot: str
    pulumi_command: str


_DEFAULTS = {
    "dr": "0.2.76",
    "uv": "0.9.0",
    "node": "24.0.0",
    "git": "2.30.0",
    "task": "3.43.3",
    "pulumi": "3.163.0",
    # The opencode plugin requires this version. With an older one, `dr opencode` downloads the
    # required version at start, which fails without network.
    "opencode": "1.19.4",
    "opencode_datarobot_skills": "1.34.0",
    "copier": "9.17.0",
    "datarobot": "3.19.0",
    "pulumi_datarobot": "0.10.43",
    "pulumi_command": "1.2.1",
}

# versions.yaml keys that differ from the field name.
_YAML_KEYS = {
    "datarobot": "drdev",
    "pulumi_datarobot": "pulumi-datarobot",
    "pulumi_command": "pulumi-command",
    "opencode_datarobot_skills": "opencode-datarobot-skills",
}

# An exact Wolfi apk suffix, not a floor like the tools above, hence its own allowlist —
# not a claim any given application template supports each of these, just what Wolfi
# packages exist to build the base image from.
SUPPORTED_PYTHON_VERSIONS = ("3.11", "3.12", "3.13", "3.14")
_DEFAULT_PYTHON_VERSION = "3.11"


def python_version(versions: dict) -> str:
    """Base-image Python version from versions.yaml's ``python.version``, default 3.11."""
    raw = str(versions.get("python", {}).get("version", _DEFAULT_PYTHON_VERSION))
    if raw not in SUPPORTED_PYTHON_VERSIONS:
        raise ValueError(
            f"unsupported python version in versions.yaml: {raw!r} "
            f"(supported: {', '.join(SUPPORTED_PYTHON_VERSIONS)})"
        )
    return raw


def _minimum_version(versions: dict, tool: str) -> str:
    key = _YAML_KEYS.get(tool, tool)
    raw = str(versions.get(key, {}).get("minimum-version", _DEFAULTS[tool]))
    if not _VERSION_RE.fullmatch(raw):
        raise ValueError(f"invalid {tool} minimum-version in versions.yaml: {raw!r}")
    return raw


def _release_tag(version: str) -> str:
    return version if version.startswith("v") else f"v{version}"


def parse_tool_versions(versions: dict) -> ToolVersions:
    return ToolVersions(
        dr=_release_tag(_minimum_version(versions, "dr")),
        uv=_minimum_version(versions, "uv"),
        node=_release_tag(_minimum_version(versions, "node")),
        git=_minimum_version(versions, "git"),
        task=_minimum_version(versions, "task"),
        pulumi=_minimum_version(versions, "pulumi"),
        opencode=_minimum_version(versions, "opencode"),
        opencode_datarobot_skills=_minimum_version(versions, "opencode_datarobot_skills"),
        copier=_minimum_version(versions, "copier"),
        datarobot=_minimum_version(versions, "datarobot"),
        pulumi_datarobot=_release_tag(_minimum_version(versions, "pulumi_datarobot")),
        pulumi_command=_release_tag(_minimum_version(versions, "pulumi_command")),
    )
