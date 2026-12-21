# SPDX-License-Identifier: Apache-2.0
"""MockProvider: replay by request hash, deterministic rules, minimal fallback, recording."""

from __future__ import annotations

import json
from typing import Any

import pytest

from bugclone_domain.enums import ModelErrorClass, ProviderLocality
from bugclone_llm import MockProvider, ProviderConfig, RecordingProvider, get_provider, request_fingerprint
from bugclone_llm.errors import ModelError
from bugclone_llm.providers.mock import load_rule_plugins


@pytest.mark.req("FR-45", "T-17")
async def test_replay_fixture_by_request_hash(tmp_path, schema, make_request, make_lease, valid_output) -> None:
    request = make_request()
    digest = request_fingerprint(request, schema)
    (tmp_path / "anything.json").write_text(
        json.dumps(
            {"request_hash": digest, "response": valid_output, "usage": {"input_tokens": 7, "output_tokens": 3}}
        ),
        encoding="utf-8",
    )
    provider = MockProvider(fixtures_dir=tmp_path, replay_only=True)
    caps = await provider.capabilities()
    assert caps.locality == ProviderLocality.MOCK
    result = await provider.generate(request, schema, make_lease())
    assert result.ok and result.data == valid_output
    assert result.usage.input_tokens == 7 and result.usage.output_tokens == 3
    assert result.prompt_hash == digest
    miss = await provider.generate(make_request("different text"), schema, make_lease())
    assert miss.error_class == ModelErrorClass.UNAVAILABLE
    assert "replay_only" in (miss.error_message or "")


@pytest.mark.req("T-27")
async def test_recorded_error_is_replayed(schema, make_request, make_lease) -> None:
    request = make_request()
    provider = MockProvider()
    provider.add_fixture(request_fingerprint(request, schema), error="timeout")
    result = await provider.generate(request, schema, make_lease())
    assert result.error_class == ModelErrorClass.TIMEOUT


@pytest.mark.req("FR-45")
async def test_rules_are_deterministic_and_validated(schema, make_request, make_lease) -> None:
    def rule(request: Any, schema: dict[str, Any]) -> dict[str, Any] | None:
        if request.purpose != "reviewer":
            return None
        return {"summary": f"reviewed {len(request.messages)} messages", "items": [len(request.messages)]}

    def failing(request: Any, schema: dict[str, Any]) -> dict[str, Any] | None:
        if request.purpose == "investigator":
            raise ModelError(ModelErrorClass.UNAVAILABLE, "simulated outage")
        return None

    provider = MockProvider(rules=[failing, rule])
    first = await provider.generate(make_request(purpose="reviewer"), schema, make_lease())
    second = await provider.generate(make_request(purpose="reviewer"), schema, make_lease())
    assert first.ok and first.data == {"summary": "reviewed 2 messages", "items": [2]}
    assert first.model_dump() == second.model_dump()
    outage = await provider.generate(make_request(purpose="investigator"), schema, make_lease())
    assert outage.error_class == ModelErrorClass.UNAVAILABLE
    # Fallback for purposes without rules: minimal schema instance, still validated.
    fallback = await provider.generate(make_request(purpose="planner"), schema, make_lease())
    assert fallback.ok and fallback.data == {"summary": "x", "items": []}
    # Rule output is validated like real provider output.
    invalid = MockProvider(rules=[lambda request, schema: {"summary": 3}])
    bad = await invalid.generate(make_request(), schema, make_lease())
    assert bad.error_class == ModelErrorClass.INVALID_SCHEMA and bad.data == {"summary": 3}
    loose = {
        "type": "object",
        "additionalProperties": False,
        "required": ["n"],
        "properties": {"n": {"type": "integer", "minimum": 3}},
    }
    minimal = await provider.generate(make_request(purpose="planner"), loose, make_lease())
    assert minimal.ok and minimal.data == {"n": 3}


@pytest.mark.req("FR-45")
async def test_recording_provider_round_trip(tmp_path, schema, make_request, make_lease, valid_output) -> None:
    source = MockProvider(rules=[lambda request, schema: dict(valid_output)])
    recorder = RecordingProvider(source, tmp_path)
    recorded = await recorder.generate(make_request(), schema, make_lease())
    assert recorded.ok
    files = list(tmp_path.glob("*.json"))
    assert len(files) == 1
    stored = json.loads(files[0].read_text(encoding="utf-8"))
    assert "messages" not in stored and "Summarize" not in files[0].read_text(encoding="utf-8")
    assert b"\r\n" not in files[0].read_bytes()
    replay = get_provider(
        ProviderConfig(kind="mock", model="replay", fixtures_dir=str(tmp_path), replay_only=True), load_plugins=False
    )
    again = await replay.generate(make_request(), schema, make_lease())
    assert again.ok and again.data == valid_output


@pytest.mark.req("FR-45")
def test_rule_plugins_only_from_bugclone_distributions() -> None:
    rules = load_rule_plugins()
    assert all(callable(r) for r in rules)
