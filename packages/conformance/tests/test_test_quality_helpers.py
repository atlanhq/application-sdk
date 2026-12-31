"""T005: a test that asserts through a helper it defines or imports from tests/."""

from __future__ import annotations

from pathlib import Path

import pytest

from conformance.suite.checks.test_quality import scan_path
from tests._helpers import ids

_HELPER = "def check(actual, expected):\n    assert actual == expected\n"
_TEST = "def test_x():\n    check(work(), 1)\n"
_ASYNC_HELPER = "async " + _HELPER


def _scan(root: Path, test: str, helper: str = _HELPER, at: str = "tests/unit/kit.py"):
    for name, text in {at: helper, "tests/unit/test_x.py": test}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return ids(scan_path(root / "tests/unit/test_x.py", root))


@pytest.mark.parametrize(
    "test",
    [
        pytest.param(_HELPER + _TEST, id="same-file"),
        pytest.param("from tests.unit.kit import check\n" + _TEST, id="absolute"),
        pytest.param("from .kit import check\n" + _TEST, id="relative"),
        pytest.param(
            "from tests.unit.kit import check as same\n"
            "def test_x():\n    for case in CASES:\n        same(work(case), 1)\n",
            id="aliased-in-a-loop",
        ),
    ],
)
def test_asserting_helper_counts(tmp_path: Path, test: str) -> None:
    assert _scan(tmp_path, test) == []


@pytest.mark.parametrize(
    "helper",
    [
        pytest.param("def check(a, b):\n    print(a, b)\n", id="asserts-nothing"),
        pytest.param("def check(a, b):\n    assert True\n", id="vacuous"),
        pytest.param(
            "def check(a, b):\n    def later():\n        assert a == b\n    return later\n",
            id="assert-only-in-a-nested-function",
        ),
        pytest.param(
            "import pytest\n@pytest.fixture\ndef check():\n    assert ready()\n",
            id="fixture",
        ),
        pytest.param(_HELPER + "check = print\n", id="rebound"),
        pytest.param(_HELPER + "    yield\n", id="generator"),
    ],
)
def test_helper_that_does_not_assert_still_fires(tmp_path: Path, helper: str) -> None:
    test = "from tests.unit.kit import check\n" + _TEST
    assert _scan(tmp_path, test, helper) == ["T005"]


def test_product_code_with_an_assert_is_not_a_test_helper(tmp_path: Path) -> None:
    test = "from app.kit import check\n" + _TEST
    assert _scan(tmp_path, test, at="app/kit.py") == ["T005"]


@pytest.mark.parametrize(
    "test",
    [
        pytest.param("def test_x(check):\n    check(work(), 1)\n", id="parameter"),
        pytest.param("def test_x():\n    work(check)\n", id="passed-not-called"),
        pytest.param("def test_x():\n    obj.check(work(), 1)\n", id="method"),
    ],
)
def test_same_name_that_is_not_the_helper_still_fires(
    tmp_path: Path, test: str
) -> None:
    assert _scan(tmp_path, "from tests.unit.kit import check\n" + test) == ["T005"]


@pytest.mark.parametrize("rebind", ["check = print\n", "def check(a, b): ...\n"])
def test_imported_helper_the_test_module_rebinds_still_fires(
    tmp_path: Path, rebind: str
) -> None:
    test = "from tests.unit.kit import check\n" + rebind + _TEST
    assert _scan(tmp_path, test) == ["T005"]


@pytest.mark.parametrize(
    ("test", "expected"),
    [
        ("async def test_x():\n    await check(work(), 1)\n", []),
        ("def test_x():\n    asyncio.run(check(work(), 1))\n", []),
        ("def test_x():\n    loop.run_until_complete(check(work(), 1))\n", []),
        ("async def test_x():\n    await gather(check(a, 1), check(b, 1))\n", []),
        ("def test_x():\n    check(work(), 1)\n", ["T005"]),
        ("async def test_x():\n    await work()\n    check(1, 1)\n", ["T005"]),
    ],
)
@pytest.mark.parametrize("imported", [True, False])
def test_async_helper_counts_only_when_it_runs(
    tmp_path: Path, test: str, expected: list[str], imported: bool
) -> None:
    prefix = "from tests.unit.kit import check\n" if imported else _ASYNC_HELPER
    assert _scan(tmp_path, prefix + test, _ASYNC_HELPER) == expected
