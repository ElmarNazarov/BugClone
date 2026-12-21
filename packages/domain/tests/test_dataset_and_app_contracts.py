# SPDX-License-Identifier: Apache-2.0
"""Dataset IR metadata, typed errors and AppSpec auth / shared env contracts (0.9 additions)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from bugclone_domain.enums import ErrorCode
from bugclone_domain.errors import BugCloneError, UnsupportedConstraintError
from bugclone_domain.models.app import AppSpec, AuthSpec, LaunchManifest, RuntimeSpec, ServiceSpec, SharedEnvKey
from bugclone_domain.models.dataset import Column, ColumnDefaultMeta


# ------------------------------------------------------------------------------ dataset metadata
@pytest.mark.req("FR-27", "FP-03", "FP-04")
@pytest.mark.parametrize(
    ("default", "literal"),
    [
        ("identity", {"identity": "always", "sequence": "public.orders_id_seq"}),
        ("sequence", {"sequence": "public.serial_seq"}),
        ("identity", {"auto_increment": True}),
        ("identity", {"rowid_alias": True, "autoincrement": False}),
        ("identity", {"rowid_alias": True, "autoincrement": True}),
        ("expression", {"expression": "now()"}),
        ("generated", {"expression": "qty * price"}),
        ("expression", {"expression": "ObjectId()"}),
    ],
)
def test_column_default_meta_round_trips_adapter_conventions(default: str, literal: dict[str, Any]) -> None:
    column = Column.model_validate(
        {"name": "id", "type": {"kind": "integer"}, "default": default, "default_literal": literal}
    )
    meta = column.default_meta()
    assert meta is not None
    assert meta.to_literal() == literal
    assert ColumnDefaultMeta.model_validate(meta.to_literal()) == meta


@pytest.mark.req("FR-27")
def test_default_meta_is_absent_for_literals_and_rejects_malformed_metadata() -> None:
    plain = Column.model_validate(
        {"name": "region", "type": {"kind": "text"}, "default": "literal", "default_literal": "EU"}
    )
    assert plain.default_meta() is None
    assert Column.model_validate({"name": "n", "type": {"kind": "text"}}).default_meta() is None
    with pytest.raises(ValueError):
        Column.model_validate(
            {"name": "id", "type": {"kind": "integer"}, "default": "sequence", "default_literal": "nextval('s')"}
        ).default_meta()
    with pytest.raises(ValidationError):
        Column.model_validate(
            {
                "name": "id",
                "type": {"kind": "integer"},
                "default": "identity",
                "default_literal": {"identity": "sometimes"},
            }
        ).default_meta()
    with pytest.raises(ValidationError):
        ColumnDefaultMeta.model_validate({"sequence": "s", "start": 1})


@pytest.mark.req("FR-28", "T-07")
def test_unsupported_constraint_error_maps_to_422() -> None:
    err = UnsupportedConstraintError("NOT NULL cycle without deferrable FK", details={"tables": ["a", "b"]})
    assert isinstance(err, BugCloneError)
    assert err.code is ErrorCode.UNSUPPORTED_CONSTRAINT
    assert err.http_status == 422
    body = err.envelope(request_id="req-1").model_dump(mode="json")
    assert body == {
        "error": {
            "code": "UNSUPPORTED_CONSTRAINT",
            "message": "NOT NULL cycle without deferrable FK",
            "request_id": "req-1",
            "details": {"tables": ["a", "b"]},
        }
    }


# ------------------------------------------------------------------------------ app auth / shared env
def _services() -> list[ServiceSpec]:
    return [
        ServiceSpec(name="db", role="target_database", env_keys=["POSTGRES_PASSWORD"]),
        ServiceSpec(name="api", role="backend", internal_port=8000, env_keys=["POSTGRES_PASSWORD", "DATABASE_URL"]),
    ]


AUTH = {
    "scheme": "bearer",
    "header": "Authorization",
    "issue_command": {
        "service": "api",
        "argv": ["python", "-m", "app.issue_tokens", "buyer-01"],
        "env": {"APP_TEST_MODE": "1"},
    },
}


@pytest.mark.req("FR-10", "BD-04")
def test_app_spec_carries_bearer_auth_and_shared_env() -> None:
    spec = AppSpec.model_validate(
        {
            "source": {"commit": "abcdef1"},
            "adapter": "fastapi-postgres",
            "services": [s.model_dump() for s in _services()],
            "auth": AUTH,
            "shared_env": [
                {"name": "POSTGRES_PASSWORD", "services": ["db", "api"]},
                {"name": "DATABASE_URL", "services": ["api"], "source": "database_url", "derive_from": "db"},
            ],
        }
    )
    assert spec.auth is not None and spec.auth.issue_command is not None
    assert spec.auth.issue_command.env == {"APP_TEST_MODE": "1"}
    assert spec.auth.issue_command.output == "json_account_token_map"
    dumped = spec.model_dump(mode="json")
    assert AppSpec.model_validate(dumped) == spec
    assert dumped["shared_env"][1]["derive_from"] == "db"
    manifest = LaunchManifest(
        manifest_id="m",
        project_id="p",
        run_id="r",
        app_spec_hash="sha256:00",
        services=spec.services,
        runtime=RuntimeSpec(),
        auth=spec.auth,
        shared_env=spec.shared_env,
    )
    assert manifest.auth == spec.auth


@pytest.mark.req("FR-10", "FR-11", "TH-08")
@pytest.mark.parametrize(
    ("auth", "shared_env"),
    [
        ({"scheme": "bearer"}, []),
        ({**AUTH, "issue_command": {**AUTH["issue_command"], "service": "worker"}}, []),  # type: ignore[dict-item]
        ({**AUTH, "issue_command": {**AUTH["issue_command"], "env": {"lower": "1"}}}, []),  # type: ignore[dict-item]
        ({**AUTH, "issue_command": {**AUTH["issue_command"], "env": {"X": "a\nb"}}}, []),  # type: ignore[dict-item]
        ({**AUTH, "issue_command": {**AUTH["issue_command"], "argv": []}}, []),  # type: ignore[dict-item]
        (None, [{"name": "POSTGRES_PASSWORD", "services": ["db", "cache"]}]),
        (None, [{"name": "SECRET_KEY", "services": ["api"]}]),
        (None, [{"name": "DATABASE_URL", "services": ["api"], "source": "database_url"}]),
        (None, [{"name": "DATABASE_URL", "services": ["api"], "source": "database_url", "derive_from": "api"}]),
        (None, [{"name": "POSTGRES_PASSWORD", "services": ["db"], "derive_from": "db"}]),
        (None, [{"name": "POSTGRES_PASSWORD", "services": ["db", "db"]}]),
        (None, [{"name": "POSTGRES_PASSWORD", "services": ["db"]}, {"name": "POSTGRES_PASSWORD", "services": ["api"]}]),
    ],
    ids=[
        "bearer-without-issuer",
        "issuer-unknown-service",
        "issuer-bad-env-key",
        "issuer-env-newline",
        "issuer-empty-argv",
        "shared-unknown-service",
        "shared-key-not-injected",
        "database-url-without-source",
        "database-url-from-non-database",
        "synthetic-with-derive-from",
        "repeated-service",
        "duplicate-declaration",
    ],
)
def test_app_spec_rejects_inconsistent_auth_and_shared_env(auth: Any, shared_env: list[dict[str, Any]]) -> None:
    body: dict[str, Any] = {
        "source": {"commit": "abcdef1"},
        "adapter": "fastapi-postgres",
        "services": [s.model_dump() for s in _services()],
        "shared_env": shared_env,
    }
    if auth is not None:
        body["auth"] = auth
    with pytest.raises(ValidationError):
        AppSpec.model_validate(body)


@pytest.mark.req("FR-10")
def test_auth_defaults_to_no_credentials() -> None:
    assert AuthSpec().scheme == "none" and AuthSpec().issue_command is None
    with pytest.raises(ValidationError):
        SharedEnvKey(name="lower_case", services=["api"])
