# SPDX-License-Identifier: Apache-2.0
"""NFR-02: control-plane read latency at 10 concurrent clients and 100 cases.

``python -m bugclone_bench nfr api-latency [--db sqlite|postgres|both] [--clients 10] [--cases 100]``

What runs (nothing is simulated):

1. A private, short BugClone home; for PostgreSQL a pinned ``postgres:16.16-alpine`` container (the
   metadata-DB image of the Compose stacks) named ``bctest-pg-<random>`` with a random password,
   published on an ephemeral loopback port.
2. ``python -m bugclone_api bootstrap`` (schema migration + owner token), then the real API served by
   ``python -m bugclone_api serve`` (uvicorn) on an ephemeral loopback port.
3. Seeding through the public REST API with the owner token: one project, ``--cases`` cases with one
   queued reproduce run each (no worker: the runs stay ``QUEUED``), and one service token per client
   (``case:read`` + ``run:read`` on that project), so every client is its own principal with its own
   rate-limit bucket, as distinct users are.
4. Load: ``--clients`` asyncio clients (one keep-alive ``httpx.AsyncClient`` each) issue
   ``--requests`` measured reads each, after ``--warmup`` unmeasured ones, paced at ``--rate`` requests
   per second per client (a request is sent at its scheduled time or at once when the client is
   behind). The mix rotates over the status/list/read-metadata endpoints in the table below with
   seeded random ids. Latency is measured from just before the request is sent until the whole body
   is read (``time.perf_counter``); every non-2xx answer counts as an error.
5. Teardown: the API process is stopped, the container removed, the home deleted.

The verdict is ``PASS`` when the overall p95 and every endpoint's p95 are <= 300 ms with zero errors,
``FAIL`` otherwise, ``BLOCKED`` when a variant cannot run here (for example Docker missing for the
PostgreSQL variant). The load generator runs on the same host as the API, which is documented in the
report; k6/Locust (named by the Master as tools) are not required: this generator implements the same
closed set of concurrent clients and is versioned with the product.
"""

from __future__ import annotations

import asyncio
import os
import random
import secrets
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from bugclone_bench.backends.inprocess import remove_tree
from bugclone_bench.nfr.common import (
    DOCKER_LABEL,
    NfrReport,
    docker,
    docker_available,
    dumps,
    free_port,
    header_markdown,
    host_facts,
    image_present,
    latency_stats,
    notes_markdown,
    now,
    random_name,
    short_temp_dir,
)

TARGET_P95_MS = 300.0
POSTGRES_IMAGE = "postgres:16.16-alpine"  # same image as metadata-db in infrastructure/compose
API = "/api/v1"
#: Endpoint mix: (name, path template). Ids are drawn from the seeded population.
ENDPOINTS: tuple[tuple[str, str], ...] = (
    ("GET /runs/{id} (run status)", "/runs/{run}"),
    ("GET /cases/{id} (case metadata)", "/cases/{case}"),
    ("GET /projects/{id}/cases (list)", "/projects/{project}/cases?limit=20"),
    ("GET /cases/{id}/runs (list)", "/cases/{case}/runs?limit=20"),
    ("GET /projects/{id} (project metadata)", "/projects/{project}"),
)
SERVER_START_TIMEOUT_S = 90.0
PG_START_TIMEOUT_S = 90.0
#: Seeding writes from one principal exceed the API's burst; 429 answers are waited out this often.
SEED_RETRIES = 30
SEED_MAX_WAIT_S = 10.0


class VariantBlocked(Exception):
    def __init__(self, reason: str, remediation: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.remediation = remediation


@dataclass
class LoadConfig:
    clients: int = 10
    cases: int = 100
    requests_per_client: int = 300
    warmup_per_client: int = 20
    rate_per_client: float = 10.0
    seed: int = 20261
    request_timeout_s: float = 30.0


@dataclass
class Population:
    project_id: str
    case_ids: list[str]
    run_ids: list[str]
    tokens: list[str] = field(default_factory=list)


@dataclass
class Sample:
    endpoint: str
    ms: float
    status: int


# ------------------------------------------------------------------------------ server lifecycle
def _python_env(home: Path, database_url: str | None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("BUGCLONE_")}
    env["BUGCLONE_HOME"] = str(home)
    env["PYTHONUNBUFFERED"] = "1"
    if database_url:
        env["BUGCLONE_DATABASE_URL"] = database_url
    return env


def bootstrap(home: Path, database_url: str | None) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "bugclone_api", "bootstrap", "--home", str(home)],
        env=_python_env(home, database_url),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )
    if proc.returncode != 0:
        raise VariantBlocked(
            f"bugclone_api bootstrap failed (exit {proc.returncode})",
            "run `python -m bugclone_api bootstrap --home <dir>` manually to see the error",
        )


class ApiServer:
    """``python -m bugclone_api serve`` on an ephemeral loopback port (argv list, no shell)."""

    def __init__(self, home: Path, database_url: str | None) -> None:
        self.home = home
        self.database_url = database_url
        self.port = free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._proc: subprocess.Popen[bytes] | None = None
        self._log: Any = None

    async def start(self) -> None:
        log_path = self.home / "logs" / "nfr-api.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log = log_path.open("ab")
        argv = [
            sys.executable,
            "-m",
            "bugclone_api",
            "serve",
            "--home",
            str(self.home),
            "--host",
            "127.0.0.1",
            "--port",
            str(self.port),
            "--log-level",
            "warning",
        ]
        self._proc = self._spawn(argv)
        deadline = time.monotonic() + SERVER_START_TIMEOUT_S
        async with httpx.AsyncClient(base_url=self.base_url, timeout=5.0) as probe:
            while time.monotonic() < deadline:
                if self._proc.poll() is not None:
                    raise VariantBlocked(
                        f"the API process exited with {self._proc.returncode}", f"see {log_path} for the error"
                    )
                try:
                    response = await probe.get("/healthz")
                    if response.status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.25)
        raise VariantBlocked("the API did not become healthy in time", f"see {log_path}")

    def _spawn(self, argv: list[str]) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            argv, env=_python_env(self.home, self.database_url), stdout=self._log, stderr=subprocess.STDOUT
        )

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=20)
        self._proc = None
        if self._log is not None:
            self._log.close()
            self._log = None


class PostgresContainer:
    """A throwaway ``bctest-pg-*`` PostgreSQL container on an ephemeral loopback port."""

    def __init__(self, image: str = POSTGRES_IMAGE) -> None:
        self.image = image
        self.name = random_name("bctest-pg")
        self._password = secrets.token_hex(16)
        self.port: int | None = None

    @property
    def url(self) -> str:
        assert self.port is not None
        return f"postgresql+asyncpg://bugclone:{self._password}@127.0.0.1:{self.port}/bugclone"

    async def start(self) -> None:
        reason = docker_available()
        if reason is not None:
            raise VariantBlocked(reason, "start Docker Desktop / the Docker daemon, or run with --db sqlite")
        if not image_present(self.image) and docker("pull", self.image, timeout=600).returncode != 0:
            raise VariantBlocked(f"image {self.image} is not available", f"docker pull {self.image}")
        run = docker(
            "run",
            "-d",
            "--name",
            self.name,
            "--label",
            DOCKER_LABEL,
            "-e",
            "POSTGRES_USER=bugclone",
            "-e",
            f"POSTGRES_PASSWORD={self._password}",
            "-e",
            "POSTGRES_DB=bugclone",
            "-p",
            "127.0.0.1::5432",
            self.image,
            timeout=120,
        )
        if run.returncode != 0:
            raise VariantBlocked("the PostgreSQL container did not start", "check `docker run` on this host")
        port_out = docker("port", self.name, "5432/tcp", timeout=30).stdout.strip().splitlines()
        try:
            self.port = int(port_out[0].rsplit(":", 1)[1])
        except (IndexError, ValueError) as exc:
            raise VariantBlocked("cannot read the published PostgreSQL port", "check `docker port`") from exc
        deadline = time.monotonic() + PG_START_TIMEOUT_S
        while time.monotonic() < deadline:
            ready = docker("exec", self.name, "pg_isready", "-U", "bugclone", "-d", "bugclone", timeout=30)
            if ready.returncode == 0:
                # pg_isready answers during the init restart; require two consecutive successes.
                await asyncio.sleep(1.0)
                again = docker("exec", self.name, "pg_isready", "-U", "bugclone", "-d", "bugclone", timeout=30)
                if again.returncode == 0:
                    return
            await asyncio.sleep(0.5)
        raise VariantBlocked("PostgreSQL did not become ready in time", f"docker logs {self.name}")

    def version(self) -> str | None:
        out = docker("exec", self.name, "postgres", "--version", timeout=30)
        return out.stdout.strip() or None if out.returncode == 0 else None

    def stop(self) -> None:
        docker("rm", "-f", "-v", self.name, timeout=120)


# ------------------------------------------------------------------------------ seeding
async def _post(
    client: httpx.AsyncClient,
    path: str,
    body: dict[str, Any],
    key: str,
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, Any]:
    """POST one seeding write. A 429 (the API's per-principal rate limit) is retried after its
    ``Retry-After`` with the same idempotency key, at most :data:`SEED_RETRIES` times; any other
    error blocks the variant."""
    for attempt in range(SEED_RETRIES + 1):
        response = await client.post(f"{API}{path}", json=body, headers={"Idempotency-Key": key})
        if response.status_code != 429 or attempt == SEED_RETRIES:
            break
        try:
            wait = float(response.headers.get("Retry-After", "1"))
        except ValueError:
            wait = 1.0
        await sleep(min(max(wait, 0.1), SEED_MAX_WAIT_S))
    if response.status_code >= 300:
        code = response.json().get("error", {}).get("code", "?") if response.content else "?"
        what = path.split("/")[1]
        raise VariantBlocked(f"seeding {what} failed: HTTP {response.status_code} {code}", "see the API log")
    data: dict[str, Any] = response.json()
    return data


async def seed(
    base_url: str, owner_token: str, config: LoadConfig, *, prefix: str = "nfr02", label: str = "NFR-02"
) -> Population:
    """Seed one project, ``config.cases`` cases with a queued run each and one read-only token per client.

    ``prefix`` names the project slug and the idempotency keys, so another benchmark (or a second run
    against the same long-lived stack) seeds its own population instead of replaying this one.
    """
    headers = {"Authorization": f"Bearer {owner_token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=60.0) as client:
        project = await _post(
            client, "/projects", {"name": f"{label} latency", "slug": f"{prefix}-latency"}, f"{prefix}-p"
        )
        population = Population(project_id=project["id"], case_ids=[], run_ids=[])
        semaphore = asyncio.Semaphore(4)

        async def one(index: int) -> None:
            async with semaphore:
                case = await _post(
                    client,
                    f"/projects/{population.project_id}/cases",
                    {
                        "title": f"Synthetic latency case {index:03d}",
                        "description": f"Fictional case created by the {label} latency benchmark.",
                        "idempotency_key": f"{prefix}-case-{index}",
                    },
                    f"{prefix}-case-{index}",
                )
                run = await _post(
                    client,
                    f"/cases/{case['id']}/runs",
                    {"kind": "reproduce", "idempotency_key": f"{prefix}-run-{index}", "reason": f"{label} seed"},
                    f"{prefix}-run-{index}",
                )
                population.case_ids.append(case["id"])
                population.run_ids.append(run["id"])

        await asyncio.gather(*(one(i) for i in range(config.cases)))
        population.case_ids.sort()
        population.run_ids.sort()
        for n in range(config.clients):
            token = await _post(
                client,
                "/tokens",
                {
                    "name": f"{prefix}-client-{n}",
                    "kind": "service",
                    "scopes": ["case:read", "run:read"],
                    "project_ids": [population.project_id],
                    "role": "agent",
                    "expires_in_days": 1,
                },
                f"{prefix}-token-{n}",
            )
            secret = token.get("token") or token.get("plaintext") or token.get("secret")
            if not isinstance(secret, str):
                raise VariantBlocked("the token API returned no secret", "check TokenOut in the API version")
            population.tokens.append(secret)
    return population


# ------------------------------------------------------------------------------ load
Endpoints = tuple[tuple[str, str], ...]


def _paths(population: Population, rng: random.Random, index: int, endpoints: Endpoints = ENDPOINTS) -> tuple[str, str]:
    name, template = endpoints[index % len(endpoints)]
    path = template.format(
        run=rng.choice(population.run_ids), case=rng.choice(population.case_ids), project=population.project_id
    )
    return name, f"{API}{path}"


async def _client(
    base_url: str,
    token: str,
    population: Population,
    config: LoadConfig,
    client_index: int,
    endpoints: Endpoints = ENDPOINTS,
) -> list[Sample]:
    rng = random.Random(config.seed * 1000 + client_index)  # noqa: S311 - reproducible load mix, not secrets
    samples: list[Sample] = []
    interval = 1.0 / config.rate_per_client if config.rate_per_client > 0 else 0.0
    total = config.warmup_per_client + config.requests_per_client
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=config.request_timeout_s) as http:
        start = time.perf_counter() + rng.random() * interval  # spread the clients' phases
        for i in range(total):
            scheduled = start + i * interval
            delay = scheduled - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
            name, path = _paths(population, rng, client_index + i, endpoints)
            began = time.perf_counter()
            try:
                response = await http.get(path)
                await response.aread()
                status = response.status_code
            except httpx.HTTPError:
                status = 0
            elapsed_ms = (time.perf_counter() - began) * 1000.0
            if i >= config.warmup_per_client:
                samples.append(Sample(endpoint=name, ms=elapsed_ms, status=status))
    return samples


async def generate_load(
    base_url: str, population: Population, config: LoadConfig, endpoints: Endpoints = ENDPOINTS
) -> tuple[list[Sample], float]:
    began = time.perf_counter()
    results = await asyncio.gather(
        *(_client(base_url, population.tokens[n], population, config, n, endpoints) for n in range(config.clients))
    )
    wall = time.perf_counter() - began
    return [s for chunk in results for s in chunk], wall


def summarize(samples: list[Sample], wall_s: float) -> dict[str, Any]:
    by_endpoint: dict[str, list[Sample]] = {}
    for sample in samples:
        by_endpoint.setdefault(sample.endpoint, []).append(sample)
    statuses: dict[str, int] = {}
    for sample in samples:
        statuses[str(sample.status)] = statuses.get(str(sample.status), 0) + 1

    def errors(chunk: list[Sample]) -> int:
        return sum(1 for s in chunk if not 200 <= s.status < 300)

    overall = latency_stats((s.ms for s in samples), errors=errors(samples))
    endpoints = {
        name: latency_stats((s.ms for s in chunk), errors=errors(chunk)).model_dump()
        for name, chunk in sorted(by_endpoint.items())
    }
    return {
        "overall": overall.model_dump(),
        "endpoints": endpoints,
        "status_codes": dict(sorted(statuses.items())),
        "wall_s": round(wall_s, 3),
        "throughput_rps": round(len(samples) / wall_s, 2) if wall_s > 0 else None,
    }


def variant_verdict(summary: dict[str, Any], target_ms: float = TARGET_P95_MS) -> tuple[str, str]:
    overall = summary["overall"]
    worst = max(
        (e["p95_ms"] for e in summary["endpoints"].values() if e["p95_ms"] is not None),
        default=overall["p95_ms"],
    )
    if overall["count"] == 0:
        return "FAIL", "no samples were measured"
    if overall["errors"]:
        return "FAIL", f"{overall['errors']} non-2xx/failed request(s)"
    if overall["p95_ms"] <= target_ms and worst <= target_ms:
        return "PASS", f"overall p95 {overall['p95_ms']} ms, worst endpoint p95 {worst} ms <= {target_ms:.0f} ms"
    return "FAIL", f"overall p95 {overall['p95_ms']} ms, worst endpoint p95 {worst} ms > {target_ms:.0f} ms"


# ------------------------------------------------------------------------------ variants
async def run_variant(db: str, config: LoadConfig) -> dict[str, Any]:
    home = short_temp_dir("bcnfr02-")
    postgres: PostgresContainer | None = None
    server: ApiServer | None = None
    info: dict[str, Any] = {"database": db}
    try:
        database_url: str | None = None
        if db == "postgres":
            postgres = PostgresContainer()
            await postgres.start()
            database_url = postgres.url
            info["database_server"] = postgres.version()
            info["database_image"] = postgres.image
        else:
            info["database_server"] = "SQLite (aiosqlite) file in the BugClone home"
        bootstrap(home, database_url)
        owner_token = (home / "token").read_text(encoding="utf-8").strip()
        server = ApiServer(home, database_url)
        await server.start()
        seed_began = time.perf_counter()
        population = await seed(server.base_url, owner_token, config)
        info["seed_s"] = round(time.perf_counter() - seed_began, 3)
        info["population"] = {
            "projects": 1,
            "cases": len(population.case_ids),
            "runs": len(population.run_ids),
            "client_principals": len(population.tokens),
        }
        samples, wall = await generate_load(server.base_url, population, config)
        summary = summarize(samples, wall)
        verdict, reason = variant_verdict(summary)
        info.update({"status": verdict, "reason": reason, **summary})
        return info
    except VariantBlocked as exc:
        info.update({"status": "BLOCKED", "reason": exc.reason, "remediation": exc.remediation})
        return info
    finally:
        if server is not None:
            server.stop()
        if postgres is not None:
            postgres.stop()
        remove_tree(home)


def overall_verdict(variants: list[dict[str, Any]]) -> tuple[str, str]:
    statuses = [v["status"] for v in variants]
    if all(s == "PASS" for s in statuses):
        return "PASS", "every database variant met p95 <= 300 ms without errors"
    if any(s == "FAIL" for s in statuses):
        failed = ", ".join(v["database"] for v in variants if v["status"] == "FAIL")
        return "FAIL", f"target missed on: {failed}"
    if all(s == "BLOCKED" for s in statuses):
        return "BLOCKED", "no variant could run on this host"
    blocked = ", ".join(v["database"] for v in variants if v["status"] == "BLOCKED")
    return "PARTIAL", f"passed where measured; BLOCKED: {blocked}"


async def measure(databases: list[str], config: LoadConfig, *, run_label: str, command: str) -> NfrReport:
    started = now()
    variants = [await run_variant(db, config) for db in databases]
    verdict, reason = overall_verdict(variants)
    return NfrReport(
        requirement="NFR-02",
        title="API latency for status/list/read-metadata endpoints",
        run_label=run_label,
        started_at=started,
        finished_at=now(),
        command=command,
        host=host_facts(probe_docker="postgres" in databases),
        method=[
            "Real API (`python -m bugclone_api serve`, uvicorn) on an ephemeral loopback port, fresh home per "
            "variant; PostgreSQL in a throwaway `bctest-pg-*` container (pinned image) or SQLite.",
            f"Seeded through the REST API: 1 project, {config.cases} cases, one queued reproduce run per case "
            "(no worker, runs stay QUEUED), one service principal per client.",
            f"{config.clients} concurrent clients, {config.warmup_per_client} warm-up + "
            f"{config.requests_per_client} measured GETs each, paced at {config.rate_per_client} req/s per "
            "client (keep-alive connections); endpoint mix rotates over the table below with seeded ids.",
            "Latency = send to full body read (time.perf_counter); percentiles are linearly interpolated; "
            "any non-2xx answer is an error.",
            f"Target (Master NFR-02): p95 <= {TARGET_P95_MS:.0f} ms overall and per endpoint, no errors.",
        ],
        parameters={
            "clients": config.clients,
            "cases": config.cases,
            "requests_per_client": config.requests_per_client,
            "warmup_per_client": config.warmup_per_client,
            "rate_per_client": config.rate_per_client,
            "seed": config.seed,
            "endpoints": [name for name, _ in ENDPOINTS],
            "databases": databases,
        },
        results={"variants": variants},
        verdict=verdict,
        verdict_reason=reason,
        notes=[
            "The load generator runs on the same host as the API and the database, so the numbers include "
            "contention with the client; a separate client host would only lower them.",
            "Uploads, model calls and builds are excluded by NFR-02 and are not part of the mix.",
            "The API's per-principal rate limit (default 20 req/s, burst 120) stays enabled; each client is "
            "its own principal and stays below it.",
            "k6/Locust are not used: this asyncio generator is versioned with the product and produces the same "
            "concurrent-client profile (D1 tool choice, see benchmarks/runner/README.md Decisions).",
        ],
    )


def render_markdown(report: NfrReport) -> str:
    lines = header_markdown(report)
    lines += ["## Results", ""]
    for variant in report.results.get("variants", []):
        lines += [f"### Database: {variant['database']} ({variant.get('database_server') or 'n/a'})", ""]
        lines.append(f"Status: **{variant['status']}** ({variant.get('reason', '')})")
        lines.append("")
        if variant["status"] == "BLOCKED":
            lines += [f"Remediation: {variant.get('remediation', '')}", ""]
            continue
        lines += [
            f"Seeded in {variant.get('seed_s')} s: {dumps(variant.get('population'))}".replace("\n", " "),
            "",
            f"Wall time {variant['wall_s']} s, throughput {variant['throughput_rps']} req/s, "
            f"status codes {variant['status_codes']}.",
            "",
            "| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        rows = [*variant["endpoints"].items(), ("**all endpoints**", variant["overall"])]
        for name, stats in rows:
            lines.append(
                f"| {name} | {stats['count']} | {stats['errors']} | {stats['p50_ms']} | {stats['p95_ms']} | "
                f"{stats['p99_ms']} | {stats['max_ms']} | {stats['mean_ms']} |"
            )
        lines.append("")
    lines += notes_markdown(report.notes)
    return "\n".join(lines)
