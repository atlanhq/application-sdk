"""P059 sees JSON written to or read from a contract ``str`` field through msgspec,
whichever way the app binds msgspec (kept out of test_prescriptions.py, which is
over the module-size limit)."""

from __future__ import annotations

from pathlib import Path

import pytest

from conformance.suite.checks.prescriptions import scan_all
from conformance.suite.schema.findings import Finding
from tests._helpers import write_py

_CONTRACTS = (
    "from typing import Annotated\n"
    "from application_sdk.contracts import Input, Output, MaxItems\n"
    "class DiscoverOutput(Output):\n"
    "    descriptors_json: Annotated[list[str], MaxItems(100)] = []\n"
    "    names: Annotated[list[str], MaxItems(100)] = []\n"
    "class ExtractInput(Input):\n"
    "    credentials_json: str = '{}'\n"
    "    note: str = ''\n"
)


def _p059(tmp_path: Path, code: str) -> list[Finding]:
    paths = write_py(tmp_path, {"app/contracts.py": _CONTRACTS, "app/x.py": code})
    return [f for f in scan_all(paths, tmp_path) if f.rule_id == "P059"]


@pytest.mark.parametrize(
    "code",
    [
        "import msgspec\nx = ExtractInput(credentials_json=msgspec.json.encode({}).decode())\n",
        "import msgspec as ms\nx = ExtractInput(credentials_json=ms.json.encode({}).decode())\n",
        "from msgspec import json as j\nx = ExtractInput(credentials_json=j.encode({}).decode())\n",
        "import msgspec.json as mj\nx = ExtractInput(credentials_json=mj.encode({}).decode())\n",
        "from msgspec.json import encode as enc\nx = ExtractInput(credentials_json=enc({}).decode())\n",
        "import msgspec as ms\ndef f(i: ExtractInput):\n    return ms.json.decode(i.credentials_json)\n",
        "from msgspec.json import decode\ndef f(i: ExtractInput):\n    return decode(i.credentials_json)\n",
    ],
)
def test_p059_follows_every_msgspec_binding(tmp_path: Path, code: str) -> None:
    assert [f.line for f in _p059(tmp_path, code)] == [7]


def test_p059_ignores_an_unrelated_encode_method(tmp_path: Path) -> None:
    code = (
        "import codecs as ms\nx = ExtractInput(credentials_json=ms.json.encode({}))\n"
    )
    assert not _p059(tmp_path, code)
