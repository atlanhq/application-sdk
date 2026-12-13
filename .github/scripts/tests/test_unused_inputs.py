"""Every reusable-workflow and composite-action input is read, or deprecated with an end.

An input nothing reads is a form field that does nothing: a caller sets it and
the run ignores it without saying so. tests-reusable.yaml's
``agent-name-override`` stayed in the bootstrap template, and so in every app's
dispatch form, for months after its last reader went (FND-5743), and setup-deps
declared a ``cache`` input its body never read.

An input may stay declared after its reader goes, so callers that pass it keep
validating, but its description must then say "deprecated" and name the SDK
version it goes in, as a full ``X.Y.Z``: "Deprecated and ignored (FND-4905);
will be removed in v3.68.0." Once ``pyproject.toml`` reaches that version the
guard fails until the input is gone, so a deprecation cannot outlive its end
date by saying "deprecated" (FND-6156). Removing a declared input breaks a
caller that still passes it, so check the fleet's callers before setting the
version or removing the input.

Forwarding is not reading. An input whose every read forwards it, as
``with: x: ${{ inputs.x }}``, into an input the callee calls deprecated is
dead too, and must be marked deprecated itself.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest
from _workflows import ACTIONS, REPO_ROOT, WORKFLOWS, load_workflow, triggers
from packaging.version import Version

#: "Will be removed in v3.68.0", "removed in 3.68.0": the version an input goes.
_REMOVAL = re.compile(r"\bremoved\s+in\s+v?(\d+\.\d+\.\d+)\b", re.IGNORECASE)

#: ``uses:`` of an SDK workflow or action, local or at ``atlanhq/application-sdk``.
_SDK_USES = re.compile(
    r"^(?:\./|atlanhq/application-sdk/)(\.github/(?:workflows|actions)/[^@\s]+)"
)

#: A ``with:`` value that is only a forward of one input, in either notation
#: ``_read_pattern`` counts as a read: ``inputs.x`` or ``inputs['x']``.
_FORWARD = re.compile(
    r"^\$\{\{\s*inputs(?:\.([\w-]+)|\[\s*['\"]([\w-]+)['\"]\s*\])\s*\}\}$"
)


def sdk_version() -> Version:
    """The SDK version ``pyproject.toml`` declares: the last release."""
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return Version(data["project"]["version"])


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


def _description(spec: object) -> str:
    return str(_mapping(spec).get("description", ""))


def is_deprecated(spec: object) -> bool:
    return "deprecated" in _description(spec).lower()


def removal_version(spec: object) -> Version | None:
    """The version a deprecated input's description says it is removed in.

    The last one named: a description that keeps a superseded deadline before
    the current one ("was to be removed in v3.10.0; will be removed in
    v3.72.0") means the later, as the symbol-deprecation extractor reads it.
    """
    matches = _REMOVAL.findall(_description(spec))
    return Version(matches[-1]) if matches else None


def _read_pattern(name: str) -> re.Pattern[str]:
    return re.compile(
        rf"inputs\.{re.escape(name)}(?![\w-])"
        rf"|inputs\[\s*['\"]{re.escape(name)}['\"]\s*\]"
    )


def _resolve_uses(uses: str, root: Path) -> Path | None:
    """The workflow or action file an SDK ``uses:`` names, under *root*."""
    match = _SDK_USES.match(uses.strip())
    if not match:
        return None
    target = root / match.group(1)
    if target.suffix in (".yaml", ".yml"):
        return target if target.is_file() else None
    for name in ("action.yaml", "action.yml"):
        if (target / name).is_file():
            return target / name
    return None


def _calls(node: object) -> Iterator[dict[str, object]]:
    """Every mapping in *node* that has both ``uses`` and ``with``: a step or job call."""
    if isinstance(node, dict):
        mapping = cast("dict[str, object]", node)
        if isinstance(mapping.get("uses"), str) and isinstance(
            mapping.get("with"), dict
        ):
            yield mapping
        for value in mapping.values():
            yield from _calls(value)
    elif isinstance(node, list):
        for value in cast("list[object]", node):
            yield from _calls(value)


def _forwards_into_deprecated(path: Path, root: Path) -> dict[str, int]:
    """How many times each input of *path* is forwarded whole into a deprecated input."""
    counts: dict[str, int] = {}
    for call in _calls(load_workflow(path)):
        target = _resolve_uses(str(call["uses"]), root)
        if target is None:
            continue
        callee = _declared_inputs(target)
        for key, value in _mapping(call["with"]).items():
            match = _FORWARD.match(str(value).strip())
            if match and key in callee and is_deprecated(callee[key]):
                name = match.group(1) or match.group(2)
                counts[name] = counts.get(name, 0) + 1
    return counts


def unread_inputs(path: Path, root: Path = REPO_ROOT) -> list[str]:
    """Inputs of *path* that nothing reads and no description calls deprecated.

    A read is ``inputs.<name>`` or ``inputs['<name>']`` in any YAML value,
    including another input's default; ``toJSON(inputs)`` reads them all.
    Comments and input descriptions never count, and neither does forwarding
    the input whole into an input the callee calls deprecated: an input only
    ever forwarded that way is unread. *root* is where an SDK ``uses:``
    resolves (the repo; a test's tmp dir).
    """
    text = _read_sites(path)
    if re.search(r"toJSON\(\s*inputs\s*\)", text):
        return []
    forwards = _forwards_into_deprecated(path, root)
    unread: list[str] = []
    for name, spec in _declared_inputs(path).items():
        if is_deprecated(spec):
            continue
        reads = len(_read_pattern(name).findall(text))
        if reads == 0 or reads == forwards.get(name, 0):
            unread.append(name)
    return unread


def deprecation_problems(path: Path, current: Version) -> list[str]:
    """Deprecated inputs of *path* with no removal version, or past it at *current*."""
    problems: list[str] = []
    for name, spec in _declared_inputs(path).items():
        if not is_deprecated(spec):
            continue
        version = removal_version(spec)
        if version is None:
            problems.append(f"{name}: says deprecated but names no removal version")
        elif current >= version:
            problems.append(
                f"{name}: due for removal in v{version}; the SDK is at v{current}"
            )
    return problems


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
        'start their description with "Deprecated, ignored" and name the '
        'version it goes in: "will be removed in vX.Y.Z". An input that is only '
        "forwarded into a deprecated input counts as unread."
    )


@pytest.mark.parametrize("path", _files(), ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_every_deprecated_input_names_a_removal_version_not_yet_reached(
    path: Path,
) -> None:
    problems = deprecation_problems(path, sdk_version())
    assert problems == [], (
        f"{path.relative_to(REPO_ROOT)}: {problems}. A deprecated input's "
        'description must name the full version it goes in ("will be removed in '
        'vX.Y.Z"), and once pyproject.toml reaches that version the input must be '
        "removed: check the fleet for callers that still pass it, then delete it "
        "here and in every workflow that forwards it."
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


def _deprecated_spec(text: str) -> dict[str, object]:
    return {"description": text}


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("Deprecated, ignored. Will be removed in v3.68.0.", Version("3.68.0")),
        ("DEPRECATED (FND-1). Removed in 4.0.0 (FND-2).", Version("4.0.0")),
        ("Deprecated, ignored. Will be removed\n  in v3.68.0.", Version("3.68.0")),
        ("Deprecated, ignored. Will be removed in v4.0.", None),
        ("Deprecated, ignored; drop it once the fleet migrates.", None),
        ("Deprecated (FND-4905) since v3.10.0.", None),
        (
            "Deprecated. Was to be removed in v3.10.0; will be removed in v3.72.0.",
            Version("3.72.0"),
        ),
    ],
)
def test_removal_version_is_a_full_version_after_removed_in(
    description: str, expected: Version | None
) -> None:
    assert removal_version(_deprecated_spec(description)) == expected


def test_a_deprecated_input_with_no_removal_version_fails(tmp_path: Path) -> None:
    action = tmp_path / "action.yaml"
    action.write_text(
        "inputs:\n"
        "  old:\n    description: Deprecated, ignored.\n"
        "  dated:\n    description: Deprecated, ignored. Will be removed in v9.0.0.\n"
        "runs:\n  using: composite\n  steps:\n    - run: echo\n      shell: bash\n",
        encoding="utf-8",
    )
    assert deprecation_problems(action, Version("3.64.0")) == [
        "old: says deprecated but names no removal version"
    ]


def test_a_deprecated_input_fails_once_the_sdk_reaches_its_removal_version(
    tmp_path: Path,
) -> None:
    action = tmp_path / "action.yaml"
    action.write_text(
        "inputs:\n"
        "  old:\n    description: Deprecated, ignored. Will be removed in v3.68.0.\n"
        "runs:\n  using: composite\n  steps:\n    - run: echo\n      shell: bash\n",
        encoding="utf-8",
    )
    assert deprecation_problems(action, Version("3.67.9")) == []
    due = ["old: due for removal in v3.68.0; the SDK is at v3.68.0"]
    assert deprecation_problems(action, Version("3.68.0")) == due
    assert deprecation_problems(action, Version("4.0.0")) != []


def test_sdk_version_reads_pyproject() -> None:
    """The clock the guard reads must be the real one, not a vacuous 0.0.0."""
    assert sdk_version() >= Version("3.64.0")


def _sdk_tree(tmp_path: Path, callee_description: str, caller_steps: str) -> Path:
    """A repo root with one SDK action (``callee``) and a caller workflow."""
    callee = tmp_path / ".github" / "actions" / "callee"
    callee.mkdir(parents=True)
    (callee / "action.yaml").write_text(
        "inputs:\n"
        f"  image:\n    description: {callee_description}\n"
        "  live:\n    description: read\n"
        "runs:\n  using: composite\n  steps:\n"
        "    - run: echo ${{ inputs.live }}\n      shell: bash\n",
        encoding="utf-8",
    )
    caller = tmp_path / ".github" / "workflows" / "caller.yaml"
    caller.parent.mkdir(parents=True)
    caller.write_text(
        "on:\n  workflow_call:\n    inputs:\n"
        "      image:\n        type: string\n        description: forwarded\n"
        "jobs:\n  j:\n    runs-on: ubuntu-latest\n    steps:\n" + caller_steps,
        encoding="utf-8",
    )
    return caller


_DEPRECATED = "Deprecated, ignored. Will be removed in v9.0.0."


@pytest.mark.parametrize(
    "uses",
    [
        "./.github/actions/callee",
        "atlanhq/application-sdk/.github/actions/callee@main",
    ],
)
def test_a_pure_passthrough_into_a_deprecated_input_is_unread(
    tmp_path: Path, uses: str
) -> None:
    caller = _sdk_tree(
        tmp_path,
        _DEPRECATED,
        f"      - uses: {uses}\n        with:\n"
        "          image: ${{ inputs.image }}\n"
        "      - uses: ./.github/actions/callee\n        with:\n"
        "          image: ${{ inputs.image }}\n",
    )
    assert unread_inputs(caller, tmp_path) == ["image"]


def test_a_bracket_notation_passthrough_into_a_deprecated_input_is_unread(
    tmp_path: Path,
) -> None:
    caller = _sdk_tree(
        tmp_path,
        _DEPRECATED,
        "      - uses: ./.github/actions/callee\n        with:\n"
        "          image: ${{ inputs['image'] }}\n"
        "      - uses: ./.github/actions/callee\n        with:\n"
        '          image: ${{ inputs[ "image" ] }}\n',
    )
    assert unread_inputs(caller, tmp_path) == ["image"]


def test_a_passthrough_into_a_live_input_is_a_read(tmp_path: Path) -> None:
    caller = _sdk_tree(
        tmp_path,
        "the image to run",
        "      - uses: ./.github/actions/callee\n        with:\n"
        "          image: ${{ inputs.image }}\n",
    )
    assert unread_inputs(caller, tmp_path) == []


def test_a_passthrough_plus_a_real_read_is_a_read(tmp_path: Path) -> None:
    caller = _sdk_tree(
        tmp_path,
        _DEPRECATED,
        "      - uses: ./.github/actions/callee\n        with:\n"
        "          image: ${{ inputs.image }}\n"
        "      - run: echo ${{ inputs.image }}\n",
    )
    assert unread_inputs(caller, tmp_path) == []


def test_a_passthrough_into_a_deprecated_input_can_itself_be_deprecated(
    tmp_path: Path,
) -> None:
    caller = _sdk_tree(
        tmp_path,
        _DEPRECATED,
        "      - uses: ./.github/actions/callee\n        with:\n"
        "          image: ${{ inputs.image }}\n",
    )
    caller.write_text(
        caller.read_text(encoding="utf-8").replace(
            "description: forwarded", f"description: {_DEPRECATED}"
        ),
        encoding="utf-8",
    )
    assert unread_inputs(caller, tmp_path) == []
    assert deprecation_problems(caller, Version("3.64.0")) == []


def test_e2e_tier_app_image_name_is_held_to_the_passthrough_rule() -> None:
    """The FND-6156 case: e2e-tests-reusable's ``app-image-name`` is only
    forwarded into build-app-image's and sdr-e2e's deprecated input, so every
    read is such a forward: only its own deprecation keeps it off the list."""
    path = WORKFLOWS / "e2e-tests-reusable.yaml"
    assert "app-image-name" not in unread_inputs(path)
    forwards = _forwards_into_deprecated(path, REPO_ROOT)
    reads = len(_read_pattern("app-image-name").findall(_read_sites(path)))
    assert forwards.get("app-image-name") == reads == 2
