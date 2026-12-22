"""Regression tests for FND-6481 and the fleet migration rules."""

import pytest

from conformance.suite.checks.dependency_conformance import scan_text as scan_project
from conformance.suite.checks.optimizations import scan_text


@pytest.mark.parametrize(
    ("statement", "use", "replacement"),
    [
        ("import orjson", "orjson.loads(raw)", "msgspec.json.decode"),
        ("import orjson as oj", "oj.dumps(data, default=str)", "enc_hook"),
        ("from orjson import dumps as d", "d(data)", "msgspec.json.encode"),
        ("from orjson import Fragment", "Fragment(data)", "msgspec.Raw"),
        ("import orjson", "orjson.JSONDecodeError", "msgspec.DecodeError"),
        ("import orjson", "orjson.OPT_APPEND_NEWLINE", "encode_lines"),
    ],
)
def test_orjson_replacement(statement, use, replacement):
    findings = scan_text(f"{statement}\n{use}\n", "app/x.py")
    assert [f.rule_id for f in findings] == ["O008", "O007"]
    assert replacement in findings[1].message


def test_unused_and_shadowed_imports():
    src = "import orjson as oj\ndef f(oj):\n    return oj.dumps({})"
    assert [f.rule_id for f in scan_text(src, "app/x.py")] == ["O008"]
    assert not scan_text("import msgspec\nmsgspec.json.encode({})", "app/x.py")
    assert not scan_text("from . import orjson\norjson.loads(data)", "app/x.py")


def test_migration_suppression_is_independent():
    findings = scan_text(
        "import orjson  # conformance: ignore[O008] temporary import\norjson.dumps(data)",
        "app/x.py",
    )
    assert [(f.rule_id, f.suppressed) for f in findings] == [
        ("O008", True),
        ("O007", False),
    ]


def test_orjson_dependencies_in_all_groups():
    src = """[project]
name="demo-app"
dependencies=["atlan-application-sdk>=3,<4", "orjson>=3"]
[project.optional-dependencies]
extra=["OrJson"]
[dependency-groups]
dev=["orjson==3.13.0"]
"""
    findings = scan_project(src, "pyproject.toml", sdk_managed_packages=set())
    assert sum(f.rule_id == "D019" for f in findings) == 3
    assert not any(
        f.rule_id == "D019"
        for f in scan_project(
            src.replace("orjson", "msgspec").replace("OrJson", "msgspec"),
            "pyproject.toml",
        )
    )


def test_o007_call_suppression_leaves_the_import_finding():
    findings = scan_text(
        "import orjson\norjson.dumps(data)  # conformance: ignore[O007] pending migration",
        "app/x.py",
    )
    assert sorted((f.rule_id, f.suppressed) for f in findings) == [
        ("O007", True),
        ("O008", False),
    ]


def test_d019_inline_suppression_marks_only_that_entry():
    src = """[project]
name="demo-app"
dependencies=[
    "atlan-application-sdk>=3,<4",
    "orjson>=3",  # conformance: ignore[D019] pinned until the fleet migrates
]
[dependency-groups]
dev=["orjson==3.13.0"]
"""
    findings = [
        f
        for f in scan_project(src, "pyproject.toml", sdk_managed_packages=set())
        if f.rule_id == "D019"
    ]
    assert sorted(f.suppressed for f in findings) == [False, True]


@pytest.mark.parametrize("rule_id", ["O007", "O008", "D019"])
def test_orjson_rules_block(rule_id):
    """BLOCK since FND-6481: the fleet migration is done and the SDK drops orjson.

    Pinned per rule because the tier is what decides whether a whole-repo run
    fails. Stdlib ``json`` is O001, which stays WARN: scripts run by a bare
    ``python3`` and other deliberate stdlib sites are unaffected.
    """
    from conformance.suite.rules import get_rule
    from conformance.suite.schema.disposition import EnforcementTier

    assert get_rule(rule_id).tier is EnforcementTier.BLOCK
    assert get_rule("O001").tier is EnforcementTier.WARN
