"""D003: a dependency that another library imports on the app's behalf."""

from __future__ import annotations

from pathlib import Path

import pytest

from conformance.suite.checks.dependency_conformance._unused import (
    _collect_top_level_imports,
)


def _modules(tmp_path: Path, *sources: str) -> set[str]:
    paths = []
    for index, source in enumerate(sources):
        path = tmp_path / f"m{index}.py"
        path.write_text(source, encoding="utf-8")
        paths.append(path)
    return _collect_top_level_imports(paths)


@pytest.mark.parametrize(
    "source", ["import zoneinfo\n", "from zoneinfo import ZoneInfo\n"]
)
def test_zoneinfo_uses_tzdata(tmp_path: Path, source: str) -> None:
    assert "tzdata" in _modules(tmp_path, source)


def test_datetime_alone_does_not_use_tzdata(tmp_path: Path) -> None:
    assert "tzdata" not in _modules(tmp_path, "from datetime import timezone\n")


@pytest.mark.parametrize("method", ["fetchdf", "fetch_df", "fetch_df_chunk"])
def test_duckdb_dataframe_fetch_uses_pandas_across_modules(
    tmp_path: Path, method: str
) -> None:
    modules = _modules(
        tmp_path, "import duckdb\n", f"rows = conn.execute(q).{method}()\n"
    )
    assert "pandas" in modules


@pytest.mark.parametrize(
    "sources",
    [
        pytest.param(
            ("import duckdb\n", "conn.execute(q).fetchall()\n"), id="no-dataframe"
        ),
        pytest.param(("conn.execute(q).fetchdf()\n",), id="no-duckdb"),
        pytest.param(("import duckdb\n", "x.df()\n"), id="ambiguous-df"),
    ],
)
def test_pandas_is_not_assumed(tmp_path: Path, sources: tuple[str, ...]) -> None:
    assert "pandas" not in _modules(tmp_path, *sources)
