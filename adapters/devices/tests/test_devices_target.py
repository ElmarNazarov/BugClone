# SPDX-License-Identifier: Apache-2.0
"""Pinned device builds and single attempts of device targets (FP-18..20, FT-14..16)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from bugclone_devices.ios import XcuitestResult
from bugclone_devices.models import DeviceSession
from bugclone_devices.target import (
    BuildRefused,
    build_digest,
    command_id,
    install_artifact,
    resolve_build,
    run_attempt,
    session_profile,
)
from bugclone_domain.models.oracle import OracleSpec
from bugclone_domain.models.platform import DeviceBuild, DeviceProfile, DeviceTarget


def _profile(platform: str = "android", **extra: Any) -> DeviceProfile:
    driver = {"android": "uiautomator2", "ios": "xcuitest", "electron": "playwright-electron"}[platform]
    return DeviceProfile(
        profile_id=f"p-{platform}",
        platform=platform,  # type: ignore[arg-type]
        os_version="34",
        app_identifier="com.example.bugclone.app",
        automation_driver=driver,  # type: ignore[arg-type]
        **extra,
    )


@pytest.mark.req("FP-18", "FP-20", "FT-16")
def test_build_digest_covers_files_and_skips_the_electron_runtime(tmp_path: Path) -> None:
    app = tmp_path / "app"
    (app / "node_modules" / "electron").mkdir(parents=True)
    (app / "main.js").write_text("main", encoding="utf-8")
    first = build_digest(app)
    (app / "node_modules" / "electron" / "big.bin").write_bytes(b"runtime")
    assert build_digest(app) == first  # the runtime is a host prerequisite, not part of the build
    (app / "ship.js").write_text("defect", encoding="utf-8")
    assert build_digest(app) != first
    apk = tmp_path / "a.apk"
    apk.write_bytes(b"apk")
    assert build_digest(apk).startswith("sha256:") and len(build_digest(apk)) == 71


@pytest.mark.req("FP-18", "FR-25", "FT-14")
def test_resolve_build_refuses_missing_escaping_and_changed_builds(tmp_path: Path) -> None:
    root = tmp_path / "builds"
    root.mkdir()
    apk = root / "defect.apk"
    apk.write_bytes(b"defect")
    pinned = DeviceBuild(path="defect.apk", sha256=build_digest(apk))
    assert resolve_build(root, pinned).path == apk.resolve()
    with pytest.raises(BuildRefused) as missing:
        resolve_build(root, DeviceBuild(path="other.apk", sha256=pinned.sha256))
    assert missing.value.code == "build_missing"
    apk.write_bytes(b"defect, rebuilt")
    with pytest.raises(BuildRefused) as changed:
        resolve_build(root, pinned)
    assert changed.value.code == "digest_mismatch"
    (tmp_path / "outside.apk").write_bytes(b"defect")
    link = root / "link"
    try:
        link.symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available on this host")
    with pytest.raises(BuildRefused) as escaped:
        resolve_build(root, DeviceBuild(path="link/outside.apk", sha256=pinned.sha256))
    assert escaped.value.code == "build_outside_root"


@pytest.mark.req("FP-18", "FP-19", "FP-20")
def test_device_build_paths_and_xcuitest_targets_are_validated() -> None:
    digest = "sha256:" + "0" * 64
    for bad in ("../x.apk", "/abs/x.apk", "a\\b.apk", "a/../b"):
        with pytest.raises(ValueError):
            DeviceBuild(path=bad, sha256=digest)
    build = DeviceBuild(path="ios/defect", sha256=digest)
    with pytest.raises(ValueError, match="only available for iOS"):
        DeviceTarget(profile=_profile("android"), case_build=build, control_build=build, driver="xcuitest")
    with pytest.raises(ValueError, match="app_bundle and xctestrun"):
        DeviceTarget(profile=_profile("ios"), case_build=build, control_build=build, driver="xcuitest")


@pytest.mark.req("FP-18", "FP-19", "FP-20")
def test_session_profile_and_install_artifact_follow_the_platform(tmp_path: Path) -> None:
    digest = "sha256:" + "0" * 64
    from bugclone_devices.target import ResolvedBuild

    build = DeviceBuild(path="x", sha256=digest)
    resolved = ResolvedBuild(build=build, path=tmp_path / "x", app_bundle=tmp_path / "x" / "A.app")
    electron = DeviceTarget(profile=_profile("electron"), case_build=build, control_build=build)
    assert session_profile(electron, resolved).image_ref == str(tmp_path / "x")
    assert install_artifact(electron, resolved) is None
    android = DeviceTarget(profile=_profile("android"), case_build=build, control_build=build)
    assert install_artifact(android, resolved) == tmp_path / "x"
    ios = DeviceTarget(profile=_profile("ios"), case_build=build, control_build=build)
    assert install_artifact(ios, resolved) == tmp_path / "x" / "A.app"


class _Ios:
    platform = "ios"

    def __init__(self, result: XcuitestResult) -> None:
        self.result = result
        self.calls: list[Path] = []

    async def run_xcuitest(self, session: DeviceSession, xctestrun: Path, *, timeout_s: float) -> XcuitestResult:
        self.calls.append(xctestrun)
        return self.result


@pytest.mark.req("FP-19", "FT-15")
async def test_xcuitest_attempt_becomes_a_command_receipt(tmp_path: Path) -> None:
    from bugclone_devices.target import ResolvedBuild

    digest = "sha256:" + "1" * 64
    build = DeviceBuild(path="ios/defect", sha256=digest, app_bundle="A.app", xctestrun="A.xctestrun")
    target = DeviceTarget(profile=_profile("ios"), case_build=build, control_build=build, driver="xcuitest")
    spec = OracleSpec.model_validate(
        {
            "oracle_id": "ios-total",
            "commands": {"xcuitest": {"command_id": "xcuitest", "argv": ["xcodebuild"], "service": "ios-simulator"}},
            "actions": [{"kind": "command", "command": "xcuitest"}],
            "expected": [
                {
                    "id": "r",
                    "kind": "command_json",
                    "command": "xcuitest",
                    "path": "$.observations.cartTotal",
                    "operator": "eq",
                    "value": "90.00",
                }
            ],
            "reference_failure": {
                "category": "invariant_violation",
                "predicate": "the total differs",
                "failed_check_ids": ["r"],
            },
        }
    )
    assert command_id(spec) == "xcuitest"
    resolved = ResolvedBuild(
        build=build, path=tmp_path, app_bundle=tmp_path / "A.app", xctestrun=tmp_path / "A.xctestrun"
    )
    session = DeviceSession(
        session_id="s1",
        profile_id="p-ios",
        platform="ios",
        device_id="udid",
        app_identifier="x",
        artifacts_dir=tmp_path,
    )
    ok = _Ios(XcuitestResult(exit_code=0, succeeded=True, observations={"cartTotal": "81.00"}))
    receipt = await run_attempt(ok, session, spec, target, resolved, run_id="run-1")  # type: ignore[arg-type]
    assert ok.calls == [tmp_path / "A.xctestrun"]
    assert receipt.run_id == "run-1" and receipt.candidate_hash == digest and receipt.infra.runner_ok
    assert receipt.commands[0].command == "xcuitest"
    assert receipt.commands[0].json_body["observations"] == {"cartTotal": "81.00"}
    broken = _Ios(XcuitestResult(exit_code=65, succeeded=False, infra_error="xcodebuild exited 65 before any test"))
    receipt = await run_attempt(broken, session, spec, target, resolved, run_id="run-1")  # type: ignore[arg-type]
    assert not receipt.infra.runner_ok and receipt.infra.errors
