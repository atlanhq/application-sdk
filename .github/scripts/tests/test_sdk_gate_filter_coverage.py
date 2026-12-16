"""Every repo path a test reads from another area runs that test (FND-4907).

``sdk-gate.yaml`` decides which test jobs run from ``dorny/paths-filter``
globs. A drift guard that reads a file from a *different* area — a toolkit
example, a canonical ``.github/`` script the conformance package vendors — is
only as good as the filter that gates its job: if the filter lists where the
test lives but not what it reads, a PR that edits only the input merges with
the guard never run, and the drift surfaces on some later, unrelated PR.

This module checks the cross-area reads the audits found, each derived from
the source rather than restated, so a new read is covered or fails here:

* the canonical sources of ``MANAGED_ACTION_FILES`` (parsed from
  ``render.py``) must run ``conformance-suite-tests``;
* every ``contract-toolkit/...`` path an SDK or conformance-package test (or
  a helper module one imports) builds must run a job that runs that test. The
  toolkit suite counts for the SDK tests it runs itself: those read
  ``contract-toolkit/src``, which only the ``toolkit`` filter matches
  (FND-6477);
* every ``application_sdk`` module a generated toolkit example imports must
  run the toolkit suite, whose ``test-sdk-import.py`` imports those examples;
* so must every ``application_sdk`` module ``test-sdk-import.py`` imports
  itself to compare ``src/SdkNames.pkl`` with the SDK (FND-4934);
* and ``uv.lock``, which pins the pyatlan it compares ``src/Connectors.pkl``
  with (FND-4933).
"""

from __future__ import annotations

import ast
import re
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
GATE = REPO_ROOT / ".github" / "workflows" / "sdk-gate.yaml"
RENDER = (
    REPO_ROOT / "packages" / "conformance" / "conformance" / "bootstrap" / "render.py"
)
EXAMPLES = REPO_ROOT / "contract-toolkit" / "examples"
SDK_IMPORT_TEST = REPO_ROOT / "contract-toolkit" / "scripts" / "test-sdk-import.py"
TOOLKIT_SUITE = REPO_ROOT / ".github" / "workflows" / "contract-toolkit-reusable.yaml"

# The path filters whose match runs each test job (the job `if:`s in
# sdk-gate.yaml). conformance-suite-tests also runs on `sdk`.
SDK_TESTS = ("sdk",)
CONFORMANCE_SUITE_TESTS = ("conformance_pkg", "sdk")
TOOLKIT_TESTS = ("toolkit",)

# Test trees and the job that runs them.
TEST_TREES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("tests", SDK_TESTS),
    ("packages/conformance/tests", CONFORMANCE_SUITE_TESTS),
)

# Reads whose path ends in a non-literal (an imported constant), so discovery
# below sees only a prefix. Keyed by test file; each value must extend the
# discovered prefix, so a moved read cannot keep a stale entry here.
RESOLVED_READS: dict[str, tuple[str, ...]] = {
    "tests/unit/validation/test_artifact_sources.py": (
        "contract-toolkit/examples/artifact-schemas/app/generated/artifact_schemas.json",
    ),
}


@cache
def _filters() -> dict[str, list[str]]:
    gate: dict[str, Any] = yaml.safe_load(GATE.read_text(encoding="utf-8"))
    jobs: dict[str, dict[str, Any]] = gate["jobs"]
    for job in jobs.values():
        steps: list[dict[str, Any]] = job.get("steps") or []
        for step in steps:
            if "paths-filter" in str(step.get("uses", "")):
                filters: dict[str, list[str]] = yaml.safe_load(step["with"]["filters"])
                return filters
    raise AssertionError("no dorny/paths-filter step in sdk-gate.yaml")


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """Translate the glob subset sdk-gate.yaml uses (picomatch, dot: true).

    ``**`` spans path segments, ``*`` and ``?`` stay within one. Negations are
    not supported, and sdk-gate.yaml must not use them (see its `sdk` note).
    """
    assert not pattern.startswith("!"), f"negated filter pattern: {pattern}"
    out = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("/**", i) and i + 3 == len(pattern):
            out += "(?:/.*)?"
            i += 3
        elif pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(out + r"\Z")


def _covering(path: str, areas: tuple[str, ...]) -> list[str]:
    filters = _filters()
    return [
        f"{area}: {pattern}"
        for area in areas
        for pattern in filters[area]
        if _glob_regex(pattern).match(path)
    ]


def _files_under(rel: str) -> list[str]:
    path = REPO_ROOT / rel
    if path.is_file():
        return [rel]
    return sorted(
        p.relative_to(REPO_ROOT).as_posix() for p in path.rglob("*") if p.is_file()
    )


def _uncovered(rel: str, areas: tuple[str, ...]) -> list[str]:
    assert (REPO_ROOT / rel).exists(), f"{rel} does not exist"
    return [f for f in _files_under(rel) if not _covering(f, areas)]


# ---------------------------------------------------------------------------
# The matcher itself: a matcher that matched everything would pass every test
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("application_sdk/**", "application_sdk/a/b.py", True),
        ("application_sdk/**", "application_sdk_x/b.py", False),
        ("application_sdk/testing/e2e/**", "application_sdk/testing/e2e.py", False),
        ("**/*.py", "a.py", True),
        ("**/*.py", "a/b/c.py", True),
        ("**/*.py", "a/b/c.pyi", False),
        (
            ".github/workflows/contract-toolkit-*.yml",
            ".github/workflows/contract-toolkit-x.yml",
            True,
        ),
        (
            ".github/workflows/contract-toolkit-*.yml",
            ".github/workflows/contract-toolkit-x/y.yml",
            False,
        ),
        ("pyproject.toml", "packages/api/pyproject.toml", False),
        (
            ".github/scripts/probe_code_scanning.py",
            ".github/scripts/probe_code_scanning.py",
            True,
        ),
    ],
)
def test_glob_matcher(pattern: str, path: str, expected: bool) -> None:
    assert bool(_glob_regex(pattern).match(path)) is expected


# ---------------------------------------------------------------------------
# Guard 1: the canonical sources of vendored bootstrap templates
# ---------------------------------------------------------------------------


def _managed_action_destinations() -> list[str]:
    tree = ast.parse(RENDER.read_text(encoding="utf-8"))
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "MANAGED_ACTION_FILES"
            and node.value is not None
        ):
            return [dest for dest, _ in ast.literal_eval(node.value)]
    raise AssertionError(f"MANAGED_ACTION_FILES not found in {RENDER}")


def test_vendored_template_sources_run_the_template_guard() -> None:
    """test_bootstrap.py byte-compares each template with its canonical file.

    Entries with no canonical file here are template-only; test_bootstrap.py
    names them and fails if one is missing unexpectedly, so skipping them here
    is not a gap.
    """
    canonical = [d for d in _managed_action_destinations() if (REPO_ROOT / d).is_file()]
    assert len(canonical) >= 3, f"expected the vendored pairs, found {canonical}"
    missing = [d for d in canonical if not _covering(d, CONFORMANCE_SUITE_TESTS)]
    assert not missing, (
        f"{missing} are vendored by bootstrap (MANAGED_ACTION_FILES) but match no "
        "`conformance_pkg` filter in sdk-gate.yaml, so a PR editing only the "
        "canonical file merges without the drift guard. Add each path there."
    )


#: The byte-equality guard the test above routes PRs to. Routing to a guard
#: that no longer exists is silent: the job runs, passes, and the two copies
#: of every vendored file are free to diverge (FND-6175).
BOOTSTRAP_TEST = REPO_ROOT / "packages" / "conformance" / "tests" / "test_bootstrap.py"
TEMPLATE_GUARD = "test_managed_action_template_matches_canonical_source"


def test_the_template_guard_exists_and_covers_every_managed_file() -> None:
    """The guard must be parametrised over MANAGED_ACTION_FILES itself.

    A hand-written list would stop covering an entry added to render.py, and
    a renamed or deleted guard would leave the filter above routing to nothing.
    """
    tree = ast.parse(BOOTSTRAP_TEST.read_text(encoding="utf-8"))
    guards = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == TEMPLATE_GUARD
    ]
    assert len(guards) == 1, (
        f"{BOOTSTRAP_TEST.relative_to(REPO_ROOT)} no longer defines "
        f"{TEMPLATE_GUARD}, the test that holds each MANAGED_ACTION_FILES "
        "template byte-equal to its copy in this repo. Without it a fix to one "
        "copy passes CI and the fleet ships the other."
    )
    parametrised_over = {
        ast.unparse(arg)
        for decorator in guards[0].decorator_list
        if isinstance(decorator, ast.Call)
        and ast.unparse(decorator.func) == "pytest.mark.parametrize"
        for arg in decorator.args[1:]
    }
    assert parametrised_over == {"MANAGED_ACTION_FILES"}, (
        f"{TEMPLATE_GUARD} is parametrised over {sorted(parametrised_over)}, not "
        "MANAGED_ACTION_FILES, so a file added to render.py is not compared."
    )


# ---------------------------------------------------------------------------
# Guard 2: toolkit paths read by SDK and conformance-package tests
# ---------------------------------------------------------------------------

# `"contract-toolkit" / "a" / "b" ...`, across line breaks; the chain stops at
# the first non-literal segment.
_TOOLKIT_READ = re.compile(
    r'"contract-toolkit"((?:\s*/\s*"[^"]+")+)(\s*/\s*[A-Za-z_])?'
)
_SEGMENT = re.compile(r'"([^"]+)"')


def _toolkit_suite_steps() -> list[dict[str, Any]]:
    suite: dict[str, Any] = yaml.safe_load(TOOLKIT_SUITE.read_text(encoding="utf-8"))
    jobs: dict[str, dict[str, Any]] = suite["jobs"]
    return [step for job in jobs.values() for step in job.get("steps") or []]


def _tests_run_by(step: dict[str, Any]) -> list[str]:
    return [
        token
        for token in str(step.get("run", "")).split()
        if token.startswith("tests/") and token.endswith(".py")
    ]


def _toolkit_suite_tests() -> set[str]:
    """SDK test files the toolkit suite runs itself."""
    return {test for step in _toolkit_suite_steps() for test in _tests_run_by(step)}


def _test_modules_imported_by(rel: str) -> set[str]:
    """Repo files of the ``tests.*`` modules ``rel`` imports, at any depth."""
    files: set[str] = set()
    for node in ast.walk(ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names = [node.module]
        elif isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        else:
            continue
        for name in names:
            if name == "tests" or name.startswith("tests."):
                base = name.replace(".", "/")
                for candidate in (f"{base}.py", f"{base}/__init__.py"):
                    if (REPO_ROOT / candidate).is_file():
                        files.add(candidate)
    return files


def _run_by_toolkit_suite() -> set[str]:
    """Files whose reads the toolkit suite exercises: its tests and their helpers."""
    tests = _toolkit_suite_tests()
    return tests.union(*(_test_modules_imported_by(t) for t in tests))


def _discovered_toolkit_reads() -> list[tuple[str, str, bool, tuple[str, ...]]]:
    """(test file, read path, ends in a non-literal, areas) per read.

    The areas are the filters of every job that runs the read: the test tree's
    own job, plus the toolkit suite when it runs the file or a test importing it.
    """
    toolkit_run = _run_by_toolkit_suite()
    reads: list[tuple[str, str, bool, tuple[str, ...]]] = []
    for tree, tree_areas in TEST_TREES:
        for test in sorted((REPO_ROOT / tree).rglob("*.py")):
            rel = test.relative_to(REPO_ROOT).as_posix()
            areas = tree_areas + (TOOLKIT_TESTS if rel in toolkit_run else ())
            text = test.read_text(encoding="utf-8")
            for m in _TOOLKIT_READ.finditer(text):
                segments = _SEGMENT.findall(m.group(1))
                path = "/".join(["contract-toolkit", *segments])
                reads.append((rel, path, m.group(2) is not None, areas))
    return reads


def test_discovery_finds_the_known_reads() -> None:
    """Non-vacuous: the reads the audit found are all seen by discovery."""
    seen = {(test, path) for test, path, _, _ in _discovered_toolkit_reads()}
    assert {
        (
            "tests/unit/validation/test_artifact_sources.py",
            "contract-toolkit/examples/artifact-schemas/app/generated",
        ),
        (
            "packages/conformance/tests/test_generated_freshness.py",
            "contract-toolkit/examples/bundle/app.pkl",
        ),
        (
            "packages/conformance/tests/test_generated_freshness.py",
            "contract-toolkit/examples/system-app",
        ),
        # Through a helper module, not a test file (FND-6477).
        ("tests/regen_fixtures.py", "contract-toolkit/src"),
    } <= seen, sorted(seen)


def test_discovery_ignores_a_bare_toolkit_name() -> None:
    """A ``"contract-toolkit"`` that is not the head of a path is not a read."""
    assert not _TOOLKIT_READ.search('ROOTS = {"contract-toolkit", "docs"}')
    m = _TOOLKIT_READ.search('_REPO / "contract-toolkit" / "src"\n')
    assert m is not None and _SEGMENT.findall(m.group(1)) == ["src"]


def test_the_rendered_fixture_check_runs_in_the_toolkit_suite() -> None:
    """The FND-6477 case: a toolkit-source PR runs the fixture comparison.

    ``tests/regen_fixtures.py`` renders with ``contract-toolkit/src``, which
    the ``sdk`` filter does not match, so SDK Tests skip on a toolkit-only PR.
    The toolkit suite must run the test itself, and must fail rather than
    skip when pkl is missing, or the check passes there by never comparing.
    """
    assert _covering("contract-toolkit/src/App.pkl", TOOLKIT_TESTS)
    assert not _covering("contract-toolkit/src/App.pkl", SDK_TESTS)
    steps = [
        step
        for step in _toolkit_suite_steps()
        if "tests/unit/test_rendered_fixtures.py" in _tests_run_by(step)
    ]
    assert steps, (
        "contract-toolkit-reusable.yaml no longer runs "
        "tests/unit/test_rendered_fixtures.py, so a toolkit change that alters "
        "a rendered SDK fixture merges with the comparison never run."
    )
    for step in steps:
        env: dict[str, str] = step.get("env") or {}
        assert env.get("SDK_TESTS_REQUIRE_PKL"), (
            f"step {step.get('name')!r} runs the fixture check without "
            "SDK_TESTS_REQUIRE_PKL, so it skips instead of failing without pkl"
        )


def test_toolkit_paths_read_by_tests_run_those_tests() -> None:
    problems: list[str] = []
    for test, path, partial, areas in _discovered_toolkit_reads():
        if partial:
            resolved = RESOLVED_READS.get(test, ())
            if not resolved or not all(r.startswith(path + "/") for r in resolved):
                problems.append(
                    f"{test} reads under {path}/ through a non-literal; list the "
                    "concrete path(s) in RESOLVED_READS"
                )
                continue
            targets = list(resolved)
        else:
            targets = [path]
        for target in targets:
            if not (REPO_ROOT / target).exists():
                problems.append(f"{test} reads {target}, which does not exist")
                continue
            uncovered = _uncovered(target, areas)
            if uncovered:
                problems.append(
                    f"{test} reads {target}, but {uncovered[:3]} match none of "
                    f"the {list(areas)} filters in sdk-gate.yaml. Add the path "
                    "to a filter of the job that runs the test, or run the "
                    "test from contract-toolkit-reusable.yaml if only the "
                    "`toolkit` filter matches it"
                )
    assert not problems, "\n".join(problems)


def test_resolved_reads_are_still_read() -> None:
    """A RESOLVED_READS entry whose test no longer reads there is stale."""
    partial = {
        test for test, _, is_partial, _ in _discovered_toolkit_reads() if is_partial
    }
    assert set(RESOLVED_READS) <= partial, sorted(set(RESOLVED_READS) - partial)


# ---------------------------------------------------------------------------
# Guard 3: SDK modules imported by generated toolkit examples
# ---------------------------------------------------------------------------


def _sdk_modules_imported_by(py: Path) -> set[str]:
    """``application_sdk`` modules ``py`` imports, at any depth (function bodies too)."""
    modules: set[str] = set()
    for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names = [node.module]
        elif isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        else:
            continue
        modules.update(
            n
            for n in names
            if n == "application_sdk" or n.startswith("application_sdk.")
        )
    return modules


def _example_sdk_modules() -> set[str]:
    modules: set[str] = set()
    for py in EXAMPLES.rglob("*.py"):
        modules |= _sdk_modules_imported_by(py)
    return modules


def _module_file(module: str) -> str:
    base = module.replace(".", "/")
    for candidate in (f"{base}.py", f"{base}/__init__.py"):
        if (REPO_ROOT / candidate).is_file():
            return candidate
    raise AssertionError(f"{module} imported by a toolkit example does not exist")


def test_sdk_modules_imported_by_toolkit_examples_run_the_toolkit_suite() -> None:
    modules = _example_sdk_modules()
    assert "application_sdk.testing.e2e" in modules, sorted(modules)
    missing = sorted(
        f"{m} ({_module_file(m)})"
        for m in modules
        if not _covering(_module_file(m), TOOLKIT_TESTS)
    )
    assert not missing, (
        f"generated toolkit examples import {missing}, but no `toolkit` filter in "
        "sdk-gate.yaml matches the module, so a change there skips "
        "contract-toolkit/scripts/test-sdk-import.py on the PR. Add the path."
    )


# ---------------------------------------------------------------------------
# Guard 4: SDK modules test-sdk-import.py compares SdkNames.pkl with
# ---------------------------------------------------------------------------


def test_sdk_modules_imported_by_the_sdk_import_test_run_the_toolkit_suite() -> None:
    """``check_sdk_names`` reads SDK constants the examples never import.

    The artifact vocabulary in ``application_sdk.validation.artifacts`` is one:
    without a ``toolkit`` filter entry, a PR adding a type there merges with the
    comparison against ``src/SdkNames.pkl`` never run.
    """
    modules = _sdk_modules_imported_by(SDK_IMPORT_TEST)
    assert "application_sdk.validation.artifacts" in modules, sorted(modules)
    missing = sorted(
        f"{m} ({_module_file(m)})"
        for m in modules
        if not _covering(_module_file(m), TOOLKIT_TESTS)
    )
    assert not missing, (
        f"contract-toolkit/scripts/test-sdk-import.py imports {missing}, but no "
        "`toolkit` filter in sdk-gate.yaml matches the module, so a change there "
        "skips the SdkNames.pkl comparison on the PR. Add the path."
    )


# ---------------------------------------------------------------------------
# Guard 5: the locked pyatlan test-sdk-import.py compares Connectors.pkl with
# ---------------------------------------------------------------------------


def _third_party_roots_imported_by(py: Path) -> set[str]:
    """Top-level package names ``py`` imports, at any depth."""
    roots: set[str] = set()
    for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".")[0])
        elif isinstance(node, ast.Import):
            roots.update(a.name.split(".")[0] for a in node.names)
    return roots


def test_locked_pyatlan_runs_the_toolkit_suite() -> None:
    """``check_connectors`` diffs ``src/Connectors.pkl`` against pyatlan.

    The installed pyatlan is the one ``uv.lock`` pins: without a ``toolkit``
    filter entry for it, a pyatlan bump that adds a connector type merges with
    the comparison never run, and the drift surfaces on a later toolkit PR.
    """
    assert "pyatlan" in _third_party_roots_imported_by(SDK_IMPORT_TEST)
    assert _covering("uv.lock", TOOLKIT_TESTS), (
        "contract-toolkit/scripts/test-sdk-import.py compares Connectors.pkl with "
        "the locked pyatlan, but no `toolkit` filter in sdk-gate.yaml matches "
        "uv.lock, so a pyatlan bump skips the comparison on the PR. Add it."
    )


# ---------------------------------------------------------------------------
# Guard 6: unit tests that read repo Markdown run when only that Markdown changes
# ---------------------------------------------------------------------------
#
# A PR that edits only Markdown sets `sdk` false (the Markdown refine in
# sdk-gate.yaml), so the SDK unit tier skips. The tests that read Markdown,
# such as the gate-policy doc sync check, then never run on the PR that breaks
# them. The `doc_inputs` filter runs them in the markdown-input-tests job
# instead (FND-6155).

DOC_INPUT_TESTS = ("doc_inputs",)
MARKDOWN_JOB = "markdown-input-tests"
POLICY_DOCS = REPO_ROOT / "application_sdk" / "preflight" / "_policy_docs.py"
POLICY_DOCS_TEST = "tests/unit/preflight/test_policy_docs.py"

#: The repo paths each Markdown-reading unit test reads, as files or as trees
#: it globs. Discovery below finds the tests, and each test must have an entry
#: here. An entry's last segment must still be a string literal in that test,
#: so a read that moves cannot leave a stale entry behind.
#: test_policy_docs.py also reads every `_policy_docs.DOCUMENTS` key, which a
#: separate test parses from the source.
MARKDOWN_READS: dict[str, tuple[str, ...]] = {
    POLICY_DOCS_TEST: (
        "docs",
        ".claude/skills",
        ".github/connector-reviewer",
        "packages/conformance/conformance/docs",
        "packages/conformance/conformance/docs/rules/by-id/F008.md",
        "packages/conformance/conformance/docs/rules/by-id/E021.md",
        ".claude/skills/typed-failures/SKILL.md",
        ".claude/skills/typed-failures/references/typed-error-prescription.md",
    ),
    "tests/unit/test_env_var_docs_coverage.py": (
        "docs/configuration.md",
        ".env.example",
    ),
    "tests/unit/test_local_dev_recipe_docs.py": (
        "docs",
        "tools/migrate_v3",
        "README.md",
    ),
    "tests/unit/test_agent_skill_paths.py": (".claude/skills", ".agents/skills"),
    "tests/unit/app/test_run_override_typing.py": ("docs/guides/getting-started.md",),
    "tests/unit/tools/test_capability_manifest_extractor.py": (
        "docs/agents/sdk-capabilities.md",
        ".claude/skills/capability-manifest/references",
    ),
    "tests/unit/tools/test_capability_manifest_imports.py": (
        "docs/agents/sdk-capabilities.md",
    ),
    "tests/unit/test_scaffold_app_skill.py": (".claude/skills/scaffold-app/SKILL.md",),
    "tests/unit/contracts/test_contract_frozenness.py": (
        "docs/agents/coding-standards.md",
    ),
    "tests/unit/test_coding_standards_docs.py": ("docs/agents/coding-standards.md",),
}

# A path-like string literal ending in `.md`, or a glob for one (`*.md`,
# `**/*.md`, `docs/**/*.md`): any segment may hold `*` wildcards.
_MD_LITERAL = re.compile(r"\A(?:[\w.*-]+/)*[\w.*-]*\.md\Z")
# Where a test anchors a path at the repo root.
_REPO_ANCHOR = re.compile(
    r"parents\[\d\]|from tests\.unit\._pyright import [^\n]*\bREPO\b"
)


def _non_docstring_strings(tree: ast.AST) -> list[str]:
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        )
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def _discovered_markdown_tests() -> list[str]:
    """Unit test files that anchor a path at the repo root and name a ``.md``.

    A ``.md`` in a docstring or comment is a reference, not a read, so only
    code string literals count.
    """
    found: list[str] = []
    for test in sorted((REPO_ROOT / "tests" / "unit").rglob("*.py")):
        text = test.read_text(encoding="utf-8")
        if not _REPO_ANCHOR.search(text):
            continue
        if any(_MD_LITERAL.match(s) for s in _non_docstring_strings(ast.parse(text))):
            found.append(test.relative_to(REPO_ROOT).as_posix())
    return found


def _markdown_job() -> dict[str, Any]:
    gate: dict[str, Any] = yaml.safe_load(GATE.read_text(encoding="utf-8"))
    job: dict[str, Any] = gate["jobs"][MARKDOWN_JOB]
    return job


def _markdown_job_tests() -> list[str]:
    steps: list[dict[str, Any]] = _markdown_job()["steps"]
    runs = " ".join(str(step.get("run", "")) for step in steps)
    return [token for token in runs.split() if token.startswith("tests/")]


def _policy_documents() -> list[str]:
    tree = ast.parse(POLICY_DOCS.read_text(encoding="utf-8"))
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "DOCUMENTS"
            and node.value is not None
        ):
            return list(ast.literal_eval(node.value))
    raise AssertionError(f"DOCUMENTS not found in {POLICY_DOCS}")


def _doc_inputs_uncovered(rel: str) -> list[str]:
    """Files under ``rel`` a test would read that match no ``doc_inputs`` glob.

    A tree read globs Markdown (and the extractor dir its ``.py``), so only
    those files under a directory are checked; a named file is always checked.
    A tree may hold none: ``.agents/skills`` holds only links into
    ``.claude/skills``, which the skill-path test does not descend.
    """
    path = REPO_ROOT / rel
    assert path.exists(), f"{rel} does not exist"
    if path.is_file():
        files = [rel]
    else:
        files = [
            f
            for f in _files_under(rel)
            if f.endswith(".md") or rel.endswith("/references")
        ]
    return [f for f in files if not _covering(f, DOC_INPUT_TESTS)]


def test_markdown_discovery_finds_the_known_readers() -> None:
    """Non-vacuous: the readers the audit found are all seen by discovery."""
    found = set(_discovered_markdown_tests())
    assert set(MARKDOWN_READS) <= found, sorted(set(MARKDOWN_READS) - found)


def test_markdown_discovery_ignores_a_docstring_reference() -> None:
    tree = ast.parse('"""See ``docs/standards/symbols.md``."""\nx = "a.py"\n')
    assert not any(_MD_LITERAL.match(s) for s in _non_docstring_strings(tree))
    tree = ast.parse(
        'x = "docs/concepts/apps.md"\ny = "*.md"\nz = "**/*.md"\nw = "docs/**/*.md"\n'
    )
    assert all(_MD_LITERAL.match(s) for s in _non_docstring_strings(tree))


def test_every_markdown_reader_has_its_reads_listed() -> None:
    found = _discovered_markdown_tests()
    unlisted = sorted(set(found) - set(MARKDOWN_READS))
    assert not unlisted, (
        f"{unlisted} read repo Markdown but have no MARKDOWN_READS entry here. "
        "List the paths each reads, and add the test to the "
        f"{MARKDOWN_JOB} job in sdk-gate.yaml."
    )
    stale = sorted(set(MARKDOWN_READS) - set(found))
    assert not stale, f"{stale} no longer read repo Markdown; drop their entries"


def test_every_markdown_reader_runs_in_the_markdown_job() -> None:
    listed = _markdown_job_tests()
    missing = sorted(set(MARKDOWN_READS) - set(listed))
    assert not missing, (
        f"{missing} read repo Markdown but are not in the {MARKDOWN_JOB} job's "
        "pytest list in sdk-gate.yaml, so a PR that edits only that Markdown "
        "never runs them. Add each file there."
    )
    extra = sorted(set(listed) - set(MARKDOWN_READS))
    assert not extra, f"{extra} are in the {MARKDOWN_JOB} job but read no Markdown"


def test_markdown_reads_are_still_read() -> None:
    """Each entry's last segment is a literal in its test, so it cannot go stale."""
    problems = [
        f"{test}: {read}"
        for test, reads in MARKDOWN_READS.items()
        for read in reads
        if read.rsplit("/", 1)[-1] not in (REPO_ROOT / test).read_text(encoding="utf-8")
    ]
    assert not problems, problems


def test_markdown_reads_run_the_markdown_job() -> None:
    problems: list[str] = []
    for test, reads in MARKDOWN_READS.items():
        for read in reads:
            uncovered = _doc_inputs_uncovered(read)
            if uncovered:
                problems.append(
                    f"{test} reads {read}, but {uncovered[:3]} match no "
                    "`doc_inputs` filter in sdk-gate.yaml"
                )
    assert not problems, "\n".join(problems)


def test_every_policy_document_runs_the_sync_check() -> None:
    documents = _policy_documents()
    assert "docs/concepts/apps.md" in documents, documents
    uncovered = [d for d in documents if _doc_inputs_uncovered(d)]
    assert not uncovered, (
        f"{uncovered} are in _policy_docs.DOCUMENTS, but match no `doc_inputs` "
        "filter in sdk-gate.yaml, so a PR that hand-edits one skips "
        f"{POLICY_DOCS_TEST}. Add each path there."
    )


def test_an_apps_md_only_diff_runs_the_gate_policy_sync_check() -> None:
    """The FND-6155 case end to end, from a diff of one file to the check.

    ``docs/concepts/apps.md`` matches ``doc_inputs``. The `changes` job exports
    that output. The markdown job's `if:` reads it and the job runs
    test_policy_docs.py. The gate job counts the job's result.
    """
    assert _covering("docs/concepts/apps.md", DOC_INPUT_TESTS)
    gate: dict[str, Any] = yaml.safe_load(GATE.read_text(encoding="utf-8"))
    outputs: dict[str, str] = gate["jobs"]["changes"]["outputs"]
    assert outputs["doc_inputs"] == "${{ steps.filter.outputs.doc_inputs }}"
    job = _markdown_job()
    assert "needs.changes.outputs.doc_inputs == 'true'" in job["if"]
    assert POLICY_DOCS_TEST in _markdown_job_tests()
    gate_job: dict[str, Any] = gate["jobs"]["gate"]
    assert MARKDOWN_JOB in gate_job["needs"]
    evaluate = next(
        s for s in gate_job["steps"] if s.get("name") == "Evaluate composed areas"
    )
    env: dict[str, str] = evaluate["env"]
    var = next(
        k for k, v in env.items() if v == f"${{{{ needs.{MARKDOWN_JOB}.result }}}}"
    )
    assert f'"${var}"' in evaluate["run"], f"the gate never checks ${var}"
