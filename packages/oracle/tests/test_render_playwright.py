# SPDX-License-Identifier: Apache-2.0
"""render_playwright: deterministic @playwright/test spec for UI oracles (FR-23, FR-36; Master §11.1)."""

from __future__ import annotations

import copy
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.oracle import OracleSpec
from bugclone_oracle import render_playwright

UI_SPEC: dict[str, Any] = {
    "oracle_id": "cart-total-nan",
    "requests": {"seed_cart": {"method": "POST", "path": "/cart/items", "body": {"sku": "SKU-1"}, "actor": "buyer"}},
    "variables": {"cart": "c-1"},
    "setup": [{"kind": "http", "request": "seed_cart", "save_as": "seeded"}],
    "preconditions": [{"kind": "http_status", "request": "seed_cart", "one_of": [200, 201]}],
    "actions": [
        {
            "kind": "ui",
            "actor": "buyer",
            "viewport": [1024, 768],
            "steps": [
                {"action": "goto", "url": "/cart/{cart}"},
                {"action": "fill", "target": {"testid": "promo"}, "value": "SAVE10"},
                {"action": "click", "target": {"role": "button", "name": "Apply"}},
                {"action": "press", "value": "Enter"},
                {"action": "select", "target": {"testid": "shipping"}, "value": "express"},
                {"action": "check", "target": {"testid": "terms"}},
                {"action": "wait_for", "target": {"testid": "cart-total"}},
                {"action": "expect_text", "target": {"testid": "cart-total"}},
                {"action": "screenshot"},
            ],
        }
    ],
    "expected": [
        {"kind": "ui_text", "target": {"testid": "cart-total"}, "regex": r"^\$[0-9]+\.[0-9]{2}$"},
        {"kind": "ui_visible", "target": {"role": "alert", "text": "Error"}, "visible": False},
        {"kind": "ui_text", "target": {"css": "#note", "nth": 0}, "equals": "ok", "contains": "o"},
    ],
    "reference_failure": {
        "category": "ui_state",
        "predicate": "cart total renders as NaN",
        "failed_check_ids": ["rule-1"],
    },
}


def _spec(**changes: Any) -> OracleSpec:
    data = copy.deepcopy(UI_SPEC)
    data.update(changes)
    return OracleSpec.model_validate(data)


@pytest.mark.req("FR-23", "FR-36")
def test_no_ui_means_no_playwright_spec(order_spec: OracleSpec) -> None:
    assert render_playwright(order_spec) is None


@pytest.mark.req("FR-23", "FR-36")
def test_render_is_deterministic_and_complete() -> None:
    source = render_playwright(_spec())
    assert source is not None
    assert render_playwright(_spec()) == source
    assert render_playwright(OracleSpec.model_validate(dict(reversed(list(copy.deepcopy(UI_SPEC).items()))))) == source
    assert "\r" not in source
    expected_lines = [
        'import { type APIRequestContext, expect, type Locator, type Page, test } from "@playwright/test";',
        'test.skip(browserName !== "chromium", "the oracle was approved for chromium");',
        'await httpAction(request, REQUESTS["seed_cart"], vars, "seeded");',
        'await prepareUi(page, { width: 1024, height: 768 }, "buyer");',
        'await page.goto(joinUrl(requireEnv(WEB_BASE_ENV), substitute("/cart/{cart}", vars, true)), { timeout: 10000 });',
        'await locate(page, {"testid": "promo"}).fill("SAVE10", { timeout: 10000 });',
        'await locate(page, {"name": "Apply", "role": "button"}).click({ timeout: 10000 });',
        'await page.keyboard.press("Enter");',
        'await locate(page, {"testid": "shipping"}).selectOption("express", { timeout: 10000 });',
        'await locate(page, {"testid": "terms"}).check({ timeout: 10000 });',
        'await locate(page, {"testid": "cart-total"}).waitFor({ timeout: 10000 });',
        'await expect(locate(page, {"testid": "cart-total"})).toBeVisible({ timeout: 10000 });',
        'await page.screenshot({ path: testInfo.outputPath("actions-0-8.png"), fullPage: true });',
        'await expect.soft(locate(page, {"role": "alert", "text": "Error"}), '
        '"rule-2: ui({\\"role\\":\\"alert\\",\\"text\\":\\"Error\\"}) is hidden").toBeHidden();',
    ]
    stripped = {line.strip() for line in source.splitlines()}
    for line in expected_lines:
        assert line in stripped, line
    assert 'toHaveText(new RegExp("^\\\\$[0-9]+\\\\.[0-9]{2}$"));' in source
    assert 'locate(page, {"css": "#note", "nth": 0}), "rule-3: ' in source
    assert "test.skip(true" not in source
    assert source.count("expect.soft(") == 4  # rule-1, rule-2 and both assertions of rule-3


@pytest.mark.req("FR-23")
def test_preconditions_use_hard_expects() -> None:
    spec = _spec(preconditions=[{"kind": "ui_visible", "target": {"testid": "cart"}}])
    source = render_playwright(spec)
    assert source is not None
    assert (
        'await expect(locate(page, {"testid": "cart"}), "pre-1: ui({\\"testid\\":\\"cart\\"}) is visible").toBeVisible();'
        in source
    )


@pytest.mark.req("FR-23", "FR-36")
def test_sandbox_only_scenarios_render_a_skip() -> None:
    commands = {"seed": {"command_id": "seed", "argv": ["python", "seed.py"], "service": "api"}}
    with_command = _spec(commands=commands, setup=[{"kind": "command", "command": "seed"}], preconditions=[])
    source = render_playwright(with_command)
    assert source is not None
    assert 'test.skip(true, "the scenario runs approved commands; only bugclone replay can execute it");' in source

    data = copy.deepcopy(UI_SPEC)
    data["actions"].append({"kind": "ui", "browser": "firefox", "steps": [{"action": "goto", "url": "/"}]})
    mixed = render_playwright(OracleSpec.model_validate(data))
    assert mixed is not None and "the oracle mixes browsers" in mixed

    no_actions = copy.deepcopy(UI_SPEC)
    no_actions["actions"] = [{"kind": "http", "request": "seed_cart"}]
    checks_only = render_playwright(OracleSpec.model_validate(no_actions))
    assert checks_only is not None and "no UI action that opens a page" in checks_only


@pytest.mark.req("FR-23")
@pytest.mark.parametrize(
    "step",
    [
        {"action": "click"},
        {"action": "fill"},
        {"action": "select", "target": {"testid": "s"}},
        {"action": "goto"},
        {"action": "check"},
    ],
)
def test_incomplete_steps_are_rejected(step: dict[str, Any]) -> None:
    data = copy.deepcopy(UI_SPEC)
    data["actions"][0]["steps"] = [{"action": "goto", "url": "/"}, step]
    with pytest.raises(ValidationFailedError):
        render_playwright(OracleSpec.model_validate(data))


def _node_strip_and_check(path: Path) -> subprocess.CompletedProcess[str]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    script = (
        "const m = require('node:module'); const fs = require('node:fs');"
        "if (!m.stripTypeScriptTypes) { process.exit(3); }"
        "fs.writeFileSync(process.argv[2], m.stripTypeScriptTypes(fs.readFileSync(process.argv[1], 'utf8')));"
    )
    stripped = path.with_suffix(".mjs")
    result = subprocess.run(
        [node, "--no-warnings", "-e", script, str(path), str(stripped)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode == 3:
        pytest.skip("this node version cannot strip TypeScript types")
    if result.returncode != 0:
        return result
    return subprocess.run([node, "--check", str(stripped)], capture_output=True, text=True, timeout=60, check=False)


@pytest.mark.req("FR-23", "FR-36")
def test_generated_spec_is_valid_typescript_syntax(tmp_path: Path) -> None:
    source = render_playwright(_spec())
    assert source is not None
    path = tmp_path / "test_ui.spec.ts"
    path.write_text(source, encoding="utf-8", newline="\n")
    result = _node_strip_and_check(path)
    assert result.returncode == 0, result.stderr
