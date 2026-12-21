# SPDX-License-Identifier: Apache-2.0
"""BugClone shared domain contracts.

This package is the single source of truth for public data contracts (CaseSpec, AppSpec,
OracleSpec, OracleResult, Capsule manifest, engine JSONL protocol, API DTOs, discovery specs)
and for the run/campaign state machines. JSON schemas in ``/schemas`` are generated from it
(``bugclone-export-schemas``) and checked for drift in CI.
"""

from bugclone_domain.version import PROTOCOL_VERSIONS, TOOL_VERSION

__all__ = ["PROTOCOL_VERSIONS", "TOOL_VERSION"]
