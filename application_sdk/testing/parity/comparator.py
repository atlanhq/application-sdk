"""Core comparison engine for parity testing.

Loads NDJSON output from two extraction runs, strips volatile fields,
joins on qualifiedName, and classifies each asset as ADDED, REMOVED,
MODIFIED, or UNCHANGED.
"""

from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

import msgspec

from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.testing.parity.models import AssetDiff, CategoryResult, FieldDiff
from application_sdk.testing.volatile_fields import RUN_VOLATILE_FIELDS

logger = get_logger(__name__)

VOLATILE_FIELDS: set[str] = set(RUN_VOLATILE_FIELDS)


def load_ndjson(directory: Path) -> list[dict[str, Any]]:
    """Load all NDJSON files from a directory, skipping statistics files."""
    assets: list[dict[str, Any]] = []
    if not directory.exists():
        return assets
    for json_file in sorted(directory.glob("*.json")):
        if "statistics" in json_file.name:
            continue
        with open(json_file, encoding="utf-8") as f:
            for line_num, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    assets.append(msgspec.json.decode(line))
                except (msgspec.DecodeError, UnicodeDecodeError):
                    logger.warning(
                        "Skipping malformed JSON at %s:%d",
                        json_file.name,
                        line_num,
                        exc_info=True,
                    )
    return assets


def strip_volatile(obj: Any, fields: Collection[str] | None = None) -> Any:
    """Recursively remove volatile fields from dicts and lists.

    Args:
        obj: Any JSON-shaped value. Dicts and lists are descended into; scalars
            are returned unchanged.
        fields: Field names to strip at every depth. Defaults to
            :data:`VOLATILE_FIELDS`.
    """
    if fields is None:
        fields = VOLATILE_FIELDS
    if isinstance(obj, dict):
        return {k: strip_volatile(v, fields) for k, v in obj.items() if k not in fields}
    if isinstance(obj, list):
        return [strip_volatile(item, fields) for item in obj]
    return obj


def _json_type(value: object) -> str:
    """The JSON type *value* would serialise as, for :func:`_strictly_equal`.

    ``bool`` is checked before ``int`` because ``bool`` subclasses ``int``. A
    list and a tuple are both a JSON array. Anything that is not a JSON value
    is tagged by its Python type, so it only ever equals its own kind.
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (list, tuple)):
        return "array"
    if isinstance(value, Mapping):
        return "object"
    return f"{type(value).__module__}.{type(value).__qualname__}"


def _strictly_equal(left: object, right: object) -> bool:
    """``==`` that also requires the same JSON type, at every depth.

    The test kit's one definition of "equal" for connector output: the golden
    diff (:mod:`application_sdk.testing.golden`) and the harness
    :class:`~application_sdk.testing.harness.expectations.Exactly` matcher both
    use it. Python's ``==`` says ``True == 1``, ``False == 0`` and ``1.0 == 1``,
    and recurses into lists and dicts with the same rule; in the Atlas wire
    format each of those pairs is two different payloads. Here ``bool`` is not
    an ``int`` and ``float`` is not an ``int``, inside lists and mappings as
    well as at the top. Mappings are equal only with the same keys, so an
    explicit null never equals a missing key.
    """
    left_type = _json_type(left)
    if left_type != _json_type(right):
        return False
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        return left.keys() == right.keys() and all(
            _strictly_equal(left[name], right[name]) for name in left
        )
    if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        return len(left) == len(right) and all(
            _strictly_equal(a, b) for a, b in zip(left, right, strict=True)
        )
    return bool(left == right)


def get_qualified_name(asset: dict[str, Any]) -> str:
    """Extract qualifiedName from an asset."""
    return asset.get("attributes", {}).get("qualifiedName", "")


def diff_dicts(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    prefix: str = "",
) -> list[FieldDiff]:
    """Deep diff two dicts, returning a list of field differences."""
    diffs: list[FieldDiff] = []
    all_keys = set(baseline.keys()) | set(candidate.keys())

    for key in sorted(all_keys):
        path = f"{prefix}.{key}" if prefix else key
        b_val = baseline.get(key)
        c_val = candidate.get(key)

        if b_val == c_val:
            continue

        if isinstance(b_val, dict) and isinstance(c_val, dict):
            diffs.extend(diff_dicts(b_val, c_val, path))
        else:
            diffs.append(
                FieldDiff(
                    field_path=path,
                    baseline_value=b_val,
                    candidate_value=c_val,
                )
            )

    return diffs


def compare_category(
    category: str,
    baseline_dir: Path,
    candidate_dir: Path,
) -> CategoryResult:
    """Compare a single category (e.g., 'table', 'column') between two runs."""
    baseline_assets = load_ndjson(baseline_dir)
    candidate_assets = load_ndjson(candidate_dir)

    baseline_map: dict[str, dict[str, Any]] = {}
    for asset in baseline_assets:
        qn = get_qualified_name(asset)
        if qn:
            baseline_map[qn] = strip_volatile(asset)

    candidate_map: dict[str, dict[str, Any]] = {}
    for asset in candidate_assets:
        qn = get_qualified_name(asset)
        if qn:
            candidate_map[qn] = strip_volatile(asset)

    result = CategoryResult(
        category=category,
        baseline_count=len(baseline_map),
        candidate_count=len(candidate_map),
    )

    # REMOVED: in baseline but not in candidate
    for qn in sorted(set(baseline_map) - set(candidate_map)):
        asset = baseline_map[qn]
        result.removed.append(
            AssetDiff(
                qualified_name=qn,
                type_name=asset.get("typeName", "?"),
                diff_type="REMOVED",
            )
        )

    # ADDED: in candidate but not in baseline
    for qn in sorted(set(candidate_map) - set(baseline_map)):
        asset = candidate_map[qn]
        result.added.append(
            AssetDiff(
                qualified_name=qn,
                type_name=asset.get("typeName", "?"),
                diff_type="ADDED",
            )
        )

    # MODIFIED: in both, check for field diffs
    for qn in sorted(set(baseline_map) & set(candidate_map)):
        field_diffs = diff_dicts(baseline_map[qn], candidate_map[qn])
        if field_diffs:
            result.modified.append(
                AssetDiff(
                    qualified_name=qn,
                    type_name=baseline_map[qn].get("typeName", "?"),
                    diff_type="MODIFIED",
                    field_diffs=field_diffs,
                )
            )

    return result


def discover_categories(baseline_dir: Path, candidate_dir: Path) -> list[str]:
    """Find all category subdirectories across both dirs."""
    categories: set[str] = set()
    for d in [baseline_dir, candidate_dir]:
        if d.exists():
            for subdir in d.iterdir():
                if subdir.is_dir() and not subdir.name.startswith("."):
                    categories.add(subdir.name)
    return sorted(categories)


def run_comparison(
    baseline_dir: Path,
    candidate_dir: Path,
) -> list[CategoryResult]:
    """Run full parity comparison across all categories."""
    categories = discover_categories(baseline_dir, candidate_dir)
    return [
        compare_category(cat, baseline_dir / cat, candidate_dir / cat)
        for cat in categories
    ]
