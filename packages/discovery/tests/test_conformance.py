# SPDX-License-Identifier: Apache-2.0
"""Cross-profile discovery conformance (Master §21.4 BD-23, §21.10 DT-17).

Every discovery profile the engine certifies has a positive demonstration (the planted defect of the
in-process warehouse replica is found) and a negative one (the fixed replica yields no claim), and every
profile it does not certify is refused explicitly: the campaign reports it as unsupported and the action
gate denies its actions instead of silently running something else.

Certified here: API (REST contract), DB (REST contract + store observation) and event (event scenarios on
top of both). Not certified for this worker: UI crawl, device actions and dependency fault scenarios.
"""

from __future__ import annotations

from typing import Any

import pytest

from bugclone_discovery.actions import ActionValidator
from bugclone_discovery.appmodel import LoadedApp
from bugclone_discovery.bench import run_campaign
from bugclone_discovery.engine import CampaignResult
from bugclone_discovery.replicas import WarehouseReplica
from bugclone_discovery.testing import InProcessSandbox
from bugclone_domain.enums import ActionKind, DiscoveryCapability, FindingStatus
from bugclone_domain.errors import PolicyDeniedError
from bugclone_domain.models.discovery import ActionSpec, DiscoveryBudget, DiscoverySpec

REST = DiscoveryCapability.REST_CONTRACT
STORE = DiscoveryCapability.STORE_OBSERVATION
EVENT = DiscoveryCapability.EVENT_SCENARIOS
CLAIMS = (FindingStatus.CANDIDATE, FindingStatus.NEEDS_ORACLE_REVIEW, FindingStatus.VERIFIED_DEFECT)


def _spec(capabilities: list[DiscoveryCapability], strategies: list[str], **extra: Any) -> DiscoverySpec:
    values: dict[str, Any] = {
        "project_id": "p1",
        "source_ref": "src",
        "actor_profiles": ["buyer", "warehouse_operator"],
        "allowed_capabilities": capabilities,
        "strategies": strategies,
        "budget": DiscoveryBudget(max_episodes=8, max_actions=400),
        "seed": 7,
    }
    values.update(extra)
    return DiscoverySpec(**values)


async def _campaign(app: LoadedApp, spec: DiscoverySpec, **replica: Any) -> CampaignResult:
    result, _ = await run_campaign(app, spec, InProcessSandbox(WarehouseReplica(app, **replica)), campaign_id="c-conf")
    assert result.stop_reason == "completed"
    return result


def _claims(result: CampaignResult, rule_kind: str | None = None) -> dict[str, FindingStatus]:
    return {
        f.violation.invariant_id: f.status
        for f in result.findings
        if f.status in CLAIMS and (rule_kind is None or f.violation.rule_kind == rule_kind)
    }


@pytest.mark.req("BD-23", "DT-17")
async def test_api_profile_finds_a_server_error_and_stays_silent_on_a_healthy_api(warehouse_app: LoadedApp) -> None:
    spec = _spec([REST], ["boundary_values"], budget=DiscoveryBudget(max_episodes=3, max_actions=200))
    positive = await _campaign(warehouse_app, spec, crash_on={"create_order"}, overcommit=False, duplicate_events=False)
    crashes = [f for f in positive.findings if f.violation.rule_kind == "no_server_error"]
    assert crashes and crashes[0].status == FindingStatus.CANDIDATE
    assert crashes[0].violation.operation_id == "create_order"
    negative = await _campaign(warehouse_app, spec, overcommit=False, duplicate_events=False)
    assert _claims(negative) == {}
    limits = " | ".join(negative.unsupported)
    assert "store observation is not enabled" in limits, "the API profile states that it does not read the store"


@pytest.mark.req("BD-23", "DT-17")
async def test_db_profile_finds_the_store_invariant_violation_and_not_on_the_fixed_revision(
    warehouse_app: LoadedApp,
) -> None:
    spec = _spec([REST, STORE], ["model_based", "multi_actor"])
    positive = await _campaign(warehouse_app, spec, duplicate_events=False)
    assert _claims(positive, "store").get("allocation-lte-order-v1") == FindingStatus.CANDIDATE
    negative = await _campaign(warehouse_app, spec, overcommit=False, duplicate_events=False)
    assert _claims(negative) == {}


@pytest.mark.req("BD-23", "DT-17")
async def test_event_profile_finds_the_redelivered_event_and_not_on_an_idempotent_handler(
    warehouse_app: LoadedApp,
) -> None:
    spec = _spec([REST, STORE, EVENT], ["async_fault", "model_based"])
    positive = await _campaign(warehouse_app, spec, overcommit=False)
    assert _claims(positive, "store").get("shipment-idempotency-v1") == FindingStatus.CANDIDATE
    negative = await _campaign(warehouse_app, spec, overcommit=False, duplicate_events=False)
    assert _claims(negative) == {}
    event = ActionSpec(
        action_id="e1",
        actor_id="operator-01",
        kind=ActionKind.EVENT,
        target_handle="rest:shipment_confirmed_event",
        inputs={"path": "/events/shipment-confirmed", "body": {"event_id": "evt-0001", "shipment_id": 1}},
    )
    assert ActionValidator(warehouse_app.model, spec).validate(event) is event
    with pytest.raises(PolicyDeniedError, match="event scenarios are not enabled"):
        ActionValidator(warehouse_app.model, _spec([REST, STORE], ["model_based"])).validate(event)


@pytest.mark.req("BD-23", "DT-17")
async def test_uncertified_ui_device_and_fault_profiles_are_explicitly_unsupported(warehouse_app: LoadedApp) -> None:
    caps = [
        REST,
        DiscoveryCapability.UI_ACTIONS,
        DiscoveryCapability.DEVICE_ACTIONS,
        DiscoveryCapability.FAULT_SCENARIOS,
    ]
    spec = _spec(caps, ["model_based"], budget=DiscoveryBudget(max_episodes=2, max_actions=40))
    result = await _campaign(warehouse_app, spec)
    limits = " | ".join(result.unsupported)
    assert "ui_actions: UI crawl needs a browser-capable runner profile" in limits
    assert "device_actions: no certified adapter is bound to this campaign" in limits
    assert "fault_scenarios: no certified adapter is bound to this campaign" in limits
    validator = ActionValidator(warehouse_app.model, spec)
    fault = ActionSpec(action_id="f1", actor_id="operator-01", kind=ActionKind.FAULT, target_handle="rest:get_order")
    with pytest.raises(PolicyDeniedError, match="fault scenarios need an approved dependency fault profile"):
        validator.validate(fault)
    ui = ActionSpec(action_id="u1", actor_id="operator-01", kind=ActionKind.NAVIGATE, target_handle="ui:/orders")
    with pytest.raises(PolicyDeniedError, match="UI actions are not enabled"):
        ActionValidator(warehouse_app.model, _spec([REST], ["model_based"])).validate(ui)
