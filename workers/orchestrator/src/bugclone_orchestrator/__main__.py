# SPDX-License-Identifier: Apache-2.0
"""``python -m bugclone_orchestrator``."""

from __future__ import annotations

import sys

from bugclone_orchestrator.cli import main

if __name__ == "__main__":
    sys.exit(main())
