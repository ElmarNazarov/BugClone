"""Benchmark backends: a running stack through the SDK, or an embedded API with the orchestrator."""

from bugclone_bench.backends.base import Backend, BenchBlocked
from bugclone_bench.backends.inprocess import InProcessBackend
from bugclone_bench.backends.stack import BENCH_APPROVAL_TYPES, SdkBackend, StackOptions

__all__ = ["BENCH_APPROVAL_TYPES", "Backend", "BenchBlocked", "InProcessBackend", "SdkBackend", "StackOptions"]
