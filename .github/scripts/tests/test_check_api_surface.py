"""Tests for check_api_surface.py."""

from __future__ import annotations

from pathlib import Path

import check_api_surface as surface
import pytest

REPO = Path(__file__).resolve().parents[3]

_PYPROJECT = """
[project]
name = "atlan-application-sdk-api"
version = "0.0.0"
dependencies = ["pydantic>=2", "fastapi>=0.1"]
"""


def _tree(tmp_path: Path, files: dict[str, str], listed: list[str]) -> Path:
    (tmp_path / "packages/api").mkdir(parents=True)
    (tmp_path / "packages/api/pyproject.toml").write_text(_PYPROJECT)
    (tmp_path / "packages/api/api-files.txt").write_text(
        "# comment\n" + "\n".join(listed) + "\n"
    )
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


_BASE = {
    "application_sdk/__init__.py": "",
    "application_sdk/handler/__init__.py": "",
    "application_sdk/execution/__init__.py": "import temporalio\n",
    "application_sdk/execution/worker.py": "",
}
_LISTED = [
    "application_sdk/__init__.py",
    "application_sdk/handler/__init__.py",
    "application_sdk/handler/base.py",
]


def _messages(tmp_path: Path, base_py: str) -> list[str]:
    root = _tree(
        tmp_path, {**_BASE, "application_sdk/handler/base.py": base_py}, _LISTED
    )
    return [p.message for p in surface.check(root)]


@pytest.mark.parametrize(
    "src",
    [
        "from application_sdk.handler import x\n",
        "import pydantic\nfrom fastapi import FastAPI\nfrom starlette import status\n",
        "import json\nfrom __future__ import annotations\n",
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n    from application_sdk.execution.worker import W\n",
        "def f():\n"
        "    try:\n"
        "        from application_sdk.execution.worker import W\n"
        "    except ModuleNotFoundError as exc:\n"
        "        if exc.name != 'application_sdk.execution':\n"
        "            raise\n",
        "def f():\n"
        "    try:\n"
        "        import temporalio\n"
        "    except (ImportError, ModuleNotFoundError):\n"
        "        pass\n",
    ],
)
def test_clean(tmp_path: Path, src: str) -> None:
    assert _messages(tmp_path, src) == []


@pytest.mark.parametrize(
    ("src", "fragment"),
    [
        ("from application_sdk.execution.worker import W\n", "not in"),
        ("from application_sdk.execution import worker\n", "not in"),
        ("from ..execution import worker\n", "not in"),
        ("import temporalio\n", "does not declare"),
        # pydantic happens to bring typing_extensions today, but it is not part
        # of pydantic's API: a file that imports it needs its own declaration.
        ("from typing_extensions import deprecated\n", "does not declare"),
        (
            "def f():\n    from application_sdk.execution.worker import W\n",
            "without a try/except ModuleNotFoundError",
        ),
        (
            "def f():\n"
            "    try:\n"
            "        from application_sdk.execution.worker import W\n"
            "    except Exception:\n"
            "        pass\n",
            "without a try/except ModuleNotFoundError",
        ),
        ("def f():\n    import temporalio\n", "does not declare"),
        ("from application_sdk.revision import X\n", "does not exist"),
        (
            "def f():\n"
            "    try:\n"
            "        from application_sdk.revision import X\n"
            "    except ModuleNotFoundError:\n"
            "        pass\n",
            "does not exist",
        ),
        ("import application_sdk.handler.nope\n", "does not exist"),
        # Only a positive TYPE_CHECKING guard skips its body: a negated one runs.
        (
            "from typing import TYPE_CHECKING\n"
            "if not TYPE_CHECKING:\n"
            "    from application_sdk.execution.worker import W\n",
            "not in",
        ),
    ],
)
def test_flagged(tmp_path: Path, src: str, fragment: str) -> None:
    messages = _messages(tmp_path, src)
    assert len(messages) == 1, messages
    assert fragment in messages[0]


_OTEL_DECLARED = """
[project]
name = "atlan-application-sdk-api"
version = "0.0.0"
dependencies = ["opentelemetry-api>=1.45"]
"""


def _otel_messages(tmp_path: Path, base_py: str) -> list[str]:
    root = _tree(
        tmp_path, {**_BASE, "application_sdk/handler/base.py": base_py}, _LISTED
    )
    (root / "packages/api/pyproject.toml").write_text(_OTEL_DECLARED)
    return [p.message for p in surface.check(root)]


@pytest.mark.parametrize(
    "src",
    [
        "from opentelemetry import metrics\n",
        "from opentelemetry.metrics import Observation\n",
        "import opentelemetry.trace\n",
        "from opentelemetry._logs import get_logger\n",
        "from opentelemetry.logs import get_logger\n",
    ],
)
def test_opentelemetry_api_subpackages_are_provided(tmp_path: Path, src: str) -> None:
    assert _otel_messages(tmp_path, src) == []


@pytest.mark.parametrize(
    "src",
    [
        "import opentelemetry.sdk.metrics\n",
        "from opentelemetry.sdk.metrics import MeterProvider\n",
        "from opentelemetry import sdk\n",
        "from opentelemetry.exporter.otlp.proto.grpc import trace_exporter\n",
    ],
)
def test_opentelemetry_sdk_side_is_not_provided_by_the_api_dist(
    tmp_path: Path, src: str
) -> None:
    """opentelemetry is a namespace split across distributions (lens F-0e7fa4).

    Declaring opentelemetry-api must not let an api file import the SDK half,
    which the api wheel does not install.
    """
    messages = _otel_messages(tmp_path, src)
    assert len(messages) == 1, messages
    assert "does not declare" in messages[0]
    assert "opentelemetry." in messages[0]


def test_unlisted_parent_package(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {**_BASE, "application_sdk/handler/base.py": ""},
        ["application_sdk/__init__.py", "application_sdk/handler/base.py"],
    )
    (problem,) = surface.check(root)
    assert "parent package application_sdk/handler/__init__.py" in problem.message


def test_missing_listed_file(tmp_path: Path) -> None:
    root = _tree(tmp_path, _BASE, _LISTED)
    (problem,) = surface.check(root)
    assert "application_sdk/handler/base.py does not exist" in problem.message


def test_the_real_api_surface_is_clean() -> None:
    assert [str(p) for p in surface.check(REPO)] == []


def test_the_real_check_catches_a_worker_import(tmp_path: Path) -> None:
    """Mutation check: the real list flags a worker import added to a listed file."""
    listed = surface.listed_files(REPO)
    files = {rel: (REPO / rel).read_text() for rel in listed}
    files["application_sdk/handler/base.py"] += (
        "\nfrom application_sdk.execution import run_dev_combined\n"
    )
    root = _tree(tmp_path, files, listed)
    (tmp_path / "packages/api/pyproject.toml").write_text(
        (REPO / "packages/api/pyproject.toml").read_text()
    )
    (tmp_path / "application_sdk/execution").mkdir(parents=True, exist_ok=True)
    (tmp_path / "application_sdk/execution/__init__.py").write_text("")
    messages = [str(p) for p in surface.check(root)]
    assert any(
        "handler/base.py" in m and "application_sdk.execution" in m for m in messages
    ), messages


_GROUPED = """
[project]
name = "atlan-application-sdk-api"
version = "0.0.0"
dependencies = ["pydantic>=2"]

[project.optional-dependencies]
sql = ["sqlalchemy>=2", "httpx>=0.27"]

[tool.atlan-api.seeds]
core = ["application_sdk.handler.base"]
sql = ["application_sdk.clients.sql"]
"""


def _grouped(tmp_path: Path, handler_src: str, sql_src: str) -> list[str]:
    root = _tree(
        tmp_path,
        {
            "application_sdk/__init__.py": "",
            "application_sdk/handler/__init__.py": "",
            "application_sdk/handler/base.py": handler_src,
            "application_sdk/clients/__init__.py": "",
            "application_sdk/clients/sql.py": sql_src,
        },
        [
            "application_sdk/__init__.py",
            "application_sdk/clients/__init__.py",
            "application_sdk/clients/sql.py",
            "application_sdk/handler/__init__.py",
            "application_sdk/handler/base.py",
        ],
    )
    (root / "packages/api/pyproject.toml").write_text(_GROUPED)
    return [p.message for p in surface.check(root)]


def test_a_group_file_may_import_its_extras_deps_at_module_level(
    tmp_path: Path,
) -> None:
    assert (
        _grouped(tmp_path, "import pydantic\n", "import httpx\nimport pydantic\n") == []
    )


def test_a_core_file_may_not_import_an_extras_dep_at_module_level(
    tmp_path: Path,
) -> None:
    (message,) = _grouped(tmp_path, "import httpx\n", "")
    assert "does not declare" in message
