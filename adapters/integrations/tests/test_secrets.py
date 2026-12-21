# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import pytest

from bugclone_domain.errors import ValidationFailedError
from bugclone_integrations.errors import SecretResolutionError
from bugclone_integrations.secrets import DefaultSecretResolver, Secret, SecretRef, is_secret_ref


@pytest.mark.req("NFR-20", "TH-13")
@pytest.mark.parametrize(
    ("ref", "scheme", "name"),
    [
        ("env:GITHUB_TOKEN", "env", "GITHUB_TOKEN"),
        ("GITHUB_TOKEN", "env", "GITHUB_TOKEN"),
        ("file:/run/secrets/token", "file", "/run/secrets/token"),
        ("keyring:bugclone-github", "keyring", "bugclone-github"),
    ],
)
def test_secret_ref_parses_references(ref: str, scheme: str, name: str) -> None:
    parsed = SecretRef.parse(ref)
    assert (parsed.scheme, parsed.name) == (scheme, name)
    assert is_secret_ref(ref)


@pytest.mark.req("NFR-20", "TH-13")
@pytest.mark.parametrize(
    "literal", ["ghp_abcdefghijklmnopqrstuvwxyz0123456789", "xoxb-1234-abcdef", "env:lower-case", "", "   "]
)
def test_secret_ref_rejects_literals_without_echoing_them(literal: str) -> None:
    with pytest.raises(ValidationFailedError) as info:
        SecretRef.parse(literal)
    if literal.strip():
        assert literal not in str(info.value)
        assert literal not in repr(info.value.details)
    assert not is_secret_ref(literal)


@pytest.mark.req("NFR-20", "TH-13")
def test_secret_value_is_masked_in_repr_and_str() -> None:
    secret = Secret("super-secret-value")
    assert "super-secret-value" not in repr(secret)
    assert "super-secret-value" not in str(secret)
    assert secret.reveal() == "super-secret-value"


@pytest.mark.req("NFR-20", "TH-13")
def test_env_resolution_and_missing_variable_remediation() -> None:
    resolver = DefaultSecretResolver(env={"MY_TOKEN": "value-1"})
    assert resolver.resolve("env:MY_TOKEN", provider="github").reveal() == "value-1"
    with pytest.raises(SecretResolutionError) as info:
        resolver.resolve("env:MISSING_TOKEN", provider="github")
    assert info.value.details.get("remediation")
    assert "value-1" not in str(info.value)


@pytest.mark.req("NFR-20", "TH-13")
def test_file_resolution_respects_allowed_roots(tmp_path) -> None:
    secret_file = tmp_path / "token.txt"
    secret_file.write_text("file-secret-value\nsecond line ignored\n", encoding="utf-8")
    resolver = DefaultSecretResolver(env={}, allowed_file_roots=[tmp_path])
    assert resolver.resolve(f"file:{secret_file}", provider="gitlab").reveal() == "file-secret-value"

    other_root = tmp_path / "allowed"
    other_root.mkdir()
    restricted = DefaultSecretResolver(env={}, allowed_file_roots=[other_root])
    with pytest.raises(SecretResolutionError):
        restricted.resolve(f"file:{secret_file}", provider="gitlab")


@pytest.mark.req("NFR-20", "TH-13")
def test_file_resolution_rejects_oversized_and_missing_files(tmp_path) -> None:
    big = tmp_path / "big.txt"
    big.write_text("x" * 100, encoding="utf-8")
    resolver = DefaultSecretResolver(env={}, max_file_bytes=10)
    with pytest.raises(SecretResolutionError):
        resolver.resolve(f"file:{big}", provider="jira")
    with pytest.raises(SecretResolutionError):
        resolver.resolve(f"file:{tmp_path / 'missing.txt'}", provider="jira")
