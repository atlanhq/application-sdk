"""The documented `poe generate` task must match the SDK's own regeneration.

Three documents show the task an app copies into its `pyproject.toml`. The
freshness gate, Renovate's toolkit bump and certify never run that task: they
regenerate through `renovate_pkl_sync.regenerate`, which formats the generated
Python with `ruff==GENERATED_RUFF_VERSION`. A task that pins another ruff, or
none, formats differently and reads as drift, so the pin in the docs must move
with the constant.
"""

from __future__ import annotations

import re
from pathlib import Path

import pkl_contract_layout as mod
import pytest

ROOT = Path(__file__).resolve().parents[3]
DOCS = (
    "docs/guides/pkl-contracts.md",
    "contract-toolkit/README.md",
    ".claude/skills/make-contract/SKILL.md",
)
_TASK_RE = re.compile(r'generate\.shell = """\n(.*?)\n"""', re.S)


def _task(rel: str) -> str:
    match = _TASK_RE.search((ROOT / rel).read_text(encoding="utf-8"))
    assert match, f"{rel} no longer shows a `generate.shell` task"
    return match.group(1)


@pytest.mark.parametrize("rel", DOCS)
def test_documented_task_pins_the_sdk_ruff(rel: str) -> None:
    pins = set(re.findall(r"uvx ruff==([\d.]+)", _task(rel)))
    assert pins == {mod.GENERATED_RUFF_VERSION}, (
        f"{rel}: the generate task pins ruff {sorted(pins)}, the SDK's regeneration "
        f"uses {mod.GENERATED_RUFF_VERSION}. Update the doc."
    )


@pytest.mark.parametrize("rel", DOCS)
def test_documented_task_fails_on_a_failed_eval(rel: str) -> None:
    task = _task(rel)
    assert task.lstrip().startswith("set -e"), (
        f"{rel}: without `set -e` a failed `pkl eval` is hidden by the ruff "
        "commands after it"
    )
    assert "app/generated/*.py" not in task, (
        f"{rel}: pass the `app/generated` folder; a bundle has no top-level .py "
        "and an unmatched pattern makes ruff fail"
    )


def test_the_three_documents_show_the_same_task() -> None:
    assert len({_task(rel) for rel in DOCS}) == 1
