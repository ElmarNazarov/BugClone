# SPDX-License-Identifier: Apache-2.0
"""Each demo reproduces its planted defect over plain HTTP/SQL, and its known-good patch fixes it.

Marked ``docker``: skipped cleanly when no Linux Docker engine is reachable. All resources are
prefixed ``bctest-apps-`` and removed afterwards; host ports are ephemeral loopback ports.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parents[4] / "examples"

pytestmark = [pytest.mark.docker, pytest.mark.slow]


def committed_openapi(demo: str) -> dict:
    return json.loads((EXAMPLES / demo / "openapi.json").read_text(encoding="utf-8"))


@pytest.mark.req("FR-48", "T-18")
def test_order_system_overshipment_and_fix(docker_harness, http_client, patched_copy) -> None:
    demo = EXAMPLES / "demo-order-system"
    h = docker_harness
    net = h.network()
    db = h.postgres(net, db="orders", user="orders")
    h.reset_database(db, db="orders", user="orders", demo=demo)
    env = {"DB_HOST": "db", "DB_PORT": "5432", "DB_NAME": "orders", "DB_USER": "orders"}

    image = h.build(demo, "bugged")
    api, port = h.run_app(image, net, suffix="api", env=env, port=8000, alias="api")
    http = http_client(port)
    http.wait()
    status, order = http.call("GET", "/orders/1042")
    assert status == 200 and (order["ordered"], order["shipped"], order["status"]) == (15, 12, "open")
    status, shipped = http.call("POST", "/orders/1042/ship", {"quantity": 6})
    assert status == 201, shipped
    assert (shipped["order"]["shipped"], shipped["order"]["ordered"]) == (18, 15)
    status, page = http.call("GET", "/ui/orders/1042", raw=True)
    assert status == 200 and 'data-testid="shipment-summary">Shipped 18 / Ordered 15<' in page
    assert (
        h.query(db, db="orders", user="orders", sql="SELECT SUM(quantity) FROM shipments WHERE order_id = 1042") == "18"
    )
    assert http.call("GET", "/openapi.json")[1] == committed_openapi("demo-order-system")
    h.remove(api)

    h.reset_database(db, db="orders", user="orders", demo=demo)
    fixed = h.build(patched_copy("demo-order-system", ["patches/fix-overshipment.patch"]), "fixed")
    _, port = h.run_app(fixed, net, suffix="api-fixed", env=env, port=8000, alias="api")
    http = http_client(port)
    http.wait()
    status, body = http.call("POST", "/orders/1042/ship", {"quantity": 6})
    assert status == 409 and body["error"]["code"] == "QUANTITY_EXCEEDS_REMAINING"
    status, ok = http.call("POST", "/orders/1042/ship", {"quantity": 3})
    assert status == 201 and (ok["order"]["shipped"], ok["order"]["status"]) == (15, "fulfilled")
    status, page = http.call("GET", "/ui/orders/1042", raw=True)
    assert "Shipped 15 / Ordered 15" in page


@pytest.mark.req("FR-48", "T-18")
def test_demo_api_total_overflow_and_fix(docker_harness, http_client, patched_copy) -> None:
    demo = EXAMPLES / "demo-api"
    h = docker_harness
    net = h.network()
    db = h.postgres(net, db="invoices", user="invoices")
    h.reset_database(db, db="invoices", user="invoices", demo=demo)
    env = {"PORT": "3000", "DB_HOST": "db", "DB_PORT": "5432", "DB_NAME": "invoices", "DB_USER": "invoices"}
    expected = int(
        h.query(
            db,
            db="invoices",
            user="invoices",
            sql="SELECT SUM(quantity * unit_price_cents - COALESCE(discount_cents, 0)) FROM invoice_lines"
            " WHERE invoice_id = 2077",
        )
    )

    image = h.build(demo, "bugged")
    api, port = h.run_app(image, net, suffix="api", env=env, port=3000, alias="api")
    http = http_client(port)
    http.wait()
    status, body = http.call("GET", "/invoices/2077/total")
    assert status == 500 and body == {
        "error": {"code": "TOTAL_OVERFLOW", "message": "invoice total is outside the supported range"}
    }
    status, other = http.call("GET", "/invoices/2078/total")
    assert status == 200 and other["total_cents"] >= 0
    assert http.call("GET", "/openapi.json")[1] == committed_openapi("demo-api")
    h.remove(api)

    fixed = h.build(patched_copy("demo-api", ["patches/fix-null-discount.patch"]), "fixed")
    _, port = h.run_app(fixed, net, suffix="api-fixed", env=env, port=3000, alias="api")
    http = http_client(port)
    http.wait()
    status, total = http.call("GET", "/invoices/2077/total")
    assert status == 200 and total["total_cents"] == expected


@pytest.mark.req("FR-48", "T-18")
def test_data_only_double_count_and_fix(docker_harness, patched_copy) -> None:
    demo = EXAMPLES / "demo-data-only"
    h = docker_harness
    net = h.network()
    db = h.postgres(net, db="sales", user="sales")
    h.reset_database(db, db="sales", user="sales", demo=demo)
    env = {"DB_HOST": "db", "DB_PORT": "5432", "DB_NAME": "sales", "DB_USER": "sales"}

    def oracle(container: str) -> tuple[int, dict, int]:
        check = h.docker("exec", container, "python", "-m", "revenue_report", "check", "--json", timeout=120)
        tests = h.docker("exec", container, "python", "-m", "pytest", "-q", "tests/test_revenue_report.py", timeout=180)
        return check.returncode, json.loads(check.stdout), tests.returncode

    image = h.build(demo, "bugged")
    report, _ = h.run_app(image, net, suffix="report", env=env, port=None, alias="report")
    assert h.docker("exec", report, "python", "-m", "revenue_report", "ping").returncode == 0
    code, result, pytest_code = oracle(report)
    assert (code, result["code"], result["mismatch_count"], pytest_code) == (1, "REVENUE_MISMATCH", 1, 1)
    h.remove(report)

    fixed = h.build(patched_copy("demo-data-only", ["patches/fix-split-payment-double-count.patch"]), "fixed")
    report, _ = h.run_app(fixed, net, suffix="report-fixed", env=env, port=None, alias="report")
    code, result, pytest_code = oracle(report)
    assert (code, result["code"], result["mismatch_count"], pytest_code) == (0, "OK", 0, 0)


@pytest.mark.req("FR-48", "T-18", "BD-04", "DT-03", "DT-09")
def test_warehouse_defects_and_fixes(docker_harness, http_client, patched_copy) -> None:
    demo = EXAMPLES / "warehouse-crm"
    h = docker_harness
    net = h.network()
    db = h.postgres(net, db="crm", user="crm")
    env = {"DB_HOST": "db", "DB_PORT": "5432", "DB_NAME": "crm", "DB_USER": "crm", "APP_TEST_MODE": "1"}

    def start(image: str, suffix: str):
        h.reset_database(db, db="crm", user="crm", demo=demo)
        api, port = h.run_app(image, net, suffix=suffix, env=env, port=8000, alias="api")
        http = http_client(port)
        http.wait()
        issued = h.docker("exec", api, "python", "-m", "app.issue_tokens", "operator-01", "buyer-01")
        assert issued.returncode == 0, "token issuance failed"
        tokens = json.loads(issued.stdout)
        assert sorted(tokens) == ["buyer-01", "operator-01"]
        return api, http, tokens

    def resend_event(http, token: str) -> list[tuple[int, dict]]:
        event = {"event_id": "evt-30202", "shipment_id": 30202}
        return [http.call("POST", "/events/shipment-confirmed", event, token=token) for _ in range(2)]

    image = h.build(demo, "bugged")
    api, http, tokens = start(image, "api")
    operator, buyer = tokens["operator-01"], tokens["buyer-01"]
    assert http.call("GET", "/orders/3015")[0] == 401
    denied = http.call("POST", "/orders/3015/allocations", {"warehouse_id": 1, "quantity": 1}, token=buyer)
    assert denied == (
        403,
        {"error": {"code": "FORBIDDEN", "message": "the account's role does not allow this operation"}},
    )
    status, order = http.call("POST", "/allocations/30152/confirm", token=operator)
    assert status == 200 and (order["allocated_quantity"], order["order_quantity"]) == (18, 15)
    results = resend_event(http, operator)
    assert [r[0] for r in results] == [200, 200] and all(r[1]["processed"] for r in results)
    order = http.call("GET", "/orders/3020", token=operator)[1]
    assert (order["shipped_quantity"], order["order_quantity"]) == (28, 20)
    assert (
        h.query(db, db="crm", user="crm", sql="SELECT COUNT(*) FROM shipment_events WHERE event_id = 'evt-30202'")
        == "2"
    )
    assert h.query(db, db="crm", user="crm", sql="SELECT COUNT(*) FROM api_tokens") == "2"
    assert http.call("GET", "/openapi.json")[1] == committed_openapi("warehouse-crm")
    h.remove(api)

    patched = patched_copy(
        "warehouse-crm", ["patches/fix-allocation-overcommit.patch", "patches/fix-idempotent-shipment-event.patch"]
    )
    fixed = h.build(patched, "fixed")
    _, http, tokens = start(fixed, "api-fixed")
    operator = tokens["operator-01"]
    status, body = http.call("POST", "/allocations/30152/confirm", token=operator)
    assert status == 409 and body["error"]["code"] == "ALLOCATION_EXCEEDS_ORDER"
    assert http.call("GET", "/orders/3015", token=operator)[1]["allocated_quantity"] == 10
    first, second = resend_event(http, operator)
    assert (first[0], first[1]["processed"], second[0], second[1]["duplicate"]) == (200, True, 200, True)
    order = http.call("GET", "/orders/3020", token=operator)[1]
    assert (order["shipped_quantity"], order["status"]) == (20, "fulfilled")
