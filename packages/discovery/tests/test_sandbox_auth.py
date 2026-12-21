# SPDX-License-Identifier: Apache-2.0
"""Discovery episodes mint synthetic tokens from the typed AppSpec.auth after every reset (FR-28,
TH-13); the auth token table never enters the app model, generated states or findings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from bugclone_discovery import appmodel
from bugclone_discovery.appmodel import LoadedApp, load_app, without_token_table
from bugclone_discovery.sandbox import DockerSandbox
from bugclone_domain.errors import BackendUnavailableError, ValidationFailedError
from bugclone_domain.models.app import AuthSpec
from bugclone_domain.models.policy import ProjectPolicy

REPO = Path(__file__).resolve().parents[3]
WAREHOUSE = REPO / "examples" / "warehouse-crm"
ISSUE = {"service": "api", "argv": ["python", "-m", "app.issue_tokens", "buyer-01"], "timeout_s": 20}


class TokenRunner:
    """Records the episode reset order; the runner keeps tokens itself (``issue_actor_tokens``)."""

    def __init__(self, *, refuse: bool = False) -> None:
        self.calls: list[str] = []
        self.declarations: list[Any] = []
        self.refuse = refuse

    async def reset_database(self, runtime_id: str, *, schema_sql: str, service: str) -> None:
        self.calls.append("reset")

    async def load_fixture_sql(self, runtime_id: str, sql: str, *, service: str, **_: Any) -> dict[str, Any]:
        self.calls.append("load")
        return {"loaded": True}

    async def issue_actor_tokens(self, runtime_id: str, auth: Any) -> list[str]:
        self.calls.append("tokens")
        self.declarations.append(auth)
        if self.refuse:
            raise ValidationFailedError("token issue command failed", details={"exit_code": 3})
        return list(auth.accounts)

    async def execute_plan(self, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover - must not be used
        raise AssertionError("tokens are issued by the runner, never through a discovery plan")


def _sandbox(app: LoadedApp, runner: TokenRunner) -> DockerSandbox:
    sandbox = DockerSandbox(
        runner=runner,
        app=app,
        project_id="proj-auth",
        campaign_id="camp-auth",
        policy=ProjectPolicy(),
        snapshot_dir=app.root,
    )
    sandbox.runtime_id = "rt-auth"
    return sandbox


def _with_auth(app: LoadedApp, **auth: Any) -> LoadedApp:
    spec = app.app_spec.model_copy(update={"auth": None if auth.get("none") else AuthSpec.model_validate(auth)})
    return LoadedApp(**{**app.__dict__, "app_spec": spec})


@pytest.mark.req("FR-28", "TH-13", "BD-24")
async def test_every_episode_reset_mints_tokens_from_the_app_spec(warehouse_app: LoadedApp) -> None:
    app = _with_auth(warehouse_app, scheme="bearer", issue_command=ISSUE, accounts=["buyer-01"])
    runner = TokenRunner()
    sandbox = _sandbox(app, runner)
    await sandbox.reset()
    await sandbox.reset()
    assert runner.calls == ["reset", "load", "tokens"] * 2
    declared = runner.declarations[0]
    assert (declared.service, declared.argv[-1], declared.accounts, declared.timeout_s) == (
        "api",
        "buyer-01",
        ["buyer-01"],
        20.0,
    )


@pytest.mark.req("FR-28", "TH-13")
async def test_the_manifest_auth_is_the_fallback_and_none_turns_tokens_off(warehouse_app: LoadedApp) -> None:
    runner = TokenRunner()
    await _sandbox(_with_auth(warehouse_app, none=True), runner).reset()
    (declared,) = runner.declarations
    assert declared.argv == list(warehouse_app.manifest.auth.issue_command.argv)
    assert {"buyer-01", "operator-01"} <= set(declared.accounts)

    off = TokenRunner()
    await _sandbox(_with_auth(warehouse_app, scheme="none"), off).reset()
    assert off.calls == ["reset", "load"]


@pytest.mark.req("FR-28", "T-11")
async def test_a_refused_token_command_stops_the_episode_as_infrastructure(warehouse_app: LoadedApp) -> None:
    runner = TokenRunner(refuse=True)
    with pytest.raises(BackendUnavailableError) as raised:
        await _sandbox(_with_auth(warehouse_app, scheme="bearer", issue_command=ISSUE), runner).reset()
    assert raised.value.details["exit_code"] == 3
    assert "remediation" in raised.value.details


@pytest.mark.req("FR-28", "FR-24", "TH-13")
def test_the_token_table_never_enters_the_app_model(monkeypatch: pytest.MonkeyPatch) -> None:
    real = appmodel.app_spec_from_manifest

    def with_token_table(manifest: Any, **kwargs: Any) -> Any:
        spec = real(manifest, **kwargs)
        auth = AuthSpec(scheme="bearer", issue_command=ISSUE, token_table="api_tokens")
        return spec.model_copy(update={"auth": auth})

    monkeypatch.setattr(appmodel, "app_spec_from_manifest", with_token_table)
    app = load_app(WAREHOUSE)
    assert app.dataset_schema is not None and app.fixture is not None
    assert "public.api_tokens" not in {t.name for t in app.dataset_schema.tables}
    assert "public.api_tokens" not in app.fixture.tables
    assert all(fk.ref_table != "public.api_tokens" for t in app.dataset_schema.tables for fk in t.foreign_keys)
    assert "public.api_tokens" not in app.model.tables and "public.api_tokens" not in app.model.fixture_rows

    monkeypatch.undo()
    plain = load_app(WAREHOUSE)
    assert "public.api_tokens" in {t.name for t in plain.dataset_schema.tables}, "nothing is dropped without auth"
    schema, fixture = without_token_table(plain.dataset_schema, plain.fixture, "public.api_tokens")
    assert {t.name for t in schema.tables} == {t.name for t in app.dataset_schema.tables}
    assert fixture is not None and set(fixture.tables) == set(app.fixture.tables)


@pytest.mark.req("FR-28", "TH-13", "BD-24")
async def test_campaign_tokens_use_the_issue_command_env_and_token_table(warehouse_app: LoadedApp) -> None:
    issue = {**ISSUE, "env": {"APP_TEST_MODE": "1"}}
    app = _with_auth(
        warehouse_app, scheme="bearer", issue_command=issue, accounts=["buyer-01"], token_table="api_tokens"
    )
    runner = TokenRunner()
    await _sandbox(app, runner).reset()
    declared = runner.declarations[0]
    assert declared.env == {"APP_TEST_MODE": "1"}
    assert declared.token_table == "api_tokens"
