# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from collections.abc import Iterator

import pytest

from bugclone_privacy import report_reserved_email_domains


@pytest.fixture
def reserved_emails_reported() -> Iterator[None]:
    """Report planted addresses even though they use reserved domains (NFR-29: synthetic data only)."""
    with report_reserved_email_domains():
        yield
