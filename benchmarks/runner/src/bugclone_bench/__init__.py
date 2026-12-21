# SPDX-License-Identifier: Apache-2.0
"""BugCloneBench / BugCloneDiscoveryBench runner (Master spec §14.2-14.3, §19.7, §21.10).

Public entry points:

* ``python -m bugclone_bench run|list|report|validate|micro`` and the console script ``bugclone-bench``;
* :func:`bugclone_bench.loader.load_suite` / :func:`bugclone_bench.loader.load_all_suites`;
* :func:`bugclone_bench.metrics.reproduction_metrics` / :func:`bugclone_bench.metrics.discovery_metrics`;
* :func:`bugclone_bench.gates.evaluate_gates`;
* :func:`bugclone_bench.report.render_markdown` / :class:`bugclone_bench.results.BenchReport`.

Results are measurements of curated, fictional suites only; nothing here simulates a verdict.
"""

from bugclone_bench.version import BENCH_REPORT_SCHEMA, BENCH_SUITE_SCHEMA, BENCH_VERSION

__all__ = ["BENCH_REPORT_SCHEMA", "BENCH_SUITE_SCHEMA", "BENCH_VERSION"]
