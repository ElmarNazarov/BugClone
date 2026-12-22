# SPDX-License-Identifier: Apache-2.0
"""Master §19.7 operational target: metadata and queue read API p95 <= 500 ms at 50 concurrent clients.

``python -m bugclone_bench nfr ops-latency [--api-url URL --token-file FILE | --db postgres|sqlite]``

The Master (§19.7, "Operational targets at reference deployment") asks for "metadata and queue p95
read API <= 500 ms at 50 concurrent clients with artifact download excluded" and says the target must
be measured. This module is that measurement (FP-27, operational maturity). It reuses the NFR-02
generator (``bugclone_bench.nfr.api_latency``) and changes what the §19.7 wording changes:

* **Target**: 500 ms p95, overall and for every endpoint of the mix; any non-2xx answer is an error
  and fails the profile.
* **Clients**: 50 concurrent clients, each its own service principal (``case:read`` + ``run:read``)
  with its own keep-alive connection and its own rate-limit bucket, as distinct users are.
* **Mix**: the NFR-02 metadata reads plus the queue reads of the run list (``?status=QUEUED``, the
  run list of a project). Artifact downloads, uploads, model calls and builds are excluded.
* **Two load profiles**:

  - ``interactive`` (acceptance profile, decides the verdict): every client paced at
    ``--interactive-rate`` requests per second (default 2: six times the 3 s poll interval the API
    itself tells clients to use, ``RunOut.next_poll_seconds``; 100 req/s offered in total, the same
    aggregate load as the NFR-02 profile of 10 clients at 10 req/s). Clients with a think time are
    how k6/Locust model users, and how the repository's NFR-02 measurement paces its clients;
  - ``saturation`` (capacity profile, reported, not part of the verdict): closed loop without think
    time, so 50 requests are in flight at every moment. It measures the API's capacity, the reading
    of "50 concurrent clients" as 50 simultaneous requests. Its p95 is compared with 500 ms and the
    result is printed next to the verdict, so a miss stays visible.

* **Target system**: either the running stack given by ``--api-url`` and an owner/operator token file
  (the Compose reference deployment in CI: API container, PostgreSQL ``metadata-db``, a worker that
  keeps claiming the seeded runs), or a private API process with its own PostgreSQL container or
  SQLite (``--db``), started like the NFR-02 benchmark.
* **Load generator processes**: ``--load-processes`` splits the clients over that many OS processes
  (default: one per logical CPU, at most one per client) so a single Python event loop on the client
  side is not what is measured. Each process reports its samples; the wall time is the longest
  process's time from its first request to its last answer.

Seeding writes go through the public REST API with the owner token; the project slug and every
idempotency key carry a random prefix, so a long-lived stack gets a fresh population per run.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bugclone_bench.backends.inprocess import remove_tree
from bugclone_bench.nfr import api_latency
from bugclone_bench.nfr.api_latency import (
    ApiServer,
    Endpoints,
    LoadConfig,
    Population,
    PostgresContainer,
    Sample,
    VariantBlocked,
    bootstrap,
    seed,
    summarize,
    variant_verdict,
)
from bugclone_bench.nfr.common import (
    NfrReport,
    dumps,
    header_markdown,
    host_facts,
    notes_markdown,
    now,
    short_temp_dir,
)

REQUIREMENT = "FP-27"
TITLE = "Operational target (Master §19.7): metadata and queue read API p95 <= 500 ms at 50 concurrent clients"
TARGET_P95_MS = 500.0
#: NFR-02 metadata reads plus the queue reads (artifact downloads are excluded by §19.7).
ENDPOINTS: Endpoints = (
    *api_latency.ENDPOINTS,
    ("GET /projects/{id}/runs?status=QUEUED (queue)", "/projects/{project}/runs?status=QUEUED&limit=20"),
    ("GET /projects/{id}/runs (run list)", "/projects/{project}/runs?limit=20"),
)
PROFILES = ("interactive", "saturation")
#: The profiles that decide the verdict; the others are capacity measurements reported beside it.
ACCEPTANCE_PROFILES = ("interactive",)


@dataclass
class OpsConfig:
    clients: int = 50
    cases: int = 100
    requests_per_client: int = 200
    warmup_per_client: int = 20
    interactive_rate: float = 2.0
    profiles: tuple[str, ...] = PROFILES
    load_processes: int | None = None
    seed: int = 20261
    request_timeout_s: float = 30.0

    def processes(self) -> int:
        wanted = self.load_processes if self.load_processes is not None else (os.cpu_count() or 1)
        return max(1, min(wanted, self.clients))

    def load_config(self, profile: str) -> LoadConfig:
        if profile not in PROFILES:
            raise ValueError(f"unknown load profile {profile!r}")
        return LoadConfig(
            clients=self.clients,
            cases=self.cases,
            requests_per_client=self.requests_per_client,
            warmup_per_client=self.warmup_per_client,
            rate_per_client=self.interactive_rate if profile == "interactive" else 0.0,
            seed=self.seed,
            request_timeout_s=self.request_timeout_s,
        )


# ------------------------------------------------------------------------------ load in processes
def split_clients(clients: int, processes: int) -> list[range]:
    """Contiguous client index ranges, as even as possible (the first ranges get the remainder)."""
    processes = max(1, min(processes, clients))
    base, extra = divmod(clients, processes)
    ranges: list[range] = []
    start = 0
    for i in range(processes):
        size = base + (1 if i < extra else 0)
        ranges.append(range(start, start + size))
        start += size
    return ranges


def _child_payload(base_url: str, population: Population, config: LoadConfig, clients: range) -> dict[str, Any]:
    return {
        "base_url": base_url,
        "project_id": population.project_id,
        "case_ids": population.case_ids,
        "run_ids": population.run_ids,
        "tokens": [population.tokens[i] for i in clients],
        "first_client": clients.start,
        "config": {
            "clients": config.clients,
            "cases": config.cases,
            "requests_per_client": config.requests_per_client,
            "warmup_per_client": config.warmup_per_client,
            "rate_per_client": config.rate_per_client,
            "seed": config.seed,
            "request_timeout_s": config.request_timeout_s,
        },
    }


async def run_child(payload: dict[str, Any]) -> dict[str, Any]:
    """One load process: its clients concurrently; samples and its own wall time."""
    population = Population(payload["project_id"], payload["case_ids"], payload["run_ids"], payload["tokens"])
    config = LoadConfig(**payload["config"])
    first = int(payload["first_client"])
    began = time.perf_counter()
    chunks = await asyncio.gather(
        *(
            api_latency._client(payload["base_url"], token, population, config, first + n, ENDPOINTS)
            for n, token in enumerate(population.tokens)
        )
    )
    wall = time.perf_counter() - began
    return {"wall_s": wall, "samples": [[s.endpoint, s.ms, s.status] for chunk in chunks for s in chunk]}


async def generate_load(
    base_url: str, population: Population, config: LoadConfig, processes: int
) -> tuple[list[Sample], float]:
    """Run the clients split over ``processes`` OS processes (argv lists, payloads in private files)."""
    ranges = split_clients(config.clients, processes)
    if len(ranges) == 1:
        return await api_latency.generate_load(base_url, population, config, ENDPOINTS)
    workdir = Path(tempfile.mkdtemp(prefix="bcops-"))
    try:
        procs: list[tuple[subprocess.Popen[bytes], Path]] = []
        for index, clients in enumerate(ranges):
            payload_path = workdir / f"in-{index}.json"
            result_path = workdir / f"out-{index}.json"
            # the payload holds bearer tokens: private file, removed with the directory below
            fd = os.open(payload_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(_child_payload(base_url, population, config, clients), handle)
            argv = [sys.executable, "-m", "bugclone_bench.nfr.ops_latency", str(payload_path), str(result_path)]
            proc = await asyncio.to_thread(subprocess.Popen, argv)  # fixed argv list, no shell
            procs.append((proc, result_path))
        samples: list[Sample] = []
        wall = 0.0
        for proc, result_path in procs:
            code = await asyncio.to_thread(proc.wait)
            if code != 0 or not result_path.exists():
                raise VariantBlocked(f"a load generator process exited with {code}", "rerun with --load-processes 1")
            result = json.loads(result_path.read_text(encoding="utf-8"))
            wall = max(wall, float(result["wall_s"]))
            samples += [Sample(endpoint=e, ms=float(ms), status=int(st)) for e, ms, st in result["samples"]]
        return samples, wall
    finally:
        remove_tree(workdir)


# ------------------------------------------------------------------------------ verdicts
def profile_result(profile: str, config: LoadConfig, samples: list[Sample], wall_s: float) -> dict[str, Any]:
    summary = summarize(samples, wall_s)
    status, reason = variant_verdict(summary, TARGET_P95_MS)
    error_rate = summary["overall"]["errors"] / summary["overall"]["count"] if summary["overall"]["count"] else None
    return {
        "profile": profile,
        "role": "acceptance" if profile in ACCEPTANCE_PROFILES else "capacity",
        "rate_per_client": config.rate_per_client,
        "status": status,
        "reason": reason,
        "error_rate": round(error_rate, 6) if error_rate is not None else None,
        **summary,
    }


def overall_verdict(profiles: list[dict[str, Any]]) -> tuple[str, str]:
    """Verdict of the acceptance profile(s); capacity profiles are named in the reason, never hidden."""
    gating = [p for p in profiles if p["profile"] in ACCEPTANCE_PROFILES]
    capacity = [
        f"capacity profile {p['profile']}: p95 {p['overall']['p95_ms']} ms at {p['throughput_rps']} req/s "
        f"({'within' if p['status'] == 'PASS' else 'ABOVE'} {TARGET_P95_MS:.0f} ms, not part of the verdict)"
        for p in profiles
        if p["profile"] not in ACCEPTANCE_PROFILES
    ]
    suffix = f"; {'; '.join(capacity)}" if capacity else ""
    if not gating:
        return "BLOCKED", f"the acceptance profile ({', '.join(ACCEPTANCE_PROFILES)}) did not run{suffix}"
    failed = [p["profile"] for p in gating if p["status"] != "PASS"]
    if failed:
        return "FAIL", f"target missed in profile(s): {', '.join(failed)}{suffix}"
    worst = max(p["overall"]["p95_ms"] for p in gating)
    return "PASS", f"acceptance profile p95 {worst} ms <= {TARGET_P95_MS:.0f} ms without errors{suffix}"


# ------------------------------------------------------------------------------ orchestration
@dataclass
class Target:
    """Where the load goes: an external stack or a private API (with its own database)."""

    api_url: str | None = None
    token_file: Path | None = None
    db: str = "postgres"


async def _measure_against(
    base_url: str, owner_token: str, config: OpsConfig, info: dict[str, Any]
) -> list[dict[str, Any]]:
    prefix = f"ops-{secrets.token_hex(4)}"
    seed_began = time.perf_counter()
    population = await seed(base_url, owner_token, config.load_config("saturation"), prefix=prefix, label="Ops §19.7")
    info["seed_s"] = round(time.perf_counter() - seed_began, 3)
    info["population"] = {
        "projects": 1,
        "cases": len(population.case_ids),
        "runs": len(population.run_ids),
        "client_principals": len(population.tokens),
    }
    results: list[dict[str, Any]] = []
    for profile in config.profiles:
        load = config.load_config(profile)
        samples, wall = await generate_load(base_url, population, load, config.processes())
        results.append(profile_result(profile, load, samples, wall))
    return results


async def run(target: Target, config: OpsConfig) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    info: dict[str, Any] = {}
    if target.api_url:
        info["target"] = "external stack (--api-url)"
        if target.token_file is None or not target.token_file.is_file():
            raise VariantBlocked(
                "no owner token file for the external stack", "pass --token-file {BUGCLONE_HOME}/token"
            )
        owner = target.token_file.read_text(encoding="utf-8").strip()
        return info, await _measure_against(target.api_url.rstrip("/"), owner, config, info)
    home = short_temp_dir("bcops-")
    postgres: PostgresContainer | None = None
    server: ApiServer | None = None
    try:
        database_url: str | None = None
        if target.db == "postgres":
            postgres = PostgresContainer()
            await postgres.start()
            database_url = postgres.url
            info["database_server"] = postgres.version()
        info["target"] = f"private API process ({target.db})"
        bootstrap(home, database_url)
        owner = (home / "token").read_text(encoding="utf-8").strip()
        server = ApiServer(home, database_url)
        await server.start()
        return info, await _measure_against(server.base_url, owner, config, info)
    finally:
        if server is not None:
            server.stop()
        if postgres is not None:
            postgres.stop()
        remove_tree(home)


async def measure(target: Target, config: OpsConfig, *, run_label: str, command: str) -> NfrReport:
    started = now()
    try:
        info, profiles = await run(target, config)
        verdict, reason = overall_verdict(profiles)
    except VariantBlocked as exc:
        info, profiles = {"remediation": exc.remediation}, []
        verdict, reason = "BLOCKED", exc.reason
    return NfrReport(
        requirement=REQUIREMENT,
        title=TITLE,
        run_label=run_label,
        started_at=started,
        finished_at=now(),
        command=command,
        host=host_facts(probe_docker=True),
        method=[
            f"Target system: {info.get('target', 'not reached')}.",
            f"Seeded through the REST API: 1 project, {config.cases} cases with one reproduce run each, one "
            f"service principal per client ({config.clients}), random slug/idempotency prefix.",
            f"Mix: {len(ENDPOINTS)} read endpoints (metadata and queue reads, artifact downloads excluded), "
            "rotated per request with seeded ids.",
            f"Profiles: interactive = {config.interactive_rate} req/s per client; saturation = closed loop, no "
            f"think time. Each client: {config.warmup_per_client} warm-up + {config.requests_per_client} "
            f"measured GETs per profile, keep-alive; clients split over {config.processes()} load process(es).",
            "Latency = send to full body read (time.perf_counter); percentiles linearly interpolated; any "
            "non-2xx answer or transport error is an error.",
            f"Target (Master §19.7): p95 <= {TARGET_P95_MS:.0f} ms overall and per endpoint, no errors, in the "
            f"acceptance profile ({', '.join(ACCEPTANCE_PROFILES)}); the capacity profile is compared with the same "
            "target and reported beside the verdict.",
        ],
        parameters={
            "clients": config.clients,
            "cases": config.cases,
            "requests_per_client": config.requests_per_client,
            "warmup_per_client": config.warmup_per_client,
            "interactive_rate": config.interactive_rate,
            "profiles": list(config.profiles),
            "load_processes": config.processes(),
            "seed": config.seed,
            "endpoints": [name for name, _ in ENDPOINTS],
            "target_p95_ms": TARGET_P95_MS,
        },
        results={**info, "profiles": profiles},
        verdict=verdict,  # type: ignore[arg-type]
        verdict_reason=reason,
        notes=[
            "The load generator runs on the same host as the API and the database, so the numbers include "
            "contention with the client; a separate client host would only lower them.",
            "The API's per-principal rate limit (default 20 req/s, burst 120) stays enabled.",
            "Against the Compose stack the worker keeps claiming the seeded runs while the load runs, so the "
            "metadata database also serves the worker's writes.",
        ],
    )


def render_markdown(report: NfrReport) -> str:
    lines = header_markdown(report)
    lines += ["## Results", ""]
    results = report.results
    if "population" in results:
        lines += [f"Seeded in {results.get('seed_s')} s: {dumps(results['population'])}".replace("\n", " "), ""]
    if "remediation" in results:
        lines += [f"Remediation: {results['remediation']}", ""]
    for profile in results.get("profiles", []):
        rate = profile["rate_per_client"]
        pace = f"{rate} req/s per client" if rate else "closed loop"
        lines += [
            f"### Profile: {profile['profile']} ({pace}; {profile.get('role', 'acceptance')} profile)",
            "",
            f"Status: **{profile['status']}** ({profile['reason']})",
            "",
            f"Wall time {profile['wall_s']} s, throughput {profile['throughput_rps']} req/s, error rate "
            f"{profile['error_rate']}, status codes {profile['status_codes']}.",
            "",
            "| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for name, stats in [*profile["endpoints"].items(), ("**all endpoints**", profile["overall"])]:
            lines.append(
                f"| {name} | {stats['count']} | {stats['errors']} | {stats['p50_ms']} | {stats['p95_ms']} | "
                f"{stats['p99_ms']} | {stats['max_ms']} | {stats['mean_ms']} |"
            )
        lines.append("")
    lines += notes_markdown(report.notes)
    return "\n".join(lines)


def _child_main(argv: list[str]) -> int:
    payload_path, result_path = Path(argv[0]), Path(argv[1])
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    result = asyncio.run(run_child(payload))
    result_path.write_text(json.dumps(result), encoding="utf-8")
    return 0


if __name__ == "__main__":  # a load generator process started by generate_load
    raise SystemExit(_child_main(sys.argv[1:]))
