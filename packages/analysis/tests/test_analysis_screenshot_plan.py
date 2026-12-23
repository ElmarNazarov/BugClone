# SPDX-License-Identifier: Apache-2.0
"""A screenshot of a broken page becomes a UI + API + database reproduction plan (Master §19.8, FP-09, FR-09).

The OCR lines of an intake screenshot are grounded deterministically: the fields of the expected
invariant must be legible on the screenshot with values that violate it, the source must render
those fields under unique ``data-testid`` hooks, and exactly one UI route must serve the resource the
API plan observes. Only then does the plan gain a browser observation of that page, a check over
what the page shows and a database precondition for the shown record. Without such grounding the
plan stays API only; nothing is guessed.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from bugclone_analysis import analyze_case
from bugclone_domain.compile import compile_executable_plan
from bugclone_domain.enums import ConfidenceClass, FactKind
from bugclone_domain.models.app import AppSpec
from bugclone_domain.models.case import CaseSpec
from bugclone_domain.models.common import Locator
from bugclone_domain.models.evidence import Observation
from bugclone_domain.models.oracle import CompareCheck, SqlValueCheck, UiAction
from bugclone_oracle.compiler import compile_oracle

from .conftest import ORDER_MAIN_PY, ORDER_OPENAPI, _app_spec, _write

ORDER_UI_ROUTES = (
    ORDER_MAIN_PY
    + """
from fastapi.responses import HTMLResponse
from app.ui import order_page
@app.get("/ui/orders/{order_id}", response_class=HTMLResponse)
def ui_order(order_id: int) -> str:
    return order_page(ORDERS[order_id].as_dict())
"""
)
ORDER_UI_PY = """def order_page(order: dict) -> str:
    return (
        f'<h1 data-testid="order-title">Order #{order["id"]}</h1>'
        f'<dd data-testid="ordered-qty">{order["ordered"]}</dd>'
        f'<dd data-testid="shipped-qty">{order["shipped"]}</dd>'
        f'<p data-testid="shipment-summary">Shipped {order["shipped"]} / Ordered {order["ordered"]}</p>'
    )
"""
ORDER_SCHEMA = """CREATE TABLE public.orders (
    id integer NOT NULL,
    sku text NOT NULL,
    ordered integer NOT NULL,
    status text NOT NULL,
    CONSTRAINT orders_pkey PRIMARY KEY (id)
);
CREATE TABLE public.shipments (
    id integer NOT NULL,
    order_id integer NOT NULL,
    quantity integer NOT NULL,
    CONSTRAINT shipments_pkey PRIMARY KEY (id),
    CONSTRAINT shipments_order_id_fkey FOREIGN KEY (order_id) REFERENCES public.orders (id)
);
"""
DESCRIPTION = "After POST /orders/1042/ship with quantity: 6 the order page looked like the attached screenshot."
SCREENSHOT_LINES = ("Order #1042", "Ordered 15", "Shipped 18", "Shipped 18 / Ordered 15")


def _source(root: Path, *, ui: bool = True) -> Path:
    files = {"app/main.py": ORDER_UI_ROUTES if ui else ORDER_MAIN_PY, "schema.sql": ORDER_SCHEMA}
    if ui:
        files["app/ui.py"] = ORDER_UI_PY
    return _write(root / "order-ui", files)


def _app(*, ui_service: str | None = "api") -> AppSpec:
    from bugclone_domain.models.app import ServiceRole

    return _app_spec(
        "fastapi-postgres",
        [("db", ServiceRole.TARGET_DATABASE), ("api", ServiceRole.BACKEND)],
        api_service="api",
        database_service="db",
        ui_service=ui_service,
        openapi_path="openapi.json",
    )


def _ocr(lines: tuple[str, ...], *, reference: bool = False) -> list[Observation]:
    return [
        Observation(
            id=f"ocr-{i}",
            case_id="case-demo",
            source_artifact_id="art-shot",
            locator=Locator(artifact_id="art-shot", kind="bbox", bbox=(0.1, 0.1 * i, 0.6, 0.1 * i + 0.05)),
            fact_kind=FactKind.OBSERVED,
            text_sanitized=text,
            confidence_class=ConfidenceClass.LIKELY,
            extractor="tesseract 5.3.0",
            data={"type": "ocr_text", **({"reference": True} if reference else {})},
        )
        for i, text in enumerate(lines)
    ]


def _case(make_case: Callable[..., CaseSpec]) -> CaseSpec:
    return make_case(
        "Order page shows more shipped than ordered", expected="shipped <= ordered", description=DESCRIPTION
    )


@pytest.mark.req("FP-09", "FR-09")
async def test_screenshot_turns_the_api_plan_into_a_ui_api_and_database_plan(
    make_case: Callable[..., CaseSpec], tmp_path: Path
) -> None:
    result, plan = await analyze_case(
        case=_case(make_case),
        observations=_ocr(SCREENSHOT_LINES),
        app_spec=_app(),
        openapi=ORDER_OPENAPI,
        source_dir=_source(tmp_path),
    )
    assert result.verdict_hint == "PLAN_READY", result.missing_inputs
    assert plan is not None
    oracle = plan.oracle
    # API: the trigger and the observation the deterministic planner derives from the report
    assert {r.operation_id for r in oracle.requests.values()} == {"ship_order", "get_order"}
    # UI: the page that renders the record, opened in a browser after the trigger
    (ui,) = [a for a in oracle.observe if isinstance(a, UiAction)]
    assert ui.service == "api" and ui.browser == "chromium"
    assert ui.steps[0].action == "goto" and ui.steps[0].url == "/ui/orders/1042"
    targets = [s.target.testid for s in ui.steps if s.action == "expect_visible" and s.target]
    assert targets == ["shipped-qty", "ordered-qty"]
    assert any(s.action == "screenshot" for s in ui.steps)
    ui_checks = [c for c in oracle.expected if isinstance(c, CompareCheck) and c.left.source == "ui"]
    (ui_check,) = ui_checks
    assert ui_check.left.ref == "shipped-qty" and ui_check.operator == "le"
    assert ui_check.right.source == "response" and ui_check.right.path == "$.ordered"
    assert ui_check.id in oracle.reference_failure.failed_check_ids
    assert "inv-shipped-le-ordered" in oracle.reference_failure.failed_check_ids
    # DB: the record the screenshot shows must exist in the database the run seeds
    (db_pre,) = [c for c in oracle.preconditions if isinstance(c, SqlValueCheck)]
    sql = oracle.sql_observations[db_pre.observation]
    assert sql.service == "db" and sql.params == {"record_id": 1042}
    assert '"public"."orders"' in sql.sql and '"id" = %(record_id)s' in sql.sql
    assert db_pre.path == "$[0].rows" and db_pre.operator == "eq" and db_pre.value == 1
    compile_executable_plan(oracle)
    compile_oracle(oracle)  # the oracle compiler the run evaluates with also accepts the SQL observation
    # the screenshot lines are cited as evidence of the hypothesis that names the page
    cited = {ref for h in result.hypotheses for ref in h.evidence_refs}
    assert {"ocr-1", "ocr-2"} <= cited
    assert any(ref.path == "app/ui.py" for ref in result.code_refs)


@pytest.mark.req("FP-09", "FR-09")
@pytest.mark.parametrize(
    ("lines", "reference", "ui", "ui_service"),
    [
        (("Shipped 12 / Ordered 15",), False, True, "api"),  # the screenshot shows no violation
        (("Order #1042", "Total due 140.00"), False, True, "api"),  # the fields are not legible
        (SCREENSHOT_LINES, True, True, "api"),  # a reference screenshot shows the expected state
        (SCREENSHOT_LINES, False, False, "api"),  # the source renders no page for the record
        (SCREENSHOT_LINES, False, True, None),  # the application declares no UI service
    ],
    ids=["no-violation", "fields-not-legible", "reference-screenshot", "no-ui-route", "no-ui-service"],
)
async def test_an_ungrounded_screenshot_leaves_the_plan_api_only(
    make_case: Callable[..., CaseSpec],
    tmp_path: Path,
    lines: tuple[str, ...],
    reference: bool,
    ui: bool,
    ui_service: str | None,
) -> None:
    result, plan = await analyze_case(
        case=_case(make_case),
        observations=_ocr(lines, reference=reference),
        app_spec=_app(ui_service=ui_service),
        openapi=ORDER_OPENAPI,
        source_dir=_source(tmp_path, ui=ui),
    )
    assert plan is not None, result.missing_inputs
    assert not any(isinstance(a, UiAction) for a in [*plan.oracle.actions, *plan.oracle.observe])
    assert not any(isinstance(c, CompareCheck) and c.left.source == "ui" for c in plan.oracle.expected)
    assert not plan.oracle.sql_observations


@pytest.mark.req("FP-09", "FR-09")
async def test_an_ambiguous_testid_is_not_guessed(make_case: Callable[..., CaseSpec], tmp_path: Path) -> None:
    root = _source(tmp_path)
    extra = """def summary(order: dict) -> str:
    return f'<span data-testid="shipped-total">{order["shipped"]}</span>'
"""
    (root / "app" / "summary.py").write_text(extra, encoding="utf-8", newline="\n")
    result, plan = await analyze_case(
        case=_case(make_case),
        observations=_ocr(SCREENSHOT_LINES),
        app_spec=_app(),
        openapi=ORDER_OPENAPI,
        source_dir=root,
    )
    assert plan is not None
    assert not any(isinstance(a, UiAction) for a in plan.oracle.observe)
    assert any("shipped" in w and "data-testid" in w for w in result.warnings), result.warnings
