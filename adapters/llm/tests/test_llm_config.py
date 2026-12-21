# SPDX-License-Identifier: Apache-2.0
"""Provider configuration, key references, locality and the default egress scanner."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bugclone_domain.enums import ModelErrorClass, ProviderLocality
from bugclone_domain.errors import ValidationFailedError
from bugclone_llm import DefaultEgressScanner, ProviderConfig, config_from_env, locality_for_url
from bugclone_llm.errors import ModelError
from bugclone_llm.schema_tools import is_strict_compatible, parse_json_object
from bugclone_llm.secrets import resolve_api_key


@pytest.mark.req("FR-45")
def test_default_is_mock_without_egress() -> None:
    config = config_from_env({})
    assert config.kind == "mock"
    assert config.locality() == ProviderLocality.MOCK
    assert "no network egress" in config.destination()


@pytest.mark.req("FR-45")
def test_env_configuration_requires_model_for_real_providers() -> None:
    with pytest.raises(ValidationFailedError) as excinfo:
        config_from_env({"BUGCLONE_LLM_PROVIDER": "anthropic", "BUGCLONE_LLM_API_KEY_REF": "env:ANTHROPIC_KEY"})
    assert "BUGCLONE_LLM_MODEL" in excinfo.value.message
    config = config_from_env(
        {
            "BUGCLONE_LLM_PROVIDER": "anthropic",
            "BUGCLONE_LLM_MODEL": "whatever-the-operator-configured",
            "BUGCLONE_LLM_API_KEY_REF": "env:ANTHROPIC_KEY",
            "BUGCLONE_LLM_TIMEOUT_S": "30",
        }
    )
    assert config.model == "whatever-the-operator-configured"
    assert config.timeout_s == 30
    assert config.locality() == ProviderLocality.REMOTE
    with pytest.raises(ValidationFailedError):
        config_from_env({"BUGCLONE_LLM_PROVIDER": "gemini", "BUGCLONE_LLM_MODEL": "m"})


@pytest.mark.req("FR-45", "TH-13")
def test_literal_keys_and_url_credentials_are_rejected_without_echo() -> None:
    secret = "sk-live-0123456789abcdefghijklmnopqrstuv"
    with pytest.raises(ValidationError) as excinfo:
        ProviderConfig(kind="openai", model="m", api_key_ref=secret)
    assert secret not in str(excinfo.value)
    with pytest.raises(ValidationFailedError) as env_exc:
        config_from_env(
            {"BUGCLONE_LLM_PROVIDER": "openai", "BUGCLONE_LLM_MODEL": "m", "BUGCLONE_LLM_API_KEY_REF": secret}
        )
    assert secret not in str(env_exc.value) and secret not in str(env_exc.value.details)
    with pytest.raises(ValidationError):
        ProviderConfig(kind="openai_compatible", model="m", base_url="https://user:pw@llm.example.com")
    with pytest.raises(ValidationError):
        ProviderConfig(kind="openai", model="m")  # remote cloud kinds need a key reference
    with pytest.raises(ValidationError):
        ProviderConfig(kind="openai_compatible", model="m")


@pytest.mark.req("FR-45", "TH-13")
def test_api_key_resolution(tmp_path) -> None:
    key_file = tmp_path / "key.txt"
    key_file.write_text("  file-secret-value\n", encoding="utf-8")
    assert resolve_api_key(f"file:{key_file}").get_secret_value() == "file-secret-value"  # type: ignore[union-attr]
    resolved = resolve_api_key("env:MY_KEY", environ={"MY_KEY": "env-secret"})
    assert resolved is not None and resolved.get_secret_value() == "env-secret"
    assert "env-secret" not in repr(resolved)
    assert resolve_api_key("MY_KEY", environ={"MY_KEY": "x"}).get_secret_value() == "x"  # type: ignore[union-attr]
    assert resolve_api_key(None) is None
    with pytest.raises(ModelError) as excinfo:
        resolve_api_key(f"file:{tmp_path / 'missing.txt'}")
    assert excinfo.value.error_class == ModelErrorClass.UNAVAILABLE


@pytest.mark.req("FR-05", "FR-45")
def test_locality_rules() -> None:
    assert locality_for_url("http://127.0.0.1:11434") == ProviderLocality.LOCAL
    assert locality_for_url("http://localhost:8080/v1") == ProviderLocality.LOCAL
    assert locality_for_url("http://[::1]:8080") == ProviderLocality.LOCAL
    assert locality_for_url("http://ollama:11434") == ProviderLocality.LOCAL
    assert locality_for_url("http://10.0.0.5:8080") == ProviderLocality.REMOTE
    assert locality_for_url("https://llm.corp.example") == ProviderLocality.REMOTE
    # Cloud kinds stay remote even behind a loopback proxy.
    assert (
        ProviderConfig(kind="openai", model="m", api_key_ref="K", base_url="http://127.0.0.1:9").locality()
        == ProviderLocality.REMOTE
    )
    assert ProviderConfig(kind="anthropic", model="m", api_key_ref="K").locality() == ProviderLocality.REMOTE


@pytest.mark.req("FR-05", "T-10", "TH-05")
@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("token bcx_canary_0a1b2c3d4e", "canary"),
        ("-----BEGIN OPENSSH PRIVATE KEY-----", "private_key"),
        ("aws AKIAABCDEFGHIJKLMNOP", "api_key"),
        ("key sk-ant-abcdefghijklmnopqrstuvwxyz012345", "api_key"),
        ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N", "token"),
        ("Authorization: Bearer abcdefghijklmnopqrstuvwx", "token"),
        ("dsn postgresql://app:hunter2@db:5432/app", "connection_string"),
        ('{"password": "correct-horse"}', "password"),
        ("Cookie: session=abcdef1234567890", "cookie"),
        ("card 4111 1111 1111 1111", "card_number"),
        ("mail anna@example.org", "email"),
    ],
)
def test_default_scanner_detects(text: str, kind: str) -> None:
    kinds = {f.kind for f in DefaultEgressScanner()(text)}
    assert kind in kinds


@pytest.mark.req("FR-05")
def test_default_scanner_ignores_redacted_and_ordinary_text() -> None:
    scanner = DefaultEgressScanner()
    assert scanner("password: [REDACTED]") == []
    assert scanner("Authorization: <redacted>") == []
    assert scanner("shipped 18 of ordered 15 on order 1234567") == []
    assert scanner("POST /orders/{order_id}/ship returned 200") == []


@pytest.mark.req("FR-19")
def test_schema_helpers() -> None:
    assert parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    with pytest.raises(ModelError):
        parse_json_object("[1, 2]")
    strict = {
        "type": "object",
        "additionalProperties": False,
        "required": ["a"],
        "properties": {"a": {"type": "string"}},
    }
    assert is_strict_compatible(strict)
    assert not is_strict_compatible({"type": "object", "properties": {"a": {"type": "string"}}})
