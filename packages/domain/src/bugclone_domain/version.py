# SPDX-License-Identifier: Apache-2.0
"""Tool and protocol versions. Protocol versions are independent of the application version."""

from typing import Final

TOOL_VERSION: Final = "0.9.0"
#: Version of the shared contract set (models, enums, schemas). Additive changes bump the minor version;
#: ``packages/domain/README.md`` ("Decisions") lists what each contract version added.
CONTRACTS_VERSION: Final = "0.12"

CASE_SCHEMA: Final = "bugclone.case.v1"
APP_SCHEMA: Final = "bugclone.app.v1"
LAUNCH_SCHEMA: Final = "bugclone.launch.v1"
ORACLE_SCHEMA: Final = "bugclone.oracle.v1"
ORACLE_RESULT_SCHEMA: Final = "bugclone.oracle-result.v1"
CAPSULE_SCHEMA: Final = "bugclone.capsule.v1"
ENGINE_PROTOCOL: Final = "bugclone.engine.v1"
DATASET_SCHEMA: Final = "bugclone.dataset-schema.v1"
FIXTURE_SCHEMA: Final = "bugclone.fixture.v1"
RECEIPT_SCHEMA: Final = "bugclone.execution-receipt.v1"
DISCOVERY_SCHEMA: Final = "bugclone.discovery.v1"
ADAPTER_PROTOCOL: Final = "bugclone.adapter.v1"
EVIDENCE_BUNDLE_SCHEMA: Final = "bugclone.evidence-bundle.v1"
UI_RESULT_SCHEMA: Final = "bugclone.ui-result.v1"
VISUAL_TIMELINE_SCHEMA: Final = "bugclone.visual-timeline.v1"
PORTABILITY_SCHEMA: Final = "bugclone.portability.v1"
FAULT_EVENTS_SCHEMA: Final = "bugclone.fault-events.v1"
LOGICAL_ENTITY_MAP_SCHEMA: Final = "bugclone.logical-entity-map.v1"
COMPOSITE_BARRIER_SCHEMA: Final = "bugclone.composite-barrier.v1"

PROTOCOL_VERSIONS: Final = {
    "case": CASE_SCHEMA,
    "app": APP_SCHEMA,
    "launch": LAUNCH_SCHEMA,
    "oracle": ORACLE_SCHEMA,
    "oracle_result": ORACLE_RESULT_SCHEMA,
    "capsule": CAPSULE_SCHEMA,
    "engine": ENGINE_PROTOCOL,
    "dataset_schema": DATASET_SCHEMA,
    "fixture": FIXTURE_SCHEMA,
    "receipt": RECEIPT_SCHEMA,
    "discovery": DISCOVERY_SCHEMA,
    "adapter": ADAPTER_PROTOCOL,
    "evidence_bundle": EVIDENCE_BUNDLE_SCHEMA,
    "ui_result": UI_RESULT_SCHEMA,
    "visual_timeline": VISUAL_TIMELINE_SCHEMA,
    "portability": PORTABILITY_SCHEMA,
    "fault_events": FAULT_EVENTS_SCHEMA,
    "logical_entity_map": LOGICAL_ENTITY_MAP_SCHEMA,
    "composite_barrier": COMPOSITE_BARRIER_SCHEMA,
}
