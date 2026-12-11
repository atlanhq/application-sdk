"""Lineage capability sheet: schema v0 validation and the source hash.

The sheet is ``lineage-capabilities.yaml`` at the repo root.  Contract:
``lineage-capability-lab/SCHEMA.md``.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any

SHEET_NAME = "lineage-capabilities.yaml"
SCHEMA_ID = "lineage-capabilities/v0"
REQUIRED_KEYS = (
    "schema",
    "app",
    "commit",
    "watched_paths",
    "raw_material",
    "points_to",
)
PROVENANCE = frozenset({"script", "ai"})
_SKIP_DIRS = frozenset({".git", ".venv", "venv", "__pycache__", "node_modules"})


def load_sheet(text: str) -> tuple[Any, str | None]:
    """Parse *text* as YAML: ``(data, None)`` or ``(None, error)``."""
    try:
        import yaml  # noqa: PLC0415 - optional until the rule is enabled fleet-wide
    except ImportError:  # pragma: no cover
        return None, "PyYAML is not installed in the conformance environment"
    try:
        return yaml.safe_load(text), None
    except yaml.YAMLError as exc:
        return None, f"not valid YAML: {str(exc).splitlines()[0]}"


def _leaf_facts(sheet: dict[str, Any]) -> list[tuple[str, Any]]:
    """``(path, node)`` for each fact that must carry ``by`` and ``cite``."""
    facts: list[tuple[str, Any]] = []
    for key in (
        "raw_material",
        "within_system",
        "switches",
        "catalogued_not_in_lineage",
    ):
        items = sheet.get(key)
        for i, item in enumerate(items if isinstance(items, list) else []):
            facts.append((f"{key}[{i}]", item))
            needs = item.get("needs") if isinstance(item, dict) else None
            for j, need in enumerate(needs if isinstance(needs, list) else []):
                facts.append((f"{key}[{i}].needs[{j}]", need))
    points = sheet.get("points_to")
    if isinstance(points, dict):
        facts.extend((f"points_to.{k}", v) for k, v in points.items())
    return facts


def _top_level_problems(sheet: dict[str, Any]) -> list[str]:
    problems = [f"missing required key `{k}`" for k in REQUIRED_KEYS if k not in sheet]
    if "schema" in sheet and sheet["schema"] != SCHEMA_ID:
        problems.append(f"`schema` must be `{SCHEMA_ID}`, got {sheet['schema']!r}")
    for key in ("app", "commit"):
        if key in sheet and not (isinstance(sheet[key], str) and sheet[key].strip()):
            problems.append(f"`{key}` must be a non-empty string")
    wp = sheet.get("watched_paths")
    if "watched_paths" in sheet and not (
        isinstance(wp, list) and wp and all(isinstance(p, str) and p for p in wp)
    ):
        problems.append("`watched_paths` must be a non-empty list of glob strings")
    if "raw_material" in sheet and not isinstance(sheet["raw_material"], list):
        problems.append("`raw_material` must be a list")
    if "points_to" in sheet and not isinstance(sheet["points_to"], dict):
        problems.append("`points_to` must be a mapping")
    return problems


def _fact_problems(path: str, fact: Any) -> list[str]:
    if not isinstance(fact, dict):
        return [f"`{path}` must be a mapping"]
    problems = []
    if fact.get("by") not in PROVENANCE:
        problems.append(f"`{path}.by` must be `script` or `ai`, got {fact.get('by')!r}")
    cite = fact.get("cite")
    if not (isinstance(cite, str) and cite.strip()):
        problems.append(f"`{path}.cite` is required")
    return problems


def validate_sheet(sheet: Any) -> list[str]:
    """Schema-v0 problems in a parsed sheet; empty when valid."""
    if not isinstance(sheet, dict):
        return ["top level is not a mapping"]
    problems = _top_level_problems(sheet)
    for path, fact in _leaf_facts(sheet):
        problems.extend(_fact_problems(path, fact))
    return problems


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """``**`` spans directories, ``*`` and ``?`` stay inside one path segment."""
    pattern = pattern.strip("/")
    if pattern.endswith("/**"):
        pattern = pattern[:-3] + "/**/*"
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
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


def watched_files(root: Path, watched_paths: list[str]) -> list[str]:
    """Sorted root-relative posix paths of files matching any watched glob."""
    regexes = [_glob_regex(p) for p in watched_paths]
    matched: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for name in filenames:
            rel = (Path(dirpath) / name).relative_to(root).as_posix()
            if rel != SHEET_NAME and any(r.match(rel) for r in regexes):
                matched.append(rel)
    return sorted(matched)


def compute_source_hash(root: Path, watched_paths: list[str]) -> tuple[str, int]:
    """``(sha256 hex, file count)`` over the watched files.

    Deterministic: files sorted by root-relative posix path; for each, the digest
    takes ``path`` utf-8, ``\\0``, the file's raw bytes, ``\\0``.  The sheet itself,
    ``.git``, virtualenvs, ``__pycache__`` and ``node_modules`` are never hashed.
    """
    files = watched_files(root, watched_paths)
    digest = hashlib.sha256()
    for rel in files:
        digest.update(rel.encode("utf-8") + b"\0")
        digest.update((root / rel).read_bytes() + b"\0")
    return digest.hexdigest(), len(files)
