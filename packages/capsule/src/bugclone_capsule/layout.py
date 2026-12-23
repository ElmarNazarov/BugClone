# SPDX-License-Identifier: Apache-2.0
"""Capsule directory layout (Master spec §11.1) and path-safety rules shared by build, inspect and extract."""

from __future__ import annotations

import re
from typing import Final, Literal

FileRole = Literal[
    "manifest_doc",
    "app_spec",
    "launch_template",
    "source_lock",
    "source_archive",
    "schema",
    "fixture",
    "negative_fixture",
    "dataset_spec",
    "oracle",
    "test",
    "evidence",
    "report",
    "readme",
    "limitations",
    "other",
]

MANIFEST: Final = "manifest.json"
CHECKSUMS: Final = "checksums.sha256"
README: Final = "README.md"
APP_SPEC: Final = "app/resolved-appspec.yaml"
LAUNCH_TEMPLATE: Final = "app/launch-template.yaml"
SOURCE_LOCK: Final = "app/source.lock.json"
SOURCE_ARCHIVE: Final = "app/source.tar.gz"
DEVICE_TARGET: Final = "app/device-target.json"
SCHEMA_SQL: Final = "fixtures/schema.sql"
FIXTURE_SQL: Final = "fixtures/synthetic-data.sql"
DATASET_SPEC: Final = "fixtures/dataset-spec.json"
ORACLE: Final = "tests/oracle.yaml"
TEST_API: Final = "tests/test_api.py"
TEST_UI: Final = "tests/test_ui.spec.ts"
NEGATIVE_DIR: Final = "tests/negative-control/"
NEGATIVE_FIXTURE: Final = "tests/negative-control/synthetic-data.sql"
NEGATIVE_ORACLE: Final = "tests/negative-control/oracle.json"
NORMALIZED_REFERENCE: Final = "evidence/normalized-reference.json"
REPLAY_RESULTS: Final = "evidence/replay-results.json"
SCREENSHOTS_DIR: Final = "evidence/sanitized-screenshots/"
EXPERIMENTS_DIR: Final = "evidence/experiments/"
REPRODUCTION_REPORT: Final = "reports/reproduction-report.json"
PRIVACY_REPORT: Final = "reports/privacy-report.json"
LIMITATIONS: Final = "reports/limitations.md"

#: Files every capsule must contain (besides the manifest and checksums themselves).
REQUIRED_FILES: Final[tuple[str, ...]] = (
    README,
    APP_SPEC,
    LAUNCH_TEMPLATE,
    SOURCE_LOCK,
    SCHEMA_SQL,
    FIXTURE_SQL,
    ORACLE,
    REPRODUCTION_REPORT,
    PRIVACY_REPORT,
    LIMITATIONS,
)

#: Top-level directories a capsule may contain. Anything else is an unsupported feature.
ALLOWED_TOP_DIRS: Final[frozenset[str]] = frozenset({"app", "fixtures", "tests", "evidence", "reports"})
ALLOWED_ROOT_FILES: Final[frozenset[str]] = frozenset({MANIFEST, CHECKSUMS, README})

#: Files that only the BugClone replay safe runner may execute (inside a sandbox).
EXECUTABLE_PREFIXES: Final[tuple[str, ...]] = ("tests/", "fixtures/")
EXECUTABLE_FILES: Final[frozenset[str]] = frozenset({LAUNCH_TEMPLATE})

_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]{0,127}$")
_SCREENSHOT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}\.(png|jpg|jpeg|webp)$")
_EXTRA_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")
MAX_PATH_LENGTH: Final = 240
MAX_DEPTH: Final = 6
_WINDOWS_RESERVED: Final[frozenset[str]] = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
)


def dir_problem(name: str) -> str | None:
    """Like :func:`path_problem` for a directory entry (``name`` without the trailing slash)."""
    parts = name.split("/")
    if len(parts) >= MAX_DEPTH:
        return "path too deep"
    if parts[0] not in ALLOWED_TOP_DIRS:
        return "unexpected top-level directory"
    return path_problem(name + "/x")


def path_problem(name: str) -> str | None:
    """Return why ``name`` is not a safe capsule-relative path, or ``None`` when it is safe.

    Safe paths are POSIX, relative, at most :data:`MAX_DEPTH` segments, made of portable
    characters only (no drive letters, backslashes, ``..``, ``.``, empty segments, control
    characters or leading dots), so the same archive extracts identically on every host.
    """
    if not name:
        return "empty path"
    if len(name) > MAX_PATH_LENGTH:
        return "path too long"
    if "\\" in name:
        return "backslash in path"
    if name.startswith("/"):
        return "absolute path"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        return "control character in path"
    parts = name.split("/")
    if len(parts) > MAX_DEPTH:
        return "path too deep"
    for part in parts:
        if part in ("", ".", ".."):
            return "path traversal or empty segment"
        if ":" in part:
            return "drive letter or stream separator in path"
        if not _SEGMENT.match(part):
            return "unsupported characters in path segment"
        if part.endswith("."):
            return "trailing dot in path segment"
        if part.split(".")[0].upper() in _WINDOWS_RESERVED:
            return "reserved device name in path"
    if len(parts) == 1 and name not in ALLOWED_ROOT_FILES:
        return "unexpected file at capsule root"
    if len(parts) > 1 and parts[0] not in ALLOWED_TOP_DIRS:
        return "unexpected top-level directory"
    return None


def is_safe_path(name: str) -> bool:
    return path_problem(name) is None


def executable_allowed(path: str) -> bool:
    """Whether a manifest entry may carry ``executable: true``."""
    return path in EXECUTABLE_FILES or path.startswith(EXECUTABLE_PREFIXES)


def default_role(path: str) -> FileRole:
    """Role of a well-known layout path (used for inspection summaries)."""
    fixed: dict[str, FileRole] = {
        README: "readme",
        APP_SPEC: "app_spec",
        LAUNCH_TEMPLATE: "launch_template",
        SOURCE_LOCK: "source_lock",
        SOURCE_ARCHIVE: "source_archive",
        SCHEMA_SQL: "schema",
        FIXTURE_SQL: "fixture",
        DATASET_SPEC: "dataset_spec",
        ORACLE: "oracle",
        TEST_API: "test",
        TEST_UI: "test",
        NORMALIZED_REFERENCE: "evidence",
        REPLAY_RESULTS: "evidence",
        REPRODUCTION_REPORT: "report",
        PRIVACY_REPORT: "report",
        LIMITATIONS: "limitations",
    }
    if path in fixed:
        return fixed[path]
    if path.startswith(NEGATIVE_DIR):
        return "negative_fixture" if path.endswith(".sql") else "test"
    if path.startswith(SCREENSHOTS_DIR) or path.startswith("evidence/"):
        return "evidence"
    if path.startswith("reports/"):
        return "report"
    if path.startswith("fixtures/"):
        return "fixture"
    if path.startswith("tests/"):
        return "test"
    return "other"


def check_screenshot_name(name: str) -> str:
    if not _SCREENSHOT_NAME.match(name):
        raise ValueError(f"invalid sanitized screenshot name: {name!r}")
    return name


def check_leaf_name(name: str) -> str:
    if not _EXTRA_NAME.match(name):
        raise ValueError(f"invalid file name: {name!r}")
    return name
