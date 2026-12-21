# SPDX-License-Identifier: Apache-2.0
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
from bugclone_domain.models.policy import UploadLimits
from bugclone_media import sniff_media_type, validate_upload, validate_upload_isolated
from bugclone_media.sniff import normalize_media_type

LIMITS = UploadLimits()


@pytest.mark.req("FR-03", "T-02")
@pytest.mark.parametrize(
    ("head", "expected"),
    [
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 16, "image/png"),
        (b"\xff\xd8\xff\xe0\x00\x10JFIF", "image/jpeg"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
        (b"GIF89a\x01\x00", "image/gif"),
        (b"%PDF-1.7\n", "application/pdf"),
        (b"PK\x03\x04\x14\x00", "application/zip"),
        (b"\x1f\x8b\x08\x00", "application/gzip"),
        (b"MZ\x90\x00", "application/x-msdownload"),
        (b"\x7fELF\x02\x01", "application/x-executable"),
        (b'{"log": {"entries": []}}', "application/json"),
        (b'{"a": 1}\n{"a": 2}\n', "application/x-ndjson"),
        (b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", "image/svg+xml"),
        (b"diff --git a/x b/x\n--- a/x\n+++ b/x\n", "text/x-diff"),
        (b"plain words\n", "text/plain"),
        (b"\x00\x01\x02\x03\xfe\xff\x00\x10", "application/octet-stream"),
        (b"", "application/x-empty"),
    ],
)
def test_sniff_by_magic(head: bytes, expected: str) -> None:
    assert sniff_media_type(head, None) == expected


@pytest.mark.req("FR-03", "T-02")
def test_sniff_containers_and_name_hints(synth: SimpleNamespace) -> None:
    assert sniff_media_type(synth.mp4(), None) == "video/mp4"
    assert sniff_media_type(synth.webm(), None) == "video/webm"
    assert sniff_media_type(synth.avi(), None) == "video/x-msvideo"
    assert sniff_media_type(b"a,b\n1,2\n", "data.csv") == "text/csv"
    assert sniff_media_type(b"openapi: 3.0.0\npaths: {}\n", "api.txt") == "application/yaml"
    # file names never override binary magic
    assert sniff_media_type(synth.png(), "evil.csv") == "image/png"
    assert normalize_media_type("image/JPG; charset=binary") == "image/jpeg"


@settings(max_examples=200, deadline=None, database=None)
@given(st.binary(max_size=600), st.one_of(st.none(), st.text(max_size=20)))
@pytest.mark.req("FR-03", "TH-06")
def test_sniff_never_raises(head: bytes, name: str | None) -> None:
    assert isinstance(sniff_media_type(head, name), str)


@pytest.mark.req("FR-03", "NFR-08")
def test_valid_screenshot_metadata(tmp_path: Path, synth: SimpleNamespace) -> None:
    path = synth.write(tmp_path, "shot.png", synth.png(320, 200))
    report = validate_upload(path, declared_media_type="image/png", role=ArtifactRole.SCREENSHOT, limits=LIMITS)
    assert report.ok, report.reason
    assert report.media_type == "image/png"
    assert report.metadata["width"] == 320 and report.metadata["height"] == 200
    assert report.metadata["sniffed_media_type"] == "image/png"
    assert report.truncated is False


@pytest.mark.req("FR-03", "T-02")
def test_invalid_screenshot_mime_rejected(tmp_path: Path, synth: SimpleNamespace) -> None:
    pdf = synth.write(tmp_path, "shot.png", synth.pdf(["hello"]))
    report = validate_upload(pdf, declared_media_type="image/png", role=ArtifactRole.SCREENSHOT, limits=LIMITS)
    assert not report.ok and report.code == "declared_type_mismatch"
    assert "application/pdf" in (report.reason or "")
    report = validate_upload(pdf, declared_media_type=None, role=ArtifactRole.SCREENSHOT, limits=LIMITS)
    assert report.code == "media_type_not_allowed"
    assert "image/png" in (report.reason or "")
    gif = synth.write(tmp_path, "anim.gif", synth.png(fmt="GIF"))
    assert (
        validate_upload(gif, declared_media_type=None, role=ArtifactRole.SCREENSHOT, limits=LIMITS).code
        == "media_type_not_allowed"
    )


@pytest.mark.req("FR-03", "NFR-18", "T-02")
def test_truncated_and_corrupt_images_rejected(tmp_path: Path, synth: SimpleNamespace) -> None:
    data = synth.png(400, 300)
    truncated = synth.write(tmp_path, "cut.png", data[: len(data) // 2])
    report = validate_upload(truncated, declared_media_type=None, role=ArtifactRole.SCREENSHOT, limits=LIMITS)
    assert not report.ok and report.code in ("truncated_image", "corrupt_image")
    garbage = synth.write(tmp_path, "bad.png", b"\x89PNG\r\n\x1a\n" + b"\x00garbage" * 20)
    report = validate_upload(garbage, declared_media_type=None, role=ArtifactRole.SCREENSHOT, limits=LIMITS)
    assert not report.ok and report.code == "corrupt_image"


@pytest.mark.req("NFR-26", "TH-06")
def test_only_allowed_decoders_parse_untrusted_images(tmp_path: Path) -> None:
    from PIL import Image

    from bugclone_media.errors import MediaRejectedError
    from bugclone_media.images import open_image

    icon = tmp_path / "icon.ico"
    Image.new("RGB", (16, 16), (10, 20, 30)).save(icon, format="ICO")
    with Image.open(icon) as probe:  # Pillow itself can decode it ...
        assert probe.format == "ICO"
    with pytest.raises(MediaRejectedError) as excinfo, open_image(icon):  # ... but the media worker never lets it
        pass
    assert excinfo.value.reason_code == "corrupt_image"


@pytest.mark.req("NFR-08", "TH-06")
def test_image_megapixel_limit_checked_before_decode(tmp_path: Path, synth: SimpleNamespace) -> None:
    path = synth.write(tmp_path, "big.png", synth.png(2000, 1100))
    report = validate_upload(
        path, declared_media_type=None, role=ArtifactRole.SCREENSHOT, limits=UploadLimits(max_image_megapixels=2)
    )
    assert not report.ok and report.code == "image_too_large"
    assert "2.2 MP" in (report.reason or "")


@pytest.mark.req("NFR-08", "FR-03")
def test_size_and_empty_limits(tmp_path: Path) -> None:
    empty = tmp_path / "empty.txt"
    empty.write_bytes(b"")
    assert (
        validate_upload(empty, declared_media_type=None, role=ArtifactRole.REPORT_TEXT, limits=LIMITS).code
        == "empty_file"
    )
    big = tmp_path / "big.log"
    big.write_bytes(b"x" * (1024 * 1024 + 1))
    report = validate_upload(big, declared_media_type=None, role=ArtifactRole.LOG, limits=UploadLimits(max_file_mib=1))
    assert report.code == "file_too_large" and "limit is 1 MiB" in (report.reason or "")


@pytest.mark.req("FR-03", "T-02", "TH-06")
def test_executables_and_svg_always_rejected(tmp_path: Path) -> None:
    exe = tmp_path / "a.png"
    exe.write_bytes(b"MZ" + b"\x00" * 200)
    assert (
        validate_upload(exe, declared_media_type=None, role=ArtifactRole.OTHER, limits=LIMITS).code
        == "executable_content"
    )
    svg = tmp_path / "x.svg"
    svg.write_text("<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", encoding="utf-8")
    assert (
        validate_upload(svg, declared_media_type=None, role=ArtifactRole.OTHER, limits=LIMITS).code
        == "executable_content"
    )
    unknown = tmp_path / "blob.bin"
    unknown.write_bytes(bytes(range(256)) * 4)
    assert (
        validate_upload(unknown, declared_media_type=None, role=ArtifactRole.OTHER, limits=LIMITS).code
        == "unrecognized_format"
    )


@pytest.mark.req("FR-03", "NFR-08")
def test_video_duration_limits(tmp_path: Path, synth: SimpleNamespace) -> None:
    ok = synth.write(tmp_path, "clip.mp4", synth.mp4(seconds=12.5))
    report = validate_upload(ok, declared_media_type="video/mp4", role=ArtifactRole.VIDEO, limits=LIMITS)
    assert report.ok, report.reason
    assert report.metadata["duration_s"] == pytest.approx(12.5)
    assert (report.metadata["width"], report.metadata["height"]) == (1280, 720)
    long = synth.write(tmp_path, "long.mp4", synth.mp4(seconds=301))
    report = validate_upload(long, declared_media_type=None, role=ArtifactRole.VIDEO, limits=LIMITS)
    assert report.code == "video_too_long" and "limit is 300s" in (report.reason or "")
    webm = synth.write(tmp_path, "rec.webm", synth.webm(seconds=400))
    assert (
        validate_upload(webm, declared_media_type=None, role=ArtifactRole.VIDEO, limits=LIMITS).code == "video_too_long"
    )
    live = synth.write(tmp_path, "live.webm", synth.webm(with_duration=False))
    report = validate_upload(live, declared_media_type="video/webm", role=ArtifactRole.VIDEO, limits=LIMITS)
    assert report.ok and report.metadata["duration_s"] is None and "duration_note" in report.metadata
    broken = synth.write(tmp_path, "nomoov.mp4", synth.mp4(with_moov=False))
    assert (
        validate_upload(broken, declared_media_type=None, role=ArtifactRole.VIDEO, limits=LIMITS).code
        == "corrupt_video"
    )


@pytest.mark.req("NFR-18", "FR-03")
def test_truncated_video_is_flagged_not_silent(tmp_path: Path, synth: SimpleNamespace) -> None:
    data = synth.mp4(seconds=5)
    path = synth.write(tmp_path, "cut.mp4", data[:-100])
    report = validate_upload(path, declared_media_type=None, role=ArtifactRole.VIDEO, limits=LIMITS)
    assert report.ok and report.truncated is True


@pytest.mark.req("FR-03", "TH-06")
def test_pdf_checks(tmp_path: Path, synth: SimpleNamespace) -> None:
    good = synth.write(tmp_path, "report.pdf", synth.pdf(["page one", "page two"]))
    report = validate_upload(good, declared_media_type="application/pdf", role=ArtifactRole.PDF, limits=LIMITS)
    assert report.ok and report.metadata["pages"] == 2 and report.truncated is False

    js_path = synth.write(
        tmp_path, "js.pdf", synth.pdf(["x"], catalog_extra="/OpenAction << /S /JavaScript /JS (app.alert) >> ")
    )
    report = validate_upload(js_path, declared_media_type=None, role=ArtifactRole.PDF, limits=LIMITS)
    assert report.code == "pdf_active_content" and "/JavaScript" in (report.reason or "")

    enc = PdfWriter()
    enc.add_blank_page(width=200, height=200)
    enc.encrypt("synthetic-password")
    enc_path = tmp_path / "enc.pdf"
    with enc_path.open("wb") as fh:
        enc.write(fh)
    assert (
        validate_upload(enc_path, declared_media_type=None, role=ArtifactRole.PDF, limits=LIMITS).code
        == "encrypted_pdf"
    )

    junk = synth.write(tmp_path, "junk.pdf", b"%PDF-1.4\n" + b"garbage " * 50)
    assert validate_upload(junk, declared_media_type=None, role=ArtifactRole.PDF, limits=LIMITS).code == "corrupt_pdf"


@pytest.mark.req("FR-03", "T-02")
def test_structured_evidence_schema_errors_are_precise(tmp_path: Path, synth: SimpleNamespace) -> None:
    har = synth.write(tmp_path, "net.har", json.dumps(synth.har()))
    report = validate_upload(har, declared_media_type="application/json", role=ArtifactRole.HAR, limits=LIMITS)
    assert report.ok and report.metadata["entries"] == 2 and report.metadata["failed_requests"] == 1
    not_har = synth.write(tmp_path, "x.har", json.dumps({"entries": []}))
    report = validate_upload(not_har, declared_media_type=None, role=ArtifactRole.HAR, limits=LIMITS)
    assert report.code == "invalid_har" and "'log'" in (report.reason or "")
    broken = synth.write(tmp_path, "broken.json", '{"log": {"entries": [}')
    report = validate_upload(broken, declared_media_type=None, role=ArtifactRole.HAR, limits=LIMITS)
    assert report.code == "invalid_har" and "line 1" in (report.reason or "")
    otlp = synth.write(tmp_path, "t.json", json.dumps(synth.otlp()))
    assert validate_upload(otlp, declared_media_type=None, role=ArtifactRole.OTEL_TRACE, limits=LIMITS).ok
    assert (
        validate_upload(otlp, declared_media_type=None, role=ArtifactRole.JAEGER_TRACE, limits=LIMITS).code
        == "invalid_jaeger"
    )
    jaeger = synth.write(tmp_path, "j.json", json.dumps(synth.jaeger()))
    assert validate_upload(jaeger, declared_media_type=None, role=ArtifactRole.JAEGER_TRACE, limits=LIMITS).ok
    sentry = synth.write(tmp_path, "s.json", json.dumps(synth.sentry()))
    assert validate_upload(sentry, declared_media_type=None, role=ArtifactRole.SENTRY_EVENT, limits=LIMITS).ok
    deep = synth.write(tmp_path, "deep.json", "[" * 100_000 + "]" * 100_000)
    assert validate_upload(deep, declared_media_type=None, role=ArtifactRole.HAR, limits=LIMITS).code == "json_too_deep"


@pytest.mark.req("FR-03", "FR-06")
def test_playwright_trace_and_bundles(tmp_path: Path, synth: SimpleNamespace) -> None:
    trace = synth.write(tmp_path, "trace.zip", synth.playwright())
    report = validate_upload(
        trace, declared_media_type="application/zip", role=ArtifactRole.PLAYWRIGHT_TRACE, limits=LIMITS
    )
    assert report.ok and report.metadata["event_count"] > 5
    not_trace = synth.write(tmp_path, "other.zip", synth.playwright(include_trace=False))
    report = validate_upload(not_trace, declared_media_type=None, role=ArtifactRole.PLAYWRIGHT_TRACE, limits=LIMITS)
    assert report.code == "not_a_playwright_trace"
    bundle = {
        "schema_version": "bugclone.evidence-bundle.v1",
        "created_at": "2026-01-02T10:00:00Z",
        "origin_allowlist": ["https://shop.test"],
        "events": [
            {
                "event_id": "e1",
                "relative_ms": 10,
                "type": "network",
                "method": "POST",
                "url_pattern": "/api/ship",
                "status": 500,
            }
        ],
    }
    path = synth.write(tmp_path, ".bugclone-evidence.json", json.dumps(bundle))
    assert validate_upload(path, declared_media_type=None, role=ArtifactRole.EVIDENCE_BUNDLE, limits=LIMITS).ok
    bad = synth.write(tmp_path, "bad-bundle.json", json.dumps({**bundle, "origin_allowlist": []}))
    report = validate_upload(bad, declared_media_type=None, role=ArtifactRole.EVIDENCE_BUNDLE, limits=LIMITS)
    assert report.code == "invalid_evidence_bundle" and "origin_allowlist" in (report.reason or "")


@pytest.mark.req("T-02", "TH-06")
def test_archive_roles_reject_unsafe_archives(tmp_path: Path) -> None:
    path = tmp_path / "src.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("../escape.txt", "x")
    report = validate_upload(path, declared_media_type=None, role=ArtifactRole.SOURCE_SNAPSHOT, limits=LIMITS)
    assert report.code == "path_traversal"
    truncated = tmp_path / "cut.zip"
    truncated.write_bytes(path.read_bytes()[:-30])
    report = validate_upload(truncated, declared_media_type=None, role=ArtifactRole.SOURCE_SNAPSHOT, limits=LIMITS)
    assert report.code == "corrupt_archive"


@pytest.mark.req("FR-03", "TH-06")
def test_yaml_alias_bomb_and_openapi(tmp_path: Path) -> None:
    bomb = "a: &a [x, x]\n" + "".join(
        f"{chr(98 + i)}: &{chr(98 + i)} [*{chr(97 + i)}, *{chr(97 + i)}]\n" for i in range(20)
    )
    bomb += "".join(f"z{i}: [*a, *a, *a, *a, *a]\n" for i in range(20))
    path = tmp_path / "bomb.yaml"
    path.write_text(bomb, encoding="utf-8")
    assert (
        validate_upload(path, declared_media_type=None, role=ArtifactRole.FIXTURE, limits=LIMITS).code
        == "yaml_alias_limit"
    )
    api = tmp_path / "openapi.yaml"
    api.write_text("openapi: 3.1.0\ninfo: {title: t, version: '1'}\npaths:\n  /orders: {}\n", encoding="utf-8")
    report = validate_upload(api, declared_media_type="application/yaml", role=ArtifactRole.OPENAPI, limits=LIMITS)
    assert report.ok and report.metadata["paths"] == 1
    not_api = tmp_path / "other.yaml"
    not_api.write_text("name: x\n", encoding="utf-8")
    assert (
        validate_upload(not_api, declared_media_type=None, role=ArtifactRole.OPENAPI, limits=LIMITS).code
        == "invalid_openapi"
    )


@pytest.mark.req("FR-03")
def test_text_refinement_and_report_encoding(tmp_path: Path) -> None:
    csv_path = tmp_path / "rows"
    csv_path.write_text("id,qty\n1,18\n", encoding="utf-8")
    report = validate_upload(
        csv_path, declared_media_type="text/csv", role=ArtifactRole.REFERENCE_DATASET, limits=LIMITS
    )
    assert report.ok and report.media_type == "text/csv"
    latin = tmp_path / "report.txt"
    latin.write_bytes("Caf\xe9 broke".encode("latin-1"))
    report = validate_upload(latin, declared_media_type=None, role=ArtifactRole.REPORT_TEXT, limits=LIMITS)
    assert report.ok is False and report.code in ("invalid_encoding", "unrecognized_format")


@pytest.mark.req("TH-06", "NFR-08")
def test_isolated_validation_matches_in_process(tmp_path: Path, synth: SimpleNamespace) -> None:
    path = synth.write(tmp_path, "shot.png", synth.png())
    report = validate_upload_isolated(
        path, declared_media_type="image/png", role=ArtifactRole.SCREENSHOT, limits=LIMITS, timeout_s=60
    )
    assert report.ok and report.metadata["width"] == 64
    bad = synth.write(tmp_path, "x.png", b"%PDF-1.4\n")
    report = validate_upload_isolated(
        bad, declared_media_type="image/png", role=ArtifactRole.SCREENSHOT, limits=LIMITS, timeout_s=60
    )
    assert not report.ok and report.code == "declared_type_mismatch"


@pytest.mark.req("TH-06")
def test_isolated_validation_timeout(tmp_path: Path, synth: SimpleNamespace) -> None:
    path = synth.write(tmp_path, "shot.png", synth.png())
    report = validate_upload_isolated(
        path, declared_media_type=None, role=ArtifactRole.SCREENSHOT, limits=LIMITS, timeout_s=0.001
    )
    assert not report.ok and report.code == "decoder_timeout"
