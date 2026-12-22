# SPDX-License-Identifier: Apache-2.0
"""Hatch build hook: bundle the Alembic environment into the API wheel (FP-30, G-08).

The migrations live at the repository root (`migrations/`). A wheel built from the source tree takes
them from `../../migrations`; a wheel built from the sdist (how a release and PyPI build it) takes them
from `migrations/` inside the sdist, which the sdist target force-includes. Editable installs find the
repository copy at runtime and need nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


def migrations_source(root: Path) -> Path:
    """The migrations directory for a build rooted at `root` (sdist copy first, then the repository)."""
    for candidate in (root / "migrations", root.parent.parent / "migrations"):
        if (candidate / "env.py").is_file():
            return candidate
    raise FileNotFoundError(f"Alembic migrations not found next to {root} or at the repository root")


class MigrationsHook(BuildHookInterface):  # type: ignore[misc]
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        if self.target_name == "wheel" and version == "standard":
            build_data["force_include"][str(migrations_source(Path(self.root)))] = "bugclone_api/_migrations"
