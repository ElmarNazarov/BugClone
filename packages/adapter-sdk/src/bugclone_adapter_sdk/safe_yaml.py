# SPDX-License-Identifier: Apache-2.0
"""Bounded, data-only YAML loading for untrusted snapshot files.

``yaml.safe_load`` never constructs arbitrary objects, but alias expansion can still be abused
("billion laughs") once the document is walked. Documents are therefore size-limited and the number
of alias events is capped before construction.
"""

from __future__ import annotations

from typing import Any

import yaml

from bugclone_adapter_sdk.errors import AdapterLifecycleError

DEFAULT_MAX_BYTES = 256 * 1024
DEFAULT_MAX_ALIASES = 64


def load_yaml_document(
    data: bytes | str,
    *,
    source: str,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_aliases: int = DEFAULT_MAX_ALIASES,
) -> Any:
    """Parse one YAML document. Raises ``AdapterLifecycleError(corrupt_artifact)`` on any problem."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    if len(raw) > max_bytes:
        raise AdapterLifecycleError(
            "corrupt_artifact",
            f"{source}: file is larger than {max_bytes} bytes",
            remediation="keep descriptor files small; large data belongs in referenced artifacts",
        )
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AdapterLifecycleError("corrupt_artifact", f"{source}: not valid UTF-8") from exc
    try:
        aliases = 0
        documents = 0
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(event, yaml.AliasEvent):
                aliases += 1
                if aliases > max_aliases:
                    raise AdapterLifecycleError(
                        "corrupt_artifact", f"{source}: more than {max_aliases} YAML aliases (refused)"
                    )
            elif isinstance(event, yaml.DocumentStartEvent):
                documents += 1
                if documents > 1:
                    raise AdapterLifecycleError("corrupt_artifact", f"{source}: multiple YAML documents")
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark is not None else ""
        raise AdapterLifecycleError("corrupt_artifact", f"{source}: invalid YAML{where}") from None


def load_yaml_mapping(data: bytes | str, *, source: str, **limits: int) -> dict[str, Any]:
    """Like :func:`load_yaml_document` but requires a top-level mapping (``schema_mismatch`` otherwise)."""
    doc = load_yaml_document(data, source=source, **limits)
    if not isinstance(doc, dict):
        raise AdapterLifecycleError("schema_mismatch", f"{source}: top-level YAML value must be a mapping")
    return doc
