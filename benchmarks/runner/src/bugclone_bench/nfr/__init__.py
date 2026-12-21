# SPDX-License-Identifier: Apache-2.0
"""Measurement benchmarks for the quantitative NFRs (Master §13.1):

* ``api_latency`` — NFR-02 API read latency at 10 concurrent clients and 100 cases;
* ``dataset_scale`` — NFR-09 small/medium dataset scale through the Rust engine;
* ``engine_speedup`` — NFR-11 Rust vs Python reference at 10k/100k/1M rows.

Each writes an :class:`~bugclone_bench.nfr.common.NfrReport` (JSON + Markdown) with host facts.
"""

from bugclone_bench.nfr.common import NFR_REPORT_SCHEMA, HostFacts, LatencyStats, NfrReport, host_facts

__all__ = ["NFR_REPORT_SCHEMA", "HostFacts", "LatencyStats", "NfrReport", "host_facts"]
