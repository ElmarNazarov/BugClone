# SPDX-License-Identifier: Apache-2.0
"""Docker-backed checks: guarded SQL on real PostgreSQL and the generated capsule tests end to end.

Containers and networks are named ``bctest-oracle-*`` and always removed. Images are pinned. The
capsule runner installs pinned ``psycopg``/``httpx``/``pytest`` (and ``@playwright/test``) from the
package registries, so these tests also need outbound network access from Docker.
"""

from __future__ import annotations

import copy
import json
import secrets
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.models.oracle import OracleSpec
from bugclone_oracle import render_playwright, render_pytest, to_numeric_params, validate_select

from .conftest import ORDER_SPEC

pytestmark = [pytest.mark.docker, pytest.mark.slow]

POSTGRES_IMAGE = "postgres:16.16-alpine"
PYTHON_IMAGE = "python:3.12-slim-bookworm"
PLAYWRIGHT_IMAGE = "mcr.microsoft.com/playwright:v1.66.1-noble"
PLAYWRIGHT_VERSION = "1.66.1"
CAPSULE_REQUIREMENTS = ["psycopg[binary]==3.2.10", "httpx==0.28.1", "pytest==8.4.2"]


def _docker_available() -> bool:
    docker = shutil.which("docker")
    if docker is None:
        return False
    try:
        return subprocess.run([docker, "info"], capture_output=True, timeout=30, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


requires_docker = pytest.mark.skipif(not _docker_available(), reason="Docker engine is not available")


def _docker(
    *args: str, timeout: int = 120, check: bool = True, input_text: str | None = None
) -> subprocess.CompletedProcess[str]:
    docker = shutil.which("docker")
    assert docker is not None
    result = subprocess.run(
        [docker, *args], capture_output=True, text=True, timeout=timeout, check=False, input=input_text
    )
    if check and result.returncode != 0:
        raise AssertionError(f"docker {args[0]} failed ({result.returncode}): {result.stderr[-2000:]}")
    return result


class _Resources:
    def __init__(self) -> None:
        self.suffix = secrets.token_hex(4)
        self.containers: list[str] = []
        self.networks: list[str] = []

    def name(self, role: str) -> str:
        return f"bctest-oracle-{role}-{self.suffix}"

    def network(self) -> str:
        name = self.name("net")
        _docker("network", "create", name)
        self.networks.append(name)
        return name

    def cleanup(self) -> None:
        for name in self.containers:
            _docker("rm", "-f", "-v", name, check=False, timeout=60)
        for name in self.networks:
            _docker("network", "rm", name, check=False, timeout=60)


@pytest.fixture
def resources() -> Iterator[_Resources]:
    res = _Resources()
    try:
        yield res
    finally:
        res.cleanup()


def _run_container(
    res: _Resources, role: str, image: str, *, network: str | None, env: dict[str, str], cmd: list[str]
) -> str:
    name = res.name(role)
    argv = ["run", "-d", "--name", name, "--label", "org.bugclone.test=oracle"]
    if network is not None:
        argv += ["--network", network]
    for key, value in env.items():
        argv += ["-e", f"{key}={value}"]
    res.containers.append(name)
    _docker(*argv, image, *cmd, timeout=180)
    return name


def _start_postgres(res: _Resources, network: str | None) -> str:
    name = _run_container(
        res, "pg", POSTGRES_IMAGE, network=network, env={"POSTGRES_HOST_AUTH_METHOD": "trust"}, cmd=[]
    )
    # Probe over TCP: the image's init phase runs a temporary socket-only server and then restarts it,
    # so a socket probe can succeed just before the socket disappears. Only the final server listens
    # on 127.0.0.1.
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        probe = _docker(
            "exec", name, "psql", "-h", "127.0.0.1", "-U", "postgres", "-tAc", "SELECT 1", check=False, timeout=30
        )
        if probe.returncode == 0 and probe.stdout.strip() == "1":
            return name
        time.sleep(1)
    raise AssertionError("PostgreSQL did not become ready")


def _psql(container: str, sql: str) -> str:
    result = _docker(
        "exec", "-i", container, "psql", "-U", "postgres", "-v", "ON_ERROR_STOP=1", "-tAq", "-f", "-", input_text=sql
    )
    return result.stdout.strip()


SCHEMA = """
CREATE TABLE orders (id serial PRIMARY KEY, sku text NOT NULL, total numeric(10,2) NOT NULL, meta jsonb, tags text[]);
INSERT INTO orders (sku, total, meta, tags) VALUES
  ('SKU-1', 80.00, '{"k": "v"}', ARRAY['a', 'b']),
  ('SKU-2', -80.00, '{"k": "w"}', ARRAY['c']);
"""


@requires_docker
@pytest.mark.req("FR-21", "TH-16")
def test_guarded_sql_executes_read_only_on_postgres(resources: _Resources) -> None:
    pg = _start_postgres(resources, None)
    _psql(pg, SCHEMA)
    cases: list[tuple[str, dict[str, Any], str]] = [
        ("SELECT count(*) AS n FROM orders WHERE total < %(zero)s", {"zero": 0}, "1"),
        ("/* c */ SELECT sku FROM orders WHERE meta->>'k' = %(k)s -- t", {"k": "w"}, "SKU-2"),
        ("SELECT tags[1] FROM orders WHERE sku LIKE 'SKU-%%' AND id = %(id)s", {"id": 1}, "a"),
        ("WITH neg AS (SELECT * FROM orders WHERE total < 0) SELECT count(*) FROM neg", {}, "1"),
        ("SELECT $$it's; DELETE$$ AS s", {}, "it's; DELETE"),
        ('SELECT "sku" FROM orders ORDER BY id FOR READ ONLY', {}, "SKU-1\nSKU-2"),
    ]
    for sql, params, expected in cases:
        numeric, args = to_numeric_params(sql, params)
        assert validate_select(numeric) == numeric
        if args:
            literals = ", ".join(f"'{a}'" if isinstance(a, str) else str(a) for a in args)
            script = f"BEGIN READ ONLY;\nPREPARE q AS {numeric};\nEXECUTE q({literals});\nROLLBACK;\n"
        else:
            script = f"BEGIN READ ONLY;\n{numeric};\nROLLBACK;\n"
        assert _psql(pg, script) == expected, sql
    assert _psql(pg, "SELECT count(*) FROM orders") == "2"


def _capsule_spec() -> OracleSpec:
    data = copy.deepcopy(ORDER_SPEC)
    data["sql_observations"]["negative_orders"]["sql"] = (
        "SELECT count(*) AS n FROM orders WHERE total < %(zero)s AND sku LIKE 'SKU-%%'"
    )
    return OracleSpec.model_validate(data)


FAKE_API = """
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
TOTAL = int(sys.argv[2])
class H(BaseHTTPRequestHandler):
    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        self._send(200, {"ok": True})
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self._send(201, {"id": 1, "total": TOTAL})
    def log_message(self, *args):
        pass
ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""


def _junit(path: Path) -> dict[str, str]:
    outcomes: dict[str, str] = {}
    for case in ET.parse(path).getroot().iter("testcase"):
        state = "passed"
        for child in case:
            if child.tag in ("failure", "error", "skipped"):
                state = child.tag
        outcomes[case.get("name", "")] = state
    return outcomes


@requires_docker
@pytest.mark.req("FR-36", "FR-21", "T-17")
def test_generated_pytest_with_sql_observations(resources: _Resources, tmp_path: Path) -> None:
    network = resources.network()
    pg = _start_postgres(resources, network)
    _psql(pg, SCHEMA)
    runner = _run_container(resources, "runner", PYTHON_IMAGE, network=network, env={}, cmd=["sleep", "900"])
    install = ["pip", "install", "--no-cache-dir", "--disable-pip-version-check", "-q", *CAPSULE_REQUIREMENTS]
    _docker("exec", runner, *install, timeout=600)
    capsule = tmp_path / "capsule"
    (capsule / "tests").mkdir(parents=True)
    (capsule / "tests" / "test_api.py").write_text(render_pytest(_capsule_spec()), encoding="utf-8", newline="\n")
    (capsule / "fake_api.py").write_text(FAKE_API, encoding="utf-8", newline="\n")
    (capsule / "pytest.ini").write_text("[pytest]\n", encoding="utf-8", newline="\n")
    _docker("cp", str(capsule), f"{runner}:/capsule")
    _docker("exec", "-d", runner, "python", "/capsule/fake_api.py", "8081", "-80")
    _docker("exec", "-d", runner, "python", "/capsule/fake_api.py", "8082", "80")
    time.sleep(2)
    dsn = f"postgresql://postgres@{pg}:5432/postgres"

    def run(port: int, report: str) -> dict[str, str]:
        _docker(
            "exec",
            "-w",
            "/capsule",
            "-e",
            f"BUGCLONE_API_BASE=http://127.0.0.1:{port}",
            "-e",
            f"BUGCLONE_DB_DSN={dsn}",
            runner,
            "python",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            f"--junitxml=/capsule/{report}",
            "tests/test_api.py",
            check=False,
            timeout=300,
        )
        _docker("cp", f"{runner}:/capsule/{report}", str(tmp_path / report))
        return _junit(tmp_path / report)

    assert run(8081, "buggy.xml") == {
        "test_rule_1": "passed",
        "test_rule_2": "failure",
        "test_rule_3": "failure",
        "test_no_unexpected_server_errors": "passed",
    }
    _psql(pg, "DELETE FROM orders WHERE total < 0;")
    assert set(run(8082, "fixed.xml").values()) == {"passed"}


UI_ORACLE: dict[str, Any] = {
    "oracle_id": "cart-total-nan",
    "requests": {"seed_cart": {"method": "POST", "path": "/cart/items", "body": {"sku": "SKU-1"}, "actor": "buyer"}},
    "setup": [{"kind": "http", "request": "seed_cart"}],
    "preconditions": [{"kind": "http_status", "request": "seed_cart", "equals": 201}],
    "actions": [
        {
            "kind": "ui",
            "actor": "buyer",
            "steps": [
                {"action": "goto", "url": "/cart"},
                {"action": "fill", "target": {"testid": "promo"}, "value": "SAVE10"},
                {"action": "click", "target": {"role": "button", "name": "Apply"}},
                {"action": "expect_text", "target": {"testid": "cart-total"}},
            ],
        }
    ],
    "expected": [
        {"kind": "ui_text", "target": {"testid": "cart-total"}, "regex": r"^\$[0-9]+\.[0-9]{2}$"},
        {"kind": "ui_visible", "target": {"role": "alert"}, "visible": False},
    ],
    "reference_failure": {
        "category": "ui_state",
        "predicate": "cart total renders NaN",
        "failed_check_ids": ["rule-1"],
    },
}

FAKE_WEB = """
const http = require("node:http");
const [port, total] = [Number(process.argv[2]), process.argv[3]];
const page = `<!doctype html><html><body>
<input data-testid="promo"><button>Apply</button>
<span data-testid="cart-total"></span>
<script>
document.querySelector("button").addEventListener("click", () => {
  document.querySelector("[data-testid=cart-total]").textContent = ${JSON.stringify(total)};
});
</script></body></html>`;
http.createServer((req, res) => {
  if (req.method === "POST" && req.url === "/cart/items") {
    const ok = req.headers.authorization === "Bearer synthetic-buyer-token";
    res.writeHead(ok ? 201 : 401, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ ok }));
    return;
  }
  res.writeHead(200, { "Content-Type": "text/html" });
  res.end(page);
}).listen(port, "127.0.0.1");
"""


@requires_docker
@pytest.mark.req("FR-23", "FR-36", "T-15")
def test_generated_playwright_spec_in_a_real_browser(resources: _Resources, tmp_path: Path) -> None:
    source = render_playwright(OracleSpec.model_validate(UI_ORACLE))
    assert source is not None
    work = tmp_path / "work"
    work.mkdir()
    (work / "test_ui.spec.ts").write_text(source, encoding="utf-8", newline="\n")
    (work / "fake_web.js").write_text(FAKE_WEB, encoding="utf-8", newline="\n")
    (work / "package.json").write_text(
        json.dumps({"name": "bctest-capsule", "private": True, "version": "0.0.0"}), encoding="utf-8", newline="\n"
    )
    runner = _run_container(resources, "pw", PLAYWRIGHT_IMAGE, network=None, env={}, cmd=["sleep", "900"])
    _docker("cp", str(work), f"{runner}:/work")
    _docker(
        "exec",
        "-w",
        "/work",
        runner,
        "npm",
        "install",
        "--no-audit",
        "--no-fund",
        "--silent",
        f"@playwright/test@{PLAYWRIGHT_VERSION}",
        timeout=600,
    )
    _docker("exec", "-d", "-w", "/work", runner, "node", "fake_web.js", "8091", "$NaN")
    _docker("exec", "-d", "-w", "/work", runner, "node", "fake_web.js", "8092", "$12.00")
    time.sleep(2)

    def run(port: int, report: str) -> dict[str, Any]:
        _docker(
            "exec",
            "-w",
            "/work",
            "-e",
            f"BUGCLONE_WEB_BASE=http://127.0.0.1:{port}",
            "-e",
            f"BUGCLONE_API_BASE=http://127.0.0.1:{port}",
            "-e",
            "BUGCLONE_ACTOR_TOKEN_BUYER=synthetic-buyer-token",
            "-e",
            f"PLAYWRIGHT_JSON_OUTPUT_NAME=/work/{report}",
            runner,
            "npx",
            "playwright",
            "test",
            "test_ui.spec.ts",
            "--reporter=json",
            "--workers=1",
            check=False,
            timeout=300,
        )
        _docker("cp", f"{runner}:/work/{report}", str(tmp_path / report))
        return dict(json.loads((tmp_path / report).read_text(encoding="utf-8"))["stats"])

    buggy = run(8091, "buggy.json")
    assert (buggy["expected"], buggy["unexpected"]) == (0, 1), buggy
    fixed = run(8092, "fixed.json")
    assert (fixed["expected"], fixed["unexpected"]) == (1, 0), fixed
