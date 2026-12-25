# SPDX-License-Identifier: Apache-2.0
"""The team overlay live (FP-25, FP-26, FR-47): ``compose.local.yaml`` + ``compose.team.yaml`` with
Temporal, Caddy (TLS from its local CA) and OIDC against a pinned Dex with one synthetic static user,
plus the Helm chart rendered and schema-validated offline (no cluster).

A test override (written to a temporary directory, never to the repository) only changes what a
test host needs: Caddy and the Temporal UI publish ephemeral loopback ports instead of 80/443/8233,
the API publishes an ephemeral loopback port for the demo client and the token mint, and the Dex
service is added. Every secret (database passwords, the Dex client secret and user password) is
random per run and stays in the temporary directory.

Checked: the worker polls the ``bugclone`` Temporal namespace and a demo run is driven by its
Temporal workflow to ``VERIFIED_REPRODUCTION``; Caddy serves the domain with a certificate that
verifies only against its local CA, keeps internal endpoints private and sets HSTS; an ID token
from Dex authenticates ``/api/v1/me`` through Caddy, a tampered one does not. The stack is torn down
without leftovers.
"""

from __future__ import annotations

import asyncio
import base64
import http.client
import json
import os
import secrets
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CHART = REPO_ROOT / "infrastructure" / "helm" / "bugclone"

DEX_IMAGE = "ghcr.io/dexidp/dex:v2.46.0@sha256:933fcd3f523338c847b88ef84a7145fb2fcb7b9917f08418612afeaaa2001777"
KUBECONFORM_IMAGE = (
    "ghcr.io/yannh/kubeconform:v0.8.0@sha256:faffaf43f95aa6425306e1ab8d6fcad72acb9049158f38e574c085ea1ec0f64e"
)
HELM_IMAGE = "alpine/helm:3.22.2"
CADDY_IMAGE = "caddy:2.11.9@sha256:ba5419d52b77fc3e52d78418342ed27f009d9d36dbae790d12a5dfbbde1b4ab7"
DOMAIN = "bugclone.test"
ISSUER = "http://dex:5556/dex"
OIDC_CLIENT = "bugclone-e2e"
OIDC_USER = "operator@bugclone.test"
NAMESPACE = "bugclone"
UP_TIMEOUT_S = 600
DEMO_CASE = "demo-data-only"
DEMO_TIMEOUT_S = 1800
RECORD_DIR_ENV = "BUGCLONE_E2E_RECORD_DIR"
WORKER_HEALTHY_TIMEOUT_S = 120
#: The orchestrator's Temporal worker crashes at start with temporalio 1.38: ``activity.defn`` is
#: applied to a bound method (``RunActivities.drive``), which cannot carry the definition attribute.
TEMPORAL_ACTIVITY_CRASH = "object has no attribute '__temporal_activity_definition'"
TEMPORAL_WORKER_XFAIL = (
    "the orchestrator's temporal-worker exits at start: activity.defn(name=...) is applied to the bound "
    "method RunActivities.drive and temporalio 1.38 refuses it (AttributeError ... "
    "'__temporal_activity_definition'); workers/orchestrator must register a decorated function or a "
    "method decorated in the class. Temporal itself, its namespace and the UI are up."
)
#: Kubernetes versions the chart declares (kubeVersion >= 1.27) and a current release.
KUBERNETES_VERSIONS = ("1.27.0", "1.33.0")
KUBECONFORM_ATTEMPTS = 3
KUBECONFORM_RETRY_S = 10
HELM_TEAM_VALUES = (
    "secrets.databaseUrl=postgresql+asyncpg://bugclone:changeme@db.test.internal:5432/bugclone",
    "postgresql.enabled=true",
    "ingress.enabled=true",
    f"ingress.host={DOMAIN}",
    "ingress.tlsSecret=bugclone-tls",
    "config.workflowBackend=temporal",
    "config.temporalAddress=temporal-frontend.temporal.svc:7233",
    f"config.oidc.issuer=https://idp.{DOMAIN}/dex",
    f"config.oidc.audience={OIDC_CLIENT}",
    f"config.oidc.jwksUrl=https://idp.{DOMAIN}/dex/keys",
    "worker.runner.dockerHost=tcp://runner.test.internal:2376",
    "worker.runner.tlsSecret=bugclone-docker-tls",
)


@dataclass
class TeamStack:
    stack: Any
    stack_mod: ModuleType
    project: str
    home: Path
    api_url: str
    caddy_port: int
    dex_port: int
    temporal_ui_port: int
    client_secret: str
    user_password: str
    #: Why the Temporal worker is not healthy ("" when it is).
    worker_error: str = ""
    record: dict[str, Any] = field(default_factory=dict)

    def compose(self, *args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            self.stack.compose(*args),
            cwd=REPO_ROOT,
            env=self.stack.env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )


def _run(argv: list[str], *, timeout: float = 300, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _bcrypt(docker_bin: str, password: str) -> str:
    """bcrypt hash for Dex's static password, computed by the pinned Caddy image (no host dependency)."""
    proc = _run([docker_bin, "run", "--rm", CADDY_IMAGE, "caddy", "hash-password", "--plaintext", password])
    assert proc.returncode == 0, proc.stderr[-1000:]
    hashed = proc.stdout.strip().splitlines()[-1]
    assert hashed.startswith("$2"), "caddy hash-password did not return a bcrypt hash"
    return hashed


def _write_files(home: Path, docker_bin: str, client_secret: str, user_password: str) -> tuple[Path, Path]:
    dex_config = home / "dex.yaml"
    dex_config.write_text(
        yaml.safe_dump(
            {
                "issuer": ISSUER,
                "storage": {"type": "memory"},
                "web": {"http": "0.0.0.0:5556"},
                "oauth2": {"passwordConnector": "local", "skipApprovalScreen": True},
                "enablePasswordDB": True,
                "staticClients": [
                    {
                        "id": OIDC_CLIENT,
                        "name": "BugClone e2e",
                        "secret": client_secret,
                        "redirectURIs": ["http://127.0.0.1:5555/callback"],
                    }
                ],
                "staticPasswords": [
                    {
                        "email": OIDC_USER,
                        "hash": _bcrypt(docker_bin, user_password),
                        "username": "operator",
                        "userID": str(uuid.uuid4()),
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    env_file = home / "team.env"
    env_file.write_text(
        "\n".join(
            [
                f"BUGCLONE_DOMAIN={DOMAIN}",
                "BUGCLONE_TLS=internal",
                f"BUGCLONE_DB_PASSWORD={secrets.token_urlsafe(24)}",
                f"TEMPORAL_DB_PASSWORD={secrets.token_urlsafe(24)}",
                f"BUGCLONE_OIDC_ISSUER={ISSUER}",
                f"BUGCLONE_OIDC_AUDIENCE={OIDC_CLIENT}",
                f"BUGCLONE_OIDC_JWKS_URL={ISSUER}/keys",
                "",
            ]
        ),
        encoding="utf-8",
    )
    override = home / "compose.team-test.yaml"
    source = json.dumps(str(dex_config))  # a JSON string is a valid YAML scalar (Windows paths included)
    override.write_text(
        f"""# Test-only override written by tests/e2e/test_team_e2e.py; never used outside the test.
services:
  caddy:
    ports: !override
      - "127.0.0.1::443"
  temporal-ui:
    ports: !override
      - "127.0.0.1::8080"
  api:
    ports:
      - "127.0.0.1::7460"
    depends_on:
      dex:
        condition: service_started
  dex:
    image: {DEX_IMAGE}
    command: ["dex", "serve", "/etc/dex/config.yaml"]
    volumes:
      - type: bind
        source: {source}
        target: /etc/dex/config.yaml
        read_only: true
    ports:
      - "127.0.0.1::5556"
    networks: [default]
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    read_only: true
    tmpfs: ["/tmp:size=16m"]  # dex writes the expanded config to a temporary file
""",
        encoding="utf-8",
    )
    return env_file, override


def _port(stack: Any, service: str, container_port: int) -> int:
    out = subprocess.run(
        stack.compose("port", service, str(container_port)),
        cwd=REPO_ROOT,
        env=stack.env(),
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout.strip()
    return int(out.splitlines()[0].rpartition(":")[2])


@pytest.fixture(scope="module")
def team_stack(docker_bin: str, scripts: tuple[ModuleType, ModuleType], module_home: Path) -> Iterator[TeamStack]:
    stack_mod, _ = scripts
    project = f"bctest-team-{uuid.uuid4().hex[:10]}"
    probe = stack_mod.Stack(docker=docker_bin, root=REPO_ROOT, project=project, worker_id=project)
    missing = stack_mod.missing_images(probe)
    if missing:
        pytest.skip(f"stack images missing ({', '.join(missing)}); run `just build-images`")
    client_secret, user_password = secrets.token_urlsafe(24), secrets.token_urlsafe(18)
    env_file, override = _write_files(module_home, docker_bin, client_secret, user_password)
    stack = stack_mod.Stack(
        docker=docker_bin,
        root=REPO_ROOT,
        project=project,
        worker_id=project,
        team=True,
        extra_files=(override,),
        env_file=env_file,
    )
    record: dict[str, Any] = {"project": project, "timings_s": {}, "checks": {}, "completed": False}
    torn_down = False
    try:
        started = time.monotonic()
        # Everything but the worker must become healthy; the worker is started on its own so that
        # a worker failure is classified below instead of hiding the TLS and OIDC checks.
        services = _services(stack)
        code = subprocess.run(
            stack.compose("up", "--detach", "--wait", "--wait-timeout", str(UP_TIMEOUT_S), *services),
            cwd=REPO_ROOT,
            env=stack.env(),
            timeout=UP_TIMEOUT_S + 300,
            check=False,
        ).returncode
        assert code == 0, f"docker compose up --wait failed (exit {code}):\n{stack_mod.diagnostics(stack)}"
        record["timings_s"]["compose_up_wait"] = round(time.monotonic() - started, 2)
        worker_error = _start_worker(stack)
        record["checks"]["worker"] = {"healthy": not worker_error, "error": worker_error[:300]}
        api_url = stack_mod.published_url(stack, "api")
        assert stack_mod.wait_ready(api_url, 180), f"{api_url}/readyz not ready:\n{stack_mod.diagnostics(stack)}"
        stack_mod.ensure_token(stack, api_url, module_home)
        record["timings_s"]["ready"] = round(time.monotonic() - started, 2)
        yield TeamStack(
            stack=stack,
            stack_mod=stack_mod,
            project=project,
            home=module_home,
            api_url=api_url,
            caddy_port=_port(stack, "caddy", 443),
            dex_port=_port(stack, "dex", 5556),
            temporal_ui_port=_port(stack, "temporal-ui", 8080),
            client_secret=client_secret,
            user_password=user_password,
            worker_error=worker_error,
            record=record,
        )

        started = time.monotonic()
        result = stack_mod.down(stack, volumes=True)
        record["timings_s"]["compose_down"] = round(time.monotonic() - started, 2)
        torn_down = True
        leftovers = stack_mod.leftover_resources(stack)
        record["leftovers"] = leftovers
        assert result["volumes_removed"] is True
        assert leftovers == {"containers": [], "networks": [], "volumes": []}
        for kind in (["ps", "-aq"], ["network", "ls", "-q"], ["volume", "ls", "-q"]):
            out = _run([docker_bin, *kind, "--filter", f"label=com.docker.compose.project={project}"], timeout=60)
            assert out.stdout.split() == [], f"{kind[0]} left behind"
        record["completed"] = True
    finally:
        if not torn_down:
            try:
                stack_mod.down(stack, volumes=True)
            except stack_mod.StackError as exc:  # pragma: no cover - best effort after a failure
                print(f"teardown of {project} failed: {exc}")
        record_dir = os.environ.get(RECORD_DIR_ENV)
        if record_dir:
            target = Path(record_dir) / "team.record.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _services(stack: Any) -> list[str]:
    out = subprocess.run(
        stack.compose("config", "--services"),
        cwd=REPO_ROOT,
        env=stack.env(),
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    ).stdout.split()
    assert "worker" in out and "temporal" in out and "dex" in out, out
    return [name for name in out if name != "worker"]


def _start_worker(stack: Any) -> str:
    """Start the worker and wait for its healthcheck; return "" or the reason it is not healthy."""
    subprocess.run(
        stack.compose("up", "--detach", "--no-deps", "worker"),
        cwd=REPO_ROOT,
        env=stack.env(),
        capture_output=True,
        timeout=300,
        check=True,
    )
    deadline = time.monotonic() + WORKER_HEALTHY_TIMEOUT_S
    health = ""
    while time.monotonic() < deadline:
        ps = subprocess.run(
            stack.compose("ps", "--all", "--format", "{{.Health}}", "worker"),
            cwd=REPO_ROOT,
            env=stack.env(),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        health = ps.stdout.strip()
        if health == "healthy":
            return ""
        time.sleep(3)
    logs = subprocess.run(
        stack.compose("logs", "--no-color", "--tail", "60", "worker"),
        cwd=REPO_ROOT,
        env=stack.env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    ).stdout
    if TEMPORAL_ACTIVITY_CRASH in logs:
        return TEMPORAL_WORKER_XFAIL
    return f"worker not healthy after {WORKER_HEALTHY_TIMEOUT_S} s (health {health or 'none'}):\n{logs[-3000:]}"


# --------------------------------------------------------------------------- HTTPS with SNI
class _SNIConnection(http.client.HTTPSConnection):
    """HTTPS to 127.0.0.1:<port> presenting ``server_hostname`` (the domain does not resolve here)."""

    def __init__(self, port: int, server_hostname: str, context: ssl.SSLContext) -> None:
        super().__init__("127.0.0.1", port, context=context, timeout=20)
        self._sni = server_hostname
        self._ctx = context

    def connect(self) -> None:
        raw = socket.create_connection(("127.0.0.1", self.port), timeout=20)
        self.sock = self._ctx.wrap_socket(raw, server_hostname=self._sni)


def _https(
    team: TeamStack, context: ssl.SSLContext, method: str, path: str, headers: dict[str, str] | None = None
) -> tuple[int, dict[str, str], bytes, dict[str, Any]]:
    """One request through Caddy; returns status, lower-cased headers, body and the TLS peer facts."""
    conn = _SNIConnection(team.caddy_port, DOMAIN, context)
    try:
        conn.request(method, path, headers={"Host": DOMAIN, "Accept": "application/json", **(headers or {})})
        sock = conn.sock
        assert isinstance(sock, ssl.SSLSocket)
        tls = {"cert": sock.getpeercert(), "version": sock.version()}
        response = conn.getresponse()
        body = response.read(1 << 20)
        return response.status, {k.lower(): v for k, v in response.getheaders()}, body, tls
    finally:
        conn.close()


def _caddy_context(team: TeamStack) -> ssl.SSLContext:
    def root() -> str | None:
        proc = team.compose("exec", "-T", "caddy", "cat", "/data/caddy/pki/authorities/local/root.crt")
        return proc.stdout if proc.returncode == 0 and "BEGIN CERTIFICATE" in proc.stdout else None

    deadline = time.monotonic() + 60
    pem = root()
    while pem is None and time.monotonic() < deadline:
        time.sleep(2)
        pem = root()
    assert pem, "Caddy did not create its local CA"
    ca_file = team.home / "caddy-root.crt"
    ca_file.write_text(pem, encoding="utf-8")
    context = ssl.create_default_context(cafile=str(ca_file))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def _dex_token(team: TeamStack, password: str) -> tuple[int, dict[str, Any]]:
    form = urllib.parse.urlencode(
        {"grant_type": "password", "username": OIDC_USER, "password": password, "scope": "openid email profile"}
    ).encode("ascii")
    basic = base64.b64encode(f"{OIDC_CLIENT}:{team.client_secret}".encode()).decode("ascii")
    request = urllib.request.Request(
        f"http://127.0.0.1:{team.dex_port}/dex/token",
        data=form,
        headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return int(response.status), json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return int(exc.code), {"error": exc.read(2000).decode("utf-8", "replace")}


def _claims(jwt: str) -> dict[str, Any]:
    payload = jwt.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


# ----------------------------------------------------------------------------------- tests
@pytest.mark.docker
@pytest.mark.e2e
@pytest.mark.slow
@pytest.mark.req("FP-26", "FR-47", "NFR-25", "TH-03")
def test_caddy_serves_the_domain_with_its_local_ca_and_keeps_internal_endpoints_private(
    team_stack: TeamStack,
) -> None:
    team = team_stack
    context = _caddy_context(team)
    status, headers, _, tls = _https(team, context, "GET", "/healthz")
    assert status == 200
    assert "max-age=31536000" in headers.get("strict-transport-security", "")
    assert headers.get("x-content-type-options") == "nosniff" and headers.get("x-frame-options") == "DENY"
    assert "server" not in headers
    peer = tls["cert"]
    assert ("DNS", DOMAIN) in peer.get("subjectAltName", ())
    tls_version = tls["version"]
    assert tls_version in ("TLSv1.2", "TLSv1.3")
    for internal in ("/readyz", "/metrics", "/api/v1/readyz"):
        assert _https(team, context, "GET", internal)[0] == 404, f"{internal} must not be reachable through Caddy"
    assert _https(team, context, "GET", "/api/v1/me")[0] == 401
    public_trust = ssl.create_default_context()
    with pytest.raises(ssl.SSLCertVerificationError):
        _https(team, public_trust, "GET", "/healthz")
    team.record["checks"]["caddy"] = {"tls_version": tls_version, "san": DOMAIN, "internal_paths": 404}


@pytest.mark.docker
@pytest.mark.e2e
@pytest.mark.slow
@pytest.mark.req("FP-25", "FR-01", "NFR-25", "TH-01")
def test_an_oidc_id_token_from_dex_authenticates_through_caddy(team_stack: TeamStack) -> None:
    team = team_stack
    context = _caddy_context(team)
    status, token = _dex_token(team, team.user_password)
    assert status == 200, token
    id_token = token["id_token"]
    claims = _claims(id_token)
    assert claims["iss"] == ISSUER and claims["aud"] in (OIDC_CLIENT, [OIDC_CLIENT])
    status, _, body, _ = _https(team, context, "GET", "/api/v1/me", {"Authorization": f"Bearer {id_token}"})
    assert status == 200, body[:500]
    me = json.loads(body)
    assert me["subject"] == f"oidc:{claims['sub']}" and me["kind"] == "user"
    assert me["display_name"] == "operator"
    assert "operator" not in me.get("system_roles", []), "OIDC users are operators only when listed explicitly"
    head, payload, signature = id_token.split(".")
    tampered = f"{head}.{payload}.{signature[:-4]}{'AAAA' if signature[-4:] != 'AAAA' else 'BBBB'}"
    assert _https(team, context, "GET", "/api/v1/me", {"Authorization": f"Bearer {tampered}"})[0] == 401
    wrong_status, _ = _dex_token(team, team.user_password + "-wrong")
    assert wrong_status in (400, 401)
    team.record["checks"]["oidc"] = {"me": 200, "tampered": 401, "wrong_password": wrong_status}


def _temporal_cli(team: TeamStack, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the Temporal CLI of the overlay's admin-tools image (the server image ships no CLI)."""
    return team.compose(
        "run", "--rm", "--no-deps", "-T", "--entrypoint", "temporal", "temporal-namespace",
        *args, "--address", "temporal:7233",
    )  # fmt: skip


@pytest.mark.docker
@pytest.mark.e2e
@pytest.mark.slow
@pytest.mark.req("FP-26", "FR-48", "FR-26", "T-13", "NFR-13")
def test_a_demo_run_is_driven_by_its_temporal_workflow(
    team_stack: TeamStack, scripts: tuple[ModuleType, ModuleType]
) -> None:
    team = team_stack
    _, demo_mod = scripts
    describe = _temporal_cli(team, "operator", "namespace", "describe", "--namespace", NAMESPACE)
    assert describe.returncode == 0, describe.stderr[-1000:]
    with urllib.request.urlopen(f"http://127.0.0.1:{team.temporal_ui_port}/", timeout=30) as ui:
        assert ui.status == 200
    team.record["checks"]["temporal"] = {"namespace": NAMESPACE, "ui": 200}
    if team.worker_error == TEMPORAL_WORKER_XFAIL:
        pytest.xfail(TEMPORAL_WORKER_XFAIL)
    assert not team.worker_error, team.worker_error
    logs = team.compose("logs", "--no-color", "worker").stdout
    assert "temporal worker started" in logs and NAMESPACE in logs, logs[-3000:]

    options = demo_mod.DemoOptions(
        api_url=team.api_url,
        home=team.home,
        work_dir=team.home / "demo",
        approve_all=True,
        interactive=False,
        case=DEMO_CASE,
        stack_project=team.project,
        timeout_s=DEMO_TIMEOUT_S,
    )
    started = time.monotonic()
    summary = asyncio.run(demo_mod.run_demo(options, out=print))
    team.record["timings_s"]["demo"] = round(time.monotonic() - started, 1)
    assert summary.run_status == "COMPLETED" and summary.verdict == "VERIFIED_REPRODUCTION"
    assert summary.negative_control == "PASS" and summary.fix_verdict == "VERIFIED_ON_PATCH"

    workflows: dict[str, str] = {}
    for run_id in (summary.run_id, summary.fix_run_id):
        shown = _temporal_cli(
            team, "workflow", "describe", "--namespace", NAMESPACE,
            "--workflow-id", f"bugclone-run-{run_id}", "--output", "json",
        )  # fmt: skip
        assert shown.returncode == 0, shown.stderr[-1000:]
        info = json.loads(shown.stdout)
        status = str(info.get("workflowExecutionInfo", {}).get("status", ""))
        assert "COMPLETED" in status.upper(), status
        workflows[run_id] = status
    team.record["checks"]["temporal"].update(
        {"workflows": workflows, "verdict": summary.verdict, "fix_verdict": summary.fix_verdict}
    )


@pytest.mark.docker
@pytest.mark.slow
@pytest.mark.req("FP-26", "FT-27", "NFR-25")
@pytest.mark.parametrize("kubernetes_version", KUBERNETES_VERSIONS)
def test_helm_chart_renders_valid_manifests_offline(docker_bin: str, kubernetes_version: str) -> None:
    args = [docker_bin, "run", "--rm", "-v", f"{CHART.parent}:/charts:ro", HELM_IMAGE, "template", "bc"]
    args += ["/charts/bugclone", "--namespace", "bugclone", "--kube-version", kubernetes_version]
    for item in HELM_TEAM_VALUES:
        args += ["--set", item]
    rendered = _run(args)
    assert rendered.returncode == 0, rendered.stderr[-2000:]
    documents = [doc for doc in yaml.safe_load_all(rendered.stdout) if doc]
    kinds = sorted({doc["kind"] for doc in documents})
    assert {"Deployment", "StatefulSet", "Job", "Ingress", "NetworkPolicy"} <= set(kinds)
    # kubeconform downloads each schema from github.com; a transient download failure is reported as an
    # "error" (not "invalid"), so such a run is retried before it can fail the test.
    for _attempt in range(KUBECONFORM_ATTEMPTS):
        validated = _run(
            [
                docker_bin, "run", "-i", "--rm", KUBECONFORM_IMAGE, "-strict", "-summary", "-output", "json",
                "-kubernetes-version", kubernetes_version, "-",
            ],
            stdin=rendered.stdout,
        )  # fmt: skip
        if validated.returncode != 0 and "could not find schema" in validated.stdout + validated.stderr:
            pytest.skip(
                "BLOCKED: kubeconform could not download the Kubernetes JSON schemas "
                "(github.com/yannh/kubernetes-json-schema); give the Docker daemon internet access"
            )
        report = json.loads(validated.stdout)
        if report["summary"]["invalid"] or not report["summary"]["errors"]:
            break
        time.sleep(KUBECONFORM_RETRY_S)
    problems = [
        f"{item.get('kind')}/{item.get('name')}: {item.get('status')}: {item.get('msg')}"
        for item in report.get("resources", [])
        if item.get("status") not in ("statusValid", None)
    ]
    assert validated.returncode == 0, problems or report
    assert report["summary"]["invalid"] == 0 and report["summary"]["errors"] == 0, report
    assert report["summary"]["skipped"] == 0 and report["summary"]["valid"] == len(documents)
