# SPDX-License-Identifier: Apache-2.0
"""Render a ``@playwright/test`` TypeScript spec for the UI part of an oracle (``tests/test_ui.spec.ts``).

The spec replays the compiled scenario (HTTP actions through Playwright's ``APIRequestContext``, UI
actions in the page; SQL/command observations are left to ``bugclone replay``) and asserts the UI
checks: preconditions with hard ``expect``, expected checks with ``expect.soft`` so every violated
rule is reported. Selectors map role/testid first (FR-23); several criteria of one selector are
combined with ``Locator.and``. Output is deterministic. Returns ``None`` for oracles without UI.
"""

from __future__ import annotations

import json
from typing import Any, Final

from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.oracle import (
    Action,
    Check,
    CommandAction,
    EventAction,
    HttpAction,
    OracleSpec,
    Selector,
    SqlObserveAction,
    UiAction,
    UiStep,
    UiTextCheck,
    UiVisibleCheck,
    WaitAction,
)
from bugclone_domain.version import TOOL_VERSION
from bugclone_oracle.compiler import compile_oracle
from bugclone_oracle.render._embed import embedded_source
from bugclone_oracle.semantics import describe_check

WEB_BASE_ENV: Final = "BUGCLONE_WEB_BASE"
API_BASE_ENV: Final = "BUGCLONE_API_BASE"
_INDENT = "    "


def _js(value: Any) -> str:
    """A JSON value as a TypeScript literal (ASCII-only, sorted keys, deterministic)."""
    return json.dumps(value, ensure_ascii=True, sort_keys=True)


def _selector(selector: Selector) -> str:
    data = {k: v for k, v in selector.model_dump(mode="json").items() if v is not None}
    return f"locate(page, {_js(data)})"


def _need_target(step: UiStep, where: str) -> str:
    if step.target is None:
        raise ValidationFailedError(f"{where}: UI step {step.action!r} needs a target selector")
    return _selector(step.target)


def _need_value(step: UiStep, where: str) -> str:
    if step.value is None:
        raise ValidationFailedError(f"{where}: UI step {step.action!r} needs a value")
    return _js(step.value)


def _render_step(step: UiStep, where: str, screenshot_name: str) -> str:
    timeout = f"{{ timeout: {step.timeout_ms} }}"
    action = step.action
    if action == "goto":
        if step.url is None:
            raise ValidationFailedError(f"{where}: UI step 'goto' needs a url")
        return (
            f"await page.goto(joinUrl(requireEnv(WEB_BASE_ENV), substitute({_js(step.url)}, vars, true)), {timeout});"
        )
    if action == "click":
        return f"await {_need_target(step, where)}.click({timeout});"
    if action == "fill":
        return f"await {_need_target(step, where)}.fill({_js(step.value or '')}, {timeout});"
    if action == "select":
        return f"await {_need_target(step, where)}.selectOption({_need_value(step, where)}, {timeout});"
    if action == "press":
        if step.target is None:
            return f"await page.keyboard.press({_need_value(step, where)});"
        return f"await {_selector(step.target)}.press({_need_value(step, where)}, {timeout});"
    if action == "check":
        return f"await {_need_target(step, where)}.check({timeout});"
    if action == "expect_visible":
        return f"await expect({_need_target(step, where)}).toBeVisible({timeout});"
    if action == "expect_text":
        target = _need_target(step, where)
        if step.value is None:
            return f"await expect({target}).toBeVisible({timeout});"
        return f"await expect({target}).toContainText({_js(step.value)}, {timeout});"
    if action == "screenshot":
        return f"await page.screenshot({{ path: testInfo.outputPath({_js(screenshot_name)}), fullPage: true }});"
    if action == "wait_for":
        if step.target is None:
            return f'await page.waitForLoadState("load", {timeout});'
        return f"await {_selector(step.target)}.waitFor({timeout});"
    raise ValidationFailedError(f"{where}: unsupported UI step {action!r}")


def _render_action(action: Action, phase: str, index: int) -> list[str]:
    where = f"{phase}[{index}]"
    if isinstance(action, HttpAction):
        return [f"await httpAction(request, REQUESTS[{_js(action.request)}], vars, {_js(action.save_as)});"]
    if isinstance(action, UiAction):
        width, height = action.viewport
        lines = [f"await prepareUi(page, {{ width: {width}, height: {height} }}, {_js(action.actor)});"]
        for step_index, step in enumerate(action.steps):
            lines.append(_render_step(step, f"{where}.steps[{step_index}]", f"{phase}-{index}-{step_index}.png"))
        return lines
    if isinstance(action, WaitAction):
        return [f"await page.waitForTimeout({action.ms});"]
    if isinstance(action, SqlObserveAction):
        return [f"// {where}: SQL observation {action.observation!r} is evaluated by test_api.py / bugclone replay"]
    if isinstance(action, CommandAction):
        return [f"// {where}: command {action.command!r} is evaluated by bugclone replay"]
    return [f"// {where}: {action.kind} action is executed by bugclone replay"]


def _render_ui_check(check: Check, *, soft: bool) -> list[str]:
    expect = "expect.soft" if soft else "expect"
    label = _js(f"{check.id}: {describe_check(check.model_dump(mode='json'))}")
    if isinstance(check, UiVisibleCheck):
        matcher = "toBeVisible" if check.visible else "toBeHidden"
        return [f"await {expect}({_selector(check.target)}, {label}).{matcher}();"]
    if isinstance(check, UiTextCheck):
        target = _selector(check.target)
        lines = []
        if check.equals is not None:
            lines.append(f"await {expect}({target}, {label}).toHaveText({_js(check.equals)});")
        if check.contains is not None:
            lines.append(f"await {expect}({target}, {label}).toContainText({_js(check.contains)});")
        if check.regex is not None:
            lines.append(f"await {expect}({target}, {label}).toHaveText(new RegExp({_js(check.regex)}));")
        return lines or [f"await {expect}({target}, {label}).toBeVisible();"]
    return []


def _block(title: str, lines: list[str]) -> list[str]:
    if not lines:
        return []
    body = [f"{_INDENT}  {line}" for line in lines]
    return [f"{_INDENT}await test.step({_js(title)}, async () => {{", *body, f"{_INDENT}}});"]


def _skip_reason(spec: OracleSpec, ui_actions: list[UiAction]) -> str | None:
    _, plan = compile_oracle(spec)
    for phase, actions in plan.phases():
        for action in actions:
            if isinstance(action, EventAction):
                return "the scenario publishes events; only bugclone replay can execute it"
            if isinstance(action, CommandAction) and phase != "observe":
                return "the scenario runs approved commands; only bugclone replay can execute it"
    if not ui_actions:
        return "the oracle has UI checks but no UI action that opens a page"
    if len({action.browser for action in ui_actions}) > 1:
        return "the oracle mixes browsers; replay it with bugclone replay"
    return None


def render_playwright(spec: OracleSpec) -> str | None:
    """Render ``tests/test_ui.spec.ts`` or return ``None`` when the oracle has no UI action or check."""
    compiled, plan = compile_oracle(spec)
    ui_actions = [a for _, actions in plan.phases() for a in actions if isinstance(a, UiAction)]
    pre_ui = [c for c in compiled.preconditions if isinstance(c, UiVisibleCheck | UiTextCheck)]
    exp_ui = [c for c in compiled.expected if isinstance(c, UiVisibleCheck | UiTextCheck)]
    if not ui_actions and not pre_ui and not exp_ui:
        return None
    skip_reason = _skip_reason(spec, ui_actions)
    browser = ui_actions[0].browser if ui_actions else "chromium"

    phase_lines = {
        phase: [line for index, action in enumerate(actions) for line in _render_action(action, phase, index)]
        for phase, actions in plan.phases()
    }
    body: list[str] = [
        f"{_INDENT}test.skip(browserName !== {_js(browser)}, {_js(f'the oracle was approved for {browser}')});",
    ]
    if skip_reason is not None:
        body.append(f"{_INDENT}test.skip(true, {_js(skip_reason)});")
    body += [
        f"{_INDENT}requireEnv(WEB_BASE_ENV);",
        f"{_INDENT}const vars: Record<string, unknown> = {{ ...VARIABLES }};",
    ]
    body += _block("setup", phase_lines["setup"])
    body += _block("preconditions", [line for c in pre_ui for line in _render_ui_check(c, soft=False)])
    body += _block("actions", phase_lines["actions"])
    body += _block("observe", phase_lines["observe"])
    body += _block("expected", [line for c in exp_ui for line in _render_ui_check(c, soft=True)])

    requests = {name: compiled.requests[name].model_dump(mode="json") for name in sorted(compiled.requests)}
    runtime = embedded_source(
        "bugclone_oracle.render", "playwright_runtime.ts", "bugclone_oracle.playwright_runtime", comment="//"
    )
    oracle_id = compiled.oracle_id
    lines = [
        f"// Generated by BugClone {TOOL_VERSION} (bugclone-oracle) from oracle {_js(oracle_id)}.",
        f"// Oracle spec {spec.spec_hash()}. Regenerate it instead of editing it by hand.",
        "//",
        "// Asserts the UI behaviour declared by the approved oracle: the test FAILS while the defect is",
        f"// present. Environment: {WEB_BASE_ENV} (required), {API_BASE_ENV} (when the scenario sends HTTP",
        "// requests), BUGCLONE_ACTOR_TOKEN_<ACTOR> (actor credentials), BUGCLONE_PAYLOAD_DIR (payloads).",
        'import { readFileSync } from "node:fs";',
        'import { dirname, join } from "node:path";',
        'import { type APIRequestContext, expect, type Locator, type Page, test } from "@playwright/test";',
        "",
        f"const WEB_BASE_ENV = {_js(WEB_BASE_ENV)};",
        f"const API_BASE_ENV = {_js(API_BASE_ENV)};",
        f"const REQUESTS: Record<string, OracleRequest> = {_js(requests)};",
        f"const VARIABLES: Record<string, unknown> = {_js(compiled.variables)};",
        "",
        runtime,
        f"test.describe({_js(f'oracle {oracle_id}')}, () => {{",
        f"  test({_js(f'UI behaviour of oracle {oracle_id}')}, "
        "async ({ page, request, browserName }, testInfo) => {",
        *body,
        "  });",
        "});",
        "",
    ]
    return "\n".join(lines)
