"""P-series catalog-seam check — AST-based.

Atlan's catalog stores are reached through JoeStar (``joestar.Catalog``), and
only through its public interface:

* ``P071`` CatalogStoreOutsideJoeStar (app) — in a connector app, any reference
  to the publish cache or ``gold.assets``, read or write; in any app, a query of
  a connection cache's ``entities`` table.  A connector is a repo whose
  ``atlan.yaml`` declares ``type: connector``; the runner reads it per repo, and
  the standalone CLI (no ``atlan.yaml`` context) leaves the connector arms off.
* ``P072`` JoeStarInternalImport (app) — an import of ``joestar.<module>`` other
  than ``joestar.partials``.
* ``P073`` ConnectionCacheReference (app) — any string naming the connection
  cache (``connection-cache``, ``concache``), read or not: the cache is being
  retired.

A file under the repo root's ``packages/joestar/`` is JoeStar itself and is not scanned; an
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
from functools import lru_cache
from pathlib import Path, PurePosixPath

from conformance.suite.checks._ast_common import (
    _parse_directives,
    discover,
    make_cli_main,
    make_scan_path,
)
from conformance.suite.checks.e2e_system_app_base import _declared_type
from conformance.suite.schema.findings import Finding

from ._lookups import check_p071, check_p072, check_p073

SERIES = "P"

__all__ = ["SERIES", "discover", "main", "scan_path", "scan_text"]


_JOESTAR_SOURCE_ROOT = ("packages", "joestar")


def _is_joestar_source(file: str) -> bool:
    """Whether *file* (root-relative) is JoeStar's own source: under the repo root's ``packages/joestar/``.

    Only that layout, anchored at the root, counts.  An app folder that merely
    happens to be named ``joestar/``, or a vendored ``vendor/packages/joestar/``
    copy of JoeStar internals, is still scanned, or copying internals into one
    would bypass P072.
    """
    return PurePosixPath(file.replace("\\", "/")).parts[:2] == _JOESTAR_SOURCE_ROOT


def scan_text(text: str, file: str, *, app_type: str | None = None) -> list[Finding]:
    """Scan a single Python source *text* for the catalog-seam findings (P071, P072, P073).

    *app_type* is ``atlan.yaml``'s top-level ``type``; only ``connector`` turns on P071's
    ``gold.assets`` and publish-cache arms.  None (no ``atlan.yaml``) leaves them off.
    """
    if _is_joestar_source(file):
        return []
    try:
        tree = ast.parse(text, filename=file)
    except SyntaxError:
        return []
    directives = _parse_directives(text)
    return [
        *check_p071(
            tree,
            file,
            directives,
            connector=(app_type or "").strip().lower() == "connector",
        ),
        *check_p072(tree, file, directives),
        *check_p073(tree, file, directives),
    ]


@lru_cache(maxsize=8)
def _app_type(root: Path) -> str | None:
    """``atlan.yaml``'s ``type`` for the repo at *root*, read once per run."""
    return _declared_type(root)


scan_path = make_scan_path(
    scan_text, context=lambda _path, root: {"app_type": _app_type(root)}
)


main = make_cli_main(
    scan_text,
    description="Catalog-seam P-series check (P071, P072, P073): asset lookups go through JoeStar's public interface.",
)
"""CLI entry point for the catalog-seam check."""


if __name__ == "__main__":
    sys.exit(main())
