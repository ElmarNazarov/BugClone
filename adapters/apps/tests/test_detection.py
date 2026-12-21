# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import os
from pathlib import Path

import pytest

from bugclone_adapter_sdk import AdapterLifecycleError
from bugclone_adapters_apps import DETECTION_ORDER, detect_adapter, list_app_adapters

DEMO_ADAPTERS = {
    "demo-order-system": "fastapi-postgres",
    "demo-api": "node-express-postgres",
    "demo-data-only": "compose-generic",
    "warehouse-crm": "fastapi-postgres",
}


@pytest.mark.req("FR-10", "FP-02")
@pytest.mark.parametrize(("demo", "adapter"), sorted(DEMO_ADAPTERS.items()))
def test_demo_manifest_selects_adapter(examples_dir: Path, demo: str, adapter: str) -> None:
    assert detect_adapter(examples_dir / demo) == adapter


@pytest.mark.req("FR-10", "FP-02")
@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (
            {"pyproject.toml": '[project]\nname = "x"\ndependencies = ["fastapi>=0.110", "psycopg[binary]"]\n'},
            "fastapi-postgres",
        ),
        ({"requirements.txt": "# api\nFastAPI==0.115.0 ; python_version >= '3.12'\n"}, "fastapi-postgres"),
        ({"pyproject.toml": '[tool.poetry.dependencies]\npython = "^3.12"\nfastapi = "*"\n'}, "fastapi-postgres"),
        ({"package.json": '{"dependencies": {"express": "^5.0.0", "pg": "^8"}}'}, "node-express-postgres"),
        ({"package.json": '{"dependencies": {"@nestjs/core": "^11", "express": "^5"}}'}, "nestjs"),
        ({"manage.py": "", "requirements.txt": "Django==5.2\n"}, "django"),
        ({"requirements.txt": "django\n"}, "django"),
        ({"compose.yaml": "services:\n  web:\n    image: nginx:1.27\n"}, "compose-generic"),
        ({"docker-compose.yml": "services:\n  web:\n    image: nginx:1.27\n"}, "compose-generic"),
        ({"Dockerfile": "FROM busybox:1.37\n"}, "generic-http"),
    ],
)
def test_layout_heuristics(make_snapshot, files: dict[str, str], expected: str) -> None:
    assert detect_adapter(make_snapshot(files)) == expected


@pytest.mark.req("FR-10")
def test_manifest_wins_over_heuristics(make_snapshot) -> None:
    root = make_snapshot(
        {
            "package.json": '{"dependencies": {"express": "5"}}',
            "bugclone.app.yaml": "name: x\nadapter: generic-http\nservices:\n  - name: app\n    role: backend\n"
            "    image: example/app:1.0\n",
        }
    )
    assert detect_adapter(root) == "generic-http"


@pytest.mark.req("FR-10", "FT-01")
def test_unknown_layout_is_unsupported(make_snapshot) -> None:
    with pytest.raises(AdapterLifecycleError) as exc:
        detect_adapter(make_snapshot({"README.md": "nothing to run\n"}))
    assert exc.value.lifecycle_code == "unsupported"
    assert exc.value.remediation


@pytest.mark.req("FR-10", "FT-01")
def test_missing_snapshot_is_missing_dependency(tmp_path: Path) -> None:
    with pytest.raises(AdapterLifecycleError) as exc:
        detect_adapter(tmp_path / "absent")
    assert exc.value.lifecycle_code == "missing_dependency"


@pytest.mark.req("FR-10", "FT-01")
def test_invalid_manifest_is_typed_error(make_snapshot) -> None:
    with pytest.raises(AdapterLifecycleError) as exc:
        detect_adapter(make_snapshot({"bugclone.app.yaml": "services: [unclosed\n"}))
    assert exc.value.lifecycle_code == "corrupt_artifact"


@pytest.mark.req("TH-02", "T-31", "G-02")
def test_detection_never_executes_snapshot_code(make_snapshot, tmp_path: Path) -> None:
    sentinel = tmp_path / "executed"
    payload = f"open({str(sentinel)!r}, 'w').write('x')\n"
    root = make_snapshot(
        {
            "manage.py": payload,
            "setup.py": payload,
            "conftest.py": payload,
            "package.json": '{"scripts": {"preinstall": "touch executed"}, "dependencies": {"express": "5"}}',
        }
    )
    assert detect_adapter(root) == "django"
    assert not sentinel.exists()


@pytest.mark.req("FR-10")
def test_detection_order_covers_every_builtin() -> None:
    assert sorted(DETECTION_ORDER) == sorted(m.name for m in list_app_adapters())


@pytest.mark.req("TH-06")
def test_symlinked_manifest_is_never_followed(make_snapshot, tmp_path: Path) -> None:
    outside = tmp_path / "outside.yaml"
    outside.write_text("name: x\nadapter: django\nservices: []\n", encoding="utf-8")
    root = make_snapshot({"Dockerfile": "FROM busybox:1.37\n"})
    try:
        os.symlink(outside, root / "bugclone.app.yaml")
    except OSError:
        pytest.skip("creating symbolic links needs a privilege this host does not grant")
    with pytest.raises(AdapterLifecycleError) as exc:
        detect_adapter(root)
    assert exc.value.lifecycle_code == "permission_denied"
