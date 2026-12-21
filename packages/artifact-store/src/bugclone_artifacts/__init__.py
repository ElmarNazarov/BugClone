# SPDX-License-Identifier: Apache-2.0
"""BugClone artifact store: filesystem CAS, S3-compatible store, quarantine -> publish and signed
download tokens (guide §6 ``bugclone_artifacts``; Master FR-04, NFR-08, NFR-25, TH-07)."""

from bugclone_artifacts.access import RESTRICTED_CLASSIFICATIONS, check_read_access
from bugclone_artifacts.errors import (
    ArtifactAccessDeniedError,
    ArtifactNotFoundError,
    DownloadTokenError,
    DownloadTokenExpiredError,
    DownloadTokenInvalidError,
    InvalidIdentifierError,
    PayloadTooLargeError,
    StoragePathTooLongError,
)
from bugclone_artifacts.filesystem import FilesystemCAS, is_path_too_long_error, long_path, translate_path_errors
from bugclone_artifacts.ids import blob_key, quarantine_key
from bugclone_artifacts.s3 import S3CAS
from bugclone_artifacts.settings import ArtifactStoreSettings, coerce_settings, make_store, signing_key
from bugclone_artifacts.tokens import (
    DEFAULT_TTL_S,
    MAX_TTL_S,
    DownloadClaims,
    load_or_create_signing_key,
    sign_download,
    verify_download,
)

__all__ = [
    "DEFAULT_TTL_S",
    "MAX_TTL_S",
    "RESTRICTED_CLASSIFICATIONS",
    "S3CAS",
    "ArtifactAccessDeniedError",
    "ArtifactNotFoundError",
    "ArtifactStoreSettings",
    "DownloadClaims",
    "DownloadTokenError",
    "DownloadTokenExpiredError",
    "DownloadTokenInvalidError",
    "FilesystemCAS",
    "InvalidIdentifierError",
    "PayloadTooLargeError",
    "StoragePathTooLongError",
    "blob_key",
    "check_read_access",
    "coerce_settings",
    "is_path_too_long_error",
    "load_or_create_signing_key",
    "long_path",
    "make_store",
    "quarantine_key",
    "sign_download",
    "signing_key",
    "translate_path_errors",
    "verify_download",
]
