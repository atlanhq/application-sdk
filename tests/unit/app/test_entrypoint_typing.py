"""``@entrypoint`` keeps the decorated method's type under pyright.

Bare ``@entrypoint`` is the documented form. Without an ``@overload`` pair,
pyright inferred the decorated method as a union of the method and the
decorator factory, so a direct call such as ``await app.extract(I())`` failed
with ``Expected 0 positional arguments``. This runs pyright on a probe app
that uses both forms and checks the revealed types and the absence of errors.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import msgspec

_PROBE = """
from dataclasses import dataclass

from application_sdk.app import App, entrypoint
from application_sdk.contracts.base import Input, Output


@dataclass
class ProbeInput(Input):
    value: str = ""


@dataclass
class ProbeOutput(Output):
    count: int = 0


class ProbeApp(App):
    @entrypoint
    async def extract(self, input: ProbeInput) -> ProbeOutput:
        return ProbeOutput()

    @entrypoint(name="mine", default=True)
    async def mine(self, input: ProbeInput) -> ProbeOutput:
        return ProbeOutput()


async def call(app: ProbeApp) -> None:
    reveal_type(app.extract)
    reveal_type(app.mine)
    extracted: ProbeOutput = await app.extract(ProbeInput())
    mined: ProbeOutput = await app.mine(ProbeInput())
"""

_METHOD_TYPE = "(input: ProbeInput) -> CoroutineType[Any, Any, ProbeOutput]"


def test_decorated_entrypoints_keep_the_method_signature(tmp_path: Path) -> None:
    probe = tmp_path / "probe.py"
    probe.write_text(_PROBE, encoding="utf-8")
    (tmp_path / "pyrightconfig.json").write_text(
        msgspec.json.encode({"pythonVersion": "3.11"}).decode(), encoding="utf-8"
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pyright",
            "--outputjson",
            "--pythonpath",
            sys.executable,
            "--project",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=300,
        check=False,
    )
    # 0: no errors, 1: errors reported. Anything else is pyright failing to run.
    assert result.returncode in (0, 1), result.stderr or result.stdout[:2000]
    report = msgspec.json.decode(result.stdout)
    assert report["summary"]["filesAnalyzed"] == 1

    diagnostics = report["generalDiagnostics"]
    errors = [
        f"probe.py:{d['range']['start']['line'] + 1}: {d['message']}"
        for d in diagnostics
        if d["severity"] == "error"
    ]
    assert not errors, "\n".join(errors)

    revealed = [
        d["message"] for d in diagnostics if d["message"].startswith("Type of ")
    ]
    assert revealed == [
        f'Type of "app.extract" is "{_METHOD_TYPE}"',
        f'Type of "app.mine" is "{_METHOD_TYPE}"',
    ]
