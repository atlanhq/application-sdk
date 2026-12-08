"""P-series lineage-capability-sheet check (P074, P075, P076) -- EXPERIMENTAL.

An app that emits lineage keeps a ``lineage-capabilities.yaml`` at its repo root saying
what raw material it reads, which asset types it links, and which other systems it links
to (schema: ``lineage-capability-lab/SCHEMA.md``).  This check keeps the sheet present,
well-formed and current:

* ``P074`` LineageCapabilitySheetMissing -- the app builds lineage entities (``Process`` /
  ``ColumnProcess`` / ``BIProcess``, ``arsIdentity``) or ships a miner/lineage workflow
  manifest, and has no sheet.
* ``P075`` LineageCapabilitySheetInvalid -- the sheet fails schema v0.
* ``P076`` LineageCapabilitySheetStale -- ``source_hash`` differs from the hash recomputed
  over the files matching ``watched_paths`` (see :func:`._sheet.compute_source_hash`).

Repo-level: ``discover`` returns the sheet path whether or not it exists (as C003 does for
``.gitignore``) and ``scan_path`` reads the rest of the repo from *root*.  A missing sheet
has no line to carry an inline ``# conformance: ignore``.
"""

from __future__ import annotations

import sys
from pathlib import Path

from conformance.suite.checks._ast_common import (
    make_cli_main,
    safe_read_text,
)
from conformance.suite.schema.findings import Finding

from ._sheet import SHEET_NAME, compute_source_hash, load_sheet, validate_sheet
from ._signals import find_lineage_signals

SERIES = "P"

__all__ = ["SERIES", "discover", "main", "scan_all", "scan_path"]

_REGENERATE = (
    "Regenerate the sheet with the lineage-capability extractor for this app "
    "(never hand-edit `source_hash`)."
)
_MAX_LISTED = 3


def discover(root: Path) -> list[Path]:
    """The sheet path, whether or not it exists."""
    return [root / SHEET_NAME]


def _finding(
    rule_id: str, message: str, *, discriminator: str | None = None
) -> Finding:
    return Finding(
        rule_id=rule_id,
        file=SHEET_NAME,
        line=1,
        column=1,
        message=message,
        discriminator=discriminator,
    )


def _missing(root: Path) -> list[Finding]:
    signals = find_lineage_signals(root)
    if not signals:
        return []
    listed = "; ".join(s.render() for s in signals[:_MAX_LISTED])
    more = (
        f" (+{len(signals) - _MAX_LISTED} more)" if len(signals) > _MAX_LISTED else ""
    )
    return [
        _finding(
            "P074",
            f"This app emits lineage ({len(signals)} signal(s): {listed}{more}) but has no "
            f"`{SHEET_NAME}` at the repo root. Add the lineage capability sheet "
            "(schema lineage-capabilities/v0). " + _REGENERATE,
        )
    ]


def scan_path(path: Path, root: Path) -> list[Finding]:
    """P074 when the sheet is absent; otherwise P075 / P076 on its content."""
    if not path.is_file():
        return _missing(root)
    text = safe_read_text(path)
    if text is None:
        return [_finding("P075", f"`{SHEET_NAME}` is not readable as UTF-8 text.")]
    sheet, error = load_sheet(text)
    problems = [error] if error else validate_sheet(sheet)
    if problems:
        return [
            _finding(
                "P075",
                f"`{SHEET_NAME}` fails schema lineage-capabilities/v0: {p}.",
                discriminator=p,
            )
            for p in problems
        ]
    actual, count = compute_source_hash(root, sheet["watched_paths"])
    if count == 0:
        return [
            _finding(
                "P075",
                "`watched_paths` matches no files in this repo, so staleness cannot be "
                "detected. Point it at the lineage code.",
                discriminator="watched_paths-empty",
            )
        ]
    recorded = str(sheet.get("source_hash") or "").removeprefix("sha256:").strip()
    if recorded == actual:
        return []
    why = (
        "has no `source_hash`" if not recorded else "records a different `source_hash`"
    )
    return [
        _finding(
            "P076",
            f"`{SHEET_NAME}` is stale: it {why} than the {count} file(s) matching "
            f"`watched_paths` hash to now (sha256:{actual[:12]}...). A lineage-relevant "
            "file changed after the sheet was generated. " + _REGENERATE,
        )
    ]


def scan_all(paths: list[Path], root: Path) -> list[Finding]:
    """Scan every discovered path (only ever the sheet)."""
    return [f for p in paths for f in scan_path(p, root)]


main = make_cli_main(
    scan_all=scan_all,
    description="Lineage-capability-sheet P-series check (P074, P075, P076).",
    discover=discover,
)
"""CLI entry point for the lineage-capability check."""


if __name__ == "__main__":
    sys.exit(main())
