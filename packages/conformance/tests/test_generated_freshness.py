"""Tests for K003/K004/K005 generated-artifact freshness (BLDX-1414).

Each test builds a minimal temporary app tree in ``tmp_path`` (a ``contract/``
directory plus generated artifacts), runs :func:`scan_all` over the discovered
paths, and asserts on the returned findings by ``rule_id``.
"""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent

import msgspec
import pytest

from conformance.suite.checks import generated_freshness
from conformance.suite.checks._toolkit_baseline import ToolkitBaseline, load_baseline
from conformance.suite.checks._version import parse_version, version_reached
from conformance.suite.checks.generated_freshness import (
    TOOLKIT_FLOOR,
    _declared_entrypoints,
    discover,
    scan_all,
)
from conformance.suite.rules import get_rule
from conformance.suite.schema.disposition import EnforcementTier, RuleScope

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

# The toolkit version lag (K007) and source check (K008) compare against the
# committed baseline, so the clean fixtures track it rather than a literal — that
# keeps this suite green across toolkit bumps (a bump regenerates the baseline).
# The clean version is also held at or above the fixed K035 floor, so the clean
# tree stays clean even while the baked baseline predates the floor.
_BASELINE = load_baseline()
assert _BASELINE is not None, "data/toolkit_baseline.json must be committed"
_BASELINE_PARSED = parse_version(_BASELINE.latest_version)
_FLOOR_PARSED = parse_version(TOOLKIT_FLOOR)
assert _BASELINE_PARSED is not None and _FLOOR_PARSED is not None
_LATEST = (
    _BASELINE.latest_version
    if version_reached(_FLOOR_PARSED, _BASELINE_PARSED)
    else TOOLKIT_FLOOR
)
_CANONICAL = _BASELINE.canonical_base
# Comfortably older than any real toolkit release, for outdated/drift cases.
_OLDER = "0.0.1"


def _pkl_project(version: str = _LATEST, base: str = _CANONICAL) -> str:
    return (
        'amends "pkl:Project"\n'
        "dependencies {\n"
        '  ["app-contract-toolkit"] {\n'
        f'    uri = "package://{base}@{version}"\n'
        "  }\n"
        "}\n"
    )


def _deps_json(
    resolved: str = _LATEST, base: str = _CANONICAL, present: bool = True
) -> str:
    deps: dict[str, object] = {}
    if present:
        deps[f"package://{base}@0"] = {
            "type": "remote",
            "uri": f"projectpackage://{base}@{resolved}",
            "checksums": {"sha256": "deadbeef"},
        }
    return (
        msgspec.json.format(
            msgspec.json.encode({"schemaVersion": 1, "resolvedDependencies": deps}),
            indent=2,
        ).decode()
        + "\n"
    )


_PKL_PROJECT = _pkl_project()
_DEPS_JSON = _deps_json()

_APP_PKL = dedent("""\
    amends "@app-contract-toolkit/App.pkl"

    name = "demo"
""")

_BANNER = "# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.\n"
_BANNER_VARIANT = (
    "# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.\n"
)


def _clean_files() -> dict[str, str]:
    """A fully conformant generated app tree."""
    return {
        "contract/PklProject": _PKL_PROJECT,
        "contract/PklProject.deps.json": _DEPS_JSON,
        "contract/app.pkl": _APP_PKL,
        "atlan.yaml": _BANNER + "name: demo\n",
        "app/generated/manifest.json": "{}\n",
        "app/generated/_input.py": _BANNER + "x = 1\n",
        "app/generated/_e2e_base.py": _BANNER + "class BaseE2E:\n    pass\n",
        "app/generated/__init__.py": "",
    }


def _scan(tmp_path: Path, files: dict[str, str]) -> list:
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return scan_all(discover(tmp_path), tmp_path)


def _placeholders(tmp_path: Path, files: dict[str, str]) -> list:
    """The formerly-K009 placeholder findings, which P074 now reports."""
    _scan(tmp_path, files)
    return generated_freshness.scan_placeholders(
        tmp_path, generated_freshness.discover(tmp_path), rule_id="P074"
    )


def _ids(findings: list) -> list[str]:
    return sorted(f.rule_id for f in findings)


# ---------------------------------------------------------------------------
# Clean tree / no-op cases
# ---------------------------------------------------------------------------


def test_clean_app_no_findings(tmp_path: Path) -> None:
    assert _scan(tmp_path, _clean_files()) == []


def test_no_contract_dir_no_findings(tmp_path: Path) -> None:
    """A repo with no contract/ (SDK-like) produces nothing even with stray files."""
    findings = _scan(
        tmp_path, {"atlan.yaml": "name: x\n", "app/generated/foo.py": "x = 1\n"}
    )
    assert findings == []


# ---------------------------------------------------------------------------
# K003 — contract lock drift
# ---------------------------------------------------------------------------


def test_k003_stale_lock(tmp_path: Path) -> None:
    files = _clean_files()
    # Pin at latest, lock resolves something else -> pin-vs-lock drift.
    files["contract/PklProject.deps.json"] = _deps_json(resolved=_OLDER)
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K003"]
    assert len(findings) == 1
    assert findings[0].file == "contract/PklProject"
    assert not findings[0].suppressed


def test_k003_missing_lock(tmp_path: Path) -> None:
    files = _clean_files()
    del files["contract/PklProject.deps.json"]
    assert _ids([f for f in _scan(tmp_path, files) if f.rule_id == "K003"]) == ["K003"]


def test_k003_dependency_absent_from_lock(tmp_path: Path) -> None:
    files = _clean_files()
    files["contract/PklProject.deps.json"] = _deps_json(present=False)
    assert _ids([f for f in _scan(tmp_path, files) if f.rule_id == "K003"]) == ["K003"]


def test_k003_broad_pin_satisfied_no_finding(tmp_path: Path) -> None:
    """A major-only pin (@N) is satisfied by any resolved N.y.z — not drift.

    The major tracks the committed baseline so a toolkit major bump does not
    turn this into a pin/lock mismatch.
    """
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(version=_LATEST.split(".")[0])
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K003"] == []


def test_k003_suppressed_via_pkl_directive(tmp_path: Path) -> None:
    files = _clean_files()
    files["contract/PklProject.deps.json"] = _deps_json(resolved=_OLDER)
    files["contract/PklProject"] = _pkl_project().replace(
        "    uri =", "    // conformance: ignore[K003] phased bump\n    uri ="
    )
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K003"]
    assert len(findings) == 1
    assert findings[0].suppressed
    assert findings[0].suppression_justification == "phased bump"


# ---------------------------------------------------------------------------
# K004 — missing generated artifact
# ---------------------------------------------------------------------------


def test_k004_missing_manifest(tmp_path: Path) -> None:
    files = _clean_files()
    del files["app/generated/manifest.json"]
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(findings) == 1
    assert findings[0].file == "contract/app.pkl"


def test_k004_all_outputs_missing(tmp_path: Path) -> None:
    files = {
        "contract/PklProject": _PKL_PROJECT,
        "contract/PklProject.deps.json": _DEPS_JSON,
        "contract/app.pkl": _APP_PKL,
    }
    # atlan.yaml, manifest.json, _input.py all absent -> three K004 findings.
    assert _ids([f for f in _scan(tmp_path, files) if f.rule_id == "K004"]) == [
        "K004",
        "K004",
        "K004",
    ]


def test_k004_no_contract_app_pkl_no_finding(tmp_path: Path) -> None:
    """No contract/app.pkl -> K004 does not fire even if outputs are absent."""
    files = {
        "contract/PklProject": _PKL_PROJECT,
        "contract/PklProject.deps.json": _DEPS_JSON,
    }
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K004"] == []


def test_k004_suppressed_via_pkl_directive(tmp_path: Path) -> None:
    files = _clean_files()
    del files["app/generated/manifest.json"]
    files["contract/app.pkl"] = (
        "// conformance: ignore[K004] utility app emits no manifest\n" + _APP_PKL
    )
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(findings) == 1
    assert findings[0].suppressed


_BUNDLE_APP_PKL = dedent("""\
    amends "@app-contract-toolkit/App.pkl"

    name = "demo"

    entrypoints {
      new Entrypoint {
        name = "crawler"
      }
    }
""")


def _bundle_files() -> dict[str, str]:
    """A conformant BUNDLE tree: generated artifacts live per-entrypoint."""
    files = _clean_files()
    files["contract/app.pkl"] = _BUNDLE_APP_PKL
    # A bundle emits nothing at the single-entrypoint paths...
    del files["app/generated/manifest.json"]
    del files["app/generated/_input.py"]
    del files["app/generated/_e2e_base.py"]
    # ...and one copy per entrypoint instead.
    files["app/generated/crawler/manifest.json"] = "{}\n"
    files["app/generated/crawler/_input.py"] = _BANNER + "x = 1\n"
    files["app/generated/crawler/_e2e_base.py"] = _BANNER + "class BaseE2E:\n    pass\n"
    files["app/generated/crawler/__init__.py"] = ""
    return files


def test_k004_bundle_per_entrypoint_outputs_no_finding(tmp_path: Path) -> None:
    """A bundle emits manifest.json / _input.py per-entrypoint — no K004.

    Regression: K004 hard-coded the single-entrypoint ``app/generated/`` prefix, so
    every bundle carried two permanently unsatisfiable findings whose remedy
    ("regenerate and commit") could not resolve them.
    """
    assert [f for f in _scan(tmp_path, _bundle_files()) if f.rule_id == "K004"] == []


def test_k004_bundle_missing_from_both_layouts_fires(tmp_path: Path) -> None:
    """Accepting either layout must not stop K004 firing on an ungenerated bundle."""
    files = _bundle_files()
    del files["app/generated/crawler/manifest.json"]
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(findings) == 1
    assert findings[0].file == "contract/app.pkl"
    # The remedy names the missing entrypoint, not a placeholder or the
    # single-entrypoint path.
    assert "app/generated/crawler/manifest.json" in findings[0].message


_TWO_ENTRYPOINT_APP_PKL = dedent("""\
    amends "@app-contract-toolkit/App.pkl"

    name = "demo"

    entrypoints {
      new Entrypoint {
        name = "crawler"
      }
      new Entrypoint {
        name = "miner"
      }
    }
""")


def test_declared_entrypoints_reads_toolkit_bundle_example() -> None:
    """The parser must read App.pkl Listing syntax used by every toolkit example."""
    example = (
        Path(__file__).resolve().parents[3]
        / "contract-toolkit"
        / "examples"
        / "bundle"
        / "app.pkl"
    )
    assert _declared_entrypoints(example.read_text(encoding="utf-8")) == (
        "crawler",
        "miner",
    )


def test_k004_mapping_syntax_bundle_still_resolves(tmp_path: Path) -> None:
    """Mapping-key bundles still resolve, even though App.pkl uses Listing form."""
    files = _bundle_files()
    files["contract/app.pkl"] = dedent("""\
        amends "@app-contract-toolkit/App.pkl"

        name = "demo"

        entrypoints {
          ["crawler"] { name = "crawler" }
        }
    """)
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K004"] == []


def test_k004_listing_bundle_fully_generated_no_finding(tmp_path: Path) -> None:
    """A Listing-syntax crawler+miner tree with both copies present is clean.

    Regression: ``_declared_entrypoints`` only read ``["key"]`` mapping keys, so
    App.pkl's ``new Entrypoint { name = "…" }`` form (every toolkit example)
    parsed as empty and K004 fired unsatisfiable ``<entrypoint>`` placeholders
    even when the files were on disk.
    """
    files = _bundle_files()
    files["contract/app.pkl"] = _TWO_ENTRYPOINT_APP_PKL
    files["app/generated/miner/manifest.json"] = "{}\n"
    files["app/generated/miner/_input.py"] = _BANNER + "x = 1\n"
    files["app/generated/miner/_e2e_base.py"] = _BANNER + "class BaseE2E:\n    pass\n"
    files["app/generated/miner/__init__.py"] = ""
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K004"] == []


def test_k004_partial_bundle_fires_for_ungenerated_entrypoint(tmp_path: Path) -> None:
    """One generated entrypoint does not satisfy K004 for the rest of the bundle.

    Regression: the unscoped ``any()`` fallback treated a same-named file under
    *any* subdirectory as enough, so adding an entrypoint and forgetting to
    regenerate produced zero findings.
    """
    files = _bundle_files()
    files["contract/app.pkl"] = _TWO_ENTRYPOINT_APP_PKL
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    messages = [f.message for f in findings]
    assert any("app/generated/miner/manifest.json" in m for m in messages)
    assert any("app/generated/miner/_input.py" in m for m in messages)
    assert not any("app/generated/crawler/" in m for m in messages)


def test_k004_empty_entrypoints_block_uses_top_level(tmp_path: Path) -> None:
    """``entrypoints { }`` is App.pkl's default Listing — single-entrypoint layout."""
    files = _clean_files()
    files["contract/app.pkl"] = dedent("""\
        amends "@app-contract-toolkit/App.pkl"

        name = "demo"

        entrypoints {}
    """)
    del files["app/generated/manifest.json"]
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(findings) == 1
    assert "'app/generated/manifest.json'" in findings[0].message


def test_k004_stray_subdirectory_does_not_satisfy_single_entrypoint(
    tmp_path: Path,
) -> None:
    """A non-bundle contract requires the top-level file, not a same-named stray.

    Regression: the one-level-down fallback was applied unconditionally, so a
    single-entrypoint app that lost ``app/generated/manifest.json`` still passed
    if any unrelated subdirectory held a copy.
    """
    files = _clean_files()
    del files["app/generated/manifest.json"]
    files["app/generated/backup_old/manifest.json"] = "{}\n"
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(findings) == 1
    assert "'app/generated/manifest.json'" in findings[0].message


def test_k004_bundle_still_requires_atlan_yaml(tmp_path: Path) -> None:
    """``atlan.yaml`` is emitted by a bundle root too, so it stays in scope."""
    files = _bundle_files()
    del files["atlan.yaml"]
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(findings) == 1
    assert "atlan.yaml" in findings[0].message


def test_k004_single_entrypoint_message_keeps_top_level_path(tmp_path: Path) -> None:
    """A non-bundle contract still names the single-entrypoint path in its remedy."""
    files = _clean_files()
    del files["app/generated/manifest.json"]
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(findings) == 1
    assert "'app/generated/manifest.json'" in findings[0].message


_SYSTEM_APP_PKL = dedent("""\
    amends "@app-contract-toolkit/App.pkl"

    name = "demo"
    type = "system"

    inputs {
      ["connection_qualified_name"] = new StringField { required = true }
    }
""")


def _system_app_files() -> dict[str, str]:
    """What ``pkl eval`` emits for a system app with no uiConfig — no manifest."""
    files = _clean_files()
    files["contract/app.pkl"] = _SYSTEM_APP_PKL
    del files["app/generated/manifest.json"]
    return files


def test_k004_system_app_without_manifest_no_finding(tmp_path: Path) -> None:
    """A system app with no uiConfig emits no manifest.json — not a K004 gap.

    Regression: K004 required manifest.json of every single-entrypoint contract,
    so every generated system app carried a finding its remedy could not clear.
    """
    assert [
        f for f in _scan(tmp_path, _system_app_files()) if f.rule_id == "K004"
    ] == []


def test_k004_system_app_missing_input_py_fires(tmp_path: Path) -> None:
    files = _system_app_files()
    del files["app/generated/_input.py"]
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(findings) == 1
    assert "app/generated/_input.py" in findings[0].message


def test_k004_ungenerated_system_app_fires(tmp_path: Path) -> None:
    """The exemption is manifest-only: a never-generated system app still fires."""
    files = {
        "contract/PklProject": _PKL_PROJECT,
        "contract/PklProject.deps.json": _DEPS_JSON,
        "contract/app.pkl": _SYSTEM_APP_PKL,
    }
    messages = [f.message for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(messages) == 2
    assert any("'atlan.yaml'" in m for m in messages)
    assert any("app/generated/_input.py" in m for m in messages)
    assert not any("manifest.json" in m for m in messages)


def test_k004_system_app_with_ui_config_still_requires_manifest(
    tmp_path: Path,
) -> None:
    """App.pkl emits manifest.json whenever uiConfig is set, system app or not."""
    files = _system_app_files()
    files["contract/app.pkl"] = _SYSTEM_APP_PKL + dedent("""\

        uiConfig = new UIConfig {
          properties {}
        }
    """)
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(findings) == 1
    assert "app/generated/manifest.json" in findings[0].message


def test_k004_system_app_explicit_null_ui_config_no_finding(tmp_path: Path) -> None:
    files = _system_app_files()
    files["contract/app.pkl"] = _SYSTEM_APP_PKL + "\nuiConfig = null\n"
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K004"] == []


def test_k004_nested_system_type_is_not_a_system_app(tmp_path: Path) -> None:
    """Only a top-level ``type = "system"`` switches modes, not a nested field."""
    files = _clean_files()
    files["contract/app.pkl"] = _APP_PKL + dedent("""\

        metadata {
          type = "system"
        }
    """)
    del files["app/generated/manifest.json"]
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(findings) == 1
    assert "app/generated/manifest.json" in findings[0].message


def test_k004_indented_top_level_ui_config_still_requires_manifest(
    tmp_path: Path,
) -> None:
    """Pkl allows an indented top-level property; it still emits a manifest."""
    files = _system_app_files()
    files["contract/app.pkl"] = (
        _SYSTEM_APP_PKL + "\n  uiConfig = new UIConfig {\n    properties {}\n  }\n"
    )
    assert "\n  uiConfig = new UIConfig" in files["contract/app.pkl"]
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(findings) == 1
    assert "app/generated/manifest.json" in findings[0].message


def test_k004_indented_top_level_system_type_is_a_system_app(tmp_path: Path) -> None:
    files = _system_app_files()
    files["contract/app.pkl"] = _SYSTEM_APP_PKL.replace(
        '\ntype = "system"', '\n    type = "system"'
    )
    assert '\n    type = "system"' in files["contract/app.pkl"]
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K004"] == []


def test_k004_commented_out_system_type_is_not_a_system_app(tmp_path: Path) -> None:
    files = _system_app_files()
    files["contract/app.pkl"] = _SYSTEM_APP_PKL.replace(
        '\ntype = "system"', '\n// type = "system"'
    )
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(findings) == 1
    assert "app/generated/manifest.json" in findings[0].message


def test_k004_toolkit_system_app_example_no_finding(tmp_path: Path) -> None:
    """The toolkit's own generated system-app example satisfies K004."""
    example = (
        Path(__file__).resolve().parents[3]
        / "contract-toolkit"
        / "examples"
        / "system-app"
    )
    files = {
        str(p.relative_to(example)): p.read_text(encoding="utf-8")
        for p in example.rglob("*")
        if p.is_file()
    }
    assert "app/generated/manifest.json" not in files
    # The example keeps app.pkl at its root; a consuming app keeps it in contract/.
    files["contract/app.pkl"] = files.pop("app.pkl")
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K004"] == []


_SYSTEM_APP_NO_INPUTS_PKL = dedent("""\
    amends "@app-contract-toolkit/App.pkl"

    name = "demo"
    type = "system"
""")

_HANDLER_APP_PKL = _SYSTEM_APP_NO_INPUTS_PKL + 'runtime = "handler"\n'


def _handler_app_files() -> dict[str, str]:
    """What ``pkl eval`` emits for a ``runtime = "handler"`` contract."""
    files = _clean_files()
    files["contract/app.pkl"] = _HANDLER_APP_PKL
    del files["app/generated/manifest.json"]
    del files["app/generated/_input.py"]
    return files


def _k004_messages(tmp_path: Path, files: dict[str, str]) -> list[str]:
    return [f.message for f in _scan(tmp_path, files) if f.rule_id == "K004"]


def test_k004_handler_app_needs_no_input_py_or_manifest(tmp_path: Path) -> None:
    """``runtime = "handler"`` declares an app with no workflows: App.pkl emits
    neither ``_input.py`` nor ``manifest.json`` for it."""
    assert _k004_messages(tmp_path, _handler_app_files()) == []


@pytest.mark.parametrize(
    "runtime_decl",
    [
        'runtime = /* HTTP-only */ "handler"\n',
        'runtime = // HTTP-only\n  "handler"\n',
        'runtime =\n  "handler"\n',
    ],
    ids=["block-comment", "line-comment", "newline"],
)
def test_k004_handler_value_after_comment_or_newline_is_recognised(
    tmp_path: Path, runtime_decl: str
) -> None:
    """Pkl allows comments and line breaks between ``=`` and the value."""
    files = _handler_app_files()
    files["contract/app.pkl"] = _SYSTEM_APP_NO_INPUTS_PKL + runtime_decl
    assert _k004_messages(tmp_path, files) == []


def test_k004_ungenerated_handler_app_still_fires_on_atlan_yaml(
    tmp_path: Path,
) -> None:
    files = {
        "contract/PklProject": _PKL_PROJECT,
        "contract/PklProject.deps.json": _DEPS_JSON,
        "contract/app.pkl": _HANDLER_APP_PKL,
    }
    messages = _k004_messages(tmp_path, files)
    assert len(messages) == 1
    assert "'atlan.yaml'" in messages[0]


@pytest.mark.parametrize(
    "inputs_decl",
    ["", "inputs {\n  // none yet\n}\n"],
    ids=["no-inputs", "empty-inputs-block"],
)
def test_k004_system_app_without_inputs_fires_and_says_to_declare_them(
    tmp_path: Path, inputs_decl: str
) -> None:
    """Without the handler declaration, a system app that declares no inputs
    keeps the finding: omitting ``inputs`` can't tell "has none" from "never
    declared them". The remedy names both fixes instead of "regenerate"."""
    files = _system_app_files()
    files["contract/app.pkl"] = _SYSTEM_APP_NO_INPUTS_PKL + "\n" + inputs_decl
    del files["app/generated/_input.py"]
    messages = _k004_messages(tmp_path, files)
    assert len(messages) == 1
    assert "'app/generated/_input.py'" in messages[0]
    assert "declare their run arguments in `inputs`" in messages[0]
    assert 'set `runtime = "handler"`' in messages[0]
    assert "`splitDeployment = false`" in messages[0]


def test_k004_system_app_with_inputs_keeps_the_regenerate_remedy(
    tmp_path: Path,
) -> None:
    files = _system_app_files()
    del files["app/generated/_input.py"]
    messages = _k004_messages(tmp_path, files)
    assert len(messages) == 1
    assert "Regenerate with 'pkl eval -m . contract/app.pkl'" in messages[0]


def test_k004_explicit_workflow_runtime_gets_no_exemption(tmp_path: Path) -> None:
    files = _system_app_files()
    files["contract/app.pkl"] = _SYSTEM_APP_NO_INPUTS_PKL + 'runtime = "workflow"\n'
    del files["app/generated/_input.py"]
    assert len(_k004_messages(tmp_path, files)) == 1


def test_k004_handler_declaration_inside_a_string_gets_no_exemption(
    tmp_path: Path,
) -> None:
    """Only a real top-level ``runtime = "handler"`` counts, not example text."""
    files = _system_app_files()
    files["contract/app.pkl"] = _SYSTEM_APP_NO_INPUTS_PKL + dedent('''\
        description = """
        runtime = "handler"
        """
    ''')
    del files["app/generated/_input.py"]
    assert len(_k004_messages(tmp_path, files)) == 1


@pytest.mark.parametrize(
    "inputs_decl",
    [
        "inputs = sharedInputs\n\ndapr {\n}\n",
        "inputs = sharedInputs\n",
        'description = """\ninputs {}\n"""\n\ninputs {\n  ["target"] = new StringField {}\n}\n',
    ],
    ids=["reference-then-empty-block", "reference-only", "example-in-a-string"],
)
def test_k004_declared_inputs_keep_the_regenerate_remedy(
    tmp_path: Path, inputs_decl: str
) -> None:
    """Inputs bound by reference, or a real block after an example inside a
    string, count as declared: the finding keeps the "regenerate" remedy."""
    files = _system_app_files()
    files["contract/app.pkl"] = _SYSTEM_APP_NO_INPUTS_PKL + "\n" + inputs_decl
    del files["app/generated/_input.py"]
    messages = _k004_messages(tmp_path, files)
    assert len(messages) == 1
    assert "Regenerate with 'pkl eval -m . contract/app.pkl'" in messages[0]


def test_k004_toolkit_handler_example_no_finding(tmp_path: Path) -> None:
    """The toolkit's own generated system-handler example satisfies K004."""
    example = (
        Path(__file__).resolve().parents[3]
        / "contract-toolkit"
        / "examples"
        / "system-handler"
    )
    files = {
        str(p.relative_to(example)): p.read_text(encoding="utf-8")
        for p in example.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    }
    assert "app/generated/_input.py" not in files
    assert "app/generated/manifest.json" not in files
    files["contract/app.pkl"] = files.pop("app.pkl")
    assert _k004_messages(tmp_path, files) == []


def _rest_only_messages(
    tmp_path: Path, second_entrypoint: str, root: str = ""
) -> list[str]:
    """K004 messages for a generated ``crawler`` plus *second_entrypoint*, for
    which nothing exists under ``app/generated/``."""
    files = _bundle_files()
    files["contract/app.pkl"] = (
        'amends "@app-contract-toolkit/App.pkl"\n\nname = "demo"\n'
        + root
        + "\nentrypoints {\n"
        + '  new Entrypoint {\n    name = "crawler"\n    contract = Crawler\n  }\n'
        + second_entrypoint
        + "}\n"
    )
    return _k004_messages(tmp_path, files)


@pytest.mark.parametrize(
    ("entrypoint", "root"),
    [
        (
            '  new Entrypoint {\n    name = "run-rules"\n    marketplaceCard = false\n  }\n',
            "",
        ),
        (
            '  new App.Entrypoint {\n    name = "run-rules"\n    // contract = RunRules\n'
            '    description = "has no contract = X"\n    marketplaceCard = false\n  }\n',
            "",
        ),
        (
            '  ["run-rules"] {\n    name = "run-rules"\n  }\n',
            "marketplaceCard = false\n",
        ),
        ('  new {\n    name = "run-rules"\n  }\n', 'type = "system"\n'),
    ],
    ids=["own-card-off", "commented-contract", "app-card-off", "system-app"],
)
def test_k004_rest_only_entrypoint_no_finding(
    tmp_path: Path, entrypoint: str, root: str
) -> None:
    """A bundle entrypoint with no contract and no tile emits nothing — no K004.

    Regression (FND-6536): the rule asked for a manifest and an ``_input.py`` the
    toolkit never writes for it, and "regenerate" could not clear the finding.
    """
    assert _rest_only_messages(tmp_path, entrypoint, root) == []


def test_k004_contractless_entrypoint_with_a_tile_still_fires(tmp_path: Path) -> None:
    """A visible tile starts a workflow, so a forgotten ``contract`` is reported,
    with a remedy that can clear it."""
    messages = _rest_only_messages(
        tmp_path, '  new Entrypoint {\n    name = "miner"\n  }\n'
    )
    assert len(messages) == 2
    assert all("Entrypoint 'miner' sets no `contract`" in m for m in messages)
    assert not any("Regenerate with" in m for m in messages)


def test_k004_entrypoint_card_overrides_the_app_card(tmp_path: Path) -> None:
    """The app hides its tiles, but this entrypoint turns its own back on."""
    messages = _rest_only_messages(
        tmp_path,
        '  new Entrypoint {\n    name = "miner"\n    marketplaceCard = true\n  }\n',
        "marketplaceCard = false\n",
    )
    assert len(messages) == 2


@pytest.mark.parametrize(
    "entrypoint",
    [
        '  new Entrypoint {\n    name = "miner"\n    marketplaceCard = false\n    contract = Miner\n  }\n',
        '  new Entrypoint {\n    name = "miner"\n    marketplaceCard = false\n    contract {\n    }\n  }\n',
        '  new Entrypoint {\n    name = "miner"\n    marketplaceCard = false\n'
        "    when (enabled) {\n      contract = Miner\n    }\n  }\n",
        '  (minerBase) {\n    name = "miner"\n    marketplaceCard = false\n  }\n',
    ],
    ids=["assigned", "amended", "conditional", "amends-another-object"],
)
def test_k004_hidden_entrypoint_with_a_contract_still_fires(
    tmp_path: Path, entrypoint: str
) -> None:
    """Hiding the tile exempts nothing by itself: an entrypoint that has, or may
    inherit, a contract is a workflow whose manifest was never generated."""
    messages = _rest_only_messages(tmp_path, entrypoint)
    assert len(messages) == 2
    assert any("app/generated/miner/manifest.json" in m for m in messages)
    assert all("Regenerate with" in m for m in messages)


# ---------------------------------------------------------------------------
# K005 — stripped provenance banner
# ---------------------------------------------------------------------------


def test_k005_stripped_banner_on_yaml(tmp_path: Path) -> None:
    files = _clean_files()
    files["atlan.yaml"] = "name: demo\n"  # no banner
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K005"]
    assert len(findings) == 1
    assert findings[0].file == "atlan.yaml"


def test_k005_banner_variant_accepted(tmp_path: Path) -> None:
    """The '… via contract-toolkit. DO NOT EDIT.' variant is a valid banner."""
    files = _clean_files()
    files["app/generated/_e2e_base.py"] = _BANNER_VARIANT + "y = 2\n"
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K005"] == []


def test_k005_empty_init_and_json_exempt(tmp_path: Path) -> None:
    """Empty __init__.py and .json outputs never carry a banner and are exempt."""
    files = _clean_files()
    # __init__.py is empty and manifest.json has no banner — neither is flagged.
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K005"] == []


def test_k005_generated_py_missing_banner(tmp_path: Path) -> None:
    files = _clean_files()
    files["app/generated/_input.py"] = "x = 1\n"  # banner stripped
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K005"]
    assert len(findings) == 1
    assert findings[0].file == "app/generated/_input.py"


def test_k005_markers_on_separate_lines_not_a_banner(tmp_path: Path) -> None:
    """A hand-written preamble that mentions "generated" and "do not edit" on
    separate lines is not a valid banner — both markers must appear together
    on the same header line."""
    files = _clean_files()
    files["atlan.yaml"] = (
        "# This file is auto-generated for reference only.\n"
        "# Please do not edit unless explicitly asked to.\n"
        "name: demo\n"
    )
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K005"]
    assert len(findings) == 1
    assert findings[0].file == "atlan.yaml"


def test_k005_suppressed(tmp_path: Path) -> None:
    files = _clean_files()
    files["atlan.yaml"] = "# conformance: ignore[K005] hand-maintained\nname: demo\n"
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K005"]
    assert len(findings) == 1
    assert findings[0].suppressed
    assert findings[0].suppression_justification == "hand-maintained"


def test_k005_not_fired_without_contract(tmp_path: Path) -> None:
    """No contract/app.pkl -> no banner expectation even on app/generated files."""
    files = {"app/generated/_input.py": "x = 1\n"}
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K005"] == []


# ---------------------------------------------------------------------------
# K007 — toolkit version outdated
# ---------------------------------------------------------------------------

# K007 fires only at or above the K035 floor (below it, K035 names the bump), so
# its lag cases need a latest version above the floor whatever the baked
# baseline says: a toolkit release later than this suite's fixtures.
_LAG_LATEST = "999.0.0"


@pytest.fixture
def _latest_above_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        generated_freshness,
        "load_baseline",
        lambda: ToolkitBaseline(canonical_base=_CANONICAL, latest_version=_LAG_LATEST),
    )


@pytest.mark.usefixtures("_latest_above_floor")
def test_k007_outdated_toolkit(tmp_path: Path) -> None:
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(version=TOOLKIT_FLOOR)
    files["contract/PklProject.deps.json"] = _deps_json(resolved=TOOLKIT_FLOOR)
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K007"]
    assert len(findings) == 1
    assert findings[0].file == "contract/PklProject"
    assert not findings[0].suppressed


def test_k007_latest_no_finding(tmp_path: Path) -> None:
    assert [f for f in _scan(tmp_path, _clean_files()) if f.rule_id == "K007"] == []


def test_k007_ahead_no_finding(tmp_path: Path) -> None:
    """An app on a newer toolkit than the recorded baseline is not flagged."""
    files = _clean_files()
    files["contract/PklProject.deps.json"] = _deps_json(resolved="999.0.0")
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K007"] == []


def test_k007_no_lock_defers_to_k003(tmp_path: Path) -> None:
    """Without a resolved lock K007 stays quiet — the missing lock is K003's job."""
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(version=_OLDER)
    del files["contract/PklProject.deps.json"]
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K007"] == []


@pytest.mark.usefixtures("_latest_above_floor")
def test_k007_suppressed(tmp_path: Path) -> None:
    files = _clean_files()
    files["contract/PklProject.deps.json"] = _deps_json(resolved=TOOLKIT_FLOOR)
    files["contract/PklProject"] = _pkl_project(version=TOOLKIT_FLOOR).replace(
        "    uri =", "    // conformance: ignore[K007] pinned intentionally\n    uri ="
    )
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K007"]
    assert len(findings) == 1
    assert findings[0].suppressed
    assert findings[0].suppression_justification == "pinned intentionally"


# ---------------------------------------------------------------------------
# K035 — toolkit below the 1.0.0 floor (FND-5567)
# ---------------------------------------------------------------------------


def _floor_ids(tmp_path: Path, files: dict[str, str]) -> list[str]:
    return _ids(
        [f for f in _scan(tmp_path, files) if f.rule_id in ("K007", "K008", "K035")]
    )


def test_k035_floor_is_one_point_zero() -> None:
    """The floor is a fixed policy value, not the baked latest version."""
    assert TOOLKIT_FLOOR == "1.0.0"


@pytest.mark.parametrize("resolved", ["0.41.0", "0.12.0", "0.99.99"])
def test_k035_below_floor(tmp_path: Path, resolved: str) -> None:
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(version=resolved)
    files["contract/PklProject.deps.json"] = _deps_json(resolved=resolved)
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K035"]
    assert len(findings) == 1
    finding = findings[0]
    assert finding.file == "contract/PklProject"
    assert finding.line == 4  # the uri line
    assert not finding.suppressed
    # The message names the fix: App.pkl, the floor, and the regenerate step.
    assert f"'{resolved}'" in finding.message
    assert "below the 1.0.0 floor" in finding.message
    assert "move the contract to App.pkl" in finding.message
    assert "pkl project resolve" in finding.message
    assert "ignore[K035]" in finding.message


@pytest.mark.parametrize("resolved", ["1.0.0-rc.1", "1.0.0-alpha", "v1.0.0-beta.2"])
def test_k035_prerelease_of_the_floor_is_below_it(
    tmp_path: Path, resolved: str
) -> None:
    """A SemVer prerelease sorts before its release, so 1.0.0-rc.1 is below the
    1.0.0 floor even though its numeric part equals it."""
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(version=resolved)
    files["contract/PklProject.deps.json"] = _deps_json(resolved=resolved)
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K035"]
    assert len(findings) == 1
    assert f"'{resolved}'" in findings[0].message


@pytest.mark.parametrize(
    "resolved",
    ["1.0.0", "1.0.1", "1.2.0", "2.0.0", "1.0.0+build.5", "1.0.1-rc.1", "2.0.0-rc.1"],
)
def test_k035_at_or_above_floor_no_finding(tmp_path: Path, resolved: str) -> None:
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(version=resolved)
    files["contract/PklProject.deps.json"] = _deps_json(resolved=resolved)
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K035"] == []


def test_k035_reads_the_lock_not_the_pin(tmp_path: Path) -> None:
    """A broad pin is judged by what the lock resolved, like K007."""
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(version="0")
    files["contract/PklProject.deps.json"] = _deps_json(resolved="0.41.0")
    assert "K035" in _floor_ids(tmp_path, files)


def test_k035_no_lock_is_unresolvable_and_defers_to_k003(tmp_path: Path) -> None:
    """No lock, no resolved version: K035 stays quiet and K003 reports the lock."""
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(version="0.41.0")
    del files["contract/PklProject.deps.json"]
    ids = _ids(_scan(tmp_path, files))
    assert "K035" not in ids
    assert "K003" in ids


def test_k035_lock_without_toolkit_is_unresolvable(tmp_path: Path) -> None:
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(version="0.41.0")
    files["contract/PklProject.deps.json"] = _deps_json(present=False)
    assert "K035" not in _floor_ids(tmp_path, files)


def test_k035_unparseable_lock_is_unresolvable(tmp_path: Path) -> None:
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(version="0.41.0")
    files["contract/PklProject.deps.json"] = "{not json"
    assert "K035" not in _floor_ids(tmp_path, files)


def test_k035_non_numeric_version_is_unresolvable(tmp_path: Path) -> None:
    files = _clean_files()
    files["contract/PklProject.deps.json"] = _deps_json(resolved="latest")
    assert "K035" not in _floor_ids(tmp_path, files)


def test_k035_replaces_k007_below_the_floor(tmp_path: Path) -> None:
    """Below the floor only K035 fires: a K007 on the same line would repeat it."""
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(version=_OLDER)
    files["contract/PklProject.deps.json"] = _deps_json(resolved=_OLDER)
    assert _floor_ids(tmp_path, files) == ["K035"]


def test_k035_applies_to_a_non_canonical_source(tmp_path: Path) -> None:
    """A fork pinned to a 0.x toolkit still carries the removed modules."""
    fork = "example.com/fork/app-contract-toolkit"
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(version="0.41.0", base=fork)
    files["contract/PklProject.deps.json"] = _deps_json(resolved="0.41.0", base=fork)
    assert _floor_ids(tmp_path, files) == ["K008", "K035"]


def test_k035_applies_without_a_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The floor needs no baked baseline; K007/K008 no-op without one."""
    monkeypatch.setattr(generated_freshness, "load_baseline", lambda: None)
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(version="0.41.0")
    files["contract/PklProject.deps.json"] = _deps_json(resolved="0.41.0")
    assert _floor_ids(tmp_path, files) == ["K035"]


def test_k035_suppressed(tmp_path: Path) -> None:
    files = _clean_files()
    files["contract/PklProject.deps.json"] = _deps_json(resolved="0.41.0")
    files["contract/PklProject"] = _pkl_project(version="0.41.0").replace(
        "    uri =", "    // conformance: ignore[K035] tracked migration\n    uri ="
    )
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K035"]
    assert len(findings) == 1
    assert findings[0].suppressed
    assert findings[0].suppression_justification == "tracked migration"


def test_k035_rule_metadata() -> None:
    rule = get_rule("K035")
    assert rule.name == "ToolkitBelowFloor"
    assert rule.tier == EnforcementTier.BLOCK
    assert rule.scope == RuleScope.APP
    assert rule.autofixable is False


# ---------------------------------------------------------------------------
# K008 — non-canonical toolkit source
# ---------------------------------------------------------------------------


def test_k008_noncanonical_source(tmp_path: Path) -> None:
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(
        base="github.com/someone/fork/app-contract-toolkit"
    )
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K008"]
    assert len(findings) == 1
    assert findings[0].file == "contract/PklProject"


def test_k008_noncanonical_suppresses_version_check(tmp_path: Path) -> None:
    """A non-canonical source reports K008 only — the version floor is moot."""
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(
        version=_OLDER, base="example.com/fork/app-contract-toolkit"
    )
    ids = _ids([f for f in _scan(tmp_path, files) if f.rule_id in ("K007", "K008")])
    assert ids == ["K008"]


def test_k008_canonical_no_finding(tmp_path: Path) -> None:
    assert [f for f in _scan(tmp_path, _clean_files()) if f.rule_id == "K008"] == []


def test_k008_suppressed(tmp_path: Path) -> None:
    files = _clean_files()
    files["contract/PklProject"] = _pkl_project(
        base="example.com/fork/app-contract-toolkit"
    ).replace("    uri =", "    // conformance: ignore[K008] vendored fork\n    uri =")
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K008"]
    assert len(findings) == 1
    assert findings[0].suppressed
    assert findings[0].suppression_justification == "vendored fork"


# ---------------------------------------------------------------------------
# K009 — unresolved scaffold placeholder
# ---------------------------------------------------------------------------


def test_k009_placeholder_in_yaml(tmp_path: Path) -> None:
    files = _clean_files()
    files["atlan.yaml"] = _BANNER + "app_id: {app_name}\n"
    findings = _placeholders(tmp_path, files)
    assert len(findings) == 1
    assert findings[0].file == "atlan.yaml"


def test_k009_placeholder_in_json(tmp_path: Path) -> None:
    files = _clean_files()
    files["app/generated/manifest.json"] = '{"conn": "{connection_name}"}\n'
    findings = _placeholders(tmp_path, files)
    assert len(findings) == 1
    assert findings[0].file == "app/generated/manifest.json"


def test_k009_double_brace_runtime_token_excluded(tmp_path: Path) -> None:
    """{{...}} E2E runtime-substitution tokens are intentional — never flagged."""
    files = _clean_files()
    files["app/generated/manifest.json"] = (
        '{"cred": "{{credential}}", "name": "{{name}}"}\n'
    )
    assert _placeholders(tmp_path, files) == []


def test_k009_deployment_name_token_is_legitimate(tmp_path: Path) -> None:
    """{deployment_name} is a deploy-time token the current toolkit still emits
    verbatim into every manifest task_queue — never a K009 leftover. Modeled on a
    real stale-toolkit manifest: {app_name} IS flagged, {deployment_name} is not."""
    files = _clean_files()
    files["app/generated/manifest.json"] = (
        "{\n"
        '  "app_name": "{app_name}",\n'
        '  "task_queue": "atlan-glue-{deployment_name}",\n'
        '  "args": {"connection": "{{connection}}"}\n'
        "}\n"
    )
    findings = _placeholders(tmp_path, files)
    assert len(findings) == 1
    assert findings[0].line == 2  # only the {app_name} line


def test_k009_suppressed_in_yaml(tmp_path: Path) -> None:
    files = _clean_files()
    files["atlan.yaml"] = (
        _BANNER
        + "# conformance: ignore[P074] legacy placeholder, migration tracked\n"
        + "app_id: {app_name}\n"
    )
    findings = _placeholders(tmp_path, files)
    assert len(findings) == 1
    assert findings[0].suppressed
    assert (
        findings[0].suppression_justification == "legacy placeholder, migration tracked"
    )


def test_k009_clean_no_finding(tmp_path: Path) -> None:
    assert _placeholders(tmp_path, _clean_files()) == []


def test_k009_non_utf8_artifact_does_not_crash(tmp_path: Path) -> None:
    """A non-UTF-8 blob under app/generated/ is skipped, never crashes the run."""
    for rel, content in _clean_files().items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    (tmp_path / "app/generated/logo.bin").write_bytes(b"\xff\xfe\x00{app_name}")
    assert (
        generated_freshness.scan_placeholders(
            tmp_path, generated_freshness.discover(tmp_path), rule_id="P074"
        )
        == []
    )


def test_k009_suppressed_after_earlier_hash(tmp_path: Path) -> None:
    """A directive after an earlier # (e.g. a URL fragment) still suppresses."""
    files = _clean_files()
    files["atlan.yaml"] = (
        _BANNER
        + 'app_id: "{app_name}#frag"  # conformance: ignore[P074] migration tracked\n'
    )
    findings = _placeholders(tmp_path, files)
    assert len(findings) == 1
    assert findings[0].suppressed
    assert findings[0].suppression_justification == "migration tracked"


def test_k009_placeholder_in_yaml_comment_is_silent(tmp_path: Path) -> None:
    """A {name} inside an explanatory YAML comment is prose, not a leftover.

    Modeled on atlan-powerbi-app atlan.yaml:17-20 — the comment documents the
    runtime URL template `GET /workflows/v1/manifest?entrypoint={name}` while
    the actual generated entrypoint names are concrete.
    """
    files = _clean_files()
    files["atlan.yaml"] = (
        _BANNER
        + "name: atlan-powerbi\n"
        + "# Generated entrypoints land under `contract/generated/` so the SDK's\n"
        + "# `GET /workflows/v1/manifest?entrypoint={name}` resolves correctly.\n"
        + "entrypoints:\n"
        + "  - crawl\n"
    )
    assert _placeholders(tmp_path, files) == []


def test_k009_placeholder_in_yaml_value_still_fires(tmp_path: Path) -> None:
    """The same URL template as a real field *value* (not a comment) still fires.

    The quoted scalar carries a # hash-route *before* the placeholder, so a
    naive "cut the line at the first #" narrowing would wrongly hide it —
    comment stripping must respect YAML quoting.
    """
    files = _clean_files()
    files["atlan.yaml"] = (
        _BANNER
        + "name: atlan-powerbi\n"
        + 'manifest_url: "https://tenant.atlan.com/#/workflows/v1/manifest?entrypoint={name}"\n'
    )
    findings = _placeholders(tmp_path, files)
    assert len(findings) == 1
    assert findings[0].file == "atlan.yaml"
    assert findings[0].line == 3


# ---------------------------------------------------------------------------
# K010 — missing E2E scaffolding
# ---------------------------------------------------------------------------


def test_k010_missing_e2e_base(tmp_path: Path) -> None:
    files = _clean_files()
    del files["app/generated/_e2e_base.py"]
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K010"]
    assert len(findings) == 1
    assert findings[0].file == "contract/app.pkl"


def test_k010_present_no_finding(tmp_path: Path) -> None:
    assert [f for f in _scan(tmp_path, _clean_files()) if f.rule_id == "K010"] == []


def test_k010_multi_entrypoint_bundle_skipped(tmp_path: Path) -> None:
    """A bundle (entrypoints block) emits E2E scaffolding per-entrypoint — no K010."""
    files = _clean_files()
    del files["app/generated/_e2e_base.py"]
    files["contract/app.pkl"] = (
        'amends "@app-contract-toolkit/App.pkl"\n\n'
        'name = "demo"\n\n'
        "entrypoints {\n"
        "  new Entrypoint {\n"
        '    name = "crawler"\n'
        "  }\n"
        "}\n"
    )
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K010"] == []


def test_k010_suppressed(tmp_path: Path) -> None:
    files = _clean_files()
    del files["app/generated/_e2e_base.py"]
    files["contract/app.pkl"] = (
        "// conformance: ignore[K010] utility app ships no e2e\n" + _APP_PKL
    )
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K010"]
    assert len(findings) == 1
    assert findings[0].suppressed


# ---------------------------------------------------------------------------
# Rule metadata
# ---------------------------------------------------------------------------


def test_rule_metadata_app_scoped_warn() -> None:
    for rid in ("K004", "K005", "K007", "K008", "K010"):
        rule = get_rule(rid)
        assert rule.scope == RuleScope.APP
        assert rule.tier == EnforcementTier.WARN
        assert rule.rationale, f"{rid} must have a non-empty rationale"


def test_k003_is_block_tier() -> None:
    """K003 left the WARN hygiene group in FND-311.

    A pin that disagrees with its lock is not a staleness proxy like its K004 /
    K005 neighbours — it means the committed artifacts were generated from a
    toolkit version the contract no longer claims, which is the route the
    K009/K011 customer-facing breakages travel to a tenant.
    """
    rule = get_rule("K003")
    assert rule.scope == RuleScope.APP
    assert rule.tier == EnforcementTier.BLOCK
    assert rule.rationale, "K003 must have a non-empty rationale"


def test_k009_is_a_pointer_to_p074() -> None:
    """K009 folded into P074 (FND-6324): the ID stays as a pointer, and P074
    reports the placeholder, still blocking."""
    assert get_rule("K009").superseded_by == "P074"
    rule = get_rule("P074")
    assert rule.scope == RuleScope.APP
    assert rule.tier == EnforcementTier.BLOCK


def test_scan_all_no_longer_reports_placeholders(tmp_path: Path) -> None:
    """generated_freshness.scan_all leaves the placeholder to P074, so a run of
    the K series and a run of the P series never report it twice."""
    files = _clean_files()
    files["atlan.yaml"] = _BANNER + "name: {app_name}\n"
    assert [f for f in _scan(tmp_path, files) if f.rule_id in ("K009", "P074")] == []
    assert len(_placeholders(tmp_path, files)) == 1


def test_module_compiles_without_syntax_warning() -> None:
    """The module source has no invalid escape sequences (FND-4670).

    An invalid escape such as ``\\s`` in a non-raw docstring is a
    DeprecationWarning on Python 3.11, a SyntaxWarning from 3.12 and a
    SyntaxError in a future Python, which would turn every scan that imports
    this check into an import failure. Every warning category is promoted so
    the guard holds on each supported version.
    """
    import warnings

    import conformance.suite.checks.generated_freshness as module

    source = Path(module.__file__).read_text(encoding="utf-8")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        compile(source, module.__file__, "exec")


# ── K004: a hyphenated entrypoint's input package dir (FND-6454) ─────────────

_HYPHENATED_BUNDLE_APP_PKL = dedent("""\
    amends "@app-contract-toolkit/App.pkl"

    name = "demo"

    entrypoints {
      new Entrypoint {
        name = "usage-stats"
      }
    }
""")


def _hyphenated_bundle_files(input_dir: str) -> dict[str, str]:
    """A bundle whose one entrypoint is ``usage-stats``, with ``_input.py`` in
    *input_dir* and everything else under the wire-name directory."""
    files = _clean_files()
    files["contract/app.pkl"] = _HYPHENATED_BUNDLE_APP_PKL
    del files["app/generated/manifest.json"]
    del files["app/generated/_input.py"]
    del files["app/generated/_e2e_base.py"]
    files["app/generated/usage-stats/manifest.json"] = "{}\n"
    files["app/generated/usage-stats/_e2e_base.py"] = (
        _BANNER + "class BaseE2E:\n    pass\n"
    )
    files[f"app/generated/{input_dir}/_input.py"] = _BANNER + "x = 1\n"
    files[f"app/generated/{input_dir}/__init__.py"] = ""
    return files


@pytest.mark.parametrize("input_dir", ["usage_stats", "usage-stats"])
def test_k004_hyphenated_entrypoint_input_in_either_dir_no_finding(
    tmp_path: Path, input_dir: str
) -> None:
    """The toolkit writes a hyphenated entrypoint's ``_input.py`` to the
    snake_case package dir, and wrote it to the wire-name dir before that.
    Both satisfy K004, so a toolkit bump is not needed to stay green."""
    files = _hyphenated_bundle_files(input_dir)
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K004"] == []


def test_k004_hyphenated_entrypoint_missing_input_names_package_dir(
    tmp_path: Path,
) -> None:
    """A missing ``_input.py`` is reported where the current toolkit writes it."""
    files = _hyphenated_bundle_files("usage_stats")
    del files["app/generated/usage_stats/_input.py"]
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(findings) == 1
    assert "app/generated/usage_stats/_input.py" in findings[0].message


def test_k004_hyphenated_entrypoint_manifest_stays_under_wire_name(
    tmp_path: Path,
) -> None:
    """Only ``_input.py`` moved: a manifest in the snake_case dir does not count."""
    files = _hyphenated_bundle_files("usage_stats")
    files["app/generated/usage_stats/manifest.json"] = files.pop(
        "app/generated/usage-stats/manifest.json"
    )
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(findings) == 1
    assert "app/generated/usage-stats/manifest.json" in findings[0].message


# ── K004 on real toolkit output (FND-6454) ───────────────────────────────────

_HYPHENATED_EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "contract-toolkit"
    / "examples"
    / "hyphenated-entrypoint"
)


def _hyphenated_example_files() -> dict[str, str]:
    """The toolkit's committed hyphenated-entrypoint example, laid out as an app
    repo: its root contract as ``contract/app.pkl``, plus the real output."""
    files = {
        p.relative_to(_HYPHENATED_EXAMPLE).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted((_HYPHENATED_EXAMPLE / "app" / "generated").rglob("*"))
        if p.is_file()
    }
    files["atlan.yaml"] = (_HYPHENATED_EXAMPLE / "atlan.yaml").read_text(
        encoding="utf-8"
    )
    files["contract/app.pkl"] = (_HYPHENATED_EXAMPLE / "app.pkl").read_text(
        encoding="utf-8"
    )
    return files


def test_k004_real_hyphenated_toolkit_output_has_no_finding(tmp_path: Path) -> None:
    files = _hyphenated_example_files()
    assert "app/generated/usage_stats/_input.py" in files
    assert "app/generated/usage-stats/_input.py" not in files
    assert [f for f in _scan(tmp_path, files) if f.rule_id == "K004"] == []


def test_k004_real_hyphenated_toolkit_output_missing_input_names_package_dir(
    tmp_path: Path,
) -> None:
    files = _hyphenated_example_files()
    del files["app/generated/usage_stats/_input.py"]
    findings = [f for f in _scan(tmp_path, files) if f.rule_id == "K004"]
    assert len(findings) == 1
    assert "app/generated/usage_stats/_input.py" in findings[0].message
