# SPDX-License-Identifier: Apache-2.0
"""NFR-11: Rust engine vs the pure-Python reference at 10k / 100k / 1M rows, natively on Linux.

``python -m bugclone_bench nfr engine [--sizes 10000,100000,1000000] [--repeat 3]``

On hosts where Application Control blocks the native engine (and where container mode would add a
``docker run`` to every ``once`` call), the comparison runs entirely inside one Linux container so
both sides are native: a throwaway image ``bctest-nfr-engine:<random>`` is built from the pinned
``python:3.12.12-slim-bookworm`` base plus the release binary copied from the engine image
(``bugclone/engine:dev``) and the host's exact pydantic/PyYAML versions; the repository's
``bugclone_domain`` and ``bugclone_engine`` sources are mounted read-only and
``python -m bugclone_engine.bench --memory`` runs with ``--network none``, a read-only root file
system, no capabilities and ``no-new-privileges``. The image is removed afterwards. Building it
downloads the two wheels from PyPI (build step only; the measurement itself has no network).

The verdict is ``PASS`` when every operation at the largest size reaches the 2x target and every
result agrees with the reference; operations below 2x at smaller sizes are listed, not hidden.
"""

from __future__ import annotations

import json
from importlib import metadata
from typing import Any

from bugclone_bench.nfr.common import (
    DOCKER_LABEL,
    NfrReport,
    docker,
    docker_available,
    header_markdown,
    host_facts,
    image_present,
    notes_markdown,
    now,
    random_name,
    short_temp_dir,
)
from bugclone_bench.paths import repo_root

DEFAULT_SIZES = (10_000, 100_000, 1_000_000)
TARGET = 2.0
BASE_IMAGE = "python:3.12.12-slim-bookworm"
ENGINE_IMAGE = "bugclone/engine:dev"
RUN_TIMEOUT_S = 3600.0
DOCKERFILE = """# Throwaway NFR-11 measurement image (bugclone_bench.nfr.engine_speedup)
FROM {engine_image} AS engine
FROM {base_image}
COPY --from=engine /usr/local/bin/bugclone-engine /usr/local/bin/bugclone-engine
RUN pip install --no-cache-dir --disable-pip-version-check "pydantic=={pydantic}" "pyyaml=={pyyaml}"
USER 65532:65532
"""


class EngineBlocked(Exception):
    def __init__(self, reason: str, remediation: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.remediation = remediation


def build_image(engine_image: str, base_image: str) -> str:
    reason = docker_available()
    if reason is not None:
        raise EngineBlocked(reason, "start Docker Desktop / the Docker daemon")
    if not image_present(engine_image):
        raise EngineBlocked(
            f"engine image {engine_image} not found",
            "build it with `uv run python -m bugclone_engine.build --mode docker`",
        )
    context = short_temp_dir("bcnfr11-")
    tag = f"{random_name('bctest-nfr-engine')}:bench"
    try:
        (context / "Dockerfile").write_text(
            DOCKERFILE.format(
                engine_image=engine_image,
                base_image=base_image,
                pydantic=metadata.version("pydantic"),
                pyyaml=metadata.version("pyyaml"),
            ),
            encoding="utf-8",
            newline="\n",
        )
        build = docker("build", "--label", DOCKER_LABEL, "-t", tag, str(context), timeout=1800)
        if build.returncode != 0:
            raise EngineBlocked(
                "the measurement image could not be built (PyPI or the base image unreachable?)",
                f"check `docker build` and network access for the build step; base image {base_image}",
            )
    finally:
        for child in context.iterdir():
            child.unlink()
        context.rmdir()
    return tag


def run_in_container(tag: str, sizes: tuple[int, ...], repeat: int) -> dict[str, Any]:
    root = repo_root()
    argv = [
        "run",
        "--rm",
        "--network",
        "none",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,size=256m",  # noqa: S108 - tmpfs inside the throwaway container, not a host path
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--memory",
        "12g",
        "--label",
        DOCKER_LABEL,
        "-v",
        f"{root / 'packages' / 'domain' / 'src'}:/opt/bc/domain:ro",
        "-v",
        f"{root / 'packages' / 'engine-bridge' / 'src'}:/opt/bc/engine:ro",
        "-e",
        "PYTHONPATH=/opt/bc/domain:/opt/bc/engine",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
        "-e",
        "BUGCLONE_ENGINE_BIN=/usr/local/bin/bugclone-engine",
        tag,
        "python",
        "-m",
        "bugclone_engine.bench",
        "--sizes",
        ",".join(str(s) for s in sizes),
        "--repeat",
        str(repeat),
        "--memory",
    ]
    proc = docker(*argv, timeout=RUN_TIMEOUT_S)
    try:
        report: dict[str, Any] = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise EngineBlocked(
            f"the benchmark printed no JSON (exit {proc.returncode})",
            "rerun `python -m bugclone_engine.bench` inside the image to see the error",
        ) from exc
    return report


def evaluate(bench: dict[str, Any]) -> tuple[str, str, list[str]]:
    results: list[dict[str, Any]] = list(bench.get("results") or [])
    if bench.get("status") == "BLOCKED" or not results:
        return "BLOCKED", str(bench.get("reason") or "the engine benchmark produced no results"), []
    disagreements = [f"{r['operation']}@{r['rows']}" for r in results if not r.get("agree")]
    largest = max(int(r["rows"]) for r in results)
    below = [
        f"{r['operation']} at {int(r['rows']):,} rows: {float(r['speedup']):.2f}x"
        for r in results
        if not r["meets_target"]
    ]
    at_largest_ok = all(r["meets_target"] for r in results if int(r["rows"]) == largest)
    if disagreements:
        return "FAIL", "Rust and Python disagree on " + ", ".join(disagreements), below
    if at_largest_ok:
        return "PASS", f"every operation at {largest:,} rows reaches >= {TARGET:.0f}x; all results agree", below
    return "FAIL", f"not every operation at {largest:,} rows reaches {TARGET:.0f}x", below


def measure(
    sizes: tuple[int, ...] = DEFAULT_SIZES,
    repeat: int = 3,
    *,
    run_label: str,
    command: str,
    engine_image: str = ENGINE_IMAGE,
    base_image: str = BASE_IMAGE,
) -> NfrReport:
    started = now()
    tag: str | None = None
    bench: dict[str, Any] = {}
    blocked: EngineBlocked | None = None
    try:
        tag = build_image(engine_image, base_image)
        bench = run_in_container(tag, sizes, repeat)
    except EngineBlocked as exc:
        blocked = exc
    finally:
        if tag is not None:
            docker("image", "rm", "-f", tag, timeout=300)
    below: list[str] = []
    if blocked is not None:
        verdict, reason = "BLOCKED", f"{blocked.reason} (remediation: {blocked.remediation})"
    else:
        verdict, reason, below = evaluate(bench)
    notes = [
        "Python and Rust both run natively inside one Linux container (Docker Desktop VM), so neither side pays "
        "a container start per call; the Python side works on already-parsed dictionaries.",
        "rust_process_s is the whole `bugclone-engine once` process on the pre-encoded request (start, read, "
        "parse, graph work, output) and is the NFR-11 metric; rust_roundtrip_s goes through EngineClient.",
    ]
    if below:
        notes.append("Below the 2x target (reported, not hidden): " + "; ".join(below) + ".")
    return NfrReport(
        requirement="NFR-11",
        title="Rust engine speedup over the Python reference (10k / 100k / 1M rows)",
        run_label=run_label,
        started_at=started,
        finished_at=now(),
        command=command,
        host=host_facts(),
        method=[
            f"Throwaway image from {base_image} + the release binary of {engine_image} + host pydantic/PyYAML "
            "versions; repository sources mounted read-only; --network none, read-only root, no capabilities.",
            f"`python -m bugclone_engine.bench --sizes {','.join(str(s) for s in sizes)} --repeat {repeat} --memory` "
            "(median of the repeats; synthetic FK graph of categories/customers/orders/order items).",
            "speedup = python_s / rust_process_s; target >= 2x on large graph operations (Master NFR-11).",
        ],
        parameters={
            "sizes": list(sizes),
            "repeat": repeat,
            "engine_image": engine_image,
            "base_image": base_image,
            "container_platform": bench.get("platform"),
            "container_python": bench.get("python"),
            "engine_version": bench.get("engine_version"),
        },
        results={"bench": bench},
        verdict=verdict,
        verdict_reason=reason,
        notes=notes,
    )


def render_markdown(report: NfrReport) -> str:
    lines = header_markdown(report)
    bench = report.results.get("bench") or {}
    lines += [
        "## Results",
        "",
        f"Container platform: {bench.get('platform', 'n/a')}; Python {bench.get('python', 'n/a')}; "
        f"engine {bench.get('engine_version', 'n/a')}.",
        "",
        "| Rows | Operation | Rust process s | Rust via client s | Python s | Speedup | >= 2x | Agree | "
        "Rust peak RSS | Python peak |",
        "|---:|---|---:|---:|---:|---:|---|---|---:|---:|",
    ]
    for r in bench.get("results") or []:
        rss = r.get("rust_peak_rss_bytes")
        peak = r.get("python_peak_bytes")
        lines.append(
            f"| {int(r['rows']):,} | {r['operation']} | {r['rust_process_s']} | {r['rust_roundtrip_s']} | "
            f"{r['python_s']} | {float(r['speedup']):.2f}x | {'yes' if r['meets_target'] else 'no'} | "
            f"{'yes' if r.get('agree') else 'NO'} | "
            f"{f'{rss / 1024**2:.0f} MiB' if rss else 'n/a'} | {f'{peak / 1024**2:.0f} MiB' if peak else 'n/a'} |"
        )
    lines.append("")
    lines += notes_markdown(report.notes)
    return "\n".join(lines)
