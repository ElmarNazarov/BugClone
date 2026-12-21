# SPDX-License-Identifier: Apache-2.0
"""Environment-driven defaults (guide §4)."""

from __future__ import annotations

import os
from pathlib import Path

from bugclone_runner.constants import (
    DEFAULT_BROWSER_IMAGE,
    DEFAULT_FAULT_PROXY_IMAGE,
    DEFAULT_RUNNER_IMAGE,
    ENV_BROWSER_IMAGE,
    ENV_FAULT_PROXY_IMAGE,
    ENV_HOME,
    ENV_RUNNER_IMAGE,
)


def default_home() -> Path:
    value = os.environ.get(ENV_HOME)
    return Path(value).expanduser() if value else Path.home() / ".bugclone"


def default_runner_image() -> str:
    return os.environ.get(ENV_RUNNER_IMAGE) or DEFAULT_RUNNER_IMAGE


def default_browser_image() -> str:
    return os.environ.get(ENV_BROWSER_IMAGE) or DEFAULT_BROWSER_IMAGE


def default_fault_proxy_image() -> str:
    return os.environ.get(ENV_FAULT_PROXY_IMAGE) or DEFAULT_FAULT_PROXY_IMAGE
