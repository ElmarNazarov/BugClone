# SPDX-License-Identifier: Apache-2.0
"""AdapterProtocol v1 manifests of the dependency adapters (FP-01, §19.2 support matrix)."""

from __future__ import annotations

from collections.abc import Iterable

from bugclone_domain.enums import SupportLevel
from bugclone_domain.errors import BackendUnavailableError
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport

VERSION = "0.9.0"
HTTP_VIRTUALIZER_IMAGE = "bugclone/http-virtualizer:0.9.0"


def list_dependency_adapters() -> list[AdapterManifest]:
    return [
        AdapterManifest(
            kind="dependency",
            name="http-virtualizer",
            version=VERSION,
            description="Allowlisted stateful HTTP stubs with deterministic clock; record mode with sanitization",
            required_host=["docker"],
            supported_features=[
                "method_path_query_header_body_matching",
                "templated_responses",
                "stateful_sequences",
                "scenario_states",
                "latency_and_jitter",
                "faults_timeout_rate_limit_error_reset",
                "unknown_request_denied_typed_mismatch",
                "journal_and_near_miss_diagnostics",
                "record_mode_sanitized_export",
                "deterministic_clock",
            ],
            unsupported_features=["https_termination", "websocket_stubs", "grpc", "universal_saas_emulation"],
            input_schema_ids=["bugclone.http-stubs.v1"],
            output_schema_ids=["bugclone.http-stubs.v1"],
            required_capabilities=["sandbox_network"],
            resource_estimates={"cpu_cores": 0.25, "memory_mib": 128},
            tested_versions={"python": "3.12", "image": HTTP_VIRTUALIZER_IMAGE},
            trusted=True,
        ),
        AdapterManifest(
            kind="dependency",
            name="fault-proxy",
            version=VERSION,
            description="TCP / HTTP fault proxy for the test network (latency, errors, resets, bandwidth, partitions)",
            required_host=["docker"],
            supported_features=[
                "tcp_latency",
                "tcp_bandwidth",
                "tcp_reset_after_bytes",
                "tcp_timeout_hold",
                "partition_refuse_or_blackhole",
                "http_error_injection",
                "http_duplicate_delivery",
                "runtime_control_api",
                "seeded_probabilities",
            ],
            unsupported_features=["udp", "tls_interception", "production_targets"],
            input_schema_ids=["bugclone.fault-profile.v1"],
            required_capabilities=["sandbox_network"],
            resource_estimates={"cpu_cores": 0.25, "memory_mib": 96},
            tested_versions={"python": "3.12"},
            trusted=True,
        ),
        AdapterManifest(
            kind="dependency",
            name="redis",
            version=VERSION,
            description="Redis key/value/hash/list/set/zset + TTL profile on a dedicated sandbox instance",
            required_host=["docker"],
            supported_features=["seed_commands", "ttl", "key_observation", "flushdb_reset_with_sentinel"],
            unsupported_features=["streams", "modules", "lua_scripts", "cluster_mode", "production_key_export"],
            input_schema_ids=["bugclone.redis-fixture.v1"],
            tested_versions={"redis": "7.4", "image": "redis:7.4-alpine"},
            trusted=True,
        ),
        AdapterManifest(
            kind="dependency",
            name="rabbitmq",
            version=VERSION,
            description="RabbitMQ isolated topology declare / seed / observe / teardown",
            required_host=["docker"],
            supported_features=[
                "namespace_isolation",
                "publisher_confirms",
                "redelivered_flag",
                "event_plan_transport",
            ],
            unsupported_features=["exactly_once_guarantee", "streams", "federation"],
            tested_versions={"rabbitmq": "4.0", "image": "rabbitmq:4.0-alpine"},
            trusted=True,
        ),
        AdapterManifest(
            kind="dependency",
            name="kafka",
            version=VERSION,
            description="Kafka isolated topics, seed with offsets, observe from offsets, per-key order checks",
            required_host=["docker"],
            supported_features=[
                "namespace_isolation",
                "seed_offsets",
                "observe_from_offsets",
                "key_order_check",
                "event_plan_transport",
            ],
            unsupported_features=["exactly_once_guarantee", "transactions", "schema_registry"],
            tested_versions={"kafka": "3.9.0", "image": "apache/kafka:3.9.0"},
            trusted=True,
        ),
        AdapterManifest(
            kind="dependency",
            name="event-oracle",
            version=VERSION,
            description="Event plan runner + oracle: ordering, non-delivery, duplicates/idempotency, time bounds",
            supported_features=[
                "partial_order",
                "non_delivery",
                "duplicate_detection",
                "time_bounds",
                "websocket_transport",
            ],
            unsupported_features=["capture_only_verdicts"],
            trusted=True,
        ),
        AdapterManifest(
            kind="test",
            name="flaky-lab",
            version=VERSION,
            description="Controlled repetitions with seeds/jitter/order and Wilson confidence intervals",
            supported_features=[
                "seeded_attempts",
                "timing_jitter",
                "order_permutation",
                "worker_limits",
                "wilson_interval",
            ],
            unsupported_features=["strict_verification_without_negative_control"],
            trusted=True,
        ),
    ]


def require_capabilities(reports: Iterable[CapabilityReport]) -> None:
    """Raise a typed :class:`BackendUnavailableError` (with remediation) unless every report is usable."""
    for r in reports:
        if r.level not in (SupportLevel.SUPPORTED, SupportLevel.EXPERIMENTAL):
            raise BackendUnavailableError(
                f"{r.component}: {r.detail}", details={"level": r.level.value, "remediation": r.remediation}
            )
