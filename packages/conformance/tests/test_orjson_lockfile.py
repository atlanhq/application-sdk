"""D020 OrjsonInLockfile — orjson resolved in the app's ``uv.lock`` (FND-6481)."""

from __future__ import annotations

from pathlib import Path

import pytest

from conformance.suite.checks.dependency_conformance import scan_all
from conformance.suite.checks.dependency_conformance._common import (
    ORJSON_FREE_SDK_VERSION,
)
from conformance.suite.rules import get_rule
from conformance.suite.schema.disposition import EnforcementTier, RuleScope

_PYPROJECT = """[project]
name = "demo-app"
version = "0.1.0"
dependencies = ["atlan-application-sdk>=3.67,<4"]

[tool.uv]
package = false
"""

_APP = """
[[package]]
name = "demo-app"
version = "0.1.0"
source = {{ virtual = "." }}
dependencies = [
{deps}
]
"""

_ORJSON = """
[[package]]
name = "orjson"
version = "3.11.6"
source = { registry = "https://pypi.org/simple" }
"""


def _pkg(name: str, version: str, deps: tuple[str, ...] = (), extra: str = "") -> str:
    body = "".join(f'    {{ name = "{d}" }},\n' for d in deps)
    out = (
        f'\n[[package]]\nname = "{name}"\nversion = "{version}"\n'
        f'source = {{ registry = "https://pypi.org/simple" }}\n'
    )
    if body:
        out += f"dependencies = [\n{body}]\n"
    if extra:
        out += extra
    return out


def _lock(
    *packages: str, app_deps: tuple[str, ...] = ("atlan-application-sdk",)
) -> str:
    deps = "\n".join(f'    {{ name = "{d}" }},' for d in app_deps)
    return 'version = 1\nrevision = 3\nrequires-python = ">=3.11"\n' + "".join(
        (_APP.format(deps=deps), *packages)
    )


def _scan(tmp_path: Path, lock: str | None, pyproject: str = _PYPROJECT) -> list:
    pp = tmp_path / "pyproject.toml"
    pp.write_text(pyproject, encoding="utf-8")
    if lock is not None:
        (tmp_path / "uv.lock").write_text(lock, encoding="utf-8")
    findings = scan_all(
        [pp],
        tmp_path,
        imported_modules=set(),
        dist_import_map={},
        dialect_drivers=set(),
    )
    return [f for f in findings if f.rule_id == "D020"]


def _sdk(version: str = "3.67.0", *, orjson: bool = True) -> str:
    return _pkg(
        "atlan-application-sdk", version, ("orjson",) if orjson else ("msgspec",)
    )


def test_sdk_below_floor_says_bump(tmp_path: Path) -> None:
    lock = _lock(
        _sdk(),
        _pkg("atlan-application-sdk-api", "3.67.0", ("orjson",)),
        _ORJSON,
        app_deps=("atlan-application-sdk", "atlan-application-sdk-api"),
    )
    (finding,) = _scan(tmp_path, lock)
    assert finding.file == "pyproject.toml"
    assert "atlan-application-sdk 3.67.0, atlan-application-sdk-api 3.67.0" in (
        finding.message
    )
    assert (
        f"bump atlan-application-sdk to >={ORJSON_FREE_SDK_VERSION}" in finding.message
    )
    assert "override-dependencies" not in finding.message
    assert "D019" not in finding.message


def test_another_library_says_override(tmp_path: Path) -> None:
    lock = _lock(
        _sdk("3.68.0", orjson=False),
        _pkg("langsmith", "0.4.1", ("orjson",)),
        _ORJSON,
        app_deps=("atlan-application-sdk", "langsmith"),
    )
    (finding,) = _scan(tmp_path, lock)
    assert "pulled in by: langsmith 0.4.1." in finding.message
    assert "override-dependencies = [\"orjson; python_version < '0'\"]" in (
        finding.message
    )
    assert "bump" not in finding.message


def test_app_own_package_points_to_d019(tmp_path: Path) -> None:
    lock = _lock(
        _sdk("3.68.0", orjson=False),
        _ORJSON,
        app_deps=("atlan-application-sdk", "orjson"),
    )
    (finding,) = _scan(tmp_path, lock)
    assert "demo-app" in finding.message
    assert "see D019" in finding.message
    assert "bump" not in finding.message
    assert "override-dependencies" not in finding.message


def test_mixed_parents_list_every_remedy(tmp_path: Path) -> None:
    """A bump alone does not clear a lock another library also pulls orjson into."""
    lock = _lock(
        _sdk(),
        _pkg("langgraph-sdk", "0.2.0", ("orjson",)),
        _ORJSON,
        app_deps=("atlan-application-sdk", "langgraph-sdk", "orjson"),
    )
    (finding,) = _scan(tmp_path, lock)
    assert "bump atlan-application-sdk" in finding.message
    assert "langgraph-sdk depends on orjson outside the SDK" in finding.message
    assert "see D019" in finding.message


def test_sdk_at_floor_that_still_pulls_orjson_is_another_library(
    tmp_path: Path,
) -> None:
    """A bump cannot fix an SDK already past the floor, so it is not told to."""
    lock = _lock(_sdk("3.68.0"), _ORJSON)
    (finding,) = _scan(tmp_path, lock)
    assert "bump" not in finding.message
    assert "override-dependencies" in finding.message


def test_conformance_package_is_not_mistaken_for_the_sdk(tmp_path: Path) -> None:
    """The SDK family is matched by exact name, not by the package prefix."""
    lock = _lock(
        _sdk("3.68.0", orjson=False),
        _pkg("atlan-application-sdk-conformance", "0.10.0", ("orjson",)),
        _ORJSON,
    )
    (finding,) = _scan(tmp_path, lock)
    assert "bump atlan-application-sdk" not in finding.message
    assert "atlan-application-sdk-conformance depends on orjson" in finding.message


@pytest.mark.parametrize("key", ["optional-dependencies", "dev-dependencies"])
def test_extra_and_dev_group_edges_count(tmp_path: Path, key: str) -> None:
    group = f'\n[package.{key}]\nworkflows = [\n    {{ name = "orjson" }},\n]\n'
    lock = _lock(_pkg("atlan-application-sdk", "3.67.0", ("msgspec",), group), _ORJSON)
    (finding,) = _scan(tmp_path, lock)
    assert "pulled in by: atlan-application-sdk 3.67.0." in finding.message


def test_metadata_requires_dist_is_not_a_parent(tmp_path: Path) -> None:
    """``[package.metadata]`` restates edges as specifiers; it adds no parent."""
    meta = (
        "\n[package.metadata]\n"
        'requires-dist = [{ name = "orjson", specifier = ">=3" }]\n'
    )
    lock = _lock(_pkg("tool", "1.0", ("msgspec",), meta), _sdk(), _ORJSON)
    (finding,) = _scan(tmp_path, lock)
    assert "tool" not in finding.message


def test_no_orjson_is_clean(tmp_path: Path) -> None:
    assert _scan(tmp_path, _lock(_sdk("3.68.0", orjson=False))) == []


def test_missing_lock_is_clean(tmp_path: Path) -> None:
    assert _scan(tmp_path, None) == []


def test_unparseable_lock_is_clean(tmp_path: Path) -> None:
    assert _scan(tmp_path, "[[package]\nname = ") == []


def test_one_finding_per_lock(tmp_path: Path) -> None:
    lock = _lock(
        _sdk(),
        _pkg("atlan-application-sdk-api", "3.67.0", ("orjson",)),
        _pkg("langsmith", "0.4.1", ("orjson",)),
        _ORJSON,
    )
    assert len(_scan(tmp_path, lock)) == 1


def test_anchor_is_tool_uv_and_inline_suppression_applies(tmp_path: Path) -> None:
    lock = _lock(_sdk(), _ORJSON)
    (finding,) = _scan(tmp_path, lock)
    anchor = _PYPROJECT.splitlines().index("[tool.uv]") + 1
    assert finding.line == anchor
    assert not finding.suppressed

    suppressed_body = _PYPROJECT.replace(
        "[tool.uv]",
        "[tool.uv]  # conformance: ignore[D020] waits for the 3.68.0 release",
    )
    (finding,) = _scan(tmp_path, lock, suppressed_body)
    assert finding.suppressed
    assert finding.suppression_justification == "waits for the 3.68.0 release"


def test_sdk_itself_is_exempt(tmp_path: Path) -> None:
    body = _PYPROJECT.replace('name = "demo-app"', 'name = "atlan-application-sdk"')
    assert _scan(tmp_path, _lock(_sdk(), _ORJSON), body) == []


def test_d020_is_app_scoped_block() -> None:
    """BLOCK: orjson in the lock ships in the customer's image.

    Pull requests gate only on what they introduce, so an app whose lock
    already resolves orjson is not failed by an unrelated change.
    """
    rule = get_rule("D020")
    assert rule.tier is EnforcementTier.BLOCK
    assert rule.scope is RuleScope.APP


def test_description_names_the_floor_the_check_uses() -> None:
    """The docs and the detector must not drift apart on the SDK floor."""
    rule = get_rule("D020")
    assert f">={ORJSON_FREE_SDK_VERSION}" in rule.full_description


def test_sdk_prerelease_of_the_floor_is_below_it(tmp_path: Path) -> None:
    """A release candidate cut before the drop may still carry orjson."""
    lock = _lock(_sdk(f"{ORJSON_FREE_SDK_VERSION}rc1"), _ORJSON)
    (finding,) = _scan(tmp_path, lock)
    assert f"bump atlan-application-sdk to >={ORJSON_FREE_SDK_VERSION}" in (
        finding.message
    )
    assert "override-dependencies" not in finding.message


def test_editable_sibling_sdk_is_not_the_apps_own_package(tmp_path: Path) -> None:
    """D019 never reads a checkout outside the repo, so it is graded by name."""
    sibling = (
        '\n[[package]]\nname = "atlan-application-sdk"\nversion = "3.67.0"\n'
        'source = { editable = "../sdk" }\n'
        'dependencies = [\n    { name = "orjson" },\n]\n'
    )
    (finding,) = _scan(tmp_path, _lock(sibling, _ORJSON))
    assert "bump atlan-application-sdk" in finding.message
    assert "D019" not in finding.message


def test_editable_workspace_member_is_the_apps_own_package(tmp_path: Path) -> None:
    member = (
        '\n[[package]]\nname = "demo-lib"\nversion = "0.1.0"\n'
        'source = { editable = "packages/lib" }\n'
        'dependencies = [\n    { name = "orjson" },\n]\n'
    )
    (finding,) = _scan(tmp_path, _lock(_sdk("3.68.0", orjson=False), member, _ORJSON))
    assert "demo-lib is built from this repo" in finding.message
    assert "see D019" in finding.message
