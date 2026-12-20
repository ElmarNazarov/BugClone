"""Run the local BugClone Docker stack (``infrastructure/compose/compose.local.yaml``).

Usage::

    uv run python scripts/dev/stack.py up     [--project-name bugclone] [--observability] [--small]
                                              [--ephemeral-ports] [--home DIR] [--no-token] [--timeout 300]
                                              [--json]
    uv run python scripts/dev/stack.py token  [--project-name bugclone] [--home DIR] [--force]
    uv run python scripts/dev/stack.py status [--project-name bugclone] [--json]
    uv run python scripts/dev/stack.py down   [--project-name bugclone] [--observability] [--volumes]

``up`` starts the stack with ``docker compose up -d --wait`` (every long-running service healthy),
prints the published endpoints and makes sure ``{BUGCLONE_HOME}/token`` holds a token that this
stack accepts. The bootstrap token is valid only for loopback clients of the API, so it never leaves
the API container: ``token`` runs ``infrastructure/docker/operator_token.py`` there
(``docker compose exec``), which mints a revocable personal operator token with the owner's scopes.
The token is written with mode 0600 and never printed. A token file that already authenticates
against this stack is kept.

``--observability`` adds ``compose.observability.yaml`` (OpenTelemetry Collector, Prometheus,
Grafana; ``GF_ADMIN_PASSWORD`` must be set). ``up`` then also makes sure the metrics scrape token
exists (``{BUGCLONE_HOME}/stack/<project>/metrics-scrape-token``, mode 0640, random, never printed):
compose passes it to the API as ``BUGCLONE_METRICS_TOKEN`` and mounts the file into Prometheus,
which joins the file's group and scrapes the API's ``/metrics`` with it. On Linux the worker gets the
group of the Docker socket unless ``BUGCLONE_DOCKER_GID`` is set. ``--small`` adds ``compose.small.yaml`` (NFR-01 small
host profile: four CPU threads, memory limits, one job at a time).

``down`` stops the stack (``--volumes`` also deletes the metadata database and the home volume) and
removes sandbox containers, networks and volumes that the stack's worker left behind (label
``org.bugclone.executor_id=<worker id>``).

Exit codes: 0 OK, 1 failed, 2 BLOCKED (Docker or an image is missing; the message says what to run).
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import stat
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import devlib

COMPOSE_DIR = Path("infrastructure/compose")
LOCAL_FILE = "compose.local.yaml"
OBSERVABILITY_FILE = "compose.observability.yaml"
SMALL_FILE = "compose.small.yaml"
TEAM_FILE = "compose.team.yaml"
METRICS_TOKEN_NAME = "metrics-scrape-token"
DEFAULT_PROJECT = "bugclone"
DEFAULT_WORKER_ID = "local-worker"
DOCKER_SOCKET = Path("/var/run/docker.sock")
EXECUTOR_LABEL = "org.bugclone.executor_id"
TOKEN_SCRIPT = "/usr/local/lib/bugclone/operator_token.py"
# service -> container port published on 127.0.0.1
PUBLISHED = {"api": 7460, "web": 7461, "mcp": 7462}
PORT_VARS = {"api": "BUGCLONE_API_PORT", "web": "BUGCLONE_WEB_PORT", "mcp": "BUGCLONE_MCP_PORT"}
# observability overlay service -> container port published on 127.0.0.1
OBSERVABILITY_PUBLISHED = {"prometheus": 9090, "grafana": 3000}
IMAGE_VARS = {
    "BUGCLONE_API_IMAGE": "bugclone/api:dev",
    "BUGCLONE_WORKER_IMAGE": "bugclone/worker:dev",
    "BUGCLONE_WEB_IMAGE": "bugclone/web:dev",
    "BUGCLONE_MCP_IMAGE": "bugclone/mcp:dev",
    "BUGCLONE_RUNNER_IMAGE": "bugclone/runner:dev",
}


class StackError(RuntimeError):
    """A stack operation failed; ``blocked`` marks missing prerequisites (exit 2)."""

    def __init__(self, message: str, *, blocked: bool = False) -> None:
        super().__init__(message)
        self.blocked = blocked


@dataclass(frozen=True)
class Stack:
    """How to address one compose project of the local stack."""

    docker: str
    root: Path
    project: str = DEFAULT_PROJECT
    observability: bool = False
    ephemeral_ports: bool = False
    worker_id: str = DEFAULT_WORKER_ID
    small: bool = False
    #: Prometheus' bearer token for the API's /metrics (observability overlay); see ensure_metrics_token.
    metrics_token_file: Path | None = None
    #: Team overlay (Temporal, Caddy, OIDC); needs ``env_file`` with its required values.
    team: bool = False
    #: Further compose files applied last (for example a test override).
    extra_files: tuple[Path, ...] = ()
    #: ``docker compose --env-file`` (the team overlay's secrets and OIDC settings).
    env_file: Path | None = None

    def files(self) -> list[Path]:
        files = [self.root / COMPOSE_DIR / LOCAL_FILE]
        if self.team:
            files.append(self.root / COMPOSE_DIR / TEAM_FILE)
        if self.observability:
            files.append(self.root / COMPOSE_DIR / OBSERVABILITY_FILE)
        if self.small:
            files.append(self.root / COMPOSE_DIR / SMALL_FILE)
        files.extend(self.extra_files)
        return files

    def compose(self, *args: str) -> list[str]:
        argv = [self.docker, "compose", "--project-name", self.project]
        if self.env_file is not None:
            argv += ["--env-file", str(self.env_file)]
        for path in self.files():
            argv += ["-f", str(path)]
        return [*argv, *args]

    def env(self, base: Mapping[str, str] | None = None) -> dict[str, str]:
        env = dict(os.environ if base is None else base)
        env["BUGCLONE_WORKER_ID"] = self.worker_id
        if not env.get("BUGCLONE_DOCKER_GID"):
            socket_gid = docker_socket_gid()
            if socket_gid is not None:
                env["BUGCLONE_DOCKER_GID"] = str(socket_gid)
        if self.ephemeral_ports:
            for var in PORT_VARS.values():
                env[var] = ""
            env["BUGCLONE_PROMETHEUS_PORT"] = ""
            env["BUGCLONE_GRAFANA_PORT"] = ""
        if self.observability and self.metrics_token_file is not None and self.metrics_token_file.is_file():
            env["BUGCLONE_METRICS_TOKEN_FILE"] = str(self.metrics_token_file)
            env["BUGCLONE_METRICS_TOKEN"] = self.metrics_token_file.read_text(encoding="utf-8").strip()
            token_gid = file_gid(self.metrics_token_file)
            if token_gid is not None:
                env["BUGCLONE_METRICS_TOKEN_GID"] = str(token_gid)
        return env


@dataclass(frozen=True)
class Endpoints:
    api_url: str
    web_url: str
    mcp_url: str


# ----------------------------------------------------------------------------------- helpers
def docker_socket_gid() -> int | None:
    """Group of the Linux Docker socket that compose mounts into the worker; ``None`` elsewhere.

    Docker Desktop on Windows and macOS presents the socket as group 0, the compose default.
    """
    if sys.platform != "linux":
        return None
    try:
        info = DOCKER_SOCKET.stat()
    except OSError:
        return None
    return info.st_gid if stat.S_ISSOCK(info.st_mode) else None


def file_gid(path: Path) -> int | None:
    """Group of ``path`` on POSIX hosts; ``None`` on Windows, where bind mounts ignore it."""
    return path.stat().st_gid if os.name == "posix" else None


def _capture(stack: Stack, argv: Sequence[str], timeout: float = 120) -> str:
    try:
        return devlib.capture(argv, cwd=stack.root, env=stack.env(), timeout=timeout)
    except RuntimeError as exc:
        raise StackError(str(exc)) from None


def missing_images(stack: Stack) -> list[str]:
    missing: list[str] = []
    for var, default in IMAGE_VARS.items():
        image = os.environ.get(var) or default
        try:
            devlib.capture([stack.docker, "image", "inspect", "--format", "{{.Id}}", image], cwd=stack.root, timeout=60)
        except RuntimeError:
            missing.append(image)
    return missing


def published_url(stack: Stack, service: str) -> str:
    port = PUBLISHED.get(service) or OBSERVABILITY_PUBLISHED[service]
    out = _capture(stack, stack.compose("port", service, str(port))).strip().splitlines()
    if not out or ":" not in out[0]:
        raise StackError(f"{service} publishes no port")
    host, _, port = out[0].strip().rpartition(":")
    host = "127.0.0.1" if host in ("0.0.0.0", "", "[::]") else host.strip("[]")  # noqa: S104 - parsing output
    return f"http://{host}:{int(port)}"


def endpoints(stack: Stack) -> Endpoints:
    return Endpoints(
        api_url=published_url(stack, "api"),
        web_url=published_url(stack, "web"),
        mcp_url=published_url(stack, "mcp") + "/mcp",
    )


def _http_status(url: str, token: str | None = None, timeout: float = 10) -> int:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)  # noqa: S310 - loopback URL of this stack
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except (urllib.error.URLError, OSError):
        return 0


def token_works(api_url: str, token_file: Path) -> bool:
    if not token_file.is_file():
        return False
    token = token_file.read_text(encoding="utf-8").strip()
    return bool(token) and _http_status(f"{api_url}/api/v1/me", token) == 200


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, path)
    if os.name == "posix":
        os.chmod(path, 0o600)


def mint_token(stack: Stack, *, name: str, days: int = 30) -> dict[str, Any]:
    """Run operator_token.py inside the API container (loopback) and return its JSON (with the token)."""
    argv = stack.compose("exec", "-T", "api", "python", TOKEN_SCRIPT, "--name", name, "--days", str(days))
    try:
        out = devlib.capture(argv, cwd=stack.root, env=stack.env(), timeout=120)
    except RuntimeError as exc:
        raise StackError(f"minting the operator token failed: {exc}") from None
    try:
        data = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise StackError("operator_token.py returned no JSON") from None
    if not isinstance(data, dict) or not data.get("token"):
        raise StackError("operator_token.py returned no token")
    return data


def ensure_token(stack: Stack, api_url: str, home: Path, *, force: bool = False) -> tuple[Path, bool]:
    """Make ``{home}/token`` authenticate against this stack. Returns ``(path, minted)``."""
    token_file = home / "token"
    if not force and token_works(api_url, token_file):
        return token_file, False
    name = "local-operator" if stack.project == DEFAULT_PROJECT else f"operator-{stack.project}"[:100]
    data = mint_token(stack, name=name)
    write_private(token_file, str(data["token"]) + "\n")
    if not token_works(api_url, token_file):
        raise StackError("the minted token is not accepted by the API")
    return token_file, True


def metrics_token_path(home: Path, project: str) -> Path:
    return home / "stack" / project / METRICS_TOKEN_NAME


def ensure_metrics_token(path: Path) -> Path:
    """Create the random metrics scrape token unless it exists; the value is never printed.

    Mode 0640: Prometheus runs as another user and reads the file through its group. The token only
    authorizes ``GET /metrics``.
    """
    if not path.is_file() or not path.read_text(encoding="utf-8").strip():
        write_private(path, secrets.token_urlsafe(32) + "\n")
    if os.name == "posix":
        os.chmod(path, 0o640)
    return path


def wait_ready(api_url: str, timeout_s: float = 60) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if _http_status(f"{api_url}/readyz") == 200:
            return True
        time.sleep(1)
    return False


def diagnostics(stack: Stack) -> str:
    """Bounded service states and log tails for a failed start (no environment values)."""
    lines: list[str] = []
    try:
        lines.append(_capture(stack, stack.compose("ps", "--all", "--format", "{{.Service}} {{.State}} {{.Health}}")))
        lines.append(_capture(stack, stack.compose("logs", "--no-color", "--tail", "40")))
    except StackError as exc:
        lines.append(str(exc))
    text = "\n".join(lines)
    return text[-8000:]


def up(
    stack: Stack,
    *,
    home: Path | None,
    timeout_s: int = 300,
    mint: bool = True,
) -> dict[str, Any]:
    missing = missing_images(stack)
    if missing:
        raise StackError(f"images not found: {', '.join(missing)}; build them with `just build-images`", blocked=True)
    if stack.observability and not os.environ.get("GF_ADMIN_PASSWORD"):
        raise StackError("the observability overlay needs GF_ADMIN_PASSWORD (Grafana admin password)", blocked=True)
    code = devlib.run(
        stack.compose("up", "--detach", "--wait", "--wait-timeout", str(timeout_s)), cwd=stack.root, env=stack.env()
    )
    if code != 0:
        raise StackError(f"docker compose up --wait failed (exit {code}):\n{diagnostics(stack)}")
    eps = endpoints(stack)
    if not wait_ready(eps.api_url):
        raise StackError(f"{eps.api_url}/readyz did not report ready:\n{diagnostics(stack)}")
    result: dict[str, Any] = {"project": stack.project, "worker_id": stack.worker_id, **asdict(eps)}
    if stack.observability:
        for service in OBSERVABILITY_PUBLISHED:
            result[f"{service}_url"] = published_url(stack, service)
        result["metrics_scrape_token"] = stack.metrics_token_file is not None
    if stack.small:
        result["profile"] = "small"
    if mint and home is not None:
        token_file, minted = ensure_token(stack, eps.api_url, home)
        result["token_file"] = str(token_file)
        result["token_minted"] = minted
    return result


def leftover_resources(stack: Stack) -> dict[str, list[str]]:
    label = f"label={EXECUTOR_LABEL}={stack.worker_id}"
    found: dict[str, list[str]] = {}
    for kind, argv in (
        ("containers", [stack.docker, "ps", "-aq", "--filter", label]),
        ("networks", [stack.docker, "network", "ls", "-q", "--filter", label]),
        ("volumes", [stack.docker, "volume", "ls", "-q", "--filter", label]),
    ):
        found[kind] = _capture(stack, argv).split()
    return found


def remove_sandboxes(stack: Stack) -> dict[str, int]:
    """Force-remove sandbox resources labelled with this stack's worker id."""
    found = leftover_resources(stack)
    removed: dict[str, int] = {}
    for kind, sub in (
        ("containers", ["rm", "-f", "-v"]),
        ("networks", ["network", "rm"]),
        ("volumes", ["volume", "rm", "-f"]),
    ):
        ids = found[kind]
        if ids:
            devlib.run([stack.docker, *sub, *ids], cwd=stack.root, timeout=300)
        removed[kind] = len(ids)
    return removed


def down(stack: Stack, *, volumes: bool = False) -> dict[str, Any]:
    args = ["down", "--remove-orphans", "--timeout", "30"]
    if volumes:
        args.append("--volumes")
    code = devlib.run(stack.compose(*args), cwd=stack.root, env=stack.env(), timeout=600)
    removed = remove_sandboxes(stack)
    if code != 0:
        raise StackError(f"docker compose down failed (exit {code})")
    return {"project": stack.project, "volumes_removed": volumes, "sandboxes_removed": removed}


def status(stack: Stack) -> dict[str, Any]:
    raw = _capture(stack, stack.compose("ps", "--all", "--format", "json"))
    services: list[dict[str, Any]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        parsed = json.loads(line)
        for item in parsed if isinstance(parsed, list) else [parsed]:
            services.append({"service": item.get("Service"), "state": item.get("State"), "health": item.get("Health")})
    result: dict[str, Any] = {"project": stack.project, "services": services}
    if any(s["service"] == "api" and s["state"] == "running" for s in services):
        eps = endpoints(stack)
        result.update(asdict(eps))
        result["ready"] = _http_status(f"{eps.api_url}/readyz") == 200
    return result


def default_home() -> Path:
    raw = os.environ.get("BUGCLONE_HOME", "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".bugclone"


# --------------------------------------------------------------------------------------- CLI
def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the local BugClone Docker stack.")
    parser.add_argument("--root", type=Path, default=devlib.repo_root())
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--project-name", default=os.environ.get("BUGCLONE_STACK_PROJECT", DEFAULT_PROJECT))
        p.add_argument("--observability", action="store_true", help="add compose.observability.yaml")
        p.add_argument("--small", action="store_true", help="add compose.small.yaml (NFR-01 small host profile)")
        p.add_argument("--worker-id", default=os.environ.get("BUGCLONE_WORKER_ID", DEFAULT_WORKER_ID))
        p.add_argument("--json", action="store_true", help="print one JSON object")

    p_up = sub.add_parser("up", help="start the stack and wait until it is healthy")
    common(p_up)
    p_up.add_argument("--ephemeral-ports", action="store_true", help="publish ephemeral loopback ports")
    p_up.add_argument("--home", type=Path, default=None, help="where the CLI token is kept (default BUGCLONE_HOME)")
    p_up.add_argument("--no-token", action="store_true", help="do not mint or check the CLI token")
    p_up.add_argument("--timeout", type=int, default=300, help="seconds to wait for healthy services")

    p_token = sub.add_parser("token", help="mint a personal operator token into {BUGCLONE_HOME}/token")
    common(p_token)
    p_token.add_argument("--home", type=Path, default=None)
    p_token.add_argument("--force", action="store_true", help="mint even if the current token works")

    p_status = sub.add_parser("status", help="service states and endpoints")
    common(p_status)

    p_down = sub.add_parser("down", help="stop the stack and remove leftover sandboxes")
    common(p_down)
    p_down.add_argument("--volumes", action="store_true", help="also delete the database and home volumes")
    return parser


def _print(result: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, sort_keys=True))
        return
    for key, value in result.items():
        print(f"{key}: {value}")


def main(argv: list[str] | None = None) -> int:
    devlib.configure_stdout()
    args = _parser().parse_args(argv)
    docker = devlib.find_tool("docker")
    if docker is None:
        return devlib.report(devlib.Outcome(devlib.EXIT_BLOCKED, "BLOCKED: docker CLI not found; install Docker."))
    home = getattr(args, "home", None) or default_home()
    metrics_token = metrics_token_path(home, args.project_name) if args.observability else None
    stack = Stack(
        docker=docker,
        root=args.root.resolve(),
        project=args.project_name,
        observability=args.observability,
        ephemeral_ports=getattr(args, "ephemeral_ports", False),
        worker_id=args.worker_id,
        small=args.small,
        metrics_token_file=metrics_token,
    )
    try:
        if args.command == "up" and metrics_token is not None:
            ensure_metrics_token(metrics_token)
        if args.command == "up":
            result = up(stack, home=None if args.no_token else home, timeout_s=args.timeout)
        elif args.command == "token":
            api_url = published_url(stack, "api")
            path, minted = ensure_token(stack, api_url, home, force=args.force)
            result = {"token_file": str(path), "token_minted": minted}
        elif args.command == "status":
            result = status(stack)
        else:
            result = down(stack, volumes=args.volumes)
    except StackError as exc:
        prefix = "BLOCKED" if exc.blocked else "ERROR"
        print(f"{prefix}: {exc}", file=sys.stderr)
        return devlib.EXIT_BLOCKED if exc.blocked else devlib.EXIT_FAILED
    _print(result, args.json)
    return devlib.EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
