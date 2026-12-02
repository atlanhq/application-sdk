"""Every reusable-workflow and composite-action input is read or marked deprecated.

An input nothing reads is a form field that does nothing: a caller sets it and
the run ignores it without saying so. tests-reusable.yaml's
``agent-name-override`` stayed in the bootstrap template, and so in every app's
dispatch form, for months after its last reader went (FND-5743), and setup-deps
declared a ``cache`` input its body never read.

An input may stay declared after its reader goes, so callers that pass it keep
validating, but its description must then say "deprecated", as
``commits.yaml``'s ``sdk_scripts_ref`` does.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import cast

import pytest
from _workflows import ACTIONS, REPO_ROOT, WORKFLOWS, load_workflow, triggers


def _mapping(value: object) -> dict[str, object]:
    """*value* when it is a YAML mapping, else an empty one."""
    return cast("dict[str, object]", value) if isinstance(value, dict) else {}


def _declared_inputs(path: Path) -> dict[str, object]:
    """The ``workflow_call`` inputs of a workflow, or the inputs of an action."""
    doc = load_workflow(path)
    if "runs" in doc:
        return _mapping(doc.get("inputs"))
    if not any(key in doc for key in ("on", True)):
        return {}
    call = _mapping(triggers(doc)).get("workflow_call")
    return _mapping(_mapping(call).get("inputs"))


def _files() -> list[Path]:
    return sorted(
        [*WORKFLOWS.glob("*.y*ml"), *ACTIONS.glob("*/action.y*ml")],
        key=lambda p: str(p),
    )


def unread_inputs(path: Path) -> list[str]:
    """Inputs of *path* that nothing reads and no description calls deprecated.

    A read is ``inputs.<name>`` or ``inputs['<name>']`` anywhere in the file,
    including another input's default; ``toJSON(inputs)`` reads them all.
    """
    text = path.read_text(encoding="utf-8")
    if "toJSON(inputs)" in text:
        return []
    unread: list[str] = []
    for name, spec in _declared_inputs(path).items():
        description = str(_mapping(spec).get("description", ""))
        if "deprecated" in description.lower():
            continue
        read = re.compile(
            rf"inputs\.{re.escape(name)}(?![\w-])"
            rf"|inputs\[\s*['\"]{re.escape(name)}['\"]\s*\]"
        )
        if not read.search(text):
            unread.append(name)
    return unread


def test_the_scan_finds_inputs() -> None:
    """Guard against a vacuous pass: the scan must see real inputs."""
    assert _declared_inputs(WORKFLOWS / "tests-reusable.yaml")
    assert _declared_inputs(ACTIONS / "setup-deps" / "action.yaml")


@pytest.mark.parametrize("path", _files(), ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_every_input_is_read_or_deprecated(path: Path) -> None:
    unread = unread_inputs(path)
    assert unread == [], (
        f"{path.relative_to(REPO_ROOT)} declares inputs nothing reads: {unread}. "
        "Read them, remove them, or (to keep callers that pass them validating) "
        'start their description with "Deprecated, ignored".'
    )


def test_an_unread_input_fails(tmp_path: Path) -> None:
    action = tmp_path / "action.yaml"
    action.write_text(
        "inputs:\n"
        "  used:\n    description: read below\n"
        "  cache:\n    description: Enable dependency caching\n"
        "  old:\n    description: Deprecated, ignored.\n"
        "runs:\n  using: composite\n  steps:\n"
        "    - run: echo ${{ inputs.used }}\n      shell: bash\n",
        encoding="utf-8",
    )
    assert unread_inputs(action) == ["cache"]


def test_a_longer_name_is_not_a_read(tmp_path: Path) -> None:
    """``inputs.cache-to`` must not count as a read of ``cache``."""
    action = tmp_path / "action.yaml"
    action.write_text(
        "inputs:\n"
        "  cache:\n    description: x\n"
        "  cache-to:\n    description: y\n"
        "runs:\n  using: composite\n  steps:\n"
        "    - run: echo ${{ inputs.cache-to }} ${{ inputs['cache_to'] }}\n"
        "      shell: bash\n",
        encoding="utf-8",
    )
    assert unread_inputs(action) == ["cache"]
