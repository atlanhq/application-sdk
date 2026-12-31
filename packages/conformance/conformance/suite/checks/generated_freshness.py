"""K003–K010 and K035 — generated-artifact freshness and toolkit hygiene.

A repo-level (``scan_all``) check under the **K** series that guards the *outputs*
of ``pkl eval`` (``atlan.yaml``, ``app/generated/**``) and the toolkit dependency
declaration, rather than the ``.pkl`` source that ``legacy_contract`` (K001/K002)
scans.  Multiple check modules under one series letter is the established pattern
(P = ``prescriptions`` + ``determinism``); this rides the existing ``K`` CI leg.

What each rule catches — all **deterministic, no pkl toolchain required**:

* **K003 ContractLockDrift** — ``contract/PklProject`` pins a dependency at an
  exact ``@<version>`` that the resolved lock ``contract/PklProject.deps.json``
  does not match (or the lock is missing / lacks the dependency).
* **K004 MissingGeneratedArtifact** — ``contract/app.pkl`` exists but an expected
  output (``atlan.yaml``, ``manifest.json``, ``_input.py``) is absent — the
  contract was never generated.  The two ``app/generated/`` artifacts are resolved
  against the layout the contract declares: top-level for a single-entrypoint app,
  and under every declared entrypoint for a bundle.  A system app
  (``type = "system"``) with no ``uiConfig`` emits no ``manifest.json``, so only
  ``atlan.yaml`` and ``_input.py`` are required of it.  A contract declaring
  ``runtime = "handler"`` (an HTTP-only app: no workflows, no ``uiConfig``, no
  ``inputs``) emits neither ``manifest.json`` nor ``_input.py``, so only
  ``atlan.yaml`` is required of it.  The exemption is keyed on that explicit
  declaration, never on an omission: a system app that simply declares no
  ``inputs`` still needs ``_input.py``, and its finding says to declare them.
  A bundle entrypoint with no ``contract`` and a tile hidden by
  ``marketplaceCard = false`` is REST-only: the toolkit lists it in
  ``atlan.yaml`` and emits nothing else for it, so neither file is required.
  An entrypoint whose own ``contract`` is a system contract with no ``uiConfig``
  has no manifest either.  When the contract builds its entrypoints with a
  function, their names are read from ``atlan.yaml``.
* **K005 GeneratedArtifactBannerStripped** — a generated text artifact is missing
  its ``… DO NOT EDIT …`` provenance banner — a heuristic hand-edit signal.
* **K007 ToolkitVersionOutdated** — the app's ``app-contract-toolkit`` dependency
  resolves (per the lock) to a version below the latest published one.
* **K008 ToolkitSourceNonCanonical** — the toolkit dependency is sourced from a
  base URI other than the canonical SDK-published package.
* **K009 UnresolvedScaffoldPlaceholder** — a generated artifact still contains a
  single-brace scaffold token (``{app_name}``, ``{name}``, …); ``{{…}}`` E2E
  runtime tokens are intentional and excluded.  Now reported as P074:
  ``checks.app_identity`` calls :func:`scan_placeholders` with its own rule ID,
  and K009 stays in the catalog as a pointer.
* **K010 E2EScaffoldingMissing** — a single-entrypoint app is missing the
  generated ``app/generated/_e2e_base.py`` the toolkit always emits for it.
* **K035 ToolkitBelowFloor** — the toolkit dependency resolves (per the lock) to
  a version below :data:`TOOLKIT_FLOOR` (1.0.0, the release that removed the
  legacy contract modules).  A fixed floor, not the baseline: K007 follows the
  latest release, K035 never moves with it.

K007/K008 read the canonical base + latest version from the baked-in
``data/toolkit_baseline.json`` (``_toolkit_baseline``): the SDK's toolkit source
is not present in a consumer repo, so the value ships with the wheel and a
drift-guard test keeps it fresh.

Scope
-----
All are ``APP``-scoped and gated on the relevant ``contract/`` file being present,
so they no-op on the SDK (no ``contract/`` at its root) and on any repo that
excludes ``contract/`` from the scan.

Suppression
-----------
Rules anchored on pkl source (``PklProject`` / ``app.pkl``: K003/K004/K007/K008/
K010/K035) reuse the ``// conformance: ignore[...]`` parser from ``legacy_contract``.
Rules anchored on the artifact file (K005/K009) use the ``# conformance:
ignore[...] <reason>`` form (both ``.yaml`` and ``.py`` use ``#``).
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

import msgspec

from conformance.suite.checks._ast_common import (
    TOOL_VERSION,
    _make_pkl_finding_suppressed,
    _parse_pkl_directives,
    make_cli_main,
    safe_read_text,
    yaml_comment_start,
)
from conformance.suite.checks._toolkit_baseline import ToolkitBaseline, load_baseline
from conformance.suite.checks._version import parse_version, version_reached
from conformance.suite.schema.findings import Finding

SERIES = "K"

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Repo-relative paths of the artifacts every generated app is expected to ship
# (K004). Kept to the outputs that both single- and multi-entrypoint apps emit.
# K004 — repo-root outputs every contract emits, bundle root included.
_EXPECTED_ROOT_OUTPUTS: tuple[str, ...] = ("atlan.yaml",)

# K004 — outputs that live under ``app/generated/``.  A single-entrypoint contract
# emits them at the top level; a bundle emits one copy per entrypoint under
# ``app/generated/<entrypoint>/`` and nothing at the top level.  Filenames are
# stored bare and resolved against the layout the contract declares (see
# ``_missing_generated_outputs``) rather than hard-coded to the single-entrypoint
# prefix — hard-coding made K004 unsatisfiable on every bundle.
_INPUT_FILENAME = "_input.py"

_EXPECTED_GENERATED_OUTPUTS: tuple[str, ...] = (
    "manifest.json",
    _INPUT_FILENAME,
)


def _input_package_dir(entrypoint: str) -> str:
    """The directory under ``app/generated/`` holding a bundle entrypoint's
    ``_input.py``: the entrypoint name in snake_case.

    A kebab-case directory is not a Python package, so the toolkit writes the
    input package to ``app/generated/<entrypoint_snake>/`` and everything else
    (``manifest.json``, the setup form) to the wire-name directory.  For a name
    with no hyphen the two are the same directory.
    """
    return entrypoint.replace("-", "_")


# The provenance banner the contract toolkit stamps into every text artifact it
# writes.  Two variants exist in the fleet — "AUTO-GENERATED from contract/app.pkl
# — DO NOT EDIT MANUALLY." and "Generated from contract/app.pkl via
# contract-toolkit. DO NOT EDIT." — so K005 matches the shared invariant: a
# comment in the first few lines that says both "generated" and "do not edit".
_BANNER_GENERATED_RE = re.compile(r"generated", re.IGNORECASE)
_BANNER_DONOTEDIT_RE = re.compile(r"do not edit", re.IGNORECASE)
_BANNER_SCAN_LINES = 5

# ``#``-comment suppression (K005/K009 — both YAML and Python use ``#``).
_HASH_SUPPRESS_RE = re.compile(
    r"#\s*conformance\s*:\s*ignore\s*(?:\[([^\]]*)\])?\s*(.*)",
    re.IGNORECASE,
)

# The pkl dependency-block key an app uses for the toolkit: ``["app-contract-toolkit"]``.
_TOOLKIT_DEP_KEY = "app-contract-toolkit"
_DEP_KEY_RE = re.compile(r'\["([^"]+)"\]')

# K009 — unresolved scaffold placeholder tokens left in a generated artifact.
# Single-brace ``{token}`` the current toolkit resolves at ``pkl eval`` time; a
# literal leftover means the artifact was generated by an outdated toolkit (or a
# legacy base) that never rendered it — e.g. ``{app_name}``, which 0.18.0+ resolves
# to the app's literal name.
#
# Two things are deliberately NOT flagged and must stay out of this set:
#   * ``{{...}}`` — Automation-Engine runtime-substitution tokens (credential,
#     connection, …), resolved at run time. Excluded by the ``(?<!\{)``/``(?!\})``
#     guards.
#   * ``{deployment_name}`` — a deploy-time token the current toolkit STILL emits
#     verbatim into every manifest (task_queue), so it is legitimate, not a
#     leftover. It is absent from the alternation below; do not add it.
_SCAFFOLD_PLACEHOLDER_RE = re.compile(
    r"(?<!\{)\{(?:app_name|app-name|name|entrypoint_name|entrypoint-kebab-name"
    r"|fetch_task_name|connection_name)\}(?!\})"
)

# K010 — E2E scaffolding module that ``pkl eval`` emits for a single-entrypoint app.
_E2E_BASE_OUTPUT = "app/generated/_e2e_base.py"

# YAML artifacts (``atlan.yaml`` / ``app.yaml`` / ``app/generated/**/*.yaml``)
# get comment-aware scanning: a ``{token}`` inside a ``#`` comment is prose,
# not a scaffold leftover.
_YAML_EXTENSIONS = (".yaml", ".yml")


# A contract that declares an ``entrypoints`` block is a multi-entrypoint bundle;
# its E2E scaffolding lands in per-entrypoint subfolders, so K010 (which requires
# the single-entrypoint _e2e_base.py path) does not apply.  K004 uses the same
# predicate, then reads each listing element's ``name`` (or mapping key) so it
# can require a copy per declared entrypoint instead of accepting any subdirectory.
_ENTRYPOINTS_RE = re.compile(r"(?m)^\s*entrypoints\b")

# K004 — a top-level ``type = "system"`` puts the contract into system-app mode.
# Matched against ``_top_level_skeleton`` output, so a nested ``type = …`` inside
# an object body does not count however it is indented.
_SYSTEM_TYPE_RE = re.compile(r'(?m)^\s*type\s*=\s*"system"')
_TYPE_KEY_RE = re.compile(r"\s*type\s*=")

# K004 — a top-level ``uiConfig`` declaration other than ``= null``.  App.pkl
# emits a single-entrypoint ``manifest.json`` only ``when (uiConfig != null)``.
# Also matched against the skeleton.
_UI_CONFIG_RE = re.compile(r"(?m)^\s*uiConfig\b(?!\s*=\s*null\b)")

# K004 — a top-level ``runtime = …`` assignment.  Matched against the skeleton
# with strings blanked, so an example inside a string can't pass for it; the
# value is then read back from the original text at the same offset.
_RUNTIME_DECL_RE = re.compile(r"(?m)^\s*runtime\s*=")

# K004 — whitespace and Pkl comments between ``runtime =`` and its value, e.g.
# ``runtime = /* HTTP-only */ "handler"``.
_PKL_GAP_RE = re.compile(r"(?:\s|//[^\n]*|/\*.*?\*/)*", re.S)

# K004 — a top-level ``inputs`` declaration.  Matched against the skeleton with
# strings blanked, whose offsets line up with the original text so the block's
# body can be read back.
_INPUTS_RE = re.compile(r"(?m)^\s*inputs\b")

# K004 — what may sit between ``inputs`` and the ``{`` of a literal block:
# nothing (amend syntax, ``inputs { … }``) or ``= new`` / ``= new Mapping<…>``.
# Anything else binds ``inputs`` to an expression the rule can't read.
_INPUTS_LITERAL_OPENER_RE = re.compile(
    r"\s*(?:=\s*new\s*(?:Mapping\s*(?:<[^>{]*>)?)?\s*)?"
)


def _top_level_skeleton(
    text: str, *, keep_strings: bool = True, keep_bodies: bool = False
) -> str:
    r"""*text* with comments and every ``{ … }`` body blanked out.

    Pkl allows a top-level property at any indentation, so column position
    cannot tell ``type = "system"`` at module level from one nested in an
    object.  Brace depth can.  Blanked characters become spaces (newlines are
    kept), so ``(?m)^\s*`` patterns run against the result only see module-level
    declarations.  String literals at depth 0 are kept verbatim by default
    (their value matters, as in ``type = "system"``); pass
    ``keep_strings=False`` to blank them too when matching a declaration's
    *name*, so example text inside a string can't pass for one.  Braces inside
    any string or comment are ignored.  ``keep_bodies=True`` keeps the
    ``{ … }`` bodies, leaving *text* with only its comments (and the strings
    ``keep_strings`` rules out) blanked.
    """
    out: list[str] = []
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if text.startswith("//", i):
            end = text.find("\n", i)
            end = n if end < 0 else end
            out.append(" " * (end - i))
            i = end
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            out.append("".join(c if c == "\n" else " " for c in text[i:end]))
            i = end
            continue
        if ch == '"':
            delim = '"""' if text.startswith('"""', i) else '"'
            j = i + len(delim)
            while j < n and not text.startswith(delim, j):
                j += 2 if text[j] == "\\" else 1
            end = min(n, j + len(delim))
            chunk = text[i:end]
            out.append(
                chunk
                if depth == 0 and keep_strings
                else "".join(c if c == "\n" else " " for c in chunk)
            )
            i = end
            continue
        if ch == "{":
            depth += 1
        keep = ch == "\n" or keep_bodies or (depth == 0 and ch != "}")
        out.append(ch if keep else " ")
        if ch == "}":
            depth = max(0, depth - 1)
        i += 1
    return "".join(out)


# ---------------------------------------------------------------------------
# Pkl URI parsing (K003)
# ---------------------------------------------------------------------------

_URI_RE = re.compile(r'uri\s*=\s*"([^"]+)"')


def _split_uri(uri: str) -> tuple[str, str] | None:
    """Return ``(scheme-less base, version)`` for a versioned pkl package URI.

    ``package://host/path/pkg@0.16.0`` → ``("host/path/pkg", "0.16.0")``.  The
    scheme is stripped so a ``package://`` pin and a ``projectpackage://`` lock
    entry for the same dependency compare equal.  Returns ``None`` for a URI with
    no ``@<version>`` suffix.
    """
    if "@" not in uri:
        return None
    base, _, version = uri.rpartition("@")
    if not version:
        return None
    # Strip the scheme (everything up to and including "://") if present.
    base = base.split("://", 1)[-1]
    return base, version


def _parse_pkl_project_deps(
    text: str,
) -> list[tuple[str | None, str, str | None, int]]:
    """Return ``[(dep_key, base, version, uri_lineno)]`` for every dependency URI
    in a ``PklProject`` — the single parser behind K003 (version drift) and
    K007/K008 (toolkit floor / source).

    ``dep_key`` is the ``["…"]`` mapping key most recently preceding the ``uri =``
    line (``None`` if the URI has no enclosing key), used to identify the toolkit
    even when its URI points at a non-canonical source.  ``base`` is scheme-less
    (so a ``package://`` pin and a ``projectpackage://`` lock entry compare
    equal); ``version`` is ``None`` for an unversioned URI (e.g. a local
    ``file://`` fork).
    """
    deps: list[tuple[str | None, str, str | None, int]] = []
    current_key: str | None = None
    for lineno, line in enumerate(text.splitlines(), start=1):
        key_m = _DEP_KEY_RE.search(line)
        if key_m is not None:
            current_key = key_m.group(1)
        uri_m = _URI_RE.search(line)
        if uri_m is None:
            continue
        split = _split_uri(uri_m.group(1))
        if split is not None:
            base, version = split
        else:
            base, version = uri_m.group(1).split("://", 1)[-1], None
        deps.append((current_key, base, version, lineno))
        current_key = None
    return deps


def _parse_deps_lock(text: str) -> dict[str, str] | None:
    """Return ``{base: resolved_version}`` from a ``PklProject.deps.json`` lock,
    or ``None`` when the file is not valid JSON (compare is then skipped)."""
    try:
        data = msgspec.json.decode(text)
    except (msgspec.DecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    resolved: dict[str, str] = {}
    deps = data.get("resolvedDependencies")
    if not isinstance(deps, dict):
        return {}
    for entry in deps.values():
        if not isinstance(entry, dict):
            continue
        uri = entry.get("uri")
        if not isinstance(uri, str):
            continue
        split = _split_uri(uri)
        if split is not None:
            resolved[split[0]] = split[1]
    return resolved


def _version_satisfied(pin: str, resolved: str) -> bool:
    """True when *resolved* is compatible with the *pin* (prefix match).

    A broad pin (``0`` or ``0.16``) is satisfied by any resolved version that
    extends it (``0.16.0``); only a fully-specified pin that disagrees is drift.
    """
    pin_parts = pin.split(".")
    resolved_parts = resolved.split(".")
    return resolved_parts[: len(pin_parts)] == pin_parts


# ---------------------------------------------------------------------------
# Toolkit dependency selection (K007/K008)
# ---------------------------------------------------------------------------


def _find_toolkit_dep(
    deps: list[tuple[str | None, str, str | None, int]],
) -> tuple[str, str | None, int] | None:
    """Return ``(base, version, lineno)`` for the app-contract-toolkit dependency.

    Identified by the ``["app-contract-toolkit"]`` mapping key first (the name an
    app amends via ``@app-contract-toolkit/App.pkl``), falling back to any URI
    whose path segment is ``app-contract-toolkit`` — so a dep pointed at a fork
    under a different key is still recognised as the toolkit.
    """
    for key, base, version, lineno in deps:
        if key == _TOOLKIT_DEP_KEY or base.rstrip("/").endswith(f"/{_TOOLKIT_DEP_KEY}"):
            return base, version, lineno
    return None


def _resolved_toolkit_version(root: Path, base: str) -> str | None:
    """Return the version the lock resolved for *base*, or ``None`` when the lock
    is absent/unparseable/does not carry the dependency."""
    deps_path = root / "contract" / "PklProject.deps.json"
    if not deps_path.is_file():
        return None
    try:
        lock = _parse_deps_lock(deps_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None
    if not lock:
        return None
    return lock.get(base)


#: The lowest toolkit version a repo may resolve (K035).  1.0.0 removed
#: NativeApp.pkl, NativeAppBundle.pkl, Config.pkl, Credential.pkl, Renderers.pkl
#: and emitEntrypoints (FND-5564).  Deliberately a constant, not
#: ``baseline.latest_version``: the floor is a policy, and must not rise with
#: every toolkit release the way K007's comparison does.
TOOLKIT_FLOOR = "1.0.0"

#: A SemVer prerelease: a ``-`` straight after the leading numeric release
#: (``"1.0.0-rc.1"``).  Build metadata (``"1.0.0+build.5"``) is not one.
_SEMVER_PRERELEASE_RE = re.compile(r"\s*[vV]?\d+(?:\.\d+)*-")


def _is_below_floor(resolved: str, floor: tuple[int, ...]) -> bool | None:
    """True when *resolved* sorts below *floor* under SemVer; ``None`` when it
    cannot be parsed.

    :func:`parse_version` drops any suffix, so ``"1.0.0-rc.1"`` reads as
    ``(1, 0, 0)``.  A prerelease sorts *before* its release, so one whose
    numeric part equals the floor is still below it.
    """
    current = parse_version(resolved)
    if current is None:
        return None
    if not version_reached(floor, current):
        return True
    return version_reached(current, floor) and bool(
        _SEMVER_PRERELEASE_RE.match(resolved)
    )


def _below_floor_finding(
    resolved: str, lineno: int, text: str, rel: str
) -> Finding | None:
    """K035 — a finding when *resolved* is below :data:`TOOLKIT_FLOOR`.

    *text* is the ``PklProject`` source, read for a ``K035`` directive.
    """
    floor = parse_version(TOOLKIT_FLOOR)
    if floor is None or not _is_below_floor(resolved, floor):
        return None
    suppressed, justification = _make_pkl_finding_suppressed(
        rule_id="K035", line=lineno, directives=_parse_pkl_directives(text)
    )
    return Finding(
        rule_id="K035",
        file=rel,
        line=lineno,
        column=1,
        message=(
            f"app-contract-toolkit resolves to '{resolved}', below the "
            f"{TOOLKIT_FLOOR} floor. Toolkit {TOOLKIT_FLOOR} removed "
            f"NativeApp.pkl, NativeAppBundle.pkl, Config.pkl, Credential.pkl, "
            f"Renderers.pkl and emitEntrypoints: move the contract to App.pkl "
            f"(clear any K001/K002 finding first), bump the pin in "
            f"contract/PklProject to {TOOLKIT_FLOOR} or later, run 'pkl project "
            f"resolve', then regenerate with the repo's generate task. "
            f"Suppress with: // conformance: ignore[K035] <reason>"
        ),
        snippet=None,
        suppressed=suppressed,
        suppression_justification=justification,
    )


def _scan_toolkit_dependency(
    root: Path, present: set[str], baseline: ToolkitBaseline | None
) -> list[Finding]:
    """K007/K008/K035 — the app's toolkit dependency must come from the
    canonical source (K008), be at/above the latest published version (K007),
    and never resolve below the fixed floor (K035)."""
    if "contract/PklProject" not in present:
        return []
    pkl_project = root / "contract" / "PklProject"
    try:
        text = pkl_project.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []

    toolkit = _find_toolkit_dep(_parse_pkl_project_deps(text))
    if toolkit is None:
        return []
    base, _pin_version, lineno = toolkit

    directives = _parse_pkl_directives(text)
    rel = "contract/PklProject"

    # Resolved lock = the version actually in use.  A missing/stale lock is K003's
    # concern, so K007 and K035 stay quiet rather than guessing from a broad pin
    # (e.g. ``@0``).  The floor applies whatever the source: a fork pinned to a
    # 0.x toolkit still carries the removed modules.
    resolved = _resolved_toolkit_version(root, base)
    floor = (
        _below_floor_finding(resolved, lineno, text, rel)
        if resolved is not None
        else None
    )
    floor_findings = [floor] if floor is not None else []

    if baseline is None:
        return floor_findings

    if base != baseline.canonical_base:
        suppressed, justification = _make_pkl_finding_suppressed(
            rule_id="K008", line=lineno, directives=directives
        )
        return [
            Finding(
                rule_id="K008",
                file=rel,
                line=lineno,
                column=1,
                message=(
                    f"app-contract-toolkit is sourced from '{base}' instead of the "
                    f"canonical '{baseline.canonical_base}'. Point the dependency at "
                    f"the SDK-published package "
                    f"'package://{baseline.canonical_base}@{baseline.latest_version}' "
                    f"and re-run 'pkl project resolve'. "
                    f"Suppress with: // conformance: ignore[K008] <reason>"
                ),
                snippet=None,
                suppressed=suppressed,
                suppression_justification=justification,
            )
        ] + floor_findings

    # Below the floor, K035 already names the bump; a K007 on the same line
    # would only repeat it.
    if resolved is None or floor_findings:
        return floor_findings
    current = parse_version(resolved)
    latest = parse_version(baseline.latest_version)
    if current is None or latest is None or version_reached(latest, current):
        return []

    suppressed, justification = _make_pkl_finding_suppressed(
        rule_id="K007", line=lineno, directives=directives
    )
    return [
        Finding(
            rule_id="K007",
            file=rel,
            line=lineno,
            column=1,
            message=(
                f"app-contract-toolkit resolves to '{resolved}' but the latest "
                f"published version is '{baseline.latest_version}'. Bump the pin in "
                f"contract/PklProject, run 'pkl project resolve', then regenerate "
                f"with 'pkl eval -m . contract/app.pkl'. An outdated toolkit is the "
                f"usual root cause of stale generated artifacts and leftover "
                f"placeholders (K009). "
                f"Suppress with: // conformance: ignore[K007] <reason>"
            ),
            snippet=None,
            suppressed=suppressed,
            suppression_justification=justification,
        )
    ]


# ---------------------------------------------------------------------------
# K005 banner / suppression helpers
# ---------------------------------------------------------------------------


def _has_banner(text: str) -> bool:
    """True when a single header line carries both provenance markers.

    Requiring both markers on the *same* line (rather than anywhere in the
    header window) avoids a false positive on a hand-written preamble that
    happens to mention "generated" and "do not edit" on separate lines.
    """
    lines = text.splitlines()[:_BANNER_SCAN_LINES]
    return any(
        _BANNER_GENERATED_RE.search(line) and _BANNER_DONOTEDIT_RE.search(line)
        for line in lines
    )


def _match_hash_directive(line: str, rule_id: str) -> str | None:
    """Return the justification for a ``# conformance: ignore`` directive on *line*
    that applies to *rule_id*, or ``None``.

    Searches the whole line rather than anchoring on the first ``#`` so a directive
    following an earlier ``#`` (e.g. a URL fragment in a YAML value) is still
    honoured. A directive with no justification text is rejected — it never
    silently suppresses.
    """
    m = _HASH_SUPPRESS_RE.search(line)
    if m is None:
        return None
    justification = m.group(2).strip()
    if not justification:
        return None
    ids = {s.strip() for s in (m.group(1) or "").split(",") if s.strip()}
    if not ids or rule_id in ids:
        return justification
    return None


def _hash_suppressed(text: str, rule_id: str) -> tuple[bool, str | None]:
    """Return ``(suppressed, justification)`` for a ``#``-comment directive in the
    file header (K005 anchors on line 1, so only the header can suppress it)."""
    for line in text.splitlines()[: _BANNER_SCAN_LINES + 1]:
        justification = _match_hash_directive(line, rule_id)
        if justification is not None:
            return True, justification
    return False, None


# ---------------------------------------------------------------------------
# Per-rule scans
# ---------------------------------------------------------------------------


def _scan_lock_drift(root: Path, present: set[str]) -> list[Finding]:
    """K003 — compare ``contract/PklProject`` pins against the resolved lock."""
    if "contract/PklProject" not in present:
        return []
    pkl_project = root / "contract" / "PklProject"
    try:
        text = pkl_project.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    pins = [
        (base, version, lineno)
        for _key, base, version, lineno in _parse_pkl_project_deps(text)
        if version is not None
    ]
    if not pins:
        return []

    directives = _parse_pkl_directives(text)
    rel = "contract/PklProject"
    findings: list[Finding] = []

    deps_path = root / "contract" / "PklProject.deps.json"
    lock: dict[str, str] | None = None
    if deps_path.is_file():
        try:
            lock = _parse_deps_lock(deps_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            lock = None

    for base, version, lineno in pins:
        if lock is None:
            message = (
                f"contract/PklProject pins '{base}@{version}' but the resolved "
                f"lock contract/PklProject.deps.json is missing or unparseable. "
                f"Run 'pkl project resolve' to regenerate the lock, then "
                f"'pkl eval -m . contract/app.pkl' to regenerate the artifacts. "
                f"Suppress with: // conformance: ignore[K003] <reason>"
            )
        else:
            resolved = lock.get(base)
            if resolved is None:
                message = (
                    f"contract/PklProject pins '{base}@{version}' but the "
                    f"dependency is absent from the resolved lock "
                    f"contract/PklProject.deps.json. Run 'pkl project resolve'. "
                    f"Suppress with: // conformance: ignore[K003] <reason>"
                )
            elif not _version_satisfied(version, resolved):
                message = (
                    f"contract/PklProject pins '{base}@{version}' but the lock "
                    f"contract/PklProject.deps.json resolved '@{resolved}'. The "
                    f"generated artifacts were built from the stale version. Run "
                    f"'pkl project resolve' then regenerate. "
                    f"Suppress with: // conformance: ignore[K003] <reason>"
                )
            else:
                continue

        suppressed, justification = _make_pkl_finding_suppressed(
            rule_id="K003", line=lineno, directives=directives
        )
        findings.append(
            Finding(
                rule_id="K003",
                file=rel,
                line=lineno,
                column=1,
                message=message,
                snippet=None,
                suppressed=suppressed,
                suppression_justification=justification,
            )
        )
    return findings


def _amends_line(text: str) -> int:
    """Return the 1-based line of the ``amends`` statement, or 1 if absent."""
    for lineno, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("amends"):
            return lineno
    return 1


# App.pkl ``Entrypoint.name`` on its own line inside a listing element
# (``new Entrypoint { name = "crawler" }`` / ``new App.Entrypoint { … }``).
# Anchored so ``username =`` / ``displayName =`` cannot match.
_ENTRYPOINT_NAME_RE = re.compile(r'(?m)^\s*name\s*=\s*"([^"]+)"')
_MAPPING_KEY_BEFORE_BRACE_RE = re.compile(r'\["([^"]+)"\]\s*$')

# K004 — an entrypoint element written out in full: ``new {``, ``new Entrypoint {``,
# ``new App.Entrypoint {`` or a mapping key.  An element that amends another object
# (``(base) { … }``) may inherit a ``contract`` this file can't show.
_LITERAL_ENTRYPOINT_RE = re.compile(r'(?:\bnew(?:\s+(?:\w+\.)*\w+)?|\["[^"]+"\])\s*$')

# K004 — a ``contract`` assignment or amendment anywhere in an entrypoint's body.
_CONTRACT_FIELD_RE = re.compile(r"\bcontract\s*(?::[^={\n]*)?[={]")

# K004 — ``contract = Ident`` in an entrypoint's body, and the import it names.
_CONTRACT_REFERENCE_RE = re.compile(r"\bcontract\s*=\s*(\w+)\s*(?:$|[;}\n])")
_PKL_IMPORT_RE = re.compile(r'(?m)^\s*import\s+"([^"@:]+\.pkl)"(?:\s+as\s+(\w+))?')
_AMENDS_APP_PKL_RE = re.compile(r'(?m)^\s*amends\s+"[^"]*/App\.pkl"')

# K004 — a ``marketplaceCard`` assignment, value captured.
_MARKETPLACE_CARD_RE = re.compile(r"\bmarketplaceCard\s*=\s*(\w+)")


def _matching_brace_end(text: str, open_at: int) -> int | None:
    """Index of the ``}`` that closes the ``{`` at *open_at*, or ``None``."""
    depth = 0
    for i, ch in enumerate(text[open_at:]):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return open_at + i
    return None


def _entrypoints_block(text: str) -> str | None:
    """Body of the contract's ``entrypoints { … }`` block, or ``None`` if absent."""
    match = _ENTRYPOINTS_RE.search(text)
    if match is None:
        return None
    rest = text[match.end() :]
    open_at = rest.find("{")
    if open_at < 0:
        return ""
    end = _matching_brace_end(rest, open_at)
    return rest[: end + 1] if end is not None else rest


@dataclass(frozen=True)
class _EntrypointElement:
    """One top-level element of the ``entrypoints`` block."""

    name: str
    #: What precedes the element's ``{`` (``new Entrypoint ``, ``["key"] ``, …).
    opener: str
    body: str


def _declared_entrypoints(text: str) -> tuple[str, ...] | None:
    """Entrypoint names the contract's ``entrypoints { … }`` block declares.

    App.pkl types ``entrypoints`` as ``Listing<Entrypoint>``, so real bundles
    write ``new Entrypoint { name = "crawler" }`` (or ``new App.Entrypoint``,
    or a typed ``new { name = "crawler" }``).  Mapping keys
    (``["crawler"] { … }``) are accepted too.  Only top-level listing
    elements are read, so a nested ``metadata { ["foo"] = … }`` is not an
    entrypoint.

    ``None`` when the contract has no ``entrypoints`` keyword, or the block
    is empty — App.pkl's default ``new Listing {}`` is single-entrypoint,
    not a bundle with missing keys.  Returned names are the directory names
    under ``app/generated/``.
    """
    return tuple(e.name for e in _entrypoint_elements(text)) or None


def _entrypoint_elements(text: str) -> list[_EntrypointElement]:
    """The named elements of the ``entrypoints`` block, first of each name.

    See :func:`_declared_entrypoints` for the syntax accepted.
    """
    block = _entrypoints_block(text)
    if block is None:
        return []
    elements: dict[str, _EntrypointElement] = {}

    def _add(name: str, opener: str, body: str) -> None:
        elements.setdefault(name, _EntrypointElement(name, opener, body))

    depth = 0
    for i, ch in enumerate(block):
        if ch == "{":
            if depth == 1:
                close = _matching_brace_end(block, i)
                body = block[i + 1 : (close if close is not None else len(block))]
                # Only the object's own fields, not nested Mapping/Listing bodies.
                own = []
                nested = 0
                for line in body.splitlines():
                    nested += line.count("{") - line.count("}")
                    if nested > 0:
                        continue
                    named = _ENTRYPOINT_NAME_RE.match(line)
                    if named:
                        own.append(named.group(1))
                keyed = _MAPPING_KEY_BEFORE_BRACE_RE.search(block[:i])
                # Prefer ``name =`` (the directory App.pkl actually emits)
                # and fall back to a mapping key when the body has no name.
                if own:
                    _add(own[0], block[:i], body)
                elif keyed:
                    _add(keyed.group(1), block[:i], body)
            depth += 1
        elif ch == "}":
            depth -= 1
    return list(elements.values())


def _is_system_app(text: str) -> bool:
    """True when the contract's own ``type`` is ``"system"``.

    The declaration is located with strings blanked, so an example inside a
    string value can't pass for it, and its value is then read from *text*.
    """
    code = _top_level_skeleton(text, keep_strings=False)
    return any(
        _TYPE_KEY_RE.match(code, match.start()) is not None
        for match in _SYSTEM_TYPE_RE.finditer(_top_level_skeleton(text))
    )


def _contractless_entrypoints(text: str) -> dict[str, bool]:
    """``{name: hidden}`` for each bundle entrypoint that sets no ``contract``.

    The toolkit renders such an entrypoint into ``atlan.yaml`` only: no
    ``manifest.json``, no ``_input.py``, no setup form, no schedule or event
    trigger.  *hidden* is whether its marketplace tile is off, by its own
    ``marketplaceCard`` or, when it sets none, the app's (a system app's tiles
    are always off).  With no tile and no manifest, only a REST call can start
    it.

    An element that may take its ``contract`` from somewhere this file does not
    show — it amends another object — is left out, so K004 keeps requiring its
    outputs.
    """
    root_card = _MARKETPLACE_CARD_RE.search(
        _top_level_skeleton(text, keep_strings=False)
    )
    hidden_by_default = _is_system_app(text) or (
        root_card is not None and root_card.group(1) == "false"
    )
    contractless: dict[str, bool] = {}
    for element in _entrypoint_elements(text):
        if _LITERAL_ENTRYPOINT_RE.search(element.opener) is None:
            continue
        code = _top_level_skeleton(element.body, keep_strings=False, keep_bodies=True)
        if _CONTRACT_FIELD_RE.search(code):
            continue
        card = _MARKETPLACE_CARD_RE.search(
            _top_level_skeleton(element.body, keep_strings=False)
        )
        contractless[element.name] = (
            card.group(1) == "false" if card is not None else hidden_by_default
        )
    return contractless


def _missing_generated_outputs(
    root: Path, filename: str, entrypoints: tuple[str, ...] | None
) -> list[str]:
    """Repo-relative paths of *filename* this contract's layout requires but lacks.

    A single-entrypoint contract (no ``entrypoints`` names) requires
    ``app/generated/<filename>`` and nothing else — a same-named file in a
    subdirectory does not count.

    A bundle requires ``app/generated/<entrypoint>/<filename>`` for every
    declared entrypoint.  One generated copy does not cover the rest.

    ``_input.py`` is looked for in the entrypoint's input package dir too
    (``_input_package_dir``): the toolkit writes it there so that it imports, and
    wrote it under the wire-name dir before that.  Either location satisfies the
    rule, so a repo on the older toolkit stays green; a missing one is reported at
    the path the current toolkit writes.

    Checking the declared layout rather than exempting bundles outright (K010's
    approach) keeps the rule's coverage: a bundle that was genuinely never
    generated has no per-entrypoint copy either, so it still fires.
    """
    generated = root / "app" / "generated"
    if not entrypoints:
        expected = f"app/generated/{filename}"
        return [] if (generated / filename).is_file() else [expected]
    missing: list[str] = []
    for key in entrypoints:
        if (generated / key / filename).is_file():
            continue
        folder = key
        if filename == _INPUT_FILENAME:
            folder = _input_package_dir(key)
            if (generated / folder / filename).is_file():
                continue
        missing.append(f"app/generated/{folder}/{filename}")
    return missing


def _emits_no_manifest(text: str, entrypoints: tuple[str, ...] | None) -> bool:
    """True for a single-entrypoint system app that declares no ``uiConfig``.

    App.pkl emits ``app/generated/manifest.json`` only ``when (uiConfig !=
    null)``; a system app with no setup form has none — its callers' DAGs start
    it.  Keyed on both conditions, not on ``type = "system"`` alone: a system
    app *with* a ``uiConfig`` still emits a manifest, so a missing one there is
    still a real finding.
    """
    if entrypoints:
        return False
    return (
        _is_system_app(text) and _UI_CONFIG_RE.search(_top_level_skeleton(text)) is None
    )


def _is_handler_app(text: str, entrypoints: tuple[str, ...] | None) -> bool:
    """True for a single-entrypoint contract declaring ``runtime = "handler"``.

    App.pkl refuses ``uiConfig``, ``inputs`` and ``entrypoints`` on such a
    contract, so it never emits ``manifest.json`` or ``_input.py``.  The
    exemption rests on that explicit declaration, not on what the contract
    leaves out.
    """
    if entrypoints:
        return False
    match = _RUNTIME_DECL_RE.search(_top_level_skeleton(text, keep_strings=False))
    if match is None:
        return False
    # The blanked skeleton turns the value into spaces, so skip whitespace and
    # comments in the original text before reading the literal.
    gap = _PKL_GAP_RE.match(text, match.end())
    return text.startswith('"handler"', gap.end() if gap else match.end())


def _declares_inputs(text: str) -> bool:
    """True when the contract's top-level ``inputs`` block has at least one entry.

    The search runs on the skeleton with strings blanked, so an ``inputs``
    example inside a string literal is not taken for the declaration.  The
    skeleton keeps offsets, so the match position is used to read the block back
    from *text*.  Comments inside the body do not count as entries.  ``inputs``
    bound to anything but a literal block (``inputs = sharedInputs``) can't be
    read statically, so it counts as declaring inputs.
    """
    match = _INPUTS_RE.search(_top_level_skeleton(text, keep_strings=False))
    if match is None:
        return False
    open_at = text.find("{", match.end())
    if open_at < 0 or not _INPUTS_LITERAL_OPENER_RE.fullmatch(
        text, match.end(), open_at
    ):
        return True
    close_at = _matching_brace_end(text, open_at)
    if close_at is None:
        return True
    body = re.sub(r"/\*.*?\*/", "", text[open_at + 1 : close_at], flags=re.S)
    body = re.sub(r"//[^\n]*", "", body)
    return bool(body.strip())


# K004 — the remedy for a missing `_input.py` on a system app with no uiConfig
# and no inputs: regenerating can't produce it.
_UNDECLARED_INPUTS_REMEDY = (
    "This system app declares no uiConfig and no inputs, so the contract "
    "generates no _input.py. If it runs workflows, declare their run arguments "
    'in `inputs` and regenerate; if it is HTTP-only, set `runtime = "handler"` '
    "with a `deploy` block that sets `splitDeployment = false`, and regenerate."
)


# K004 — the remedy for a missing output of a bundle entrypoint with a visible
# tile and no ``contract``: regenerating can't produce it.
_NO_CONTRACT_REMEDY = (
    "Entrypoint '{name}' sets no `contract`, so the toolkit generates nothing for "
    "it. If it runs a workflow from a tile, a schedule or another app, give it a "
    "`contract` and regenerate; if it is only ever started over REST, set "
    "`marketplaceCard = false` on it and regenerate."
)


# K004 — the remedy when neither the contract nor ``atlan.yaml`` names a bundle's
# entrypoints, so there is no directory to look in.
_UNNAMED_ENTRYPOINTS_REMEDY = (
    "The contract builds its entrypoints with an expression, and atlan.yaml names "
    "none of them. Regenerate with 'pkl eval -m . contract/app.pkl' and commit the "
    "result, atlan.yaml included."
)


def _required_generated_outputs(
    text: str, entrypoints: tuple[str, ...] | None
) -> dict[str, str | None]:
    """The ``app/generated/`` outputs K004 requires of this contract, each mapped
    to the remedy its finding names (``None``: regenerate and commit).

    A ``runtime = "handler"`` contract is required neither file.  A system app
    with no ``uiConfig`` is not required ``manifest.json``; it is still required
    ``_input.py``, and when it declares no ``inputs`` the remedy is to declare
    them (or the handler runtime), because regenerating can't produce the file.
    """
    handler_app = _is_handler_app(text, entrypoints)
    no_ui_system_app = _emits_no_manifest(text, entrypoints)
    required: dict[str, str | None] = {}
    for filename in _EXPECTED_GENERATED_OUTPUTS:
        if handler_app or (filename == "manifest.json" and no_ui_system_app):
            continue
        undeclared = (
            filename == "_input.py" and no_ui_system_app and not _declares_inputs(text)
        )
        required[filename] = _UNDECLARED_INPUTS_REMEDY if undeclared else None
    return required


def _generated_entrypoints(root: Path, text: str) -> dict[str, bool] | None:
    """``{entrypoint: needs a manifest}`` for a bundle, or ``None`` when it is not one.

    A contract may build its entrypoints with a function
    (``csaEntrypoint("export", …)``), which names nothing this scan can read.
    When the ``entrypoints`` block has content but no readable element, the names
    the toolkit rendered into ``atlan.yaml`` are used.  An empty mapping means a
    bundle whose entrypoints neither source names.
    """
    declared = _declared_entrypoints(text)
    if declared:
        return dict.fromkeys(declared, True)
    code = _top_level_skeleton(text, keep_strings=False, keep_bodies=True)
    block = _entrypoints_block(code)
    if block is None or not block.strip("{} \t\r\n"):
        return None
    return _rendered_entrypoints(root, system_app=_is_system_app(text))


def _rendered_entrypoints(root: Path, *, system_app: bool) -> dict[str, bool]:
    """``{entrypoint: needs a manifest}`` as ``atlan.yaml`` names them.

    The ``entrypoints`` list holds every entrypoint of an ordinary app, but only
    those with a schedule or event of a system app, which may have no such list
    at all.  ``names.by_entrypoint`` holds them all, and is absent from files an
    older toolkit wrote.  A system app's entrypoint that only the second names is
    started by its callers and may have no manifest, so none is required of it.
    """
    rendered = safe_read_text(root / "atlan.yaml")
    try:
        document = msgspec.yaml.decode(rendered or "")
    except (msgspec.DecodeError, ValueError):
        return {}
    if not isinstance(document, dict):
        return {}
    listed = document.get("entrypoints")
    names = document.get("names")
    keyed = names.get("by_entrypoint") if isinstance(names, dict) else None
    entrypoints = {
        entry["name"]: True
        for entry in (listed if isinstance(listed, list) else ())
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    }
    for name in keyed if isinstance(keyed, dict) else ():
        if isinstance(name, str):
            entrypoints.setdefault(name, not system_app)
    entrypoints.pop("", None)
    return entrypoints


def _no_manifest_contracts(root: Path, text: str) -> dict[str, str]:
    """``{entrypoint: contract text}`` for entrypoints whose own contract has no manifest.

    App.pkl renders an entrypoint's ``manifest.json`` from its ``contract``, and
    only when that contract sets ``uiConfig``.  A system sub-contract with none
    has no manifest, exactly as a single-entrypoint system app has none (see
    :func:`_emits_no_manifest`).  Only ``contract = Name`` bound by a relative
    ``import`` of a file that amends App.pkl directly counts: any other shape may
    take a ``uiConfig`` from a file this scan does not read.
    """
    imports = {
        alias or Path(target).stem: target
        for target, alias in _PKL_IMPORT_RE.findall(_top_level_skeleton(text))
    }
    contracts: dict[str, str] = {}
    for element in _entrypoint_elements(text):
        body = _top_level_skeleton(element.body, keep_strings=False)
        reference = _CONTRACT_REFERENCE_RE.search(body)
        target = imports.get(reference.group(1)) if reference else None
        if target is None:
            continue
        contract = safe_read_text(root / "contract" / target)
        if (
            contract is not None
            and _AMENDS_APP_PKL_RE.search(_top_level_skeleton(contract))
            and _emits_no_manifest(contract, None)
        ):
            contracts[element.name] = contract
    return contracts


def _missing_app_outputs(root: Path, text: str) -> list[tuple[str, str | None]]:
    """``(path, remedy)`` for each ``app/generated/`` output this contract
    requires and the repo lacks (remedy ``None``: regenerate and commit).

    The path is the one the declared layout puts the file at, so a bundle's
    finding names the entrypoint that is missing it.
    """
    bundle = _generated_entrypoints(root, text)
    if bundle == {}:
        # Root-level files don't count: a bundle has none, so any that exist are
        # left over from before the app became one.
        return [
            (f"app/generated/<entrypoint>/{filename}", _UNNAMED_ENTRYPOINTS_REMEDY)
            for filename in _EXPECTED_GENERATED_OUTPUTS
            if filename != "manifest.json" or not _is_system_app(text)
        ]
    entrypoints = tuple(bundle) if bundle else None
    contractless = _contractless_entrypoints(text)
    no_manifest = _no_manifest_contracts(root, text) if entrypoints else {}
    missing: list[tuple[str, str | None]] = []
    for filename, remedy in _required_generated_outputs(text, entrypoints).items():
        if not bundle:
            missing += [
                (p, remedy) for p in _missing_generated_outputs(root, filename, None)
            ]
            continue
        for name, needs_manifest in bundle.items():
            if filename == "manifest.json" and not needs_manifest:
                continue
            hidden = contractless.get(name)
            if hidden:
                # REST-only: listed in atlan.yaml, nothing else is generated.
                continue
            if name in no_manifest:
                own = _required_generated_outputs(no_manifest[name], None)
                if filename not in own:
                    continue
                remedy = own[filename]
            fix = remedy if hidden is None else _NO_CONTRACT_REMEDY.format(name=name)
            missing += [
                (p, fix) for p in _missing_generated_outputs(root, filename, (name,))
            ]
    return missing


def _scan_missing_outputs(root: Path, present: set[str]) -> list[Finding]:
    """K004 — flag expected generated outputs that are absent while the contract
    exists."""
    if "contract/app.pkl" not in present:
        return []
    app_pkl = root / "contract" / "app.pkl"
    try:
        text = app_pkl.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []

    directives = _parse_pkl_directives(text)
    anchor = _amends_line(text)
    rel = "contract/app.pkl"
    findings: list[Finding] = []

    def _missing(expected: str, remedy: str | None = None) -> None:
        suppressed, justification = _make_pkl_finding_suppressed(
            rule_id="K004", line=anchor, directives=directives
        )
        remedy = remedy or (
            "Regenerate with 'pkl eval -m . contract/app.pkl' and commit the result."
        )
        findings.append(
            Finding(
                rule_id="K004",
                file=rel,
                line=anchor,
                column=1,
                message=(
                    f"contract/app.pkl exists but the expected generated artifact "
                    f"'{expected}' is missing. {remedy} "
                    f"Suppress with: // conformance: ignore[K004] <reason>"
                ),
                snippet=None,
                suppressed=suppressed,
                suppression_justification=justification,
            )
        )

    for expected in _EXPECTED_ROOT_OUTPUTS:
        if not (root / expected).is_file():
            _missing(expected)

    for path, remedy in _missing_app_outputs(root, text):
        _missing(path, remedy)

    return findings


def _is_banner_bearing(rel: str) -> bool:
    """True for a generated text artifact expected to carry a provenance banner.

    ``atlan.yaml`` / ``app.yaml`` at the repo root, and any ``.py`` under
    ``app/generated/`` other than the (empty) ``__init__.py``.  ``.json`` outputs
    are excluded — JSON has no comment syntax to carry a banner.
    """
    if rel in ("atlan.yaml", "app.yaml"):
        return True
    if not rel.startswith("app/generated/"):
        return False
    if not rel.endswith(".py"):
        return False
    return Path(rel).name != "__init__.py"


def _scan_banners(root: Path, present: set[str]) -> list[Finding]:
    """K005 — flag banner-bearing generated artifacts whose banner is missing."""
    if "contract/app.pkl" not in present:
        return []
    findings: list[Finding] = []
    for rel in sorted(present):
        if "__pycache__" in rel or not _is_banner_bearing(rel):
            continue
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if _has_banner(text):
            continue
        suppressed, justification = _hash_suppressed(text, "K005")
        findings.append(
            Finding(
                rule_id="K005",
                file=rel,
                line=1,
                column=1,
                message=(
                    f"Generated artifact '{rel}' is missing its "
                    f"'DO NOT EDIT' provenance banner — it was likely hand-authored "
                    f"or hand-edited and will drift from the contract on the next "
                    f"regeneration. Regenerate with 'pkl eval -m . contract/app.pkl', "
                    f"or if this file is intentionally hand-maintained, suppress "
                    f"with: # conformance: ignore[K005] <reason>"
                ),
                snippet=None,
                suppressed=suppressed,
                suppression_justification=justification,
            )
        )
    return findings


# ---------------------------------------------------------------------------
# K009 placeholder / K010 E2E scaffolding
# ---------------------------------------------------------------------------


def _line_hash_suppressed(
    lines: list[str], lineno: int, rule_id: str
) -> tuple[bool, str | None]:
    """Return ``(suppressed, justification)`` for a ``#``-comment directive on the
    finding's own line or the comment-only line directly above it."""
    for check_line in (lineno, lineno - 1):
        if check_line < 1 or check_line > len(lines):
            continue
        raw = lines[check_line - 1]
        if check_line == lineno - 1 and raw.lstrip()[:1] != "#":
            # A trailing inline directive on a content line must not absorb the
            # finding on the following line.
            continue
        justification = _match_hash_directive(raw, rule_id)
        if justification is not None:
            return True, justification
    return False, None


def _is_generated_artifact(rel: str) -> bool:
    """True for a committed ``pkl eval`` output that should never carry a
    leftover scaffold placeholder — ``atlan.yaml`` / ``app.yaml`` and anything
    under ``app/generated/``."""
    return rel in ("atlan.yaml", "app.yaml") or rel.startswith("app/generated/")


def scan_placeholders(root: Path, paths: list[Path], *, rule_id: str) -> list[Finding]:
    """Flag unresolved scaffold placeholder tokens in generated artifacts.

    Formerly K009. The check now reports under P074 (``app_identity``), which
    passes its own *rule_id*: an unrendered ``{app_name}`` is a name that is not
    the derived one. It stays here because it shares this module's artifact
    discovery and ``#``-directive handling.

    *paths* are the files the runner kept after ``--exclude``; only those among
    :func:`discover`'s artifacts are read, and the scan runs only when
    ``contract/app.pkl`` is one of them.
    """
    artifacts = {p.resolve() for p in discover(root)}
    present: set[str] = set()
    for p in paths:
        if p.resolve() not in artifacts:
            continue
        try:
            present.add(p.relative_to(root).as_posix())
        except ValueError:
            continue
    if "contract/app.pkl" not in present:
        return []
    findings: list[Finding] = []
    for rel in sorted(present):
        if "__pycache__" in rel or not _is_generated_artifact(rel):
            continue
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            # ``app/generated/`` can hold non-text blobs (e.g. a stray binary or
            # .DS_Store); skip them rather than crash the whole suite run.
            continue
        lines = text.splitlines()
        is_yaml = rel.endswith(_YAML_EXTENSIONS)
        for i, line in enumerate(lines, start=1):
            # K009 targets scaffold *values*. A token inside a YAML ``#``
            # comment is prose — e.g. an explanatory note documenting the
            # runtime URL template ``GET /workflows/v1/manifest?entrypoint={name}``
            # — not an unresolved leftover, so it is never flagged.
            scan_region = line[: yaml_comment_start(line)] if is_yaml else line
            for m in _SCAFFOLD_PLACEHOLDER_RE.finditer(scan_region):
                suppressed, justification = _line_hash_suppressed(lines, i, rule_id)
                findings.append(
                    Finding(
                        rule_id=rule_id,
                        file=rel,
                        line=i,
                        column=m.start() + 1,
                        message=(
                            f"Generated artifact '{rel}' contains the unresolved "
                            f"scaffold placeholder '{m.group(0)}' — the current toolkit "
                            f"renders this to a literal value, so the artifact was "
                            f"generated by an outdated toolkit or a legacy NativeApp.pkl "
                            f"base and is wrong as shipped. Upgrade app-contract-toolkit "
                            f"to the latest version (and migrate to App.pkl if still on "
                            f"NativeApp.pkl), then regenerate with "
                            f"'pkl eval -m . contract/app.pkl'. (Formerly K009.) "
                            f"Suppress with: # conformance: ignore[{rule_id}] <reason>"
                        ),
                        snippet=None,
                        suppressed=suppressed,
                        suppression_justification=justification,
                    )
                )
    return findings


def _scan_e2e_scaffolding(root: Path, present: set[str]) -> list[Finding]:
    """K010 — a single-entrypoint app must ship the generated ``_e2e_base.py``."""
    if "contract/app.pkl" not in present:
        return []
    app_pkl = root / "contract" / "app.pkl"
    try:
        text = app_pkl.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    if _ENTRYPOINTS_RE.search(text):
        # Multi-entrypoint bundle: E2E scaffolding lands per-entrypoint, not at the
        # single-entrypoint _e2e_base.py path — out of scope for K010.
        return []
    if _E2E_BASE_OUTPUT in present:
        return []

    directives = _parse_pkl_directives(text)
    anchor = _amends_line(text)
    suppressed, justification = _make_pkl_finding_suppressed(
        rule_id="K010", line=anchor, directives=directives
    )
    return [
        Finding(
            rule_id="K010",
            file="contract/app.pkl",
            line=anchor,
            column=1,
            message=(
                f"contract/app.pkl exists but the generated E2E scaffolding "
                f"'{_E2E_BASE_OUTPUT}' is missing. The toolkit emits it for every "
                f"single-entrypoint app; regenerate with "
                f"'pkl eval -m . contract/app.pkl' and commit the result. "
                f"Suppress with: // conformance: ignore[K010] <reason>"
            ),
            snippet=None,
            suppressed=suppressed,
            suppression_justification=justification,
        )
    ]


# ---------------------------------------------------------------------------
# Scan API
# ---------------------------------------------------------------------------


def scan_all(paths: list[Path], root: Path) -> list[Finding]:
    """Run the K003–K010 generated-artifact / toolkit rules over *paths*.

    ``paths`` is the post-exclusion discovery list; membership gates each rule so
    excluding ``contract/`` disables the whole check for a repo.
    """
    present: set[str] = set()
    for p in paths:
        try:
            present.add(p.relative_to(root).as_posix())
        except ValueError:
            continue
    baseline = load_baseline()
    findings: list[Finding] = []
    findings.extend(_scan_lock_drift(root, present))
    findings.extend(_scan_missing_outputs(root, present))
    findings.extend(_scan_banners(root, present))
    findings.extend(_scan_toolkit_dependency(root, present, baseline))
    findings.extend(_scan_e2e_scaffolding(root, present))
    return findings


def discover(root: Path) -> list[Path]:
    """Return the contract source + generated artifacts under *root*.

    Only the repo-root ``contract/``, ``atlan.yaml`` / ``app.yaml``, and
    ``app/generated/`` are considered — the app layout — so nested toolkit
    examples in the SDK are never scanned (and APP scope drops them anyway).
    """
    out: list[Path] = []
    contract = root / "contract"
    for name in ("PklProject", "PklProject.deps.json", "app.pkl"):
        candidate = contract / name
        if candidate.is_file():
            out.append(candidate)
    for name in ("atlan.yaml", "app.yaml"):
        candidate = root / name
        if candidate.is_file():
            out.append(candidate)
    generated = root / "app" / "generated"
    if generated.is_dir():
        out.extend(p for p in sorted(generated.rglob("*")) if p.is_file())
    return out


main = make_cli_main(
    scan_all=scan_all,
    description=(
        "K003/K004/K005 generated-artifact freshness: flag a stale Pkl lock "
        "(PklProject vs PklProject.deps.json), missing generated outputs, or a "
        "generated artifact whose provenance banner has been stripped (BLDX-1414)."
    ),
    discover=discover,
    default_scan_paths=(".",),
    default_tool_version=TOOL_VERSION,
)
"""CLI entry point for the generated-artifact freshness check."""


if __name__ == "__main__":
    sys.exit(main())
