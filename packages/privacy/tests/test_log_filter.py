# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import io
import logging

import pytest

from bugclone_privacy import RedactingLogFilter, install_log_redaction, make_canary


def _logger(name: str, flt: logging.Filter) -> tuple[logging.Logger, io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s %(tenant)s"))
    handler.addFilter(flt)
    logger = logging.getLogger(name)
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    return logger, stream


@pytest.mark.req("TH-13", "T-10")
@pytest.mark.usefixtures("reserved_emails_reported")
def test_filter_redacts_message_args_extra_and_exception() -> None:
    canary = make_canary()
    logger, stream = _logger("bctest.redact", RedactingLogFilter(sensitive_values=["Rowena-7781"]))
    try:
        raise RuntimeError(f"db failed for postgresql://app:pw-{canary}@db/app")
    except RuntimeError:
        logger.exception(
            "login %s with Authorization: Bearer %s for %s",
            "ann@mailbox.test",
            "tok_0123456789abcdef",
            "Rowena-7781",
            extra={"tenant": f"t-{canary}"},
        )
    output = stream.getvalue()
    for raw in (canary, "ann@mailbox.test", "tok_0123456789abcdef", "Rowena-7781"):
        assert raw not in output
    assert "[REDACTED:email]" in output
    assert "RuntimeError" in output  # exception type and traceback structure survive


@pytest.mark.req("TH-13")
def test_filter_never_drops_records_and_handles_bad_args() -> None:
    logger, stream = _logger("bctest.badargs", RedactingLogFilter())
    logger.info("value %d %d", 1, extra={"tenant": "t"})  # missing arg
    assert "unformattable" in stream.getvalue()


@pytest.mark.req("TH-13")
def test_install_on_root_handlers_covers_child_loggers() -> None:
    root = logging.getLogger()
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    root.addHandler(handler)
    try:
        flt = install_log_redaction(canaries=["custom-canary-xyz"])
        assert flt in handler.filters
        install_log_redaction()  # idempotent per handler
        assert sum(isinstance(f, RedactingLogFilter) for f in handler.filters) == 1
        child = logging.getLogger("bctest.child.module")
        child.setLevel(logging.INFO)
        child.warning("leaked custom-canary-xyz and password=hunter22")
        out = stream.getvalue()
        assert "custom-canary-xyz" not in out
        assert "hunter22" not in out
    finally:
        root.removeHandler(handler)
