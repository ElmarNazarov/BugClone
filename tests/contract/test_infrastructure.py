# SPDX-License-Identifier: Apache-2.0
"""Deployment infrastructure contracts (Master §5.5, §9, §12.4, §15; FP-25-FP-27, TH-03, TH-10).

Static checks parse every YAML and JSON file under ``infrastructure/`` and ``.github/`` and verify
security-relevant invariants (Docker socket only in the worker, loopback ports, hardening, pinned
images and actions, least-privilege workflows, telemetry redaction, metric names).

Docker-marked checks run the real tools from pinned images — ``docker compose config``, ``helm
lint``/``helm template`` (helm is not installed on the reference host), ``promtool``, ``caddy
validate``, ``otelcol validate`` and ``docker build --check`` — and inspect what they render.
"""

from __future__ import annotations

import base64
import json
import re
import secrets
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft7Validator

REPO_ROOT = Path(__file__).resolve().parents[2]
INFRA = REPO_ROOT / "infrastructure"
COMPOSE_DIR = INFRA / "compose"
CHART = INFRA / "helm" / "bugclone"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
DOCKERFILES = sorted((INFRA / "docker").glob("*.Dockerfile"))

LoadYaml = Callable[[Path], Any]

BUGCLONE_SERVICES = ("migrate", "api", "worker", "web", "mcp")
DOCKER_SOCKET = "/var/run/docker.sock"
_ACTION_PIN_RE = re.compile(r"^\s*-?\s*uses:\s*(\S+)@(\S+)(?:\s+#\s*(\S+))?\s*$")
_METRIC_RE = re.compile(r"\bbugclone_[a-z0-9_]+\b")


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _yaml_files() -> list[Path]:
    files: list[Path] = []
    for base in (INFRA, REPO_ROOT / ".github"):
        for path in sorted(base.rglob("*")):
            if path.suffix in (".yaml", ".yml") and path.is_file():
                # Helm templates are Go templates, rendered and parsed by the Docker-marked tests.
                if CHART / "templates" in path.parents:
                    continue
                files.append(path)
    return files


def _json_files() -> list[Path]:
    return sorted(p for base in (INFRA, REPO_ROOT / ".github") for p in base.rglob("*.json") if p.is_file())


def _compose(load_yaml: LoadYaml, name: str) -> dict[str, Any]:
    data = load_yaml(COMPOSE_DIR / name)
    assert isinstance(data, dict) and isinstance(data.get("services"), dict)
    return data


def _volume_sources(service: dict[str, Any]) -> list[str]:
    sources: list[str] = []
    for volume in service.get("volumes") or []:
        if isinstance(volume, str):
            sources.append(volume.split(":", 1)[0])
        elif isinstance(volume, dict):
            sources.append(str(volume.get("source", "")))
    return sources


def _documented_metrics() -> set[str]:
    text = (REPO_ROOT / "docs" / "operator-guide.md").read_text(encoding="utf-8")
    section = text.split("### Metrics", 1)[1].split("###", 1)[0]
    return set(_METRIC_RE.findall(section))


def _base_metric(name: str) -> str:
    for suffix in ("_bucket", "_sum", "_count"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


# ----------------------------------------------------------------------------- parsing


@pytest.mark.req("G-08", "FT-27")
@pytest.mark.parametrize("path", _yaml_files(), ids=_rel)
def test_yaml_files_parse(path: Path, load_yaml_all: Callable[[Path], list[Any]]) -> None:
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf") and b"\r\n" not in raw, "UTF-8 without BOM, LF only"
    documents = load_yaml_all(path)
    assert documents and all(doc is not None for doc in documents)


@pytest.mark.req("G-08", "FT-27")
@pytest.mark.parametrize("path", _json_files(), ids=_rel)
def test_json_files_parse(path: Path) -> None:
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf") and b"\r\n" not in raw
    assert isinstance(json.loads(raw.decode("utf-8")), dict)


# ----------------------------------------------------------------------------- compose


@pytest.mark.req("TH-03", "NFR-25")
def test_docker_socket_only_in_worker(load_yaml: LoadYaml) -> None:
    mounted: list[str] = []
    for path in sorted(COMPOSE_DIR.glob("compose.*.yaml")):
        for name, service in _compose(load_yaml, path.name)["services"].items():
            if any(DOCKER_SOCKET in source or "docker.sock" in source for source in _volume_sources(service)):
                mounted.append(f"{path.name}:{name}")
            assert service.get("privileged") is not True, f"{path.name}:{name} is privileged"
            assert service.get("network_mode") != "host", f"{path.name}:{name} uses host networking"
            assert service.get("pid") != "host", f"{path.name}:{name} shares the host PID namespace"
    assert mounted == ["compose.local.yaml:worker", "compose.release.yaml:worker"]


@pytest.mark.req("NFR-25", "TH-15")
@pytest.mark.parametrize("name", ["compose.local.yaml", "compose.observability.yaml", "compose.release.yaml"])
def test_local_ports_bind_loopback_only(name: str, load_yaml: LoadYaml) -> None:
    for service_name, service in _compose(load_yaml, name)["services"].items():
        for port in service.get("ports") or []:
            assert isinstance(port, str) and port.startswith("127.0.0.1:"), f"{service_name}: {port}"


@pytest.mark.req("FR-47", "FP-25")
def test_team_overlay_exposes_only_the_tls_proxy(load_yaml: LoadYaml) -> None:
    services = _compose(load_yaml, "compose.team.yaml")["services"]
    for name in ("api", "web", "mcp"):
        assert services[name]["ports"] == [], f"{name} must not publish ports in team mode"
    public = {
        name: service["ports"]
        for name, service in services.items()
        if any(not str(p).startswith("127.0.0.1:") for p in service.get("ports") or [])
    }
    assert public == {"caddy": ["80:80", "443:443", "443:443/udp"]}
    env = _compose(load_yaml, "compose.team.yaml")["x-team-env"]
    for key in ("BUGCLONE_OIDC_ISSUER", "BUGCLONE_OIDC_AUDIENCE", "BUGCLONE_OIDC_JWKS_URL"):
        assert ":?" in env[key], f"{key} must be required in team mode"


@pytest.mark.req("TH-03", "TH-09", "NFR-25")
@pytest.mark.parametrize("name", ["compose.local.yaml", "compose.release.yaml"])
def test_bugclone_services_are_hardened(name: str, load_yaml: LoadYaml) -> None:
    services = _compose(load_yaml, name)["services"]
    for name in BUGCLONE_SERVICES:
        service = services[name]
        assert service.get("cap_drop") == ["ALL"], name
        assert "no-new-privileges:true" in (service.get("security_opt") or []), name
        assert service.get("read_only") is True, name
        assert not service.get("cap_add"), name
    worker_groups = services["worker"].get("group_add") or []
    assert worker_groups == ["${BUGCLONE_DOCKER_GID:-0}"]


@pytest.mark.req("FP-27", "NFR-25")
def test_compose_api_workers_share_one_rate_limit_budget(load_yaml: LoadYaml) -> None:
    api = _compose(load_yaml, "compose.local.yaml")["services"]["api"]
    command = [str(part) for part in api["command"]]
    workers = command[command.index("--workers") + 1]
    assert workers == api["environment"]["BUGCLONE_API_WORKERS"] == "${BUGCLONE_API_WORKERS:-2}"
    assert api["environment"]["BUGCLONE_RATE_LIMIT_BACKEND"] == "database", (
        "several worker processes must draw from the shared rate-limit buckets"
    )


@pytest.mark.req("TH-13", "FR-44")
def test_internal_networks_isolate_state_and_telemetry(load_yaml: LoadYaml) -> None:
    local = _compose(load_yaml, "compose.local.yaml")
    assert local["networks"]["metadata"].get("internal") is True
    team = _compose(load_yaml, "compose.team.yaml")
    assert team["networks"]["temporal"].get("internal") is True
    observability = _compose(load_yaml, "compose.observability.yaml")
    assert observability["networks"]["observability"].get("internal") is True


@pytest.mark.req("TH-10", "NFR-26")
def test_compose_images_are_pinned(load_yaml: LoadYaml) -> None:
    for path in sorted(COMPOSE_DIR.glob("compose.*.yaml")):
        for name, service in _compose(load_yaml, path.name)["services"].items():
            image = service.get("image")
            if image is None:
                continue
            default = re.fullmatch(r"\$\{[A-Z0-9_]+:-([^}]+)\}", image)
            ref = default.group(1) if default else image
            assert "${" not in ref, f"{path.name}:{name} image without pinned default"
            tag = ref.rsplit("/", 1)[-1]
            assert ":" in tag and not tag.endswith(":latest"), f"{path.name}:{name} uses {image}"


@pytest.mark.req("NFR-25", "TH-13")
def test_env_examples_contain_no_secrets() -> None:
    for name in (".env.example", "team.env.example"):
        for line in (COMPOSE_DIR / name).read_text(encoding="utf-8").splitlines():
            if line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if any(word in key for word in ("PASSWORD", "SECRET", "TOKEN", "API_KEY")):
                assert value in ("", "bugclone"), f"{name}: {key} must not carry a real value"


@pytest.mark.req("FR-44", "TH-13")
def test_otel_collector_redacts_every_pipeline(load_yaml: LoadYaml) -> None:
    config = load_yaml(COMPOSE_DIR / "otel-collector.yaml")
    pipelines = config["service"]["pipelines"]
    assert set(pipelines) == {"metrics", "traces", "logs"}
    for name, pipeline in pipelines.items():
        processors = pipeline["processors"]
        assert "attributes/redact" in processors and "transform/redact-secrets" in processors, name
        assert processors.index("transform/redact-secrets") < processors.index("batch"), name
        assert set(pipeline["exporters"]) <= {"prometheus", "debug"}, f"{name} exports outside the host"
    deleted = {
        a.get("key") for a in config["processors"]["attributes/redact"]["actions"] if a.get("action") == "delete"
    }
    assert {"http.request.header.authorization", "http.request.header.cookie"} <= deleted


# ----------------------------------------------------------------------------- dockerfiles


@pytest.mark.req("TH-10", "TH-03")
@pytest.mark.parametrize("path", DOCKERFILES, ids=_rel)
def test_dockerfiles_run_as_non_root_with_pinned_bases(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    args = dict(re.findall(r"^ARG\s+([A-Z0-9_]+)=(\S+)$", text, flags=re.MULTILINE))
    bases = re.findall(r"^FROM\s+(\S+)", text, flags=re.MULTILINE)
    stages = set(re.findall(r"^FROM\s+\S+\s+AS\s+(\S+)", text, flags=re.MULTILINE))
    assert bases
    for base in bases:
        ref = args.get(base[2:-1], base) if base.startswith("${") else base
        if ref in stages:
            continue
        assert ":" in ref.rsplit("/", 1)[-1] and not ref.endswith(":latest"), f"unpinned base {base}"
    users = re.findall(r"^USER\s+(\S+)", text, flags=re.MULTILINE)
    assert users and users[-1] not in ("root", "0", "0:0"), "final stage must run as a non-root user"
    assert "HEALTHCHECK" in text or path.name == "worker.Dockerfile"
    assert (path.parent / f"{path.name}.dockerignore").is_file()
    ignore = (path.parent / f"{path.name}.dockerignore").read_text(encoding="utf-8")
    for pattern in (".git", ".env", "node_modules", ".venv"):
        assert pattern in ignore, f"{path.name}.dockerignore must exclude {pattern}"


@pytest.mark.req("TH-03")
def test_only_worker_image_ships_docker_cli() -> None:
    for path in DOCKERFILES:
        ships_cli = "docker:" in path.read_text(encoding="utf-8")
        assert ships_cli == (path.name == "worker.Dockerfile"), path.name


# ----------------------------------------------------------------------------- helm (static)


@pytest.mark.req("FP-26", "TH-10")
def test_chart_versions_and_default_values_match_schema(load_yaml: LoadYaml) -> None:
    chart = load_yaml(CHART / "Chart.yaml")
    values = load_yaml(CHART / "values.yaml")
    schema = json.loads((CHART / "values.schema.json").read_text(encoding="utf-8"))
    Draft7Validator.check_schema(schema)
    assert list(Draft7Validator(schema).iter_errors(values)) == []
    assert chart["apiVersion"] == "v2"
    assert str(chart["version"]) == str(chart["appVersion"]) == values["image"]["tag"]


@pytest.mark.req("FP-26", "NFR-25", "TH-03")
@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("image", "tag"), "latest"),
        (("containerSecurityContext", "privileged"), True),
        (("containerSecurityContext", "allowPrivilegeEscalation"), True),
        (("containerSecurityContext", "capabilities", "add"), ["NET_ADMIN"]),
        (("podSecurityContext", "runAsNonRoot"), False),
        (("podSecurityContext", "runAsUser"), 0),
    ],
    ids=lambda v: ".".join(v) if isinstance(v, tuple) else str(v),
)
def test_values_schema_rejects_weakened_security(path: tuple[str, ...], value: Any, load_yaml: LoadYaml) -> None:
    values = load_yaml(CHART / "values.yaml")
    schema = json.loads((CHART / "values.schema.json").read_text(encoding="utf-8"))
    node = values
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = value
    assert list(Draft7Validator(schema).iter_errors(values)), f"schema accepted {'.'.join(path)}={value!r}"


# ----------------------------------------------------------------------------- prometheus & grafana


@pytest.mark.req("FP-27", "FR-46")
def test_alert_rules_are_complete(load_yaml: LoadYaml) -> None:
    rules = [rule for group in load_yaml(INFRA / "prometheus" / "alerts.yml")["groups"] for rule in group["rules"]]
    names = [rule["alert"] for rule in rules]
    assert len(names) == len(set(names)) >= 8
    for rule in rules:
        assert rule["labels"]["severity"] in ("info", "warning", "critical"), rule["alert"]
        assert rule["annotations"]["summary"] and rule["annotations"]["description"], rule["alert"]
    assert {"BugCloneCleanupFailures", "BugCloneWorkerHeartbeatStale", "BugCloneQueueBacklog"} <= set(names)


@pytest.mark.req("FR-44", "FP-27")
def test_dashboards_and_alerts_use_documented_metrics(load_yaml: LoadYaml) -> None:
    documented = _documented_metrics()
    assert len(documented) >= 15
    used: dict[str, str] = {}
    alerts = load_yaml(INFRA / "prometheus" / "alerts.yml")
    for group in alerts["groups"]:
        for rule in group["rules"]:
            for metric in _METRIC_RE.findall(rule["expr"]):
                used[_base_metric(metric)] = f"alert {rule['alert']}"
    for path in sorted((INFRA / "grafana" / "dashboards").glob("*.json")):
        for panel in json.loads(path.read_text(encoding="utf-8"))["panels"]:
            for target in panel.get("targets", []):
                for metric in _METRIC_RE.findall(target["expr"]):
                    used[_base_metric(metric)] = f"{path.name} panel {panel['title']!r}"
    undocumented = {metric: where for metric, where in used.items() if metric not in documented}
    assert not undocumented, f"metrics missing from docs/operator-guide.md: {undocumented}"


@pytest.mark.req("FP-27", "FR-44")
def test_grafana_dashboards_reference_the_provisioned_datasource(load_yaml: LoadYaml) -> None:
    datasource = load_yaml(INFRA / "grafana" / "provisioning" / "datasources" / "prometheus.yaml")["datasources"][0]
    uids: set[str] = set()
    for path in sorted((INFRA / "grafana" / "dashboards").glob("*.json")):
        dashboard = json.loads(path.read_text(encoding="utf-8"))
        assert dashboard["uid"] not in uids
        uids.add(dashboard["uid"])
        ids = [panel["id"] for panel in dashboard["panels"]]
        assert len(ids) == len(set(ids)), path.name
        for panel in dashboard["panels"]:
            assert panel["datasource"]["uid"] == datasource["uid"], f"{path.name}: {panel['title']}"
    assert uids == {"bugclone-overview", "bugclone-operations"}


@pytest.mark.req("FP-27")
def test_prometheus_rule_file_matches_compose_mount(load_yaml: LoadYaml) -> None:
    config = load_yaml(INFRA / "prometheus" / "prometheus.yml")
    mounts = _compose(load_yaml, "compose.observability.yaml")["services"]["prometheus"]["volumes"]
    targets = {volume.split(":")[1] for volume in mounts if isinstance(volume, str)}
    assert set(config["rule_files"]) <= targets


@pytest.mark.req("FR-47", "TH-13", "TH-15")
def test_caddy_hardens_the_public_entry_point() -> None:
    text = (INFRA / "caddy" / "Caddyfile").read_text(encoding="utf-8")
    assert re.search(r"^\s*admin off\s*$", text, flags=re.MULTILINE)
    assert "tls {$BUGCLONE_TLS:internal}" in text
    assert "Strict-Transport-Security" in text
    for header in ("Authorization", "Cookie", "Set-Cookie"):
        assert header in text, f"access log must drop {header}"
    assert "/readyz" in text and "/metrics" in text


# ----------------------------------------------------------------------------- github


_RELEASE_JOB_PERMISSIONS = {
    "sign": {("id-token", "write")},
    "publish": {("id-token", "write"), ("contents", "write"), ("packages", "write")},
}


def _workflows(load_yaml: LoadYaml) -> Iterator[tuple[Path, dict[str, Any]]]:
    for path in sorted(WORKFLOWS.glob("*.yml")):
        yield path, load_yaml(path)


@pytest.mark.req("TH-10", "NFR-26")
def test_workflow_actions_are_pinned_to_commit_shas() -> None:
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for line in path.read_text(encoding="utf-8").splitlines():
            match = _ACTION_PIN_RE.match(line)
            if not match:
                continue
            action, ref, comment = match.groups()
            assert not action.startswith("./"), f"{path.name}: local actions are not used"
            assert re.fullmatch(r"[0-9a-f]{40}", ref), f"{path.name}: {action}@{ref} is not pinned to a SHA"
            assert comment and comment.startswith("v"), f"{path.name}: {action} needs a '# vX.Y.Z' comment"


@pytest.mark.req("TH-10", "NFR-26", "TH-04")
def test_workflows_use_least_privilege(load_yaml: LoadYaml) -> None:
    for path, workflow in _workflows(load_yaml):
        triggers = workflow.get(True, workflow.get("on"))  # PyYAML reads the key "on" as True
        assert "pull_request_target" not in (triggers or {}), path.name
        assert workflow.get("permissions") == {"contents": "read"}, path.name
        for job_name, job in workflow["jobs"].items():
            extra = set((job.get("permissions") or {}).items()) - {("contents", "read")}
            if path.name == "codeql.yml":
                assert extra <= {("security-events", "write"), ("actions", "read")}, job_name
            elif path.name == "release.yml" and job_name in _RELEASE_JOB_PERMISSIONS:
                # keyless signing needs an OIDC token; publishing (tag + approved environment) writes
                assert extra <= _RELEASE_JOB_PERMISSIONS[job_name], job_name
            else:
                assert not extra, f"{path.name}:{job_name} escalates permissions"
            assert job.get("timeout-minutes"), f"{path.name}:{job_name} needs a timeout"
            for step in job.get("steps", []):
                if str(step.get("uses", "")).startswith("actions/checkout@"):
                    assert step.get("with", {}).get("persist-credentials") is False, f"{path.name}:{job_name}"
                run = step.get("run", "")
                assert "${{" not in run, f"{path.name}:{job_name}: pass expressions through env, not run"
                assert "uv run pytest" not in run, f"{path.name}: use `uv run python -m pytest`"


@pytest.mark.req("NFR-26", "SDD-08", "SDD-04")
def test_ci_runs_lint_tests_and_spec_checks() -> None:
    ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    for command in (
        "uv sync --all-packages --locked",
        "uv run ruff check",
        "uv run mypy",
        "uv run python -m pytest",
        "bugclone-export-schemas --out schemas --check",
        "scripts/spec/validate.py",
        "scripts/spec/check_traceability.py",
        "scripts/spec/check_contract_drift.py",
        "scripts/dev/docs_check.py",
        "cargo",
        "pnpm",
    ):
        assert command in ci, command
    release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    assert "release_dry_run.py" in release
    for forbidden in ("docker push", "git push", "gh release", "npm publish", "uv publish", "twine"):
        assert forbidden not in release, f"release dry run must not {forbidden}"


@pytest.mark.req("NFR-26", "TH-10")
def test_dependabot_covers_every_ecosystem(load_yaml: LoadYaml) -> None:
    config = load_yaml(REPO_ROOT / ".github" / "dependabot.yml")
    assert config["version"] == 2
    ecosystems = {update["package-ecosystem"] for update in config["updates"]}
    assert ecosystems == {"github-actions", "uv", "npm", "cargo", "docker", "docker-compose"}


@pytest.mark.req("SDD-07", "SDD-09")
def test_issue_forms_and_codeowners(load_yaml: LoadYaml) -> None:
    templates = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
    assert load_yaml(templates / "config.yml")["blank_issues_enabled"] is False
    for name in ("bug_report.yml", "feature_request.yml", "change_request.yml"):
        form = load_yaml(templates / name)
        assert form["name"] and form["description"] and form["body"], name
        ids = [item["id"] for item in form["body"] if "id" in item]
        assert len(ids) == len(set(ids)), name
    change = load_yaml(templates / "change_request.yml")
    assert any(item.get("id") == "ids" for item in change["body"])
    codeowners = (REPO_ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
    for path in ("/specs/", "/schemas/", "/workers/runner-launcher/", "/.github/"):
        assert path in codeowners, path


# ----------------------------------------------------------------------------- docker-marked: tools


def _random_env() -> dict[str, str]:
    """Throwaway values for required variables; generated per run, never real credentials."""
    return {
        "BUGCLONE_DOMAIN": "bugclone.test.internal",
        "BUGCLONE_TLS": "internal",
        "BUGCLONE_DB_PASSWORD": secrets.token_hex(16),
        "TEMPORAL_DB_PASSWORD": secrets.token_hex(16),
        "BUGCLONE_OIDC_ISSUER": "https://idp.test.internal/realms/bugclone",
        "BUGCLONE_OIDC_AUDIENCE": "bugclone",
        "BUGCLONE_OIDC_JWKS_URL": "https://idp.test.internal/realms/bugclone/certs",
        "GF_ADMIN_PASSWORD": secrets.token_hex(16),
    }


def _compose_config(docker: Any, files: list[str], env: dict[str, str]) -> dict[str, Any]:
    args = ["compose", "--project-name", "bctest-config"]
    for name in files:
        args += ["-f", str(COMPOSE_DIR / name)]
    proc = docker.command([*args, "config", "--format", "json"], cwd=REPO_ROOT, env=env, timeout=120)
    if proc.returncode != 0 and "is not a docker command" in proc.stderr:
        pytest.skip("docker compose plugin not available")
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(proc.stdout)


@pytest.mark.docker
@pytest.mark.req("TH-03", "NFR-25", "FT-27")
@pytest.mark.parametrize(
    "files",
    [
        ["compose.local.yaml"],
        ["compose.local.yaml", "compose.team.yaml"],
        ["compose.local.yaml", "compose.observability.yaml"],
        ["compose.local.yaml", "compose.team.yaml", "compose.observability.yaml"],
        ["compose.release.yaml"],
    ],
    ids=["local", "team", "observability", "team+observability", "release"],
)
def test_compose_renders_with_socket_only_in_worker(files: list[str], docker: Any) -> None:
    config = _compose_config(docker, files, _random_env())
    team = "compose.team.yaml" in files
    for name, service in config["services"].items():
        binds = [v.get("source", "") for v in service.get("volumes", []) if v.get("type") == "bind"]
        has_socket = any(source.endswith("docker.sock") for source in binds)
        assert has_socket == (name == "worker"), f"{name}: docker socket mount = {has_socket}"
        for port in service.get("ports", []):
            if team and name == "caddy":
                continue
            assert port.get("host_ip") == "127.0.0.1", f"{name}: {port}"
    if team:
        assert config["services"]["worker"]["command"][-1] == "temporal-worker"
        assert "ports" not in config["services"]["api"] or config["services"]["api"]["ports"] == []


@pytest.mark.docker
@pytest.mark.req("FR-47", "FP-25")
def test_team_compose_refuses_missing_secrets(docker: Any) -> None:
    env = _random_env()
    env["BUGCLONE_OIDC_ISSUER"] = ""
    args = ["compose", "-f", str(COMPOSE_DIR / "compose.local.yaml"), "-f", str(COMPOSE_DIR / "compose.team.yaml")]
    proc = docker.command([*args, "config", "--quiet"], cwd=REPO_ROOT, env=env, timeout=120)
    assert proc.returncode != 0
    assert "BUGCLONE_OIDC_ISSUER" in proc.stderr


def _helm(docker: Any, docker_image: Callable[[str], str], image: str, args: list[str]) -> Any:
    return docker.run_container(
        docker_image(image),
        args,
        mounts=[(INFRA / "helm", "/charts")],
        timeout=300,
    )


def _render(docker: Any, docker_image: Callable[[str], str], image: str, sets: list[str]) -> list[dict[str, Any]]:
    args = ["template", "bc", "/charts/bugclone", "--namespace", "bugclone"]
    for item in sets:
        args += ["--set", item]
    proc = _helm(docker, docker_image, image, args)
    assert proc.returncode == 0, proc.stderr[-2000:]
    return [doc for doc in yaml.safe_load_all(proc.stdout) if doc]


def _pod_specs(manifests: list[dict[str, Any]]) -> Iterator[tuple[str, dict[str, Any]]]:
    for doc in manifests:
        if doc["kind"] in ("Deployment", "StatefulSet", "Job"):
            yield f"{doc['kind']}/{doc['metadata']['name']}", doc["spec"]["template"]["spec"]


TEST_DSN = "postgresql+asyncpg://bugclone:changeme@db.test.internal:5432/bugclone"


@pytest.mark.docker
@pytest.mark.req("FP-26", "FT-27")
def test_helm_lint_passes(docker: Any, docker_image: Callable[[str], str], tool_images: dict[str, str]) -> None:
    proc = _helm(
        docker,
        docker_image,
        tool_images["helm"],
        ["lint", "/charts/bugclone", "--set", f"secrets.databaseUrl={TEST_DSN}"],
    )
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    assert "0 chart(s) failed" in proc.stdout


@pytest.mark.docker
@pytest.mark.req("FP-26", "NFR-25", "TH-03", "FT-20")
def test_helm_manifests_meet_restricted_pod_security(
    docker: Any, docker_image: Callable[[str], str], tool_images: dict[str, str]
) -> None:
    manifests = _render(
        docker,
        docker_image,
        tool_images["helm"],
        [
            f"secrets.databaseUrl={TEST_DSN}",
            "postgresql.enabled=true",
            "ingress.enabled=true",
            "ingress.host=bugclone.test.internal",
            "ingress.tlsSecret=bugclone-tls",
            "worker.runner.dockerHost=tcp://runner.test.internal:2376",
            "worker.runner.tlsSecret=bugclone-docker-tls",
            "networkPolicy.externalEgress[0].cidr=10.20.0.0/16",
            "networkPolicy.externalEgress[0].ports={443,2376}",
        ],
    )
    kinds = [doc["kind"] for doc in manifests]
    assert kinds.count("Deployment") == 4 and "StatefulSet" in kinds and "Job" in kinds
    pods = list(_pod_specs(manifests))
    assert len(pods) == 6
    for name, pod in pods:
        context = pod["securityContext"]
        assert context["runAsNonRoot"] is True, name
        assert context["seccompProfile"]["type"] == "RuntimeDefault", name
        assert pod.get("automountServiceAccountToken") is False, name
        for flag in ("hostNetwork", "hostPID", "hostIPC"):
            assert not pod.get(flag), f"{name}: {flag}"
        assert not any("hostPath" in volume for volume in pod.get("volumes", [])), name
        for container in pod.get("initContainers", []) + pod["containers"]:
            where = f"{name}/{container['name']}"
            sc = container["securityContext"]
            assert sc["allowPrivilegeEscalation"] is False, where
            assert "ALL" in sc["capabilities"]["drop"] and not sc["capabilities"].get("add"), where
            assert not sc.get("privileged"), where
            assert sc.get("readOnlyRootFilesystem") is True, where
            image = container["image"]
            assert ":" in image.rsplit("/", 1)[-1] and not image.endswith(":latest"), where
            assert container.get("resources", {}).get("limits"), f"{where}: resource limits"
            assert not container.get("ports") or all("hostPort" not in p for p in container["ports"]), where
    services = [doc for doc in manifests if doc["kind"] == "Service"]
    assert all(doc["spec"].get("type", "ClusterIP") == "ClusterIP" for doc in services)
    ingress = next(doc for doc in manifests if doc["kind"] == "Ingress")
    assert ingress["spec"]["tls"] and ingress["spec"]["tls"][0]["secretName"] == "bugclone-tls"
    policies = [doc for doc in manifests if doc["kind"] == "NetworkPolicy"]
    default_deny = [
        p
        for p in policies
        if set(p["spec"].get("policyTypes", [])) == {"Ingress", "Egress"}
        and not p["spec"].get("ingress")
        and not p["spec"].get("egress")
    ]
    assert len(default_deny) == 1
    selector = default_deny[0]["spec"]["podSelector"].get("matchLabels", {})
    for doc in manifests:
        if doc["kind"] in ("Deployment", "StatefulSet", "Job"):
            labels = doc["spec"]["template"]["metadata"]["labels"]
            assert selector.items() <= labels.items(), f"{doc['metadata']['name']} escapes the default deny policy"
    worker = next(
        doc for doc in manifests if doc["kind"] == "Deployment" and doc["metadata"]["name"].endswith("worker")
    )
    env = {item["name"]: item.get("value") for item in worker["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["DOCKER_HOST"] == "tcp://runner.test.internal:2376"
    assert env.get("DOCKER_TLS_VERIFY") == "1"


@pytest.mark.docker
@pytest.mark.req("FP-26", "FT-27")
def test_helm_mcp_server_accepts_its_rendered_environment(
    docker: Any, docker_image: Callable[[str], str], tool_images: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found by the live kind install (stage 24): the MCP server refused the chart's in-cluster
    plain-HTTP API URL at start-up and crash-looped. The rendered environment must pass the same
    transport check the server runs (bugclone_sdk.config.check_transport_security)."""
    from bugclone_mcp.config import ServerConfig
    from bugclone_sdk.config import check_transport_security

    monkeypatch.delenv("BUGCLONE_ALLOW_INSECURE_HTTP", raising=False)
    manifests = _render(docker, docker_image, tool_images["helm"], [f"secrets.databaseUrl={TEST_DSN}"])
    mcp = next(doc for doc in manifests if doc["kind"] == "Deployment" and doc["metadata"]["name"].endswith("-mcp"))
    env = {
        item["name"]: item["value"]
        for item in mcp["spec"]["template"]["spec"]["containers"][0]["env"]
        if "value" in item
    }
    config = ServerConfig.from_env(env, home="/tmp/bugclone-home")
    assert config.api_url.startswith("http://") and config.api_url.endswith("-api:7460")
    check_transport_security(config.api_url, allow_insecure_http=config.allow_insecure_http)


K8S_MODE_SETS = [
    f"secrets.databaseUrl={TEST_DSN}",
    "postgresql.enabled=true",
    "worker.runner.mode=kubernetes",
    "worker.runner.dockerHost=tcp://runner.test.internal:2376",
    "worker.runner.tlsSecret=bugclone-docker-tls",
    "worker.runner.kubernetes.hardenedRuntimeClassName=gvisor",
    "worker.runner.kubernetes.nodeSelector.bugclone\\.dev/pool=sandbox",
    "worker.runner.kubernetes.tolerations[0].key=bugclone.dev/sandbox",
    "worker.runner.kubernetes.tolerations[0].operator=Equal",
    "worker.runner.kubernetes.tolerations[0].value=dedicated",
    "worker.runner.kubernetes.tolerations[0].effect=NoSchedule",
    "worker.runner.kubernetes.apiServerEgress[0].cidr=172.30.0.0/16",
    "worker.runner.kubernetes.apiServerEgress[0].ports={6443}",
]


def _named(manifests: list[dict[str, Any]], kind: str) -> dict[str, dict[str, Any]]:
    return {doc["metadata"]["name"]: doc for doc in manifests if doc["kind"] == kind}


def _deployment(manifests: list[dict[str, Any]], suffix: str) -> dict[str, Any]:
    return next(d for d in manifests if d["kind"] == "Deployment" and d["metadata"]["name"].endswith(suffix))


@pytest.mark.docker
@pytest.mark.req("FP-26", "FT-20", "TH-03", "NFR-25")
def test_helm_kubernetes_mode_confines_the_worker_to_its_sandbox_namespaces(
    docker: Any, docker_image: Callable[[str], str], tool_images: dict[str, str]
) -> None:
    """worker.runner.mode=kubernetes: the worker drives KubernetesRunner with a dedicated service account
    whose cluster-wide rights stop at creating and deleting its own bc-* namespaces; everything inside a
    sandbox namespace comes from a per-namespace RoleBinding, and an admission policy keeps the worker
    out of every other namespace (no privileged pods, no node access, restricted pods unchanged)."""
    manifests = _render(docker, docker_image, tool_images["helm"], K8S_MODE_SETS)
    accounts = _named(manifests, "ServiceAccount")
    assert set(accounts) == {"bc-bugclone", "bc-bugclone-worker"}
    assert all(sa.get("automountServiceAccountToken") is False for sa in accounts.values())

    worker = _deployment(manifests, "-worker")["spec"]["template"]["spec"]
    assert worker["serviceAccountName"] == "bc-bugclone-worker"
    assert worker.get("automountServiceAccountToken") is False
    token_volumes = [v for v in worker["volumes"] if "projected" in v]
    assert len(token_volumes) == 1
    sources = token_volumes[0]["projected"]["sources"]
    assert any("serviceAccountToken" in s and s["serviceAccountToken"]["expirationSeconds"] <= 3600 for s in sources)
    container = worker["containers"][0]
    mount = next(m for m in container["volumeMounts"] if m["name"] == token_volumes[0]["name"])
    assert mount["mountPath"] == "/var/run/secrets/kubernetes.io/serviceaccount" and mount["readOnly"] is True
    env = {item["name"]: item.get("value") for item in container["env"]}
    assert env["BUGCLONE_RUNNER_MODE"] == "kubernetes"
    assert env["BUGCLONE_K8S_SERVICE_ACCOUNT"] == "bugclone:bc-bugclone-worker"
    assert env["BUGCLONE_K8S_SANDBOX_ROLE"] == "bugclone-bc-bugclone-sandbox"
    assert env["BUGCLONE_K8S_EXECUTOR_ID"] == "bc-bugclone-worker"
    assert env["BUGCLONE_K8S_HARDENED_RUNTIME_CLASS"] == "gvisor"
    assert env["BUGCLONE_K8S_RUNTIME_CLASS"] == ""
    assert json.loads(env["BUGCLONE_K8S_NODE_SELECTOR"]) == {"bugclone.dev/pool": "sandbox"}
    assert json.loads(env["BUGCLONE_K8S_TOLERATIONS"])[0]["key"] == "bugclone.dev/sandbox"
    assert env["KUBECACHEDIR"].startswith("/tmp/")
    assert env["DOCKER_HOST"] == "tcp://runner.test.internal:2376"
    for name, pod in _pod_specs(manifests):
        assert pod.get("automountServiceAccountToken") is False, name
        if not name.endswith("-worker"):
            assert pod.get("serviceAccountName") in (None, "bc-bugclone"), name
            assert not any("projected" in v for v in pod.get("volumes", [])), name
        for flag in ("hostNetwork", "hostPID", "hostIPC"):
            assert not pod.get(flag), f"{name}: {flag}"
        for c in pod.get("initContainers", []) + pod["containers"]:
            assert c["securityContext"]["allowPrivilegeEscalation"] is False and not c["securityContext"].get(
                "privileged"
            )

    roles = _named(manifests, "ClusterRole")
    assert set(roles) == {"bugclone-bc-bugclone-sandbox", "bugclone-bc-bugclone-worker"}
    for role in roles.values():
        for rule in role["rules"]:
            assert "*" not in rule["verbs"] and "*" not in rule.get("resources", []), rule
            assert not {"escalate", "impersonate"} & set(rule["verbs"]), rule
            assert not {"nodes", "nodes/proxy", "clusterrolebindings", "serviceaccounts/token"} & set(rule["resources"])
    cluster_wide = roles["bugclone-bc-bugclone-worker"]["rules"]
    granted = {
        (g, r): set(rule["verbs"]) for rule in cluster_wide for g in rule["apiGroups"] for r in rule["resources"]
    }
    assert set(granted) == {
        ("", "namespaces"),
        ("node.k8s.io", "runtimeclasses"),
        ("rbac.authorization.k8s.io", "rolebindings"),
        ("rbac.authorization.k8s.io", "clusterroles"),
    }
    assert granted[("rbac.authorization.k8s.io", "rolebindings")] == {"create"}
    assert granted[("node.k8s.io", "runtimeclasses")] == {"get"}
    bind = next(rule for rule in cluster_wide if "clusterroles" in rule["resources"])
    assert bind["verbs"] == ["bind"] and bind["resourceNames"] == ["bugclone-bc-bugclone-sandbox"]
    sandbox = roles["bugclone-bc-bugclone-sandbox"]["rules"]
    sandbox_resources = {r for rule in sandbox for r in rule["resources"]}
    assert {"pods/exec", "pods/log", "deployments", "jobs", "networkpolicies", "secrets"} <= sandbox_resources
    assert not {"namespaces", "rolebindings", "roles", "persistentvolumes"} & sandbox_resources
    bindings = _named(manifests, "ClusterRoleBinding")
    assert list(bindings) == ["bugclone-bc-bugclone-worker"], "the sandbox role is only ever bound per namespace"
    binding = bindings["bugclone-bc-bugclone-worker"]
    assert binding["roleRef"]["name"] == "bugclone-bc-bugclone-worker"
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "bc-bugclone-worker", "namespace": "bugclone"}]
    assert not _named(manifests, "RoleBinding") and not _named(manifests, "Role")

    policies = _named(manifests, "ValidatingAdmissionPolicy")
    assert len(policies) == 1
    policy = next(iter(policies.values()))["spec"]
    assert policy["failurePolicy"] == "Fail"
    assert "system:serviceaccount:bugclone:bc-bugclone-worker" in policy["matchConditions"][0]["expression"]
    resources = {r for rule in policy["matchConstraints"]["resourceRules"] for r in rule["resources"]}
    assert resources == {"namespaces", "rolebindings"}
    rules = " ".join(v["expression"] for v in policy["validations"])
    for needle in ('"bc-"', "pod-security.kubernetes.io/enforce", "bugclone-bc-bugclone-sandbox", "bc-bugclone-worker"):
        assert needle in rules
    policy_bindings = list(_named(manifests, "ValidatingAdmissionPolicyBinding").values())
    assert len(policy_bindings) == 1 and policy_bindings[0]["spec"]["validationActions"] == ["Deny"]

    egress = next(
        p for p in manifests if p["kind"] == "NetworkPolicy" and p["metadata"]["name"].endswith("worker-kubernetes-api")
    )
    assert egress["spec"]["podSelector"]["matchLabels"]["app.kubernetes.io/component"] == "worker"
    assert egress["spec"]["egress"][0]["to"][0]["ipBlock"]["cidr"] == "172.30.0.0/16"
    assert egress["spec"]["egress"][0]["ports"] == [{"protocol": "TCP", "port": 6443}]


@pytest.mark.docker
@pytest.mark.req("FP-26", "TH-03")
def test_helm_remote_docker_mode_has_no_kubernetes_api_access(
    docker: Any, docker_image: Callable[[str], str], tool_images: dict[str, str]
) -> None:
    manifests = _render(docker, docker_image, tool_images["helm"], [f"secrets.databaseUrl={TEST_DSN}"])
    kinds = {doc["kind"] for doc in manifests}
    assert not kinds & {"ClusterRole", "ClusterRoleBinding", "Role", "RoleBinding", "ValidatingAdmissionPolicy"}
    for name, pod in _pod_specs(manifests):
        assert pod.get("automountServiceAccountToken") is False, name
        assert not any("projected" in v for v in pod.get("volumes", [])), name
    worker = _deployment(manifests, "-worker")["spec"]["template"]["spec"]
    env = {item["name"]: item.get("value") for item in worker["containers"][0]["env"]}
    assert env["BUGCLONE_RUNNER_MODE"] == "remoteDocker" and "BUGCLONE_K8S_SANDBOX_ROLE" not in env


@pytest.mark.docker
@pytest.mark.req("FP-26", "FR-47", "NFR-25")
def test_helm_migration_job_registers_a_generated_operator_token(
    docker: Any, docker_image: Callable[[str], str], tool_images: dict[str, str]
) -> None:
    """The chart's first operator credential: a random bct_ token in a kept Secret, registered by the
    migration job from that Secret (never on its command line, never printed)."""
    manifests = _render(docker, docker_image, tool_images["helm"], [f"secrets.databaseUrl={TEST_DSN}"])
    secret = _named(manifests, "Secret")["bc-bugclone-operator-token"]
    assert secret["metadata"]["annotations"]["helm.sh/resource-policy"] == "keep"
    token = base64.b64decode(secret["data"]["token"]).decode("ascii")
    assert re.fullmatch(r"bct_[A-Za-z0-9_-]{43}", token)
    job = next(doc for doc in manifests if doc["kind"] == "Job")
    pod = job["spec"]["template"]["spec"]
    assert [c["args"][:3] for c in pod["initContainers"]] == [["alembic", "-c", "migrations/alembic.ini"]]
    register = pod["containers"][0]
    assert register["args"][:5] == ["python", "-m", "bugclone_api", "operator-token", "--from-env"]
    assert "BUGCLONE_INITIAL_OPERATOR_TOKEN" in register["args"] and token not in json.dumps(job)
    ref = next(e for e in register["env"] if e["name"] == "BUGCLONE_INITIAL_OPERATOR_TOKEN")["valueFrom"]
    assert ref["secretKeyRef"] == {"name": "bc-bugclone-operator-token", "key": "token", "optional": True}
    assert register["securityContext"]["readOnlyRootFilesystem"] is True
    disabled = _render(
        docker,
        docker_image,
        tool_images["helm"],
        [f"secrets.databaseUrl={TEST_DSN}", "bootstrap.operatorToken.enabled=false"],
    )
    assert "bc-bugclone-operator-token" not in _named(disabled, "Secret")
    job = next(doc for doc in disabled if doc["kind"] == "Job")["spec"]["template"]["spec"]
    assert [c["args"][0] for c in job["containers"]] == ["alembic"] and not job.get("initContainers")


@pytest.mark.docker
@pytest.mark.req("FP-26", "NFR-25", "TH-10", "FR-47")
@pytest.mark.parametrize(
    ("sets", "message"),
    [
        (["image.tag=latest"], "schema"),
        (["containerSecurityContext.privileged=true"], "schema"),
        (["podSecurityContext.runAsNonRoot=false"], "schema"),
        (["ingress.enabled=true", "ingress.host=bugclone.test.internal"], "ingress.tlsSecret is required"),
        (["worker.runner.mode=privileged"], "schema"),
        (["worker.runner.mode=kubernetes", "serviceAccount.create=false"], "worker.runner.mode=kubernetes needs"),
    ],
    ids=["latest-tag", "privileged", "root", "ingress-without-tls", "unknown-runner-mode", "kubernetes-without-sa"],
)
def test_helm_refuses_insecure_values(
    sets: list[str], message: str, docker: Any, docker_image: Callable[[str], str], tool_images: dict[str, str]
) -> None:
    args = ["template", "bc", "/charts/bugclone", "--set", f"secrets.databaseUrl={TEST_DSN}"]
    for item in sets:
        args += ["--set", item]
    proc = _helm(docker, docker_image, tool_images["helm"], args)
    assert proc.returncode != 0
    assert message in proc.stderr


@pytest.mark.docker
@pytest.mark.req("FP-27", "FR-46")
def test_promtool_accepts_config_and_rules(
    docker: Any, docker_image: Callable[[str], str], tool_images: dict[str, str]
) -> None:
    image = docker_image(tool_images["prometheus"])
    mounts = [(INFRA / "prometheus", "/etc/prometheus")]
    rules = docker.run_container(
        image, ["check", "rules", "/etc/prometheus/alerts.yml"], mounts=mounts, entrypoint="/bin/promtool"
    )
    assert rules.returncode == 0, rules.stdout + rules.stderr
    assert "SUCCESS" in rules.stdout + rules.stderr
    config = docker.run_container(
        image, ["check", "config", "/etc/prometheus/prometheus.yml"], mounts=mounts, entrypoint="/bin/promtool"
    )
    assert config.returncode == 0, config.stdout + config.stderr


@pytest.mark.docker
@pytest.mark.req("FR-47", "TH-15")
def test_caddy_validates_the_caddyfile(
    docker: Any, docker_image: Callable[[str], str], tool_images: dict[str, str]
) -> None:
    proc = docker.run_container(
        docker_image(tool_images["caddy"]),
        ["caddy", "validate", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"],
        mounts=[(INFRA / "caddy", "/etc/caddy")],
        env={"BUGCLONE_DOMAIN": "bugclone.test.internal", "BUGCLONE_TLS": "internal"},
    )
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    assert "Valid configuration" in proc.stdout + proc.stderr


@pytest.mark.docker
@pytest.mark.req("FR-44", "TH-13")
def test_otel_collector_validates_its_config(
    docker: Any, docker_image: Callable[[str], str], tool_images: dict[str, str]
) -> None:
    proc = docker.run_container(
        docker_image(tool_images["otelcol"]),
        ["validate", "--config", "/etc/otelcol-contrib/config.yaml"],
        mounts=[(COMPOSE_DIR / "otel-collector.yaml", "/etc/otelcol-contrib/config.yaml")],
    )
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]


@pytest.mark.docker
@pytest.mark.req("TH-10", "G-08")
@pytest.mark.parametrize("path", DOCKERFILES, ids=_rel)
def test_dockerfile_passes_build_checks(path: Path, docker: Any) -> None:
    proc = docker.command(["build", "--check", "--file", str(path), str(REPO_ROOT)], cwd=REPO_ROOT, timeout=600)
    if proc.returncode != 0 and "unknown flag: --check" in proc.stderr:
        pytest.skip("docker buildx without --check support")
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    assert "WARNING" not in proc.stdout.upper().replace("NO WARNINGS", "")
