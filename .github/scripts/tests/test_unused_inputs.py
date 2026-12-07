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
    return _inputs_of(load_workflow(path))


def _inputs_of(doc: dict[str, object]) -> dict[str, object]:
    """The declared inputs mapping inside *doc* itself (not a copy)."""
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


def _strings(node: object) -> list[str]:
    """Every string value in a parsed YAML node, depth first."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [
            s for v in cast("dict[object, object]", node).values() for s in _strings(v)
        ]
    if isinstance(node, list):
        return [s for v in cast("list[object]", node) for s in _strings(v)]
    return []


def _read_sites(path: Path) -> str:
    """The values in *path* that can read an input, joined.

    Taken from the parsed YAML, so comments never count as a read. The declared
    inputs contribute only their defaults (one input's default may read
    another); their descriptions are prose, not expressions.
    """
    doc = load_workflow(path)
    declared = _inputs_of(doc)
    found: list[str] = []

    def walk(node: object) -> None:
        if node is declared:
            for spec in declared.values():
                found.extend(_strings(_mapping(spec).get("default")))
            return
        if isinstance(node, dict):
            for value in cast("dict[object, object]", node).values():
                walk(value)
        elif isinstance(node, list):
            for value in cast("list[object]", node):
                walk(value)
        elif isinstance(node, str):
            found.append(node)

    walk(doc)
    return "\n".join(found)


def unread_inputs(path: Path) -> list[str]:
    """Inputs of *path* that nothing reads and no description calls deprecated.

    A read is ``inputs.<name>`` or ``inputs['<name>']`` in any YAML value,
    including another input's default; ``toJSON(inputs)`` reads them all.
    Comments and input descriptions never count.
    """
    text = _read_sites(path)
    if re.search(r"toJSON\(\s*inputs\s*\)", text):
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


def test_comments_and_descriptions_are_not_reads(tmp_path: Path) -> None:
    """Only YAML values that can run an expression count: a comment naming
    ``toJSON(inputs)`` or ``inputs.cache``, or a description that does, is prose.
    """
    action = tmp_path / "action.yaml"
    action.write_text(
        "# toJSON(inputs) was used here before; so was inputs.cache\n"
        "inputs:\n"
        "  cache:\n    description: forwarded as inputs.cache once\n"
        "  used:\n    description: read below\n"
        "runs:\n  using: composite\n  steps:\n"
        "    - run: echo ${{ inputs.used }}  # not inputs.cache\n"
        "      shell: bash\n",
        encoding="utf-8",
    )
    assert unread_inputs(action) == ["cache"]


def test_a_default_and_an_if_are_reads(tmp_path: Path) -> None:
    action = tmp_path / "action.yaml"
    action.write_text(
        "inputs:\n"
        "  a:\n    description: x\n"
        "  b:\n    description: y\n    default: ${{ inputs.a }}\n"
        "runs:\n  using: composite\n  steps:\n"
        "    - if: inputs.b != ''\n      run: echo\n      shell: bash\n",
        encoding="utf-8",
    )
    assert unread_inputs(action) == []
