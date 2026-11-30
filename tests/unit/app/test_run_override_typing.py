"""Overriding ``App.run`` with the app's own Input and Output type-checks.

Every app narrows ``run``: ``async def run(self, input: MyInput) -> MyOutput``
is the shape the getting-started guide, the reference docs and ``App``'s own
docstring teach. While ``App.run`` was typed ``run(self, input: Input)``, that
override was ``reportIncompatibleMethodOverride`` under pyright ``standard``,
the floor conformance D008 holds apps to, so an author's first app failed its
own CI type-check. ``App`` is generic over what ``run`` takes and returns, with
no defaults, so a bare ``App`` subclass may narrow both and an
``App[MyInput, MyOutput]`` subclass is checked against them.

``[tool.pyright]`` excludes ``tests``, so these run pyright themselves, on the
author's code, under the repo's rules.
"""

from __future__ import annotations

import re
from pathlib import Path

from application_sdk.app import App
from application_sdk.contracts import Input, Output
from tests.unit._pyright import REPO, run_pyright

_GETTING_STARTED = REPO / "docs" / "guides" / "getting-started.md"
_PYTHON_FENCE = re.compile(r"```python\n(?P<code>.*?)\n```", re.DOTALL)

_CONTRACTS = """\
from application_sdk.app import App
from application_sdk.contracts import Input, Output


class HelloInput(Input):
    name: str = "world"


class OtherInput(Input):
    other: str = ""


class HelloOutput(Output):
    message: str = ""
"""


def _getting_started_app() -> str:
    """The guide's ``app.py`` block, verbatim."""
    blocks = [
        m["code"]
        for m in _PYTHON_FENCE.finditer(_GETTING_STARTED.read_text(encoding="utf-8"))
        if "(App):" in m["code"]
    ]
    assert len(blocks) == 1, "expected one App block in getting-started.md"
    return blocks[0] + "\n"


def test_getting_started_app_has_no_pyright_errors(tmp_path: Path) -> None:
    report = run_pyright(tmp_path, {"app.py": _getting_started_app()})

    assert report.files_analyzed == 1
    assert not report.errors, (
        "The getting-started app fails pyright. An author who copies it fails "
        "their own CI type-check:\n" + "\n".join(report.errors)
    )


def test_parameterised_app_with_matching_run_has_no_pyright_errors(
    tmp_path: Path,
) -> None:
    code = (
        _CONTRACTS
        + """

class HelloApp(App[HelloInput, HelloOutput]):
    async def run(self, input: HelloInput) -> HelloOutput:
        return HelloOutput(message=input.name)
"""
    )
    report = run_pyright(tmp_path, {"app.py": code})

    assert not report.errors, "\n".join(report.errors)


def test_parameterised_app_still_checks_the_run_override(tmp_path: Path) -> None:
    """Opting in with ``App[In, Out]`` keeps pyright checking ``run`` against them."""
    code = (
        _CONTRACTS
        + """

class HelloApp(App[HelloInput, HelloOutput]):
    async def run(self, input: OtherInput) -> HelloOutput:
        return HelloOutput(message=input.other)
"""
    )
    report = run_pyright(tmp_path, {"app.py": code})

    assert len(report.errors) == 1, "\n".join(report.errors)
    assert "reportIncompatibleMethodOverride" in report.errors[0]


class _TypedRunInput(Input):
    value: str = ""


class _TypedRunOutput(Output):
    result: str = ""


def test_parameterised_app_registers_its_run_contracts() -> None:
    """Subscripting ``App`` changes nothing at runtime: registration reads ``run``."""

    class ParameterisedRunApp(App[_TypedRunInput, _TypedRunOutput]):
        async def run(self, input: _TypedRunInput) -> _TypedRunOutput:
            return _TypedRunOutput(result=input.value)

    assert ParameterisedRunApp._input_type is _TypedRunInput
    assert ParameterisedRunApp._output_type is _TypedRunOutput
