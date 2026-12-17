"""Print a run's lineage coverage by type, verdict and reason.

    python -m application_sdk.observability.lineage.report <lineage-coverage dir>

Reads the three files the coverage task writes. For a run in the object store,
download its ``lineage-coverage/`` folder first.
"""

from __future__ import annotations

import os
import sys
from collections import Counter
from typing import Any

import orjson

from application_sdk.observability.lineage.run import ASSETS_FILE, SUMMARY_FILE

__all__ = ["format_report", "main"]

_VERDICTS = ("VALID", "PENDING", "INVALID", "MISSING", "VALID_NONE")


def format_report(coverage_dir: str) -> str:
    """The report for the coverage files under ``coverage_dir``, as text."""
    with open(os.path.join(coverage_dir, SUMMARY_FILE), "rb") as fh:
        summary: dict[str, Any] = orjson.loads(fh.read())
    by_type: dict[str, Counter[str]] = {}
    reasons: dict[str, dict[str, Counter[str]]] = {}
    assets = os.path.join(coverage_dir, ASSETS_FILE)
    if os.path.exists(assets):
        with open(assets, "rb") as fh:
            for line in fh:
                if not line.strip():
                    continue
                row = orjson.loads(line)
                type_name = str(row.get("assetType"))
                verdict = str(row.get("verdict"))
                by_type.setdefault(type_name, Counter())[verdict] += 1
                if row.get("reasonCode"):
                    reasons.setdefault(type_name, {}).setdefault(verdict, Counter())[
                        str(row["reasonCode"])
                    ] += 1
    lines: list[str] = []
    for type_name in sorted(by_type):
        counts = by_type[type_name]
        cells = "   ".join(f"{v} {counts[v]:,}" for v in _VERDICTS if counts[v])
        lines.append(f"{type_name}   {sum(counts.values()):,} assets   {cells}")
        for verdict in _VERDICTS:
            held = reasons.get(type_name, {}).get(verdict)
            if held:
                detail = " · ".join(f"{code} {n:,}" for code, n in held.most_common())
                lines.append(f"    {verdict} by reason   {detail}")
    rate = (summary.get("totals") or {}).get("coverageRate")
    warnings = ", ".join(summary.get("warnings") or []) or "none"
    lines.append(
        f"status {summary.get('coverageStatus')} · warnings {warnings}"
        + (f" · coverage rate {rate:.1%}" if isinstance(rate, (int, float)) else "")
    )
    error = summary.get("coverageError") or summary.get("recorderError")
    if error:
        lines.append(f"error {error}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        sys.stderr.write(__doc__ or "")
        return 2
    sys.stdout.write(format_report(args[0]) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
