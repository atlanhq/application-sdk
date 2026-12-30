"""Every document that shows the `poe generate` task shows the SDK command.

An app copies the task into its `pyproject.toml` from one of these three. The
command takes pkl and ruff from the installed SDK. A document that spells the
steps out again puts a ruff version in every app that copies it, and that copy
stays behind when the SDK moves (FND-6590).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
DOCS = (
    "docs/guides/pkl-contracts.md",
    "contract-toolkit/README.md",
    ".claude/skills/make-contract/SKILL.md",
)


@pytest.mark.parametrize("rel", DOCS)
def test_documented_task_is_the_sdk_command(rel: str) -> None:
    text = (ROOT / rel).read_text(encoding="utf-8")
    assert re.findall(r"^generate\b.*$", text, re.M) == [
        'generate = "python -m application_sdk.dev.pkl generate"'
    ]


@pytest.mark.parametrize("rel", DOCS)
def test_no_document_pins_a_ruff_for_apps(rel: str) -> None:
    assert "ruff==" not in (ROOT / rel).read_text(encoding="utf-8")
