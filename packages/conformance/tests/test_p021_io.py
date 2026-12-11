"""P021's exact-match I/O set: every member is flagged in workflow code.

``_IO_EXACT`` is one of several layers in ``_is_io_target``. Two of its members
(``open`` and ``os.listdir``) are also matched by inventories P021 borrows from
P023 (its client factories and its traversal set), so an end-to-end scan alone
would keep passing if either were deleted from ``_IO_EXACT``. The second test
therefore turns those borrowed layers off and checks that the exact set flags
each member by itself: deleting any member fails it.

The members are listed here by hand, not read from ``_IO_EXACT``: a case list
derived from the set would shrink along with it.
"""

from __future__ import annotations

import pytest

from conformance.suite.checks.determinism import _p021_io, scan_text

# (resolved target, the workflow-code call that reaches it)
_EXACT_CASES: list[tuple[str, str]] = [
    ("open", "f = open('/tmp/x')"),
    ("os.getenv", "v = os.getenv('HOME')"),
    ("os.system", "os.system('ls')"),
    ("os.popen", "p = os.popen('ls')"),
    ("os.environ.get", "v = os.environ.get('HOME')"),
    ("os.listdir", "names = os.listdir('/tmp')"),
]
_CASE_IDS = [target for target, _ in _EXACT_CASES]


def _p021(stmt: str) -> list:
    src = (
        "import os\n"
        "from application_sdk.app import App\n"
        "class MyApp(App):\n"
        "    async def run(self, input):\n"
        f"        {stmt}\n"
    )
    return [f for f in scan_text(src, "app/x.py") if f.rule_id == "P021"]


@pytest.mark.parametrize(("target", "stmt"), _EXACT_CASES, ids=_CASE_IDS)
def test_exact_member_is_flagged_in_workflow_code(target: str, stmt: str) -> None:
    (finding,) = _p021(stmt)
    assert f"'{target}()'" in finding.message


@pytest.mark.parametrize(("target", "stmt"), _EXACT_CASES, ids=_CASE_IDS)
def test_exact_member_is_flagged_by_the_exact_set_alone(
    target: str, stmt: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_p021_io, "is_client_factory", lambda _target: False)
    monkeypatch.setattr(_p021_io, "is_data_scale_io", lambda _target: False)
    (finding,) = _p021(stmt)
    assert f"'{target}()'" in finding.message
