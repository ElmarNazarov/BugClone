# SPDX-License-Identifier: Apache-2.0
"""Test plans with a native device target (FP-18..20; contract added in 0.14)."""

from __future__ import annotations

import pytest

from bugclone_domain.models.oracle import TestPlan
from bugclone_domain.models.platform import DeviceTarget

DIGEST = "sha256:" + "a" * 64
ORACLE = {
    "oracle_id": "native-ship-quantity",
    "actions": [{"kind": "ui", "steps": [{"action": "goto", "url": "/"}]}],
    "expected": [{"id": "rule-1", "kind": "ui_text", "target": {"testid": "status"}, "equals": "Shipped: 3"}],
    "reference_failure": {"category": "ui_state", "predicate": "wrong quantity", "failed_check_ids": ["rule-1"]},
}
TARGET = {
    "profile": {
        "profile_id": "native-defect-android",
        "platform": "android",
        "os_version": "34",
        "app_identifier": "com.example.bugclone.warehouse",
        "automation_driver": "uiautomator2",
    },
    "case_build": {"path": "android/defect.apk", "sha256": DIGEST},
    "control_build": {"path": "android/fixed.apk", "sha256": DIGEST},
}


@pytest.mark.req("FP-18", "FR-21")
def test_plan_hash_is_unchanged_without_a_device_and_covers_the_device_target() -> None:
    plain = TestPlan.model_validate({"plan_id": "p", "case_id": "c", "oracle": ORACLE})
    assert "device" not in plain.model_dump(mode="json")
    with_device = TestPlan.model_validate({"plan_id": "p", "case_id": "c", "oracle": ORACLE, "device": TARGET})
    assert isinstance(with_device.device, DeviceTarget)
    assert with_device.spec_hash() != plain.spec_hash()
    other = dict(TARGET, control_build={"path": "android/fixed.apk", "sha256": "sha256:" + "b" * 64})
    changed = TestPlan.model_validate({"plan_id": "p", "case_id": "c", "oracle": ORACLE, "device": other})
    assert changed.spec_hash() != with_device.spec_hash()  # the approval covers the pinned build digests


@pytest.mark.req("FP-18")
def test_device_build_digest_must_be_a_sha256() -> None:
    bad = dict(TARGET, case_build={"path": "android/defect.apk", "sha256": "md5:abc"})
    with pytest.raises(ValueError):
        DeviceTarget.model_validate(bad)
