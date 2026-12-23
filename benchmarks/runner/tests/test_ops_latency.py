# SPDX-License-Identifier: Apache-2.0
"""Master §19.7 operational target: metadata and queue read API p95 <= 500 ms at 50 concurrent clients.

Unit tests cover the profiles, the client split over load processes, the verdicts and the report; the
slow test drives the real API (SQLite in a temporary home) with two load generator processes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from bugclone_bench.cli import EXIT_USAGE, main
from bugclone_bench.nfr import api_latency, ops_latency
from bugclone_bench.nfr.common import NfrReport, host_facts, now


def _samples(ms: float, n: int, endpoint: str = "a", status: int = 200) -> list[api_latency.Sample]:
    return [api_latency.Sample(endpoint=endpoint, ms=ms, status=status) for _ in range(n)]


@pytest.mark.req("FP-27")
def test_the_target_and_the_mix_follow_master_19_7() -> None:
    assert ops_latency.TARGET_P95_MS == 500.0
    names = [name for name, _ in ops_latency.ENDPOINTS]
    assert names[: len(api_latency.ENDPOINTS)] == [name for name, _ in api_latency.ENDPOINTS]
    assert any("status=QUEUED" in path for _, path in ops_latency.ENDPOINTS), "queue reads are part of the mix"
    assert not any("download" in path for _, path in ops_latency.ENDPOINTS), "artifact downloads are excluded"
    config = ops_latency.OpsConfig()
    assert config.clients == 50
    assert config.load_config("interactive").rate_per_client == 2.0
    assert config.load_config("saturation").rate_per_client == 0.0, "saturation is a closed loop"
    with pytest.raises(ValueError):
        config.load_config("gentle")


@pytest.mark.req("FP-27")
def test_clients_are_split_evenly_over_the_load_processes() -> None:
    ranges = ops_latency.split_clients(50, 4)
    assert [len(r) for r in ranges] == [13, 13, 12, 12]
    assert [i for r in ranges for i in r] == list(range(50))
    assert ops_latency.split_clients(3, 8) == [range(0, 1), range(1, 2), range(2, 3)]
    assert ops_latency.OpsConfig(clients=5, load_processes=16).processes() == 5
    assert ops_latency.OpsConfig(load_processes=1).processes() == 1


@pytest.mark.req("FP-27")
def test_profile_verdicts_use_the_500_ms_target_per_endpoint_and_count_errors() -> None:
    load = ops_latency.OpsConfig().load_config("saturation")
    ok = ops_latency.profile_result("saturation", load, _samples(400.0, 40), wall_s=2.0)
    assert ok["status"] == "PASS" and ok["error_rate"] == 0.0, "400 ms misses NFR-02 (300) but meets §19.7 (500)"
    slow_endpoint = ops_latency.profile_result(
        "saturation", load, _samples(10.0, 95) + _samples(600.0, 5, endpoint="b"), wall_s=1.0
    )
    assert slow_endpoint["status"] == "FAIL", "every endpoint must meet the target"
    errors = ops_latency.profile_result("saturation", load, _samples(5.0, 99) + _samples(5.0, 1, status=429), 1.0)
    assert errors["status"] == "FAIL" and errors["error_rate"] == 0.01
    assert ops_latency.ACCEPTANCE_PROFILES == ("saturation",), "50 requests in flight decide the verdict"
    assert ok["role"] == "acceptance"
    interactive_ok = dict(ok, profile="interactive", role="informational")
    passed = ops_latency.overall_verdict([interactive_ok, ok])
    assert passed[0] == "PASS"
    slow = ops_latency.profile_result("saturation", load, _samples(700.0, 40), wall_s=2.0)
    verdict, reason = ops_latency.overall_verdict([interactive_ok, slow])
    assert verdict == "FAIL", "the strict closed-loop profile gates the verdict"
    assert reason.startswith("target missed in profile(s): saturation")
    paced_slow = ops_latency.profile_result("interactive", ops_latency.OpsConfig().load_config("interactive"),
                                            _samples(700.0, 40), wall_s=2.0)  # fmt: skip
    assert paced_slow["role"] == "informational"
    verdict, reason = ops_latency.overall_verdict([paced_slow, ok])
    assert verdict == "PASS", "the paced profile is reported, not gated"
    assert "informational profile interactive: p95 700.0 ms" in reason and "ABOVE 500 ms" in reason
    assert ops_latency.overall_verdict([interactive_ok])[0] == "BLOCKED", "the acceptance profile must run"
    assert ops_latency.overall_verdict([])[0] == "BLOCKED"


@pytest.mark.req("FP-27")
def test_the_markdown_report_lists_every_profile_and_endpoint() -> None:
    load = ops_latency.OpsConfig().load_config("interactive")
    samples = [s for name, _ in ops_latency.ENDPOINTS for s in _samples(12.0, 3, endpoint=name)]
    profile = ops_latency.profile_result("interactive", load, samples, wall_s=1.0)
    report = NfrReport(
        requirement="FP-27",
        title=ops_latency.TITLE,
        run_label="unit",
        started_at=now(),
        finished_at=now(),
        command="python -m bugclone_bench nfr ops-latency",
        host=host_facts(probe_docker=False),
        results={"population": {"cases": 1}, "seed_s": 0.1, "profiles": [profile]},
        verdict="PASS",
        verdict_reason="ok",
    )
    text = ops_latency.render_markdown(report)
    assert "### Profile: interactive (2.0 req/s per client; informational profile)" in text
    for name, _ in ops_latency.ENDPOINTS:
        assert f"| {name} |" in text
    assert "| **all endpoints** |" in text


@pytest.mark.req("FP-27")
def test_the_external_stack_needs_a_token_file(tmp_path: Path) -> None:
    import anyio

    target = ops_latency.Target(api_url="http://127.0.0.1:9", token_file=tmp_path / "missing")
    report = anyio.run(
        lambda: ops_latency.measure(target, ops_latency.OpsConfig(), run_label="x", command="python -m bugclone_bench")
    )
    assert report.verdict == "BLOCKED" and "token file" in report.verdict_reason


@pytest.mark.req("FP-27")
def test_ops_latency_cli_rejects_bad_arguments() -> None:
    for argv in (
        ["nfr", "ops-latency", "--profiles", "gentle"],
        ["nfr", "ops-latency", "--clients", "0"],
        ["nfr", "ops-latency", "--load-processes", "0"],
    ):
        with pytest.raises(SystemExit) as exc:
            main(argv)
        assert exc.value.code == EXIT_USAGE


@pytest.mark.slow
@pytest.mark.req("FP-27")
def test_ops_latency_against_the_real_api_with_two_load_processes(tmp_path: Path) -> None:
    code = main(
        [
            "nfr", "ops-latency", "--db", "sqlite", "--clients", "4", "--cases", "6", "--requests", "7",
            "--warmup", "1", "--load-processes", "2", "--out", str(tmp_path), "--label", "ops",
        ]
    )  # fmt: skip
    data: dict[str, Any] = json.loads((tmp_path / "ops.json").read_text(encoding="utf-8"))
    assert data["requirement"] == "FP-27" and data["parameters"]["load_processes"] == 2
    assert data["results"]["population"] == {"projects": 1, "cases": 6, "runs": 6, "client_principals": 4}
    profiles = {p["profile"]: p for p in data["results"]["profiles"]}
    assert set(profiles) == {"interactive", "saturation"}
    for profile in profiles.values():
        assert profile["overall"]["count"] == 28 and profile["overall"]["errors"] == 0, profile["status_codes"]
        assert set(profile["endpoints"]) <= {name for name, _ in ops_latency.ENDPOINTS}
    assert code in (0, 1)
