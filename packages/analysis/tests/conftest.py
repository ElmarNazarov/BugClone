# SPDX-License-Identifier: Apache-2.0
"""Fixtures for the four demo applications of guide §8 (minimal OpenAPI, schema and source files)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from bugclone_analysis import MOCK_RULES
from bugclone_domain.enums import CaseCategory, SourceKind
from bugclone_domain.models.app import AppSourceLock, AppSpec, ServiceRole, ServiceSpec
from bugclone_domain.models.case import CaseSpec, PredicateText, SourceRef
from bugclone_domain.models.llm import BudgetLease
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_llm import MockProvider, StructuredCaller

COMMIT = "0123456789abcdef0123456789abcdef01234567"


def _json(ref: str) -> dict[str, Any]:
    return {"content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{ref}"}}}}


def _param(name: str) -> dict[str, Any]:
    return {"name": name, "in": "path", "required": True, "schema": {"type": "integer"}}


ORDER_OPENAPI: dict[str, Any] = {
    "openapi": "3.1.0",
    "info": {"title": "demo-order-system", "version": "1.0.0"},
    "paths": {
        "/orders": {
            "post": {
                "operationId": "create_order",
                "summary": "Create an order",
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/OrderCreate"},
                            "example": {"sku": "SKU-1", "ordered": 15},
                        }
                    },
                },
                "responses": {"201": {"description": "created", **_json("Order")}},
            }
        },
        "/orders/{id}": {
            "get": {
                "operationId": "get_order",
                "summary": "Read an order",
                "parameters": [_param("id")],
                "responses": {"200": {"description": "ok", **_json("Order")}, "404": {"description": "missing"}},
            }
        },
        "/orders/{id}/ship": {
            "post": {
                "operationId": "ship_order",
                "summary": "Ship part of an order",
                "parameters": [_param("id")],
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ShipRequest"},
                            "example": {"quantity": 10},
                        }
                    },
                },
                "responses": {
                    "200": {"description": "shipped", **_json("Order")},
                    "409": {"description": "over shipment"},
                    "422": {"description": "invalid"},
                },
            }
        },
    },
    "components": {
        "schemas": {
            "Order": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "sku": {"type": "string"},
                    "ordered": {"type": "integer"},
                    "shipped": {"type": "integer"},
                    "status": {"type": "string"},
                    "created_at": {"type": "string", "format": "date-time"},
                },
            },
            "OrderCreate": {
                "type": "object",
                "required": ["sku", "ordered"],
                "properties": {"sku": {"type": "string"}, "ordered": {"type": "integer"}},
            },
            "ShipRequest": {
                "type": "object",
                "required": ["quantity"],
                "properties": {"quantity": {"type": "integer", "minimum": 1}},
            },
        }
    },
}

ORDER_MAIN_PY = """from fastapi import APIRouter, FastAPI, HTTPException

app = FastAPI()
router = APIRouter(prefix="/orders")
ORDERS: dict = {}


@router.get("/{id}")
def get_order(id: int) -> dict:
    return ORDERS[id].as_dict()


@router.post("/{id}/ship")
def ship_order(id: int, body: dict) -> dict:
    order = ORDERS[id]
    qty = body["quantity"]
    if qty > order.ordered:
        raise HTTPException(status_code=409, detail="over shipment")
    order.shipped += qty
    return order.as_dict()


app.include_router(router)
"""

API_OPENAPI: dict[str, Any] = {
    "openapi": "3.0.3",
    "info": {"title": "demo-api", "version": "1.0.0"},
    "paths": {
        "/invoices/{id}": {
            "get": {
                "operationId": "get_invoice",
                "parameters": [_param("id")],
                "responses": {"200": {"description": "ok", **_json("Invoice")}, "404": {"description": "missing"}},
            }
        },
        "/invoices/{id}/total": {
            "get": {
                "operationId": "get_invoice_total",
                "summary": "Invoice total",
                "parameters": [_param("id")],
                "responses": {
                    "200": {"description": "ok", **_json("InvoiceTotal")},
                    "404": {"description": "missing"},
                    "500": {"description": "error", **_json("Error")},
                },
            }
        },
    },
    "components": {
        "schemas": {
            "Invoice": {
                "type": "object",
                "properties": {"id": {"type": "integer"}, "customer": {"type": "string"}},
            },
            "InvoiceTotal": {
                "type": "object",
                "properties": {"invoice_id": {"type": "integer"}, "total": {"type": "number"}},
            },
            "Error": {
                "type": "object",
                "properties": {"error": {"type": "object", "properties": {"code": {"type": "string"}}}},
            },
        }
    },
}

API_APP_JS = """const express = require("express");
const { query } = require("./db");

const app = express();

function lineTotal(line) {
  const discount = Number.parseFloat(line.discount);
  return line.quantity * line.unit_price - discount;
}

app.get("/invoices/:id/total", async (req, res) => {
  const lines = await query("SELECT * FROM invoice_lines WHERE invoice_id = $1", [req.params.id]);
  const total = lines.reduce((sum, line) => sum + lineTotal(line), 0);
  if (!Number.isFinite(total)) {
    return res.status(500).json({ error: { code: "TOTAL_OVERFLOW" } });
  }
  return res.json({ invoice_id: Number(req.params.id), total });
});

module.exports = app;
"""

DATA_SCHEMA_SQL = """-- demo-data-only schema
CREATE TABLE customers (
    id serial PRIMARY KEY,
    name text NOT NULL
);
CREATE TABLE orders (
    id serial PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES customers(id),
    amount numeric(12, 2) NOT NULL,
    created_at timestamptz DEFAULT now()
);
CREATE TABLE payments (
    id serial PRIMARY KEY,
    order_id integer NOT NULL,
    paid numeric(12, 2) NOT NULL
);
ALTER TABLE payments ADD CONSTRAINT payments_order_fk FOREIGN KEY (order_id) REFERENCES orders (id);
/* the report double-counts orders with more than one payment */
CREATE VIEW customer_revenue AS
SELECT c.id AS customer_id, sum(o.amount) AS revenue
FROM customers c
JOIN orders o ON o.customer_id = c.id
JOIN payments p ON p.order_id = o.id
GROUP BY c.id;
"""

DATA_APP_YAML = """adapter: data-only
schema: db/schema.sql
synthetic_accounts: []
oracle_commands:
  - command_id: report-tests
    argv: ["pytest", "-q", "tests/test_report.py"]
    service: tests
    timeout_ms: 120000
    description: revenue report regression tests
"""

WAREHOUSE_OPENAPI: dict[str, Any] = {
    "openapi": "3.1.0",
    "info": {"title": "warehouse-crm", "version": "1.0.0"},
    "security": [{"bearer": []}],
    "paths": {
        "/health": {"get": {"operationId": "health", "security": [], "responses": {"200": {"description": "ok"}}}},
        "/orders": {
            "post": {
                "operationId": "create_order",
                "x-bugclone-roles": ["buyer"],
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/OrderCreate"},
                            "example": {"sku": "SKU-9", "order_quantity": 10},
                        }
                    },
                },
                "responses": {"201": {"description": "created", **_json("Order")}},
            }
        },
        "/orders/{order_id}": {
            "get": {
                "operationId": "get_order",
                "x-bugclone-roles": ["buyer", "warehouse_operator", "test_admin"],
                "parameters": [_param("order_id")],
                "responses": {"200": {"description": "ok", **_json("Order")}, "404": {"description": "missing"}},
            }
        },
        "/orders/{order_id}/allocations": {
            "post": {
                "operationId": "create_allocation",
                "summary": "Allocate stock to an order",
                "x-bugclone-roles": ["warehouse_operator"],
                "parameters": [_param("order_id")],
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/AllocationRequest"},
                            "example": {"quantity": 6},
                        }
                    },
                },
                "responses": {
                    "201": {"description": "allocated", **_json("Order")},
                    "409": {"description": "over allocation"},
                    "422": {"description": "invalid"},
                },
            }
        },
        "/orders/{order_id}/confirm_shipment": {
            "post": {
                "operationId": "confirm_shipment",
                "summary": "Confirm the shipment of allocated stock",
                "x-bugclone-roles": ["warehouse_operator"],
                "parameters": [_param("order_id")],
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ShipmentConfirm"}}},
                },
                "responses": {"200": {"description": "confirmed", **_json("Order")}, "409": {"description": "dup"}},
            }
        },
    },
    "components": {
        "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
        "schemas": {
            "Order": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "sku": {"type": "string"},
                    "order_quantity": {"type": "integer"},
                    "allocated_quantity": {"type": "integer"},
                    "shipped_quantity": {"type": "integer"},
                    "status": {"type": "string"},
                    "updated_at": {"type": "string", "format": "date-time"},
                },
            },
            "OrderCreate": {
                "type": "object",
                "required": ["sku", "order_quantity"],
                "properties": {"sku": {"type": "string"}, "order_quantity": {"type": "integer"}},
            },
            "AllocationRequest": {
                "type": "object",
                "required": ["quantity"],
                "properties": {"quantity": {"type": "integer"}},
            },
            "ShipmentConfirm": {
                "type": "object",
                "required": ["shipment_id"],
                "properties": {"shipment_id": {"type": "string"}},
            },
        },
    },
}


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    return root


def _app_spec(adapter: str, services: list[tuple[str, ServiceRole]], **kw: Any) -> AppSpec:
    return AppSpec(
        source=AppSourceLock(commit=COMMIT),
        adapter=adapter,
        services=[ServiceSpec(name=n, role=r) for n, r in services],
        **kw,
    )


@pytest.fixture
def make_case() -> Callable[..., CaseSpec]:
    def _make(title: str, *, expected: str | None, observed: str | None = None, **kw: Any) -> CaseSpec:
        return CaseSpec(
            case_id=kw.pop("case_id", "case-demo"),
            project_id=kw.pop("project_id", "proj-demo"),
            title=title,
            expected=PredicateText(text=expected) if expected else None,
            observed=PredicateText(kind="text", text=observed) if observed else None,
            source=SourceRef(kind=SourceKind.GIT_REVISION, commit=COMMIT),
            category=kw.pop("category", CaseCategory.UI_API_DATA),
            **kw,
        )

    return _make


@pytest.fixture
def order_app() -> AppSpec:
    return _app_spec(
        "fastapi-postgres",
        [("db", ServiceRole.TARGET_DATABASE), ("api", ServiceRole.BACKEND)],
        api_service="api",
        database_service="db",
        openapi_path="openapi.json",
    )


@pytest.fixture
def order_source(tmp_path: Path) -> Path:
    return _write(tmp_path / "demo-order-system", {"app/main.py": ORDER_MAIN_PY, "README.md": "demo\n"})


@pytest.fixture
def api_app() -> AppSpec:
    return _app_spec(
        "express-postgres", [("db", ServiceRole.TARGET_DATABASE), ("api", ServiceRole.BACKEND)], api_service="api"
    )


@pytest.fixture
def api_source(tmp_path: Path) -> Path:
    return _write(tmp_path / "demo-api", {"src/app.js": API_APP_JS})


@pytest.fixture
def data_app() -> AppSpec:
    return _app_spec(
        "data-only",
        [("db", ServiceRole.TARGET_DATABASE), ("tests", ServiceRole.WORKER)],
        database_service="db",
    )


@pytest.fixture
def data_source(tmp_path: Path) -> Path:
    return _write(
        tmp_path / "demo-data-only",
        {
            "bugclone.app.yaml": DATA_APP_YAML,
            "db/schema.sql": DATA_SCHEMA_SQL,
            "tests/test_report.py": "def test_revenue_counts_each_order_once():\n    assert True\n",
        },
    )


@pytest.fixture
def warehouse_app() -> AppSpec:
    return _app_spec(
        "fastapi-postgres",
        [("db", ServiceRole.TARGET_DATABASE), ("api", ServiceRole.BACKEND)],
        api_service="api",
        database_service="db",
        synthetic_accounts=["buyer", "warehouse_operator", "test_admin"],
    )


@pytest.fixture
def lease() -> Callable[..., BudgetLease]:
    def _make(calls: int = 10, tokens: int = 200_000) -> BudgetLease:
        return BudgetLease(lease_id="lease-analysis", calls_remaining=calls, tokens_remaining=tokens)

    return _make


@pytest.fixture
def mock_caller() -> Callable[..., StructuredCaller]:
    def _make(*rules: Any, provider: Any = None) -> StructuredCaller:
        return StructuredCaller(
            provider or MockProvider(rules=list(rules) or list(MOCK_RULES)),
            policy=ProjectPolicy(),
            case_allows_external=False,
            approved_external=False,
        )

    return _make


@pytest.fixture
def demo_openapi() -> dict[str, dict[str, Any]]:
    return {"order": ORDER_OPENAPI, "api": API_OPENAPI, "warehouse": WAREHOUSE_OPENAPI}
