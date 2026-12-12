#!/usr/bin/env python3
"""Capability manifest extractor for application_sdk.

Three subcommands:
  dump       -- Load via griffe, print raw JSON to stdout
  normalize  -- Filter/sort/extract from raw JSON, print normalized JSON to stdout
  render     -- Render markdown manifest from normalized JSON + purposes YAML

Usage (from repo root):
  uv run --with griffe==2.1.0 python .claude/skills/capability-manifest/references/extractor.py dump
  uv run --with griffe==2.1.0 python .claude/skills/capability-manifest/references/extractor.py normalize /tmp/capability-manifest/raw.json
  uv run --with griffe==2.1.0 python .claude/skills/capability-manifest/references/extractor.py render /tmp/capability-manifest/normalized.json .claude/skills/capability-manifest/references/subpackage-purposes.yaml
"""

from __future__ import annotations

import ast
import importlib
import inspect
import json
import linecache
import re
import sys
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Repo root detection
# ---------------------------------------------------------------------------

REPO_ROOT = (
    Path(__file__).resolve().parents[4]
)  # .claude/skills/capability-manifest/references/extractor.py
PKG_ROOT = REPO_ROOT / "application_sdk"

#: The conformance package's record of every deprecated SDK name: the same table
#: B001 reads to nudge apps off them. The manifest reads it rather than
#: re-deriving deprecation from decorators, so the two never disagree.
DEPRECATED_SYMBOLS_PATH = (
    REPO_ROOT
    / "packages"
    / "conformance"
    / "conformance"
    / "data"
    / "deprecated_symbols.json"
)

# The ``kind`` values in deprecated_symbols.json that name something importable
# from its module. ``method``, ``property`` and ``enum_member`` live on a class.
MODULE_LEVEL_DEPRECATION_KINDS = frozenset({"class", "function", "constant"})

# Subpackages are not hand-listed: every public module that declares ``__all__`` is
# discovered by walking the tree (see ``discover_public_modules``). A hand-maintained
# list is exactly how the manifest came to omit ``application_sdk.execution.heartbeat``
# (FND-439) — and how it silently omitted the ``dev`` and ``validation`` subpackages,
# which no list-keeper had added.

# Names treated as decorators (returned callables)
DECORATOR_NAMES = {"task", "entrypoint", "on_event"}

# Contract namespaces to catalog (griffe module paths)
CONTRACT_NAMESPACES = [
    "application_sdk.contracts",
    "application_sdk.handler.contracts",
    "application_sdk.templates.contracts",
]

# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------


def eprint(*args: Any, **kwargs: Any) -> None:
    """Print to stderr."""
    print(*args, file=sys.stderr, **kwargs)  # noqa: T201


def extract_all_from_init(pkg_path: Path) -> list[str]:
    """Parse __all__ from a package __init__.py or a top-level .py module.

    Accepts either:
    - a directory (package): reads ``pkg_path/__init__.py``
    - a file path (top-level module): reads ``pkg_path`` directly
    Also accepts ``pkg_path`` as a name without extension — tries
    ``pkg_path/__init__.py`` first, then ``pkg_path.py`` as a fallback.
    """
    if pkg_path.is_dir():
        source_file = pkg_path / "__init__.py"
    elif pkg_path.suffix == ".py" and pkg_path.is_file():
        source_file = pkg_path
    else:
        # Try package first, then top-level module
        init = pkg_path / "__init__.py"
        module = pkg_path.parent / (pkg_path.name + ".py")
        if init.exists():
            source_file = init
        elif module.exists():
            source_file = module
        else:
            return []

    if not source_file.exists():
        return []
    # Explicit UTF-8: without it Windows reads source through cp1252 and any
    # non-Latin-1 character in the file — an em dash in a docstring is enough —
    # raises UnicodeDecodeError. Latent while only a handful of __init__ files
    # were parsed on Linux; every public module is parsed now, on every platform
    # the unit suite runs (FND-439).
    tree = ast.parse(source_file.read_text(encoding="utf-8"))
    # A leaf module's shim serves a name that merely used to be importable there;
    # a package ``__init__`` listing a deprecated name is its documented home.
    shimmed = (
        frozenset()
        if source_file.name == "__init__.py"
        else _deprecated_constant_names(tree)
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    if isinstance(node.value, (ast.List, ast.Tuple)):
                        return [
                            elt.value
                            for elt in node.value.elts
                            if isinstance(elt, ast.Constant)
                            and isinstance(elt.value, str)
                            and elt.value not in shimmed
                            and not _is_private_name(elt.value)
                        ]
    return []


def _is_private_name(name: str) -> bool:
    """``_helper`` and ``__helper`` are private; ``__version__`` and other dunders are not.

    An ``_`` name carries no compatibility promise (``docs/standards/symbols.md``),
    so listing it in ``__all__`` does not make it API. The manifest must not print
    an "Import:" line for it: conformance B008 flags an app that imports one.
    """
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _deprecated_constant_names(tree: ast.Module) -> frozenset[str]:
    """Keys of the module's ``_DEPRECATED_CONSTANTS`` table.

    A leaf module lists such a name in ``__all__`` so ``from module import *`` keeps
    serving it, with its warning, until removal. The manifest must not offer it:
    it would name the deprecated path as the place to import from.
    """
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if any(
            isinstance(t, ast.Name) and t.id == "_DEPRECATED_CONSTANTS" for t in targets
        ) and isinstance(node.value, ast.Dict):
            return frozenset(
                k.value
                for k in node.value.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            )
    return frozenset()


def load_deprecations(path: Path = DEPRECATED_SYMBOLS_PATH) -> dict[str, str]:
    """``"module:symbol"`` -> deprecation notice, from ``deprecated_symbols.json``.

    Only module-level names: a deprecated method, property or enum member does
    not make its class deprecated, and it cannot be imported from the module.
    The JSON records a method or property by its bare name (``get_all_versions``,
    not ``AppRegistry.get_all_versions``), so the record's ``kind`` decides, not
    a ``.`` in the symbol; an unknown kind is left out rather than rendered as
    an import line that may not resolve.
    """
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        f"{entry['module']}:{entry['symbol']}": entry["message"]
        for entry in data.get("symbols", [])
        if entry.get("kind") in MODULE_LEVEL_DEPRECATION_KINDS
        and "." not in entry["symbol"]
    }


def _module_of_filepath(filepath: str) -> str:
    """``application_sdk/app/registry.py`` -> ``application_sdk.app.registry``."""
    if not filepath.endswith(".py"):
        return ""
    dotted = filepath.removesuffix(".py").replace("/", ".").replace("\\", ".")
    return dotted.removesuffix(".__init__")


def deprecation_for(
    name: str, modules: list[str], filepath: str, deprecations: dict[str, str]
) -> str | None:
    """The notice when *name* is deprecated at any path it is listed under.

    *modules* are the public modules exporting it; the module that defines it
    (from *filepath*) is checked too, since a ``@deprecated`` class is recorded
    where it is defined, not where it is re-exported.
    """
    defining = _module_of_filepath(filepath)
    for module in [*modules, defining]:
        if module and (notice := deprecations.get(f"{module}:{name}")):
            return notice
    return None


def deprecated_names_by_subpackage(
    deprecations: dict[str, str],
) -> dict[str, list[tuple[str, str, str]]]:
    """Every deprecated name at a public module, as ``subpkg -> [(module, name, notice)]``.

    A deprecated alias is often kept out of its module's ``__all__`` (a
    star-import must not export it, or it is a leaf-module shim the manifest
    must not offer as the import path), so the ``__all__`` walk never sees it.
    It still imports, with a warning, so the manifest lists it as deprecated:
    someone reading code that uses the old name finds its replacement. A name
    in a private module (any ``_`` component) is not public and is skipped.
    """
    found: dict[str, list[tuple[str, str, str]]] = {}
    # Shortest module path first, so a package path wins the entry over a leaf.
    for key, notice in sorted(
        deprecations.items(), key=lambda kv: (kv[0].count("."), kv[0])
    ):
        module, _, name = key.partition(":")
        parts = module.split(".")
        if parts[0] != "application_sdk" or len(parts) < 2:
            continue
        if any(part.startswith("_") for part in parts[1:]):
            continue
        found.setdefault(parts[1], []).append((module, name, notice))
    return found


def discover_public_modules() -> list[tuple[str, str, list[str]]]:
    """Find every public module under ``application_sdk`` that declares ``__all__``.

    ``__all__`` in a submodule is an author declaring a public surface, so the manifest
    has to read it. Only indexing package ``__init__`` files is what made
    ``from application_sdk.execution.heartbeat import run_in_thread`` invisible here
    (FND-439): the offload seam moved to ``application_sdk._runtime.offload`` under
    ADR-0019 and is re-exported from ``execution/heartbeat.py``, so it is named in a
    submodule ``__all__`` and nowhere in a package ``__init__``.

    Returns:
        ``(subpackage, dotted_module_path, __all__ names)`` triples, ordered by
        subpackage, then by module depth so a package ``__init__`` always precedes its
        own submodules — which is what lets the caller treat the shortest import path
        as canonical.

    A module is public when no component of its dotted path starts with ``_``. That
    excludes the substrate (``_runtime``), ``execution._temporal``,
    ``infrastructure._dapr`` and friends by construction: they are deliberately private
    homes for symbols whose public path is a re-export somewhere else.
    """
    found: list[tuple[str, int, str, list[str]]] = []
    for path in sorted(PKG_ROOT.rglob("*.py")):
        parts = list(path.relative_to(PKG_ROOT).parts)
        mod_parts = (
            parts[:-1]
            if parts[-1] == "__init__.py"
            else parts[:-1] + [parts[-1].removesuffix(".py")]
        )
        if not mod_parts:
            continue  # application_sdk/__init__.py — the root, not a subpackage
        if any(part.startswith("_") for part in mod_parts):
            continue
        names = extract_all_from_init(path)
        if not names:
            continue
        dotted = "application_sdk." + ".".join(mod_parts)
        found.append((mod_parts[0], len(mod_parts), dotted, names))

    found.sort()
    return [(subpkg, dotted, names) for subpkg, _, dotted, names in found]


def _navigate_module(griffe_root: Any, dotted_path: str) -> Any:
    """Walk griffe's member graph to the module named by *dotted_path*, or None."""
    obj = griffe_root
    for part in dotted_path.split(".")[1:]:  # skip 'application_sdk'
        if obj is None or not hasattr(obj, "members"):
            return None
        obj = obj.members.get(part)
    return obj


def _rendered_as_contract(
    module_path: str, name: str, contracts: dict[str, list[dict[str, Any]]]
) -> bool:
    """True if *name* is already rendered, with its fields, in the Contracts section.

    Only consulted for submodules, never for a package ``__init__``. A submodule that
    re-exports a contract already rendered under an ancestor namespace — every name in
    ``templates/contracts/incremental_sql.py``, for instance — would otherwise be
    emitted a second time as a bare class signature, which is strictly less than the
    Contracts section already says. The package ``__init__`` listing is deliberately
    left duplicated: it is the top-level index an agent scans first, and thinning it
    would cost more than the repetition does.
    """
    return any(
        (module_path == ns or module_path.startswith(ns + "."))
        and any(model["name"] == name for model in models)
        for ns, models in contracts.items()
    )


# ---------------------------------------------------------------------------
# Griffe helpers
# ---------------------------------------------------------------------------


def _griffe_obj_kind(obj: Any) -> str:
    """Return a simple string kind for a griffe object."""
    return str(obj.kind).split(".")[-1].upper()


def _render_annotation(ann: Any) -> str:
    """Convert a griffe annotation expression to a plain string."""
    if ann is None:
        return ""
    return str(ann)


def _is_classvar_attribute(obj: Any) -> bool:
    """True if a griffe attribute is annotated ``ClassVar[...]`` in source.

    griffe strips the ``ClassVar`` wrapper from ``.annotation``, so a config-only
    ClassVar reads like a settable field. Recover the marker from the declaration
    line — checking the source (not a griffe label, which also matches properties
    and plain class constants) keeps this precise to genuine ClassVars.
    """
    filepath = getattr(obj, "filepath", None)
    lineno = getattr(obj, "lineno", None)
    if not filepath or not lineno:
        return False
    source_line = linecache.getline(str(filepath), lineno)
    return bool(re.search(r":\s*ClassVar\b", source_line))


def _contract_members(cls_obj: Any) -> list[tuple[str, Any]]:
    """A griffe class's members, inherited ones included, in Pydantic field order.

    A contract that shares its fields through a base class (``PreflightInput``
    and ``WarmupInput`` both extend ``_SourceRequestInput``) would otherwise list
    only the fields it declares itself. Bases come first, walking the MRO from
    the root; a subclass's redefinition replaces the base's member but keeps the
    base's position, the order Pydantic gives ``model_fields``. Bases griffe
    cannot resolve (``pydantic.BaseModel``, which it never loads) are skipped by
    ``mro()`` itself; if the MRO cannot be computed at all, only the class's own
    members are returned.
    """
    own = list(cls_obj.members.items()) if hasattr(cls_obj, "members") else []
    try:
        bases = list(reversed(cls_obj.mro()))
    except (
        Exception
    ):  # ValueError or AliasResolutionError: an MRO griffe cannot compute
        return own
    merged: dict[str, Any] = {}
    for base in bases:
        for name, member in base.members.items():
            merged[name] = member
    for name, member in own:
        merged[name] = member
    return list(merged.items())


def _render_signature(obj: Any) -> str:
    """Render a callable's signature string (≤120 chars, truncated deterministically).

    griffe's .signature() already includes the function name, e.g.:
      task(func: F | None = None, ...) -> F | Callable[[F], F]
    We use it directly; no extra name prefix.

    Truncation preserves the keyword-only marker ``*`` and any ``secrets``
    parameter so security-relevant kwargs stay visible in the manifest.
    """
    try:
        if hasattr(obj, "signature") and callable(obj.signature):
            sig = str(obj.signature())
        elif hasattr(obj, "signature"):
            sig = str(obj.signature)
        else:
            sig = ""
    except Exception:
        sig = ""

    if not sig:
        return ""

    # Strip return annotation for conciseness (everything after the closing paren + ' -> ')
    # Keep it if it fits within 120; remove it when truncating.
    if len(sig) <= 120:
        return sig

    # Truncate: strip return annotation, then keep only first arg
    paren_pos = sig.find("(")
    if paren_pos == -1:
        return sig[:120]
    fn_name = sig[:paren_pos]
    args_part = sig[paren_pos + 1 :]
    first_arg = (
        args_part.split(",")[0].strip()
        if "," in args_part
        else args_part.split(")")[0].strip()
    )
    # Keep the keyword-only marker and the secrets kwarg visible when truncating:
    # callers reading the manifest need to see that the function takes
    # keyword-only args and accepts a secret map.
    extras: list[str] = []
    if "," in args_part and ("*," in args_part or args_part.lstrip().startswith("*")):
        extras.append("*")
    if "secrets:" in args_part:
        secrets_arg = next(
            (
                a.strip()
                for a in args_part.split(",")
                if a.strip().startswith("secrets:")
            ),
            None,
        )
        if secrets_arg:
            # Strip any trailing close-paren(s) captured when secrets is the last arg.
            extras.append(secrets_arg.rstrip(")"))
    suffix = (", " + ", ".join(extras)) if extras else ""
    return fn_name + "(" + first_arg + suffix + ", ...)"


def _render_class_signature(cls_obj: Any) -> str:
    """Render a class signature from its __init__ (if available)."""
    init = cls_obj.members.get("__init__") if hasattr(cls_obj, "members") else None
    if init is None:
        return "class " + cls_obj.name
    try:
        if callable(init.signature):
            raw = str(init.signature())
        else:
            raw = str(init.signature)
        # griffe returns "__init__(self, ...)" — strip the method name prefix
        raw = raw.removeprefix("__init__")
        # raw is now "(self, ...)" — strip self
        inner = raw.lstrip("(")
        if inner.startswith("self, "):
            args = "(" + inner[len("self, ") :]
        elif inner.startswith("self)"):
            args = "()"
        else:
            args = raw  # no self found; keep as-is
        full = "class " + cls_obj.name + args
        if len(full) <= 120:
            return full
        # Truncate to first arg
        first_arg = args.lstrip("(").split(",")[0].strip()
        return "class " + cls_obj.name + "(" + first_arg + ", ...)"
    except Exception:
        return "class " + cls_obj.name


def _docstring_summary(obj: Any) -> str:
    """Extract the first sentence from a griffe object's docstring."""
    try:
        docstring = obj.docstring
    except Exception:
        return "_(no docstring)_"
    if docstring is None:
        return "_(no docstring)_"
    text = docstring.value.strip()
    if not text:
        return "_(no docstring)_"
    # First non-empty line, then trim at first period if it terminates a sentence
    first_line = text.split("\n")[0].strip()
    return first_line


def _relative_filepath(obj: Any) -> str:
    """Return the filepath relative to REPO_ROOT."""
    try:
        fp = Path(obj.filepath)
        return str(fp.relative_to(REPO_ROOT))
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Symbol classification
# ---------------------------------------------------------------------------

KIND_CLASS = "class"
KIND_DECORATOR = "decorator"
KIND_FUNCTION = "function"
KIND_CONSTANT = "constant"


def _classify_symbol(name: str, griffe_obj: Any) -> str:
    """Classify a symbol into one of the four manifest kinds."""
    if griffe_obj is None:
        return KIND_FUNCTION
    obj_kind = _griffe_obj_kind(griffe_obj)
    if obj_kind == "CLASS":
        return KIND_CLASS
    if obj_kind in ("FUNCTION", "MODULE"):
        # If it's a module, look for the same-named function inside (re-export)
        if obj_kind == "MODULE":
            inner = (
                griffe_obj.members.get(name) if hasattr(griffe_obj, "members") else None
            )
            if inner is not None:
                inner_kind = _griffe_obj_kind(inner)
                if inner_kind == "FUNCTION":
                    return KIND_DECORATOR if name in DECORATOR_NAMES else KIND_FUNCTION
                if inner_kind == "CLASS":
                    return KIND_CLASS
        return KIND_DECORATOR if name in DECORATOR_NAMES else KIND_FUNCTION
    if obj_kind == "ATTRIBUTE":
        return KIND_CONSTANT
    return KIND_FUNCTION


def _resolve_actual_obj(name: str, griffe_obj: Any) -> Any:
    """Resolve the real callable/class when griffe gives us a module-level re-export."""
    if griffe_obj is None:
        return None
    obj_kind = _griffe_obj_kind(griffe_obj)
    if obj_kind == "MODULE" and hasattr(griffe_obj, "members"):
        inner = griffe_obj.members.get(name)
        if inner is not None:
            return inner
    return griffe_obj


def _external_alias_target(griffe_obj: Any) -> str | None:
    """Return the dotted target path if *griffe_obj* is a re-export of a symbol from
    outside ``application_sdk`` (e.g. ``temporalio.exceptions.ActivityError``), else None.

    Griffe only loads the ``application_sdk`` package (see ``cmd_dump``), so an alias
    pointing at a third-party module is never resolved through griffe's static graph —
    accessing ``.docstring``/``.final_target`` on it raises ``AliasResolutionError``.
    Detecting this case lets the caller fall back to runtime introspection instead of
    emitting a blanket "no docstring".
    """
    if not getattr(griffe_obj, "is_alias", False):
        return None
    try:
        target_path = griffe_obj.target_path
    except Exception:
        return None
    if not target_path or target_path.startswith("application_sdk"):
        return None
    return target_path


def _import_external_target(target_path: str) -> Any:
    """Best-effort runtime import of a dotted path like ``temporalio.exceptions.ActivityError``.

    Tries progressively shorter module prefixes (a dotted path can't be split into
    module/attribute without knowing where the module ends and class attributes begin).
    """
    parts = target_path.split(".")
    for split in range(len(parts) - 1, 0, -1):
        module_name = ".".join(parts[:split])
        try:
            obj = importlib.import_module(module_name)
        except ImportError:
            continue
        try:
            for attr in parts[split:]:
                obj = getattr(obj, attr)
            return obj
        except AttributeError:
            continue
    return None


_MEMORY_ADDRESS_RE = re.compile(r" at 0x[0-9a-fA-F]+")


def _truncate_signature(full: str, prefix: str, sig: inspect.Signature | None) -> str:
    """Shorten an ``inspect``-derived signature to a deterministic, readable form.

    Two independent reasons to truncate: the existing 120-char convention shared with
    the griffe-based renderers, and the fact that ``inspect.signature`` embeds the
    *repr* of mutable default values — which can contain a live memory address (e.g. a
    ``DataConverter(...)`` instance default). That address changes every run, which
    would make this generated, diffed file non-deterministic.

    Takes the actual ``inspect.Signature`` (not a pre-rendered string) so the first
    parameter can be pulled out structurally — string-splitting on the first comma
    would cut a generic annotation like ``Dict[str, Any]`` in half.
    """
    if len(full) <= 120 and not _MEMORY_ADDRESS_RE.search(full):
        return full
    if sig is None or not sig.parameters:
        return prefix + "(...)"
    first_param = str(next(iter(sig.parameters.values())))
    if _MEMORY_ADDRESS_RE.search(first_param):
        return prefix + "(...)"
    return prefix + "(" + first_param + ", ...)"


def _external_alias_symbol(name: str, target_path: str) -> dict[str, Any] | None:
    """Build a manifest symbol entry for an external re-export via runtime introspection.

    Returns None if the target can't be imported (e.g. an optional dependency isn't
    installed) — the caller falls back to the normal griffe-based path in that case.
    """
    obj = _import_external_target(target_path)
    if obj is None:
        return None

    doc = inspect.getdoc(obj)
    first_line = doc.strip().split("\n")[0].strip() if doc and doc.strip() else None
    summary = (
        f"{first_line} _(re-exported from `{target_path}`)_"
        if first_line
        else f"_(re-exported from `{target_path}`, no docstring)_"
    )

    if inspect.isclass(obj):
        kind = KIND_CLASS
        try:
            # inspect.signature() on the class itself (not obj.__init__) already
            # drops `self` and correctly returns an empty signature when the class
            # has no custom __init__ — no manual prefix-stripping needed.
            sig: inspect.Signature | None = inspect.signature(obj).replace(
                return_annotation=inspect.Signature.empty
            )
        except (TypeError, ValueError):
            sig = None
        args = str(sig) if sig is not None else "()"
        signature = _truncate_signature(f"class {name}{args}", f"class {name}", sig)
    elif inspect.isroutine(obj):
        kind = KIND_FUNCTION
        try:
            sig = inspect.signature(obj)
        except (TypeError, ValueError):
            sig = None
        args = str(sig) if sig is not None else "(...)"
        signature = _truncate_signature(name + args, name, sig)
    else:
        kind = KIND_CONSTANT
        signature = name

    return {
        "name": name,
        "kind": kind,
        "signature": signature,
        "summary": summary,
        "filepath": "",
    }


def _symbol_for(name: str, griffe_obj: Any) -> dict[str, Any]:
    """Build one manifest symbol entry for an exported name.

    Tries runtime introspection first for aliases pointing outside
    ``application_sdk`` (see ``_external_alias_target``); falls back to the
    griffe-based path for everything else, including an alias whose target
    turned out to be unimportable.
    """
    external_target = _external_alias_target(griffe_obj)
    if external_target is not None:
        external_symbol = _external_alias_symbol(name, external_target)
        if external_symbol is not None:
            return external_symbol
        # Import failed (e.g. optional dependency not installed) — fall through
        # to the normal griffe-based path, which will emit "no docstring".

    resolved = _resolve_actual_obj(name, griffe_obj)
    kind = _classify_symbol(name, griffe_obj)

    if kind == KIND_CLASS:
        sig = (
            _render_class_signature(resolved)
            if resolved is not None
            else ("class " + name)
        )
    elif kind in (KIND_FUNCTION, KIND_DECORATOR):
        sig = _render_signature(resolved) if resolved is not None else (name + "(...)")
    else:
        # constant/enum
        ann = (
            _render_annotation(resolved.annotation)
            if resolved is not None and hasattr(resolved, "annotation")
            else ""
        )
        sig = name + (": " + ann if ann else "")

    summary = (
        _docstring_summary(resolved) if resolved is not None else "_(no docstring)_"
    )
    filepath = _relative_filepath(resolved) if resolved is not None else ""

    return {
        "name": name,
        "kind": kind,
        "signature": sig,
        "summary": summary,
        "filepath": filepath,
    }


# ---------------------------------------------------------------------------
# DUMP subcommand
# ---------------------------------------------------------------------------


def cmd_dump() -> None:
    """Run griffe, serialise to JSON, print to stdout."""
    eprint("Loading application_sdk via griffe...")
    import griffe  # noqa: PLC0415

    pkg = griffe.load(
        "application_sdk",
        search_paths=[str(REPO_ROOT)],
        docstring_parser="google",
    )

    output: dict[str, Any] = {
        "subpackages": {},
    }

    # Collect contracts
    eprint("Collecting contract models...")
    contracts_data: dict[str, list[dict[str, Any]]] = {}

    def collect_models_from_namespace(
        ns_path: str, griffe_root: Any
    ) -> list[dict[str, Any]]:
        """Walk a namespace in griffe and collect Pydantic model entries."""
        # Navigate to the namespace
        parts = ns_path.split(".")
        obj = griffe_root
        for part in parts[1:]:  # skip 'application_sdk'
            if obj is None or not hasattr(obj, "members"):
                return []
            obj = obj.members.get(part)
        if obj is None:
            return []

        models: list[dict[str, Any]] = []
        seen: set[str] = set()

        def _collect_from(mod_obj: Any, canonical_ns: str) -> None:
            if mod_obj is None or not hasattr(mod_obj, "members"):
                return
            for m_name, m_obj in sorted(mod_obj.members.items()):
                if m_name.startswith("_"):
                    continue
                m_kind = _griffe_obj_kind(m_obj)
                if m_kind != "CLASS":
                    continue
                if not hasattr(m_obj, "bases"):
                    continue
                # Check if it's a Pydantic model
                bases_str = " ".join(str(b) for b in m_obj.bases)
                if not any(b in bases_str for b in ("BaseModel", "Input", "Output")):
                    continue
                uid = canonical_ns + "." + m_name
                if uid in seen:
                    continue
                seen.add(uid)
                # Extract fields (class attributes with annotations)
                # Exclude Pydantic internals and class-level config
                PYDANTIC_INTERNALS = {
                    "model_config",
                    "model_fields",
                    "model_computed_fields",
                }
                fields: list[dict[str, Any]] = []
                for f_name, f_obj in _contract_members(m_obj):
                    if f_name.startswith("_"):
                        continue
                    if f_name in PYDANTIC_INTERNALS:
                        continue
                    f_kind = _griffe_obj_kind(f_obj)
                    if f_kind != "ATTRIBUTE":
                        continue
                    ann = (
                        _render_annotation(f_obj.annotation)
                        if hasattr(f_obj, "annotation")
                        else ""
                    )
                    # Skip attributes with no annotation (class-level assignments without type hints)
                    if not ann:
                        continue
                    # griffe strips ``ClassVar[...]`` from the rendered annotation, so
                    # a config-only ClassVar (e.g. ``preflight_credential_refs``) would
                    # otherwise read as a settable payload field an author could wrongly
                    # declare as a pydantic field. Re-wrap it — confirmed from the source
                    # declaration so properties and plain constants are not mislabeled.
                    if _is_classvar_attribute(f_obj):
                        ann = f"ClassVar[{ann}]"
                    default = (
                        str(f_obj.value)
                        if hasattr(f_obj, "value") and f_obj.value is not None
                        else None
                    )
                    desc = (
                        f_obj.docstring.value.strip().split("\n")[0].strip()
                        if hasattr(f_obj, "docstring") and f_obj.docstring
                        else ""
                    )
                    fields.append(
                        {
                            "name": f_name,
                            "annotation": ann,
                            "default": default,
                            "description": desc,
                        }
                    )
                models.append(
                    {
                        "name": m_name,
                        "namespace": canonical_ns,
                        "summary": _docstring_summary(m_obj),
                        "filepath": _relative_filepath(m_obj),
                        "fields": fields,
                    }
                )

        _collect_from(obj, ns_path)
        return models

    for ns in CONTRACT_NAMESPACES:
        models = collect_models_from_namespace(ns, pkg)
        if models:
            contracts_data[ns] = models
            eprint(f"  {ns}: {len(models)} models")

    deprecations = load_deprecations()
    for ns_models in contracts_data.values():
        for model in ns_models:
            notice = deprecation_for(
                model["name"], [model["namespace"]], model["filepath"], deprecations
            )
            if notice:
                model["deprecated"] = notice

    output["contracts"] = contracts_data

    # Subpackages are collected after contracts so a submodule re-export of an
    # already-rendered contract can be skipped (see ``_rendered_as_contract``). The
    # output key order is fixed by the dict literal above, so this stays a no-op for
    # the emitted JSON.
    eprint("Collecting public symbols...")
    modules_by_subpkg: dict[str, list[tuple[str, list[str]]]] = {}
    for subpkg_name, dotted, all_names in discover_public_modules():
        modules_by_subpkg.setdefault(subpkg_name, []).append((dotted, all_names))
    deprecated_by_subpkg = deprecated_names_by_subpackage(deprecations)
    for subpkg_name in deprecated_by_subpkg:
        modules_by_subpkg.setdefault(subpkg_name, [])

    for subpkg_name, modules in sorted(modules_by_subpkg.items()):
        root_path = "application_sdk." + subpkg_name
        symbols: list[dict[str, Any]] = []
        by_name: dict[str, dict[str, Any]] = {}
        root_all: list[str] = []

        for dotted, all_names in modules:
            griffe_mod = _navigate_module(pkg, dotted)
            if griffe_mod is None:
                # Hard failure, never a skip. This module declares ``__all__``, so it
                # has public surface, and silently omitting it is the exact bug this
                # walk exists to fix (FND-439). In practice it means an ancestor
                # directory has no ``__init__.py``, making it an implicit namespace
                # package that griffe does not descend into. Introspecting it at
                # runtime instead was tried and rejected: an export behind an optional
                # extra (``server.mcp.MCPServer`` needs ``fastmcp``) would then appear
                # or vanish with the installed extras, so the drift check would fail
                # for anyone who ran the documented `uv sync --all-extras`.
                eprint(
                    f"  ERROR: {dotted} declares __all__ but is not in griffe's "
                    "graph — add an __init__.py to it and to every parent directory "
                    "up to application_sdk/, then re-run."
                )
                sys.exit(1)
            is_root = dotted == root_path
            if is_root:
                root_all = all_names

            for name in all_names:
                if not is_root and _rendered_as_contract(dotted, name, contracts_data):
                    continue
                existing = by_name.get(name)
                if existing is not None:
                    # Same name, second public path. The first one wins the entry —
                    # modules arrive shortest-first, so that is the canonical import —
                    # and the rest are named on it, because "which paths resolve" is
                    # the question that sent an agent hunting through source in the
                    # first place.
                    if dotted not in existing["also_exported_from"]:
                        existing["also_exported_from"].append(dotted)
                    continue
                symbol = _symbol_for(name, griffe_mod.members.get(name))
                symbol["module"] = dotted
                symbol["also_exported_from"] = []
                by_name[name] = symbol
                symbols.append(symbol)

        for symbol in symbols:
            notice = deprecation_for(
                symbol["name"],
                [symbol["module"], *symbol["also_exported_from"]],
                symbol["filepath"],
                deprecations,
            )
            if notice:
                symbol["deprecated"] = notice

        # name -> its deprecated entry, which is not always ``by_name[name]``: a
        # name can be current at one path and a deprecated alias at others.
        deprecated_entries = {
            sym["name"]: sym for sym in symbols if "deprecated" in sym
        }
        for module, name, notice in deprecated_by_subpkg.get(subpkg_name, []):
            current = by_name.get(name)
            if current is not None and module in (
                current["module"],
                *current["also_exported_from"],
            ):
                continue  # already listed at this path from ``__all__``
            existing = deprecated_entries.get(name)
            if existing is not None:
                # The same deprecated name at a second path: name the path on it.
                existing["also_exported_from"].append(module)
                continue
            griffe_mod = _navigate_module(pkg, module)
            member = (
                griffe_mod.members.get(name)
                if griffe_mod is not None and hasattr(griffe_mod, "members")
                else None
            )
            if member is not None:
                symbol = _symbol_for(name, member)
                if symbol["summary"] == "_(no docstring)_":
                    symbol["summary"] = "Deprecated alias, served with a warning."
            else:
                symbol = {
                    "name": name,
                    "kind": KIND_CONSTANT,
                    "signature": name,
                    "summary": "Deprecated alias, served with a warning.",
                    "filepath": "",
                }
            symbol["module"] = module
            symbol["also_exported_from"] = []
            symbol["deprecated"] = notice
            deprecated_entries[name] = symbol
            by_name.setdefault(name, symbol)
            symbols.append(symbol)

        if not symbols:
            continue
        n_submodules = sum(1 for dotted, _ in modules if dotted != root_path)
        eprint(
            f"  {subpkg_name}: {len(symbols)} exports "
            f"({len(root_all)} from the package, {n_submodules} submodule(s) walked)"
        )
        output["subpackages"][subpkg_name] = {
            "all": root_all,
            "symbols": symbols,
        }

    print(json.dumps(output, indent=2))  # noqa: T201
    eprint("Dump complete.")


# ---------------------------------------------------------------------------
# NORMALIZE subcommand
# ---------------------------------------------------------------------------


def cmd_normalize(raw_json_path: str) -> None:
    """Filter/sort the raw dump, print normalized JSON to stdout."""
    eprint(f"Normalizing {raw_json_path}...")
    with open(raw_json_path, encoding="utf-8") as f:
        raw = json.load(f)

    normalized: dict[str, Any] = {
        "subpackages": {},
        "contracts": {},
    }

    # Sort subpackages alphabetically
    GROUP_ORDER = {KIND_CLASS: 0, KIND_DECORATOR: 1, KIND_FUNCTION: 2, KIND_CONSTANT: 3}

    for subpkg_name in sorted(raw["subpackages"].keys()):
        subpkg = raw["subpackages"][subpkg_name]
        # Sort symbols: by kind group, deprecated ones after the rest of their
        # group (they are kept for migration, not offered), then alphabetical.
        symbols = sorted(
            subpkg["symbols"],
            key=lambda s: (
                GROUP_ORDER.get(s["kind"], 99),
                "deprecated" in s,
                s["name"].lower(),
            ),
        )
        normalized["subpackages"][subpkg_name] = {
            "all": subpkg["all"],
            "symbols": symbols,
        }

    # Sort contracts alphabetically by namespace, then by model name
    for ns in sorted(raw["contracts"].keys()):
        models = sorted(
            raw["contracts"][ns], key=lambda m: ("deprecated" in m, m["name"].lower())
        )
        normalized["contracts"][ns] = models

    print(json.dumps(normalized, indent=2))  # noqa: T201
    eprint("Normalize complete.")


# ---------------------------------------------------------------------------
# RENDER subcommand
# ---------------------------------------------------------------------------


def _sentence(text: str) -> str:
    """*text* stripped, ending in a full stop, so a following sentence reads on."""
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


def _load_purposes(yaml_path: str) -> dict[str, str]:
    """Load subpackage purposes from YAML (simple hand-rolled parser — avoids PyYAML dep)."""
    purposes: dict[str, str] = {}
    with open(yaml_path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip()
            if not line or line.startswith("#"):
                continue
            if ": " in line:
                key, _, value = line.partition(": ")
                key = key.strip().strip('"').strip("'")
                value = value.strip().strip('"').strip("'")
                purposes[key] = value
    return purposes


def cmd_render(normalized_json_path: str, purposes_yaml_path: str) -> None:
    """Render the markdown manifest from normalized JSON + purposes YAML, print to stdout."""
    eprint(f"Rendering from {normalized_json_path}...")
    with open(normalized_json_path, encoding="utf-8") as f:
        data = json.load(f)

    purposes = _load_purposes(purposes_yaml_path)

    subpackages = data["subpackages"]
    contracts = data["contracts"]

    lines: list[str] = []

    # -----------------------------------------------------------------------
    # Header
    # -----------------------------------------------------------------------
    lines.append("<!--")
    lines.append(
        "generated-by:  capability-manifest skill (.claude/skills/capability-manifest)"
    )
    lines.append("do-not-edit:   re-run the skill instead of hand-editing")
    lines.append("-->")
    lines.append("")
    lines.append("# Atlan Application SDK — Capability Manifest")
    lines.append("")
    lines.append(
        "> Canonical inventory of every public symbol exposed by `application_sdk`,"
    )
    lines.append("> plus every typed Input/Output contract.")
    lines.append(
        "> Read this before reading SDK source. Generated by `.claude/skills/capability-manifest`."
    )
    lines.append(">")
    lines.append(
        "> A heading marked **(deprecated)** is listed so existing code can be read and"
        " migrated, not as a recommendation: its **Deprecated** line names the replacement."
    )
    lines.append(">")
    lines.append(
        "> **To check if current:** `uv run poe regen-capabilities &&"
        " git diff --exit-code -- docs/agents/sdk-capabilities.md`"
    )
    lines.append("")

    # -----------------------------------------------------------------------
    # Section 1 — Subpackage index
    # -----------------------------------------------------------------------
    lines.append("## Subpackage Index")
    lines.append("")
    lines.append("| Subpackage | Purpose | Exports |")
    lines.append("|---|---|---|")

    for subpkg_name in sorted(subpackages.keys()):
        full_name = "application_sdk." + subpkg_name
        purpose = purposes.get(
            subpkg_name, purposes.get(full_name, "_(no description)_")
        )
        # Every emitted symbol, not just the package ``__init__``'s ``__all__`` —
        # submodule exports are real public surface and are counted as such.
        n_exports = len(subpackages[subpkg_name]["symbols"])
        lines.append(f"| `{full_name}` | {purpose} | {n_exports} |")

    lines.append("")

    # -----------------------------------------------------------------------
    # Section 2 — Per-subpackage detail
    # -----------------------------------------------------------------------
    lines.append("## Subpackage Details")
    lines.append("")

    GROUP_LABELS = {
        KIND_CLASS: "Classes",
        KIND_DECORATOR: "Decorators",
        KIND_FUNCTION: "Functions",
        KIND_CONSTANT: "Constants and Enums",
    }
    GROUP_ORDER = [KIND_CLASS, KIND_DECORATOR, KIND_FUNCTION, KIND_CONSTANT]

    for subpkg_name in sorted(subpackages.keys()):
        full_name = "application_sdk." + subpkg_name
        purpose = purposes.get(subpkg_name, purposes.get(full_name, ""))
        symbols = subpackages[subpkg_name]["symbols"]

        lines.append(f"## `{full_name}`")
        lines.append("")
        if purpose:
            lines.append(purpose)
            lines.append("")

        # Group symbols by kind
        by_kind: dict[str, list[dict[str, Any]]] = {k: [] for k in GROUP_ORDER}
        for sym in symbols:
            k = sym["kind"]
            if k in by_kind:
                by_kind[k].append(sym)

        for kind in GROUP_ORDER:
            group_symbols = by_kind[kind]
            if not group_symbols:
                continue
            lines.append(f"### {GROUP_LABELS[kind]}")
            lines.append("")
            for sym in group_symbols:
                name = sym["name"]
                sig = sym["signature"]
                summary = sym["summary"]
                filepath = sym["filepath"]
                prefix = "@" if kind == KIND_DECORATOR else ""
                # The module the symbol is exported from, which is not always the
                # subpackage root: a submodule ``__all__`` is public surface too.
                module = sym.get("module", full_name)
                also = sym.get("also_exported_from") or []
                deprecated = sym.get("deprecated")
                heading = f"#### `{prefix}{name}`"
                lines.append(f"{heading} (deprecated)" if deprecated else heading)
                lines.append("")
                if deprecated:
                    lines.append(
                        f"- **Deprecated:** {_sentence(deprecated)} Do not use in new code."
                    )
                lines.append(f"- **Import:** `from {module} import {name}`")
                if also:
                    paths = ", ".join(f"`{path}`" for path in also)
                    lines.append(f"- **Also importable from:** {paths}")
                if sig:
                    lines.append(f"- **Signature:** `{sig}`")
                lines.append(f"- **Summary:** {summary}")
                if filepath:
                    lines.append(f"- **Defined in:** `{filepath}`")
                lines.append("")

    # -----------------------------------------------------------------------
    # Section 3 — Contracts
    # -----------------------------------------------------------------------
    lines.append("## Contracts")
    lines.append("")
    lines.append(
        "Strongly-typed Pydantic models for SDK methods. "
        "Contracts in `application_sdk.contracts` inherit from `Input`/`Output`; "
        "contracts in `application_sdk.handler.contracts` are direct `pydantic.BaseModel` subclasses."
    )
    lines.append("")

    for ns in sorted(contracts.keys()):
        models = contracts[ns]
        if not models:
            continue
        lines.append(f"### `{ns}`")
        lines.append("")
        for model in models:
            m_name = model["name"]
            m_summary = model["summary"]
            m_filepath = model["filepath"]
            m_fields = model["fields"]
            m_deprecated = model.get("deprecated")
            heading = f"#### `{m_name}`"
            lines.append(f"{heading} (deprecated)" if m_deprecated else heading)
            lines.append("")
            if m_deprecated:
                lines.append(
                    f"- **Deprecated:** {_sentence(m_deprecated)} Do not use in new code."
                )
            lines.append(f"- **Import:** `from {ns} import {m_name}`")
            lines.append(f"- **Summary:** {m_summary}")
            if m_fields:
                lines.append("- **Fields:**")
                for field in m_fields:
                    f_name = field["name"]
                    f_ann = field["annotation"]
                    f_default = field["default"]
                    f_desc = field["description"]
                    field_str = f"  - `{f_name}: {f_ann}`"
                    if f_default is not None and f_default != "None":
                        field_str += f" `= {f_default}`"
                    if f_desc:
                        field_str += f" — {f_desc}"
                    lines.append(field_str)
            if m_filepath:
                lines.append(f"- **Defined in:** `{m_filepath}`")
            lines.append("")

    # Final newline
    content = "\n".join(lines) + "\n"
    print(content, end="")  # noqa: T201
    eprint("Render complete.")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)  # noqa: T201
        sys.exit(1)

    cmd = sys.argv[1]
    if cmd == "dump":
        cmd_dump()
    elif cmd == "normalize":
        if len(sys.argv) < 3:
            eprint("Usage: extractor.py normalize <raw.json>")
            sys.exit(1)
        cmd_normalize(sys.argv[2])
    elif cmd == "render":
        if len(sys.argv) < 4:
            eprint(
                "Usage: extractor.py render <normalized.json> <subpackage-purposes.yaml>"
            )
            sys.exit(1)
        cmd_render(sys.argv[2], sys.argv[3])
    else:
        eprint(f"Unknown subcommand: {cmd}")
        sys.exit(1)


if __name__ == "__main__":
    main()
