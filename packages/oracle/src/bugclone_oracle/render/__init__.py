# SPDX-License-Identifier: Apache-2.0
"""Capsule test renderers: ``tests/test_api.py`` (pytest) and ``tests/test_ui.spec.ts`` (Playwright)."""

from bugclone_oracle.render.playwright_renderer import render_playwright
from bugclone_oracle.render.pytest_renderer import render_pytest, scenario_skip_reason

__all__ = ["render_playwright", "render_pytest", "scenario_skip_reason"]
