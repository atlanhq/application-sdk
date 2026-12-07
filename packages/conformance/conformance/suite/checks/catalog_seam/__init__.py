"""P-series catalog-seam check — AST-based.

Atlan's catalog stores are reached through JoeStar (``joestar.Catalog``), and
only through its public interface:

* ``P071`` CatalogStoreOutsideJoeStar (app) — any reference to the publish
  cache or ``gold.assets``, read or write, or a query of a connection cache's
  ``entities`` table.
* ``P072`` JoeStarInternalImport (app) — an import of ``joestar.<module>`` other
  than ``joestar.partials``.
* ``P073`` ConnectionCacheReference (app) — any string naming the connection
  cache (``connection-cache``, ``concache``), read or not: the cache is being
  retired.

A file under ``packages/joestar/`` is JoeStar itself and is not scanned; an
app's own folder named ``joestar/`` is scanned like any other.  The
shared discovery walk excludes ``tests/`` but not ``vendor/``, so a vendored copy
of an old cache checker is scanned too.

Inline suppression
------------------
Add ``# conformance: ignore[P071] <reason>`` (or ``P072`` / ``P073``) on the offending line
or the comment-only line directly above it.
"""

from __future__ import annotations

import ast
import sys
from pathlib import PurePosixPath

from conformance.suite.checks._ast_common import (
    _parse_directives,
    discover,
    make_cli_main,
    make_scan_path,
)
from conformance.suite.schema.findings import Finding

from ._lookups import check_p071, check_p072, check_p073

SERIES = "P"

__all__ = ["SERIES", "discover", "main", "scan_path", "scan_text"]


_JOESTAR_SOURCE_ROOT = ("packages", "joestar")


def _is_joestar_source(file: str) -> bool:
    """Whether *file* is JoeStar's own source: under ``packages/joestar/`` in the repo that ships it.

    Only that layout counts.  An app folder that merely happens to be named
    ``joestar/`` (a vendored copy of JoeStar internals, say) is still scanned,
    or copying internals into one would bypass P072.
    """
    parts = PurePosixPath(file.replace("\\", "/")).parts[:-1]
    return any(parts[i : i + 2] == _JOESTAR_SOURCE_ROOT for i in range(len(parts) - 1))


def scan_text(text: str, file: str) -> list[Finding]:
    """Scan a single Python source *text* for the catalog-seam findings (P071, P072, P073)."""
    if _is_joestar_source(file):
        return []
    try:
        tree = ast.parse(text, filename=file)
    except SyntaxError:
        return []
    directives = _parse_directives(text)
    return [
        *check_p071(tree, file, directives),
        *check_p072(tree, file, directives),
        *check_p073(tree, file, directives),
    ]


scan_path = make_scan_path(scan_text)


main = make_cli_main(
    scan_text,
    description="Catalog-seam P-series check (P071, P072, P073): asset lookups go through JoeStar's public interface.",
)
"""CLI entry point for the catalog-seam check."""


if __name__ == "__main__":
    sys.exit(main())
