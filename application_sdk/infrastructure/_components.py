"""Read Dapr Component documents from a components directory.

The one loader behind every SDK reader of component YAML: the object-store
resolver (``storage/binding.py``), the startup diagnostics
(``infrastructure/_bootstrap.py``) and the event-ingress URL lookup
(``execution/_temporal/interceptors/events.py``). It accepts what Dapr's
standalone loader accepts, so the SDK sees the components the sidecar sees:

* both ``*.yaml`` and ``*.yml`` files;
* several ``---``-separated documents in one file;
* a file that does not parse is skipped with a warning, rather than hiding
  every component in the files after it.

Kept free of package-level imports beyond the logger so ``storage`` can import
it lazily without pulling in the rest of ``infrastructure``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

from application_sdk.common.logger import lazy_logger

# Lazy logger: ``storage`` imports this module, and ``storage`` sits on the
# observability -> storage import path.
_log = lazy_logger(__name__)

_COMPONENT_SUFFIXES = (".yaml", ".yml")


def _component_files(directory: Path) -> list[Path]:
    """Every ``*.yaml`` and ``*.yml`` file directly in *directory*, sorted by name."""
    if not directory.is_dir():
        return []
    return sorted(
        (
            path
            for path in directory.iterdir()
            if path.suffix in _COMPONENT_SUFFIXES and path.is_file()
        ),
        key=lambda path: path.name,
    )


def _load_documents(path: Path) -> list[Any] | None:
    """Every YAML document in *path*, or ``None`` when the file does not parse."""
    import yaml  # noqa: PLC0415 — cold path: yaml only when reading component files

    try:
        with path.open(encoding="utf-8") as fh:
            # Materialise inside the guard: safe_load_all is lazy, and a parse
            # error in a later document must skip the whole file.
            return list(yaml.safe_load_all(fh))
    # conformance: ignore[E004] a component file that fails to parse must not hide the components in its siblings; Dapr skips it too, so warn and move on
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        # Log where the error is, not the message: a YAML error's message
        # quotes the offending line, which may hold a credential value.
        mark = getattr(exc, "problem_mark", None)
        _log().warning(
            "Skipping Dapr component file %s: %s at line %s; the components "
            "in it are not visible to the SDK",
            path,
            type(exc).__name__,
            mark.line + 1 if mark is not None else "unknown",
        )
        return None


def _shape_error(doc: dict[str, Any]) -> str | None:
    """Why a named Component document cannot be used, or ``None`` when it can.

    Every consumer reads ``spec``, ``spec.metadata`` and ``auth`` with
    ``.get``, so each one present must be the shape Dapr's schema gives it.
    Absent (or null) ``spec.metadata`` and ``auth`` are fine; a ``spec`` that
    is present must be a mapping.
    """
    if "spec" in doc and not isinstance(doc["spec"], dict):
        return "spec is not a mapping"
    items = (doc.get("spec") or {}).get("metadata")
    if items is not None and not (
        isinstance(items, list) and all(isinstance(item, dict) for item in items)
    ):
        return "spec.metadata is not a list of mappings"
    auth = doc.get("auth")
    if auth is not None and not isinstance(auth, dict):
        return "auth is not a mapping"
    return None


def iter_components(components_dir: Path | str) -> Iterator[dict[str, Any]]:
    """Yield every usable Dapr ``Component`` document in *components_dir*.

    Files are read in name order and documents in file order. A document is
    considered only when it is a mapping with ``kind: Component`` and a
    mapping ``metadata`` holding a non-empty string ``name``; anything else (a
    ``Configuration``, an empty document, a half-rendered template) is
    skipped silently, as it names no component. A named component whose
    ``spec``, ``spec.metadata`` or ``auth`` has the wrong shape is skipped
    with a warning, so a consumer never meets a value it cannot ``.get``
    from. A file that does not parse is skipped with a warning. A missing
    directory yields nothing.
    """
    for path in _component_files(Path(components_dir)):
        documents = _load_documents(path)
        if documents is None:
            continue
        for doc in documents:
            if not isinstance(doc, dict) or doc.get("kind") != "Component":
                continue
            metadata = doc.get("metadata")
            if not isinstance(metadata, dict):
                continue
            name = metadata.get("name")
            if not (isinstance(name, str) and name):
                continue
            problem = _shape_error(doc)
            if problem is not None:
                _log().warning(
                    "Skipping Dapr component %s in %s: %s; the SDK treats it as absent",
                    name,
                    path,
                    problem,
                )
                continue
            yield doc


def find_component(name: str, components_dir: Path | str) -> dict[str, Any] | None:
    """Return the first Dapr ``Component`` document named *name*, or ``None``."""
    for doc in iter_components(components_dir):
        if doc["metadata"]["name"] == name:
            return doc
    return None
