"""v2 → v3 migration tooling for application-sdk connectors.

Holds the class-name tables every module of the tool reads, so there is one
copy of each. Stdlib only: ``check_migration`` imports this package and must
run without the SDK installed.
"""

from __future__ import annotations

import os
from pathlib import Path

#: The SDK's ``App``-family bases: ``App`` plus ``application_sdk.templates.__all__``.
#: A class extending one of these is a v3 app. Equal to conformance's
#: ``SDK_APP_BASE_NAMES`` (``conformance/suite/checks/_ast_common/_sdk_app.py``);
#: ``tests/unit/tools/test_import_mapping.py`` fails if the two drift apart.
SDK_APP_BASE_NAMES: frozenset[str] = frozenset(
    {
        "App",
        "SqlApp",
        "BaseMetadataExtractor",
        "IncrementalSqlMetadataExtractor",
        "SqlMetadataExtractor",
        "SqlQueryExtractor",
    }
)

#: The v2 SDK's application bases (``application_sdk.application`` and
#: ``application_sdk.application.metadata_extraction.sql``). A class extending
#: one of these is a v2 app, and the file that defines or instantiates it holds
#: the app's entry point.
V2_APP_BASE_NAMES: frozenset[str] = frozenset(
    {"BaseApplication", "BaseSQLMetadataExtractionApplication"}
)

#: Handler base classes, v2 and v3. A class extending one of these is a handler.
HANDLER_BASE_NAMES: frozenset[str] = frozenset(
    {"BaseHandler", "Handler", "DefaultHandler", "BaseSQLHandler", "HandlerInterface"}
)


#: Directory names no migration tool descends into. Any other dot-directory
#: (``.venv`` under another name, ``.mypy_cache``, ...) is skipped too.
SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {"__pycache__", ".venv", "venv", ".git", "node_modules", ".tox", "site-packages"}
)


def _should_skip_dir(name: str) -> bool:
    return name in SKIP_DIR_NAMES or name.startswith(".")


def iter_py_files(root: Path) -> list[Path]:
    """Return the app's own ``.py`` files under *root*, sorted.

    A synced virtualenv, VCS metadata and caches are pruned, so third-party
    code is never scanned or rewritten. Only the directories between *root*
    and a file are tested; *root*'s own ancestors are not, so an app checked
    out under a dot-directory (such as ``.claude/worktrees/``) is still
    collected. A *root* that is a file is returned as the only entry.
    """
    if not root.is_dir():
        return [root]
    results: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not _should_skip_dir(d)]
        base = Path(dirpath)
        results.extend(base / f for f in filenames if f.endswith(".py"))
    return sorted(results)
