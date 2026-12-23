"""Tests for tools/migrate_v3/import_mapping.py and the package's shared name tables."""

from __future__ import annotations

import re
from pathlib import Path

import msgspec

from tools.migrate_v3 import SDK_APP_BASE_NAMES
from tools.migrate_v3.import_mapping import (
    DEPRECATED_MODULE_ROOTS,
    MODULE_MAP,
    SYMBOL_MAP,
)

_MANIFEST = (
    Path(__file__).resolve().parents[3]
    / "packages/conformance/conformance/data/deprecated_symbols.json"
)

#: Deprecated targets the rewriter still writes, each with the reason.
#: SqlQueryExtractor: the owner review of #4552 (FND-4313) kept query-log
#: connectors on it until SqlApp has an opt-in query-log capability; the
#: upgrade guide (Step 2) and MIGRATION_PROMPT.md §2b teach it until then.
#: When that capability lands, retarget the three entries and drop this.
#: TaskResult (FND-4914): v2's ActivityResult has no non-deprecated equivalent;
#: the entry is structural, so its TODO tells the app to replace it. Retarget
#: or drop the entry when TaskResult is removed in v4.0.
_KNOWN_DEPRECATED_TARGETS = frozenset(
    {
        ("application_sdk.templates", "SqlQueryExtractor"),
        ("application_sdk.common.models", "TaskResult"),
    }
)


def _deprecated_symbols() -> list[dict[str, object]]:
    return msgspec.json.decode(_MANIFEST.read_bytes())["symbols"]


def _under(module: str, roots: tuple[str, ...]) -> bool:
    return any(module == r or module.startswith(r + ".") for r in roots)


def _is_deprecated(module: str, symbol: str) -> bool:
    """True if ``from <module> import <symbol>`` reaches a deprecated name.

    The manifest records the defining module; a target may import it through
    a parent package's re-export (``application_sdk.templates`` re-exports
    ``application_sdk.templates.sql_metadata_extractor.SqlMetadataExtractor``).
    Methods and properties are not importable, so they never match.
    """
    for entry in _deprecated_symbols():
        if entry["symbol"] != symbol or entry["kind"] in ("method", "property"):
            continue
        defining = str(entry["module"])
        if defining == module or defining.startswith(module + "."):
            return True
    return False


def test_no_symbol_target_is_deprecated() -> None:
    """The rewriter must not move an app onto a name the SDK tells it to leave
    (conformance B001)."""
    deprecated = {
        (t.new_module, t.new_symbol)
        for t in SYMBOL_MAP.values()
        if t.new_symbol is not None and _is_deprecated(t.new_module, t.new_symbol)
    }
    assert deprecated == _KNOWN_DEPRECATED_TARGETS


def test_the_deprecation_lookup_sees_re_exported_templates() -> None:
    """Guards the guard: through the ``templates`` re-export, the deprecated
    template the six SQL metadata entries used to target is found."""
    assert _is_deprecated("application_sdk.templates", "SqlMetadataExtractor")
    assert not _is_deprecated("application_sdk.templates", "SqlApp")


def test_no_note_recommends_a_deprecated_template() -> None:
    """A TODO note naming a deprecated template sends the reader back to it."""
    templates = {
        str(e["symbol"])
        for e in _deprecated_symbols()
        if str(e["module"]).startswith("application_sdk.templates.")
        and e["kind"] == "class"
    }
    allowed = {symbol for _, symbol in _KNOWN_DEPRECATED_TARGETS}
    notes = [t.note for t in SYMBOL_MAP.values()] + [
        n for _, _, n in MODULE_MAP.values()
    ]
    named = {
        name
        for note in notes
        for name in templates - allowed
        if re.search(rf"\b{name}\b", note)
    }
    assert named == set()


def _private_targets() -> set[str]:
    targets = {t.new_module for t in SYMBOL_MAP.values()} | {
        module for module, _, _ in MODULE_MAP.values()
    }
    return {m for m in targets if any(seg.startswith("_") for seg in m.split("."))}


def test_no_target_is_an_sdk_private_module() -> None:
    """The rewriter must not move an app onto an ``_``-prefixed module the SDK
    may move without a deprecation cycle (conformance P005)."""
    assert _private_targets() == set()


def test_no_symbol_target_is_a_private_name() -> None:
    names = {
        t.new_symbol
        for t in SYMBOL_MAP.values()
        if t.new_symbol is not None and t.new_symbol.startswith("_")
    }
    assert names == set()


def test_every_unstructured_symbol_target_is_importable() -> None:
    """A non-structural rewrite carries no TODO, so its target must import."""
    import importlib

    missing = {
        (t.new_module, t.new_symbol)
        for t in SYMBOL_MAP.values()
        if not t.structural
        and t.new_symbol is not None
        and not hasattr(importlib.import_module(t.new_module), t.new_symbol)
    }
    assert missing == set()


def test_every_mapped_module_is_under_a_deprecated_root() -> None:
    """check_migration fails on DEPRECATED_MODULE_ROOTS; a v2 module the
    rewriter maps but the checker would pass is a gap between the two."""
    sources = set(MODULE_MAP) | {module for module, _ in SYMBOL_MAP}
    uncovered = {m for m in sources if not _under(m, DEPRECATED_MODULE_ROOTS)}
    assert uncovered == set()


def test_every_b009_removed_module_is_under_a_deprecated_root() -> None:
    """Conformance B009 and check_migration read two copies of the removed-module
    list (check_migration runs without conformance installed). A module B009
    warns on that check_migration passes reports broken code as migrated
    (FND-5731), so every B009 entry must sit under a check_migration root."""
    from conformance.suite.checks.deprecation._removed_imports import (
        REMOVED_SDK_MODULES,
    )

    uncovered = {
        m for m in REMOVED_SDK_MODULES if not _under(m, DEPRECATED_MODULE_ROOTS)
    }
    assert uncovered == set()


def test_every_deprecated_root_is_a_b009_module_or_holds_one() -> None:
    """The reverse direction: a check_migration root B009 knows nothing about
    is a removal recorded in one place only."""
    from conformance.suite.checks.deprecation._removed_imports import (
        REMOVED_SDK_MODULES,
    )

    unknown = {
        root
        for root in DEPRECATED_MODULE_ROOTS
        if not any(_under(m, (root,)) for m in REMOVED_SDK_MODULES)
    }
    assert unknown == set()


def test_b009_and_module_map_name_the_same_successor() -> None:
    """Where both tables name a successor for one removed module, it is the
    same module: an app is not told two different places to move to."""
    from conformance.suite.checks.deprecation._removed_imports import (
        REMOVED_SDK_MODULES,
    )

    differ = {
        module: (MODULE_MAP[module][0], entry.replacement)
        for module, entry in REMOVED_SDK_MODULES.items()
        if module in MODULE_MAP
        and entry.replacement is not None
        and MODULE_MAP[module][0] != entry.replacement
    }
    assert differ == {}


def test_sdk_app_base_names_match_conformance_and_the_sdk() -> None:
    """One table for the tool, held equal to conformance's copy and to
    ``App`` plus ``application_sdk.templates.__all__``."""
    from conformance.suite.checks._ast_common._sdk_app import (
        SDK_APP_BASE_NAMES as CONFORMANCE_SDK_APP_BASE_NAMES,
    )

    import application_sdk.templates as templates

    assert SDK_APP_BASE_NAMES == CONFORMANCE_SDK_APP_BASE_NAMES
    assert SDK_APP_BASE_NAMES == frozenset(templates.__all__) | {"App"}
