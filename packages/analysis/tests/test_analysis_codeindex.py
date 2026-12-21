# SPDX-License-Identifier: Apache-2.0
"""CodeIndex: symbols, routes for FastAPI/Flask/Django/Express/NestJS, search and verification (FR-20, FP-16)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from bugclone_analysis import CodeIndex, normalize_route
from bugclone_domain.models.evidence import CodeReference

COMMIT = "abcdef0123456789abcdef0123456789abcdef01"

FILES = {
    "app/main.py": (
        "from fastapi import APIRouter, FastAPI\n"
        "\n"
        "app = FastAPI()\n"
        'router = APIRouter(prefix="/orders")\n'
        "\n"
        "\n"
        '@router.post("/{id}/ship")\n'
        "async def ship_order(id: int) -> dict:\n"
        "    return {}\n"
        "\n"
        "\n"
        '@app.get("/health")\n'
        "def health() -> dict:\n"
        '    return {"ok": True}\n'
        "\n"
        "\n"
        "class Service:\n"
        "    def allocate(self, qty: int) -> None:\n"
        "        self.allocated = qty\n"
    ),
    "legacy/flask_app.py": (
        "from flask import Flask\n"
        "app = Flask(__name__)\n"
        "\n"
        '@app.route("/legacy/<int:item_id>", methods=["GET", "DELETE"])\n'
        "def legacy(item_id):\n"
        "    return ''\n"
    ),
    "shop/urls.py": (
        "from django.urls import path, re_path\n"
        "from . import views\n"
        "\n"
        "urlpatterns = [\n"
        '    path("orders/<int:pk>/", views.order_detail),\n'
        '    re_path(r"^reports/(?P<year>[0-9]{4})/$", views.report),\n'
        "]\n"
    ),
    "src/app.js": (
        'const express = require("express");\n'
        "const app = express();\n"
        "\n"
        "function lineTotal(line) {\n"
        "  return line.quantity * line.unit_price;\n"
        "}\n"
        "\n"
        'app.get("/invoices/:id/total", async (req, res) => {\n'
        '  res.status(500).json({ error: { code: "TOTAL_OVERFLOW" } });\n'
        "});\n"
        "\n"
        "const router = express.Router();\n"
        "router.post('/lines', (req, res) => res.sendStatus(201));\n"
        'axios.get("/not-a-route");\n'
    ),
    "src/orders.controller.ts": (
        "import { Controller, Get, Param, Post } from '@nestjs/common';\n"
        "\n"
        "@Controller('orders')\n"
        "export class OrdersController {\n"
        "  @Get(':id')\n"
        "  async findOne(@Param('id') id: string): Promise<Order> {\n"
        "    return this.service.find(id);\n"
        "  }\n"
        "\n"
        "  @Post(':id/allocations')\n"
        "  async allocate(@Param('id') id: string) {\n"
        "    return this.service.allocate(id);\n"
        "  }\n"
        "}\n"
    ),
    ".env": "DATABASE_PASSWORD=hunter2-not-real\n",
    "keys/server.pem": "-----BEGIN PRIVATE KEY-----\n",
    "node_modules/pkg/index.js": 'app.get("/vendored", () => 1);\n',
    "assets/logo.png": "not really a png\n",
}


@pytest.fixture
def source(tmp_path: Path) -> Path:
    root = tmp_path / "snapshot"
    for rel, text in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    return root


@pytest.fixture
def index(source: Path) -> CodeIndex:
    return CodeIndex.build(source, COMMIT)


def _routes(index: CodeIndex) -> set[tuple[str, str, str]]:
    return {(r.method, r.normalized, r.framework) for r in index.routes}


@pytest.mark.req("FR-20", "FP-16")
def test_routes_for_all_supported_frameworks(index):
    routes = _routes(index)
    assert ("POST", "/orders/{}/ship", "fastapi") in routes
    assert ("GET", "/health", "fastapi") in routes
    assert {("GET", "/legacy/{}", "flask"), ("DELETE", "/legacy/{}", "flask")} <= routes
    assert ("ANY", "/orders/{}", "django") in routes
    assert ("ANY", "/reports/{}", "django") in routes
    assert ("GET", "/invoices/{}/total", "express") in routes
    assert ("POST", "/lines", "express") in routes
    assert ("GET", "/orders/{}", "nestjs") in routes
    assert ("POST", "/orders/{}/allocations", "nestjs") in routes
    assert not any(path in ("/not-a-route", "/vendored") for _, path, _ in routes)


@pytest.mark.req("FR-20", "FP-16")
def test_secret_and_vendored_files_are_never_indexed(index):
    assert ".env" not in index.files and "keys/server.pem" not in index.files
    assert not any(p.startswith("node_modules/") for p in index.files)
    assert "assets/logo.png" not in index.files
    assert {".env", "keys/server.pem"} <= set(index.skipped)
    assert index.search("hunter2") == []


@pytest.mark.req("FR-20", "FP-16")
def test_symbols_and_search(index):
    qualnames = {(s.qualname, s.kind, s.path) for s in index.symbols}
    assert ("ship_order", "function", "app/main.py") in qualnames
    assert ("Service.allocate", "method", "app/main.py") in qualnames
    assert ("OrdersController.allocate", "method", "src/orders.controller.ts") in qualnames
    assert ("lineTotal", "function", "src/app.js") in qualnames
    first = index.search("ship_order")[0]
    assert (first.path, first.line, first.verified, first.commit) == ("app/main.py", 8, True, COMMIT)
    by_route = index.search("POST /orders/{id}/allocations")[0]
    assert by_route.path == "src/orders.controller.ts" and by_route.symbol == "OrdersController.allocate"
    marker = index.search("TOTAL_OVERFLOW")
    assert [(r.path, r.line) for r in marker] == [("src/app.js", 9)]


@pytest.mark.req("FR-20", "FT-13")
def test_verify_code_references(index):
    good = index.verify(CodeReference(path="app/main.py", line=8, excerpt="async def ship_order(id: int)"))
    assert good.verified and good.symbol == "ship_order" and good.commit == COMMIT
    hashed = index.line_hash("app/main.py", 8)
    assert index.verify(CodeReference(path="app/main.py", line=8, excerpt=hashed)).verified
    assert index.verify(CodeReference(path="./app/main.py", line=8, commit=COMMIT[:12])).verified
    rejected = [
        CodeReference(path="app/main.py", line=8, excerpt="def something_else"),
        CodeReference(path="app/main.py", line=999),
        CodeReference(path="app/missing.py", line=1),
        CodeReference(path="../snapshot/app/main.py", line=8),
        CodeReference(path="C:/Windows/win.ini", line=1),
        CodeReference(path=".env", line=1),
        CodeReference(path="app/main.py", line=8, commit="1111111"),
        CodeReference(path="app/main.py", line=8, excerpt="sha256:" + "0" * 64),
    ]
    for ref in rejected:
        assert not index.verify(ref).verified, ref


@pytest.mark.req("FR-20")
def test_stack_frames_and_route_normalization(index):
    py = index.resolve_stack_frame('File "/srv/app/app/main.py", line 9, in ship_order')
    assert py is not None and (py.path, py.line, py.symbol) == ("app/main.py", 9, "ship_order")
    js = index.resolve_stack_frame("at lineTotal (/usr/src/app/src/app.js:5:15)")
    assert js is not None and (js.path, js.line) == ("src/app.js", 5)
    assert index.resolve_stack_frame("no frame here") is None
    assert normalize_route("/orders/{id}") == normalize_route("orders/:id/") == normalize_route("/orders/<int:pk>")


@pytest.mark.req("FR-20", "FP-16")
def test_incremental_refresh(index, source):
    controller = source / "src" / "orders.controller.ts"
    text = controller.read_text(encoding="utf-8").replace(
        "\n}\n", "\n  @Post(':id/cancel')\n  async cancel(@Param('id') id: string) {\n    return id;\n  }\n}\n"
    )
    controller.write_text(text, encoding="utf-8", newline="\n")
    stat = controller.stat()
    os.utime(controller, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    (source / "app" / "extra.py").write_text("def extra():\n    return 1\n", encoding="utf-8", newline="\n")
    (source / "legacy" / "flask_app.py").unlink()
    changed = index.refresh()
    assert changed == ["app/extra.py", "legacy/flask_app.py", "src/orders.controller.ts"]
    assert ("POST", "/orders/{}/cancel", "nestjs") in _routes(index)
    assert not any(r.framework == "flask" for r in index.routes)
    assert any(s.name == "extra" for s in index.symbols)
    assert index.refresh() == []


@pytest.mark.req("FR-20")
def test_limits_and_missing_root(tmp_path, source):
    small = CodeIndex.build(source, None, max_files=2)
    assert small.truncated and len(small.files) == 2
    with pytest.raises(FileNotFoundError):
        CodeIndex.build(tmp_path / "nope", None)
