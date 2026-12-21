# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from bugclone_capsule import build_capsule, inspect_capsule, read_manifest_file, write_bcz
from bugclone_capsule.layout import REQUIRED_FILES
from bugclone_domain.enums import CapsuleVariant, ExportGate, Verdict
from bugclone_domain.errors import ConflictError, PolicyDeniedError, ValidationFailedError
from bugclone_domain.models.capsule import CapsulePrivacy, CapsuleSource, CapsuleVerification
from bugclone_domain.models.oracle import OracleSpec


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.mark.req("FR-36", "FR-38")
def test_build_writes_layout_manifest_and_checksums(capsule_dir: Path) -> None:
    files = _tree(capsule_dir)
    for required in (*REQUIRED_FILES, "manifest.json", "checksums.sha256"):
        assert required in files, required
    assert "tests/negative-control/synthetic-data.sql" in files
    assert "evidence/sanitized-screenshots/order-1.png" in files

    manifest = read_manifest_file(capsule_dir)
    listed = {f.path: f for f in manifest.files}
    assert set(listed) == set(files) - {"manifest.json", "checksums.sha256"}
    assert (
        manifest.oracle_sha256
        == OracleSpec.model_validate(__import__("yaml").safe_load(files["tests/oracle.yaml"])).spec_hash()
    )
    sums = dict(reversed(line.split("  ", 1)) for line in files["checksums.sha256"].decode().splitlines())
    assert set(sums) == set(listed) | {"manifest.json"}
    assert listed["tests/test_api.py"].executable and listed["fixtures/synthetic-data.sql"].executable
    assert listed["app/launch-template.yaml"].executable
    assert not listed["reports/privacy-report.json"].executable
    assert manifest.limitations[0].startswith("Requires an authorized checkout")


@pytest.mark.req("FR-36", "FR-33")
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits are not modelled by Windows ACLs")
def test_built_capsule_files_are_private_to_the_owner(capsule_dir: Path) -> None:
    files = [p for p in capsule_dir.rglob("*") if p.is_file()]
    assert files
    for path in files:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path.relative_to(capsule_dir).as_posix()


@pytest.mark.req("FR-38", "T-17")
def test_readme_documents_expected_result_prerequisites_limitations_license_cleanup(capsule_dir: Path) -> None:
    readme = (capsule_dir / "README.md").read_text(encoding="utf-8")
    for heading in (
        "## Expected result",
        "## Replay",
        "## Prerequisites",
        "## Known limitations",
        "## License and distribution",
        "## Cleanup",
    ):
        assert heading in readme
    assert "bugclone replay" in readme
    assert "No AI model" in readme


@pytest.mark.req("FR-36", "NFR-20")
def test_build_and_bcz_are_deterministic(tmp_path: Path, make_capsule_inputs: Any) -> None:
    a, b = tmp_path / "x" / "a", tmp_path / "y" / "nested" / "b"
    build_capsule(out_dir=a, inputs=make_capsule_inputs())
    build_capsule(out_dir=b, inputs=make_capsule_inputs())
    assert _tree(a) == _tree(b)
    sha_a = write_bcz(a, tmp_path / "a.bcz")
    sha_b = write_bcz(b, tmp_path / "b.bcz")
    assert sha_a == sha_b
    assert (tmp_path / "a.bcz").read_bytes() == (tmp_path / "b.bcz").read_bytes()
    stored_a = write_bcz(a, tmp_path / "a-stored.bcz", compression="store")
    stored_b = write_bcz(b, tmp_path / "b-stored.bcz", compression="store")
    assert stored_a == stored_b != sha_a


@pytest.mark.req("FR-36")
def test_different_inputs_change_archive_hash(tmp_path: Path, make_capsule_inputs: Any) -> None:
    build_capsule(out_dir=tmp_path / "a", inputs=make_capsule_inputs())
    build_capsule(out_dir=tmp_path / "b", inputs=make_capsule_inputs(seed=43))
    assert write_bcz(tmp_path / "a", tmp_path / "a.bcz") != write_bcz(tmp_path / "b", tmp_path / "b.bcz")


@pytest.mark.req("FR-33", "T-10")
@pytest.mark.parametrize("gate", [ExportGate.BLOCKED, ExportGate.NOT_RUN])
def test_build_refuses_when_privacy_gate_not_passed(tmp_path: Path, make_capsule_inputs: Any, gate: ExportGate) -> None:
    with pytest.raises(PolicyDeniedError):
        build_capsule(out_dir=tmp_path / "c", inputs=make_capsule_inputs(privacy=CapsulePrivacy(gate=gate)))
    assert not (tmp_path / "c").exists()


@pytest.mark.req("FR-36", "T-32")
def test_source_reference_must_not_include_source(tmp_path: Path, make_capsule_inputs: Any) -> None:
    with pytest.raises(ValidationFailedError):
        build_capsule(out_dir=tmp_path / "c", inputs=make_capsule_inputs(source_archive=b"tar"))
    with pytest.raises(ValidationFailedError):
        build_capsule(
            out_dir=tmp_path / "d",
            inputs=make_capsule_inputs(source=CapsuleSource(kind="git_revision", commit=None)),
        )


@pytest.mark.req("T-32")
def test_source_included_variant_requires_archive_and_states_requirements(
    tmp_path: Path, make_capsule_inputs: Any
) -> None:
    src = CapsuleSource(kind="git_revision", commit="abc1234", source_included=True, requires_authorized_checkout=False)
    with pytest.raises(ValidationFailedError):
        build_capsule(
            out_dir=tmp_path / "c", inputs=make_capsule_inputs(variant=CapsuleVariant.SOURCE_INCLUDED, source=src)
        )
    manifest = build_capsule(
        out_dir=tmp_path / "d",
        inputs=make_capsule_inputs(variant=CapsuleVariant.SOURCE_INCLUDED, source=src, source_archive=b"\x1f\x8bsrc"),
    )
    assert any(f.role == "source_archive" for f in manifest.files)
    report = inspect_capsule(tmp_path / "d")
    assert report.valid, report.issues
    assert not any("Authorized checkout" in r for r in report.requirements)

    ref = inspect_capsule(_build_default(tmp_path / "e", make_capsule_inputs))
    assert any("Authorized checkout" in r for r in ref.requirements)


def _build_default(out: Path, factory: Any) -> Path:
    build_capsule(out_dir=out, inputs=factory())
    return out


@pytest.mark.req("NFR-10")
def test_payload_cap_is_enforced(tmp_path: Path, make_capsule_inputs: Any) -> None:
    with pytest.raises(ValidationFailedError) as exc:
        build_capsule(out_dir=tmp_path / "c", inputs=make_capsule_inputs(max_payload_bytes=1024))
    assert exc.value.details["max_payload_bytes"] == 1024


@pytest.mark.req("FR-36")
def test_refuses_non_empty_output_dir(tmp_path: Path, inputs: Any) -> None:
    out = tmp_path / "c"
    out.mkdir()
    (out / "existing").write_text("x")
    with pytest.raises(ConflictError):
        build_capsule(out_dir=out, inputs=inputs)


@pytest.mark.req("TH-17", "FR-25")
def test_refuses_verified_claim_without_full_verification(tmp_path: Path, make_capsule_inputs: Any) -> None:
    weak = CapsuleVerification(matched_replays=2, total_replays=3, negative_control="PASS")
    with pytest.raises(ValidationFailedError):
        build_capsule(out_dir=tmp_path / "c", inputs=make_capsule_inputs(verification=weak))
    no_control = CapsuleVerification(matched_replays=3, total_replays=3, negative_control="NOT_RUN")
    with pytest.raises(ValidationFailedError):
        build_capsule(out_dir=tmp_path / "d", inputs=make_capsule_inputs(verification=no_control))
    manifest = build_capsule(
        out_dir=tmp_path / "e", inputs=make_capsule_inputs(verdict=Verdict.FLAKY, verification=weak)
    )
    assert manifest.verdict == Verdict.FLAKY


@pytest.mark.req("FR-11", "T-05")
@pytest.mark.parametrize(
    "service",
    [
        {"name": "api", "privileged": True},
        {"name": "api", "network_mode": "host"},
        {"name": "api", "volumes": ["/var/run/docker.sock:/var/run/docker.sock"]},
        {"name": "api", "volumes": ["/etc:/host-etc:ro"]},
        {"name": "api", "cap_add": ["SYS_ADMIN"]},
        {"name": "api", "security_opt": ["seccomp=unconfined"]},
    ],
)
def test_build_refuses_dangerous_launch_template(tmp_path: Path, make_capsule_inputs: Any, service: dict) -> None:
    with pytest.raises(PolicyDeniedError):
        build_capsule(out_dir=tmp_path / "c", inputs=make_capsule_inputs(launch_template={"services": [service]}))


@pytest.mark.req("FR-36")
def test_launch_template_text_is_kept_verbatim(tmp_path: Path, make_capsule_inputs: Any) -> None:
    text = "services:\n  - name: api\n    role: backend\n"
    build_capsule(out_dir=tmp_path / "c", inputs=make_capsule_inputs(launch_template=text))
    assert (tmp_path / "c" / "app" / "launch-template.yaml").read_text(encoding="utf-8") == text
    with pytest.raises(ValidationFailedError):
        build_capsule(out_dir=tmp_path / "d", inputs=make_capsule_inputs(launch_template="- just\n- a list\n"))


@pytest.mark.req("FR-36")
def test_unsafe_names_rejected_at_input_validation(make_capsule_inputs: Any) -> None:
    with pytest.raises(ValueError):
        make_capsule_inputs(sanitized_screenshots={"../escape.png": b"x"})
    with pytest.raises(ValueError):
        make_capsule_inputs(negative_control_files={"a/b.sql": b"x"})


@pytest.mark.req("FR-38")
def test_manifest_json_is_sorted_and_parseable(capsule_dir: Path) -> None:
    raw = (capsule_dir / "manifest.json").read_text(encoding="utf-8")
    data = json.loads(raw)
    assert raw == json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert data["schema_version"] == "bugclone.capsule.v1"
    assert data["signature"] is None
