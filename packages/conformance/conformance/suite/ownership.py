"""Findings in source the scanned repo does not own, or that cannot use the SDK.

Three kinds of source hold Python the repo's own rules misjudge:

* **Vendored trees** — a copy of another project's source, kept in step with
  its upstream.  The fix a style or error-handling rule asks for has to be made
  upstream: made here, it is lost on the next re-vendor.  Those findings are
  *suppressed*, not dropped, so the SARIF still shows what the copy carries.
* **Independent packages** — a nested distribution with its own
  ``pyproject.toml`` that does not depend on ``atlan-application-sdk``.  A rule
  whose only fix is an SDK import cannot be satisfied there, so it does not
  apply and its findings are dropped.
* **Databricks notebooks** — a file that opens with the ``# Databricks notebook
  source`` marker is shipped to a Databricks workspace and runs on that
  cluster, outside the app and without the SDK.  The same rules do not apply.

All are recognised by what the repo declares, never by a per-repo list.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path, PurePosixPath

from conformance.suite.checks._ast_common import is_sdk_package_name, safe_read_text
from conformance.suite.schema.findings import Finding

#: Directory names that conventionally hold a copy of someone else's source.
VENDOR_DIR_NAMES: frozenset[str] = frozenset(
    {"vendor", "_vendor", "vendored", "third_party"}
)

#: File stems (upper-cased) that say where a vendored copy came from. The name
#: of the directory alone is not enough: moving app code under ``vendor/`` must
#: not switch rules off without a statement of what the code is a copy of.
_PROVENANCE_STEMS: frozenset[str] = frozenset(
    {"README", "LICENSE", "LICENCE", "NOTICE", "VENDOR", "VENDORED", "UPSTREAM"}
)

#: Rules whose fix rewrites the flagged line.  Security (E017, L010, S-series),
#: runtime breakage (L012, L013, E013, B-series, O007, O008) and architecture
#: (P071-P073) rules keep firing in a vendored tree: those are the repo's
#: problem whoever wrote the line.
VENDORED_EXEMPT_RULES: frozenset[str] = frozenset(
    {
        *(f"E{n:03d}" for n in (*range(1, 13), 14, 15, 16, 18, 19, 20)),
        *(f"L{n:03d}" for n in (*range(1, 10), 11, 14, 17, 18, 20, 22)),
        "O001",
        "P023",
    }
)

#: First line Databricks requires of a notebook kept as a ``.py`` file.
_DATABRICKS_NOTEBOOK_MARKER = "# Databricks notebook source"

#: Rules whose only fix is an import from ``application_sdk``.
SDK_ONLY_RULES: frozenset[str] = frozenset({"E012", "L002"})

_REQUIREMENT_NAME_RE = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _has_provenance(directory: Path) -> bool:
    """Whether *directory* itself holds a non-empty provenance file."""
    try:
        return any(
            entry.stem.upper() in _PROVENANCE_STEMS
            and entry.is_file()
            and entry.stat().st_size > 0
            for entry in directory.iterdir()
            if entry.suffix.lower() in {"", ".md", ".rst", ".txt"}
        )
    except OSError:
        return False


def _requirement_strings(project: dict[str, object]) -> list[str]:
    """Every requirement in ``dependencies`` and ``optional-dependencies``."""
    groups: list[object] = [project.get("dependencies")]
    optional = project.get("optional-dependencies")
    if isinstance(optional, dict):
        groups.extend(optional.values())
    return [
        requirement
        for group in groups
        if isinstance(group, list)
        for requirement in group
        if isinstance(requirement, str)
    ]


def _is_sdk_free_package(pyproject: Path) -> bool:
    """Whether *pyproject* names a distribution that does not depend on the SDK.

    An unreadable file, one with no ``[project].name``, or one with dynamic
    dependencies proves nothing, so it is not treated as SDK-free.
    """
    text = safe_read_text(pyproject)
    if text is None:
        return False
    try:
        project = tomllib.loads(text).get("project")
    except tomllib.TOMLDecodeError:
        return False
    if not isinstance(project, dict) or not isinstance(project.get("name"), str):
        return False
    dynamic = project.get("dynamic")
    if isinstance(dynamic, list) and (
        {"dependencies", "optional-dependencies"} & {str(name) for name in dynamic}
    ):
        return False
    names = (
        match.group(1)
        for requirement in _requirement_strings(project)
        if (match := _REQUIREMENT_NAME_RE.match(requirement))
    )
    return not any(is_sdk_package_name(name) for name in names)


def _nearest(
    root: Path, file: str, matches: Callable[[Path], bool]
) -> PurePosixPath | None:
    """The innermost directory above *file*, below *root*, that *matches*."""
    for parent in PurePosixPath(file).parents:
        if parent.parts and matches(root / parent):
            return parent
    return None


def _vendor_dir(root: Path, file: str) -> PurePosixPath | None:
    return _nearest(
        root,
        file,
        lambda d: d.name in VENDOR_DIR_NAMES and _has_provenance(d),
    )


def _in_sdk_free_package(root: Path, file: str) -> bool:
    package = _nearest(root, file, lambda d: (d / "pyproject.toml").is_file())
    return package is not None and _is_sdk_free_package(
        root / package / "pyproject.toml"
    )


def _is_databricks_notebook(root: Path, file: str) -> bool:
    text = safe_read_text(root / file)
    return (
        text is not None
        and text.split("\n", 1)[0].rstrip() == _DATABRICKS_NOTEBOOK_MARKER
    )


def apply_ownership(findings: list[Finding], root: Path) -> list[Finding]:
    """Suppress or drop the findings *root* cannot act on (see the module docstring)."""
    kept: list[Finding] = []
    for finding in findings:
        # Vendored first: E012 and L002 are in both sets, and a copy's findings
        # stay visible as suppressed even inside a package without the SDK.
        if not finding.suppressed and finding.rule_id in VENDORED_EXEMPT_RULES:
            vendor = _vendor_dir(root, finding.file)
            if vendor is not None:
                finding = replace(
                    finding,
                    suppressed=True,
                    suppression_justification=(
                        f"vendored source: {vendor}/ is a copy of another project "
                        "(provenance file in that directory); fix it upstream"
                    ),
                )
                kept.append(finding)
                continue
        if finding.rule_id in SDK_ONLY_RULES and (
            _in_sdk_free_package(root, finding.file)
            or _is_databricks_notebook(root, finding.file)
        ):
            continue
        kept.append(finding)
    return kept
