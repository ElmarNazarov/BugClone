# SPDX-License-Identifier: Apache-2.0
"""Every rejected upload carries ``reason_code`` (the fine-grained cause) and maps to the shared
``UploadValidation`` with the coarse HTTP class (FR-03, NFR-08). All inputs are synthetic."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pypdf import PdfWriter

from bugclone_domain.enums import ArtifactRole
from bugclone_domain.models.media import UploadValidation
from bugclone_domain.models.policy import UploadLimits
from bugclone_media import ValidationReport, rejection_class, validate_upload, validate_upload_isolated
from bugclone_media.cli import main

LIMITS = UploadLimits()


def _pdf(path: Path, pages: int) -> Path:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=100, height=100)
    with path.open("wb") as fh:
        writer.write(fh)
    return path


def _rejections(tmp_path: Path, synth: SimpleNamespace) -> list[tuple[ValidationReport, str, str]]:
    shot = synth.write(tmp_path, "shot.png", synth.png())
    empty = synth.write(tmp_path, "empty.txt", b"")
    unknown = synth.write(tmp_path, "blob.bin", bytes(range(256)) * 4)
    bad_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../escape.txt", "x")
    pdf = _pdf(tmp_path / "long.pdf", 3)
    return [
        (validate_upload(shot, declared_media_type=None, role=ArtifactRole.PDF, limits=LIMITS),
         "media_type_not_allowed", "unsupported_media"),
        (validate_upload(shot, declared_media_type="application/pdf", role=ArtifactRole.OTHER, limits=LIMITS),
         "declared_type_mismatch", "unsupported_media"),
        (validate_upload(empty, declared_media_type=None, role=ArtifactRole.REPORT_TEXT, limits=LIMITS),
         "empty_file", "invalid"),
        (validate_upload(unknown, declared_media_type=None, role=ArtifactRole.OTHER, limits=LIMITS),
         "unrecognized_format", "unsupported_media"),
        (validate_upload(tmp_path / "missing.png", declared_media_type=None, role=ArtifactRole.SCREENSHOT,
                         limits=LIMITS), "unreadable", "invalid"),
        (validate_upload(bad_zip, declared_media_type=None, role=ArtifactRole.EVIDENCE_BUNDLE, limits=LIMITS),
         "path_traversal", "invalid"),
        (validate_upload(pdf, declared_media_type=None, role=ArtifactRole.PDF,
                         limits=UploadLimits(max_pdf_pages=2)), "too_many_pages", "too_large"),
    ]  # fmt: skip


@pytest.mark.req("FR-03", "NFR-08")
def test_every_rejection_carries_reason_code_and_http_class(tmp_path: Path, synth: SimpleNamespace) -> None:
    for report, fine, coarse in _rejections(tmp_path, synth):
        assert report.ok is False
        assert report.code == report.reason_code == fine
        assert report.rejection_class == coarse == rejection_class(fine)
        shared = report.to_upload_validation()
        assert isinstance(shared, UploadValidation)
        assert (shared.ok, shared.code, shared.reason_code, shared.reason) == (False, coarse, fine, report.reason)


@pytest.mark.req("FR-03", "NFR-08")
def test_pdf_page_limit_comes_from_upload_limits(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path / "three.pdf", 3)
    assert validate_upload(pdf, declared_media_type=None, role=ArtifactRole.PDF, limits=LIMITS).ok
    report = validate_upload(pdf, declared_media_type=None, role=ArtifactRole.PDF, limits=UploadLimits(max_pdf_pages=2))
    assert report.reason_code == "too_many_pages" and "limit is 2" in (report.reason or "")


@pytest.mark.req("FR-03", "TH-06")
def test_accepted_upload_has_no_codes(tmp_path: Path, synth: SimpleNamespace) -> None:
    shot = synth.write(tmp_path, "ok.png", synth.png())
    report = validate_upload(shot, declared_media_type="image/png", role=ArtifactRole.SCREENSHOT, limits=LIMITS)
    assert report.ok and report.code is None and report.reason_code is None and report.rejection_class is None
    shared = report.to_upload_validation()
    assert shared.ok and shared.code is None and shared.reason_code is None
    # A report built from a producer that set only one of the names still carries both.
    legacy = ValidationReport.model_validate({"ok": False, "media_type": "image/png", "code": "corrupt_image"})
    assert legacy.reason_code == "corrupt_image"
    named = ValidationReport(ok=False, media_type="image/png", reason_code="image_too_large")
    assert named.code == "image_too_large" and named.rejection_class == "too_large"
    bare = ValidationReport(ok=False, media_type="image/png")
    assert bare.code == bare.reason_code == "invalid"


@pytest.mark.req("TH-06", "NFR-08")
def test_isolated_validation_failures_carry_reason_code(tmp_path: Path, synth: SimpleNamespace) -> None:
    path = synth.write(tmp_path, "shot.png", synth.png())
    report = validate_upload_isolated(
        path, declared_media_type=None, role=ArtifactRole.SCREENSHOT, limits=LIMITS, timeout_s=0.001
    )
    assert report.reason_code == "decoder_timeout" and report.to_upload_validation().code == "invalid"


@pytest.mark.req("FR-03")
def test_cli_rejections_print_reason_code(
    tmp_path: Path, synth: SimpleNamespace, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    shot = synth.write(tmp_path, "s.png", synth.png())
    assert main(["validate", str(shot), "--role", "pdf"]) == 14
    payload = json.loads(capsysbinary.readouterr().out.decode("utf-8"))
    assert payload["reason_code"] == payload["code"] == "media_type_not_allowed"
    archive = tmp_path / "a.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../x.txt", "x")
    assert main(["extract-zip", str(archive), str(tmp_path / "out")]) == 14
    payload = json.loads(capsysbinary.readouterr().out.decode("utf-8"))
    assert payload["reason_code"] == payload["code"] == "path_traversal"


@pytest.mark.req("FR-03", "T-02")
@settings(max_examples=60, deadline=None)
@given(data=st.binary(min_size=1, max_size=512))
def test_random_bytes_never_reject_without_reason_code(tmp_path_factory: pytest.TempPathFactory, data: bytes) -> None:
    path = tmp_path_factory.mktemp("fuzz") / "upload.bin"
    path.write_bytes(data)
    report = validate_upload(path, declared_media_type=None, role=ArtifactRole.OTHER, limits=LIMITS)
    if not report.ok:
        assert report.reason_code and report.reason_code == report.code
        assert report.to_upload_validation().reason_code == report.reason_code
