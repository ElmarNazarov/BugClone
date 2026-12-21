# SPDX-License-Identifier: Apache-2.0
"""ASGI entry point: ``uvicorn bugclone_api.main:app --host 127.0.0.1 --port 7460``."""

from __future__ import annotations

from bugclone_api.app import create_app

app = create_app()
