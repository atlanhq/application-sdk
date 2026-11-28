#!/usr/bin/env python3
"""Org-wide census of app-contract-toolkit consumers (FND-5545).

Answers one question for every repo in the org: which toolkit base do its Pkl
contracts resolve to? Every gate of the "Contract toolkit 1.0: App.pkl only"
project ("zero active legacy", "every repo on 1.0.0") is a result of this scan,
so it has to be reproducible by anyone with one command:

    uv run python .github/scripts/pkl_census.py
    uv run python .github/scripts/pkl_census.py --diff-baseline

Stages:
  1. enumerate  ``gh repo list atlanhq`` plus the org's reported repo counts, so
                the report can state the visibility gap.
  2. tree scan  one ``git/trees/HEAD?recursive=1`` per repo; keeps ``*.pkl`` and
                ``PklProject*``. Empty, errored and truncated trees are recorded.
  3. fetch      every kept blob, batched through GraphQL.
  4. parse      a string-aware header parser: a ``//`` inside ``package://`` is
                not a comment.
  5. resolve    ``amends``/``extends`` chains through local files, ``@dep/...``
                through the nearest ``PklProject``, and ``import "M" as X``
                followed by ``(X) { ... }`` as an instance of ``M``.
  6. classify   per repo, by resolved base, never by file name.
  7. cross-check the shipped conformance detectors (K001, K008) over the same
                files, reconciled in both directions.

Every network answer is cached under ``--cache-dir`` (by default a directory
named for today's date), so a scan is resumable and a new day starts clean.
The Markdown report and its JSON twin go to ``--out-dir``, outside the repo by
default: they carry file paths, which must not be committed.

``--diff-baseline`` compares the scan with the committed baseline
(``pkl_census_baseline.json``, 2026-11-27) and lists every repo whose
classification, scope or toolkit version changed. Off-fleet repos are keyed in
the baseline by a hash of their name (see ``record_key``) so the committed
file carries no names beyond the fleet list's.

Scope: "in scope" is the connector-pulse fleet list plus ``atlan-app-template``.
Everything else is off-fleet and reported for information only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import posixpath
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

import _gh

ORG = "atlanhq"
TEMPLATE_REPO = "atlan-app-template"
FLEET_SOURCE = "repos/atlanhq/connector-pulse/contents/src/services/repos.json"
BASELINE_PATH = Path(__file__).resolve().parent / "pkl_census_baseline.json"
REPO_LIST_LIMIT = 5000
BLOB_BATCH = 50
WORKERS = 6

TOOLKIT_PACKAGE = "app-contract-toolkit"
CANONICAL_HOST = "atlanhq.github.io/application-sdk/contracts/app-contract-toolkit"
ARCHIVED_HOST = "atlanhq.github.io/app-contract-toolkit/app-contract-toolkit"
APP_BASE = "App.pkl"
LEGACY_MODULES = frozenset(
    {
        "NativeApp.pkl",
        "NativeAppBundle.pkl",
        "Config.pkl",
        "Credential.pkl",
        "Renderers.pkl",
    }
)
# K001's own definition of a legacy amend, used for the reconciliation.
K001_MODULES = frozenset({"NativeApp.pkl", "NativeAppBundle.pkl"})

# Repo-level classifications.
APP_PKL = "app-pkl"
LEGACY = "legacy"
MIXED = "mixed"
TOOLKIT_SOURCE = "toolkit-source"
NO_TOOLKIT_BASE = "toolkit-dep-no-base"
NOT_APP_CONTRACT = "not-app-contract"
NO_PKL = "no-pkl"
UNKNOWN = "unknown"

IN_SCOPE = "in-scope"
OFF_FLEET = "off-fleet"

_REPO_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
_SHA = re.compile(r"^[0-9a-f]{40}$")

JSON = _gh.JSON
JsonObj = dict[str, JSON]


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def strip_comments(text: str) -> str:
    """Drop ``//`` and ``/* */`` comments, leaving string literals intact.

    Handles ``"..."`` and ``\"\"\"...\"\"\"`` strings with backslash escapes, which
    is all a module header uses. Newlines inside a block comment are kept so
    line numbers survive.
    """
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text.startswith('"""', i):
            end = text.find('"""', i + 3)
            end = n if end < 0 else end + 3
            out.append(text[i:end])
            i = end
            continue
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] not in '"\n':
                j += 2 if text[j] == "\\" else 1
            j = min(j + 1, n)
            out.append(text[i:j])
            i = j
            continue
        if text.startswith("//", i):
            nl = text.find("\n", i)
            i = n if nl < 0 else nl
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            out.append("\n" * text.count("\n", i, end))
            i = end
            continue
        out.append(c)
        i += 1
    return "".join(out)


_AMENDS = re.compile(r'^\s*(?:amends|extends)\s+"([^"]+)"', re.M)
_IMPORT = re.compile(r'^\s*import\*?\s+"([^"]+)"(?:\s+as\s+(\w+))?', re.M)
_IMPORT_EXPR = re.compile(r'\bimport\*?\(\s*"([^"]+)"\s*\)')
_DEP_URI = re.compile(
    r'\[\s*"([^"]+)"\s*\]\s*(?:=\s*new\s*\w*\s*)?\{[^}]*?\buri\s*=\s*"([^"]+)"', re.S
)
_DEP_LOCAL = re.compile(r'\[\s*"([^"]+)"\s*\]\s*=\s*import\(\s*"([^"]+)"\s*\)')
_PACKAGE_BLOCK = re.compile(r"\bpackage\s*\{(.*?)\n\}", re.S)
_PACKAGE_NAME = re.compile(r'\bname\s*=\s*"([^"]+)"')


@dataclass(frozen=True)
class PklHeader:
    """What a ``.pkl`` file amends and imports."""

    amends: str | None
    imports: tuple[str, ...]
    # Imports used as ``(X) { ... }``: the file builds an instance of them.
    instantiated: tuple[str, ...]


def parse_header(text: str) -> PklHeader:
    clean = strip_comments(text)
    amends = _AMENDS.search(clean)
    imports: set[str] = set()
    instantiated: set[str] = set()
    for m in _IMPORT.finditer(clean):
        ref, alias = m.group(1), m.group(2)
        imports.add(ref)
        # Pkl's default import name is the module's file stem.
        name = alias or posixpath.basename(ref).removesuffix(".pkl")
        if re.search(rf"\(\s*{re.escape(name)}\s*\)\s*\{{", clean):
            instantiated.add(ref)
    imports.update(m.group(1) for m in _IMPORT_EXPR.finditer(clean))
    return PklHeader(
        amends=amends.group(1) if amends else None,
        imports=tuple(sorted(imports)),
        instantiated=tuple(sorted(instantiated)),
    )


@dataclass(frozen=True)
class PklProject:
    """A ``PklProject``: its dependencies and, for a package, its name."""

    deps: Mapping[str, str]  # dependency name -> package URI (or "local:<path>")
    package_name: str | None


def parse_pkl_project(text: str) -> PklProject:
    clean = strip_comments(text)
    deps: dict[str, str] = {m.group(1): m.group(2) for m in _DEP_URI.finditer(clean)}
    deps.update({m.group(1): f"local:{m.group(2)}" for m in _DEP_LOCAL.finditer(clean)})
    block = _PACKAGE_BLOCK.search(clean)
    name = _PACKAGE_NAME.search(block.group(1)) if block else None
    return PklProject(deps=deps, package_name=name.group(1) if name else None)


def toolkit_source(uri: str) -> str:
    if CANONICAL_HOST in uri:
        return "canonical"
    if ARCHIVED_HOST in uri:
        return "archived-repo"
    return "other"


def uri_version(uri: str) -> str | None:
    m = re.search(r"@([^#/\s\"]+)(?:#|$)", uri)
    return m.group(1) if m else None


def is_toolkit_uri(uri: str) -> bool:
    return f"/{TOOLKIT_PACKAGE}@" in uri


# ---------------------------------------------------------------------------
# Resolution and classification
# ---------------------------------------------------------------------------


@dataclass
class RepoFacts:
    """The parsed Pkl files of one repo, keyed by repo-relative path."""

    headers: dict[str, PklHeader] = field(default_factory=dict[str, PklHeader])
    projects: dict[str, PklProject] = field(default_factory=dict[str, PklProject])


def facts_from_files(files: Mapping[str, str]) -> RepoFacts:
    facts = RepoFacts()
    for path, text in files.items():
        if posixpath.basename(path) == "PklProject":
            facts.projects[posixpath.dirname(path)] = parse_pkl_project(text)
        elif path.endswith(".pkl"):
            facts.headers[path] = parse_header(text)
    return facts


def _project_of(facts: RepoFacts, path: str) -> PklProject | None:
    d = posixpath.dirname(path)
    while True:
        if d in facts.projects:
            return facts.projects[d]
        if not d:
            return None
        d = posixpath.dirname(d)


def toolkit_module(facts: RepoFacts, path: str, ref: str) -> str | None:
    """The toolkit module *ref* names, or ``None`` when it names something else.

    ``@dep/M.pkl`` is a toolkit module when the nearest ``PklProject`` maps
    ``dep`` to an app-contract-toolkit package; ``package://…@v#/M.pkl`` when
    the URI is one.
    """
    m = re.match(r"@([\w.-]+)/(.+)$", ref)
    if m:
        project = _project_of(facts, path)
        uri = project.deps.get(m.group(1), "") if project else ""
        return posixpath.basename(m.group(2)) if is_toolkit_uri(uri) else None
    if ref.startswith("package://") and is_toolkit_uri(ref) and "#" in ref:
        return posixpath.basename(ref.split("#", 1)[1])
    return None


def _local(path: str, ref: str) -> str | None:
    if ref.startswith(("@", "pkl:", "modulepath:")) or "://" in ref:
        return None
    return posixpath.normpath(posixpath.join(posixpath.dirname(path), ref))


def resolved_base(
    facts: RepoFacts, path: str, seen: frozenset[str] = frozenset()
) -> str | None:
    """The toolkit module *path* ultimately amends, through local chains.

    A file with no ``amends`` that instantiates exactly one toolkit import as
    ``(X) { … }`` resolves to that module.
    """
    header = facts.headers.get(path)
    if header is None or path in seen:
        return None
    if header.amends is None:
        mods = {toolkit_module(facts, path, r) for r in header.instantiated} - {None}
        return next(iter(mods)) if len(mods) == 1 else None
    module = toolkit_module(facts, path, header.amends)
    if module is not None:
        return module
    local = _local(path, header.amends)
    if local is not None:
        return resolved_base(facts, local, seen | {path})
    return None


def legacy_imports(facts: RepoFacts, path: str) -> set[str]:
    header = facts.headers[path]
    mods = {toolkit_module(facts, path, ref) for ref in header.imports}
    return {m for m in mods if m in LEGACY_MODULES}


@dataclass
class Classification:
    classification: str
    bases: list[str]
    toolkit_source: str | None
    toolkit_version: str | None
    k001_shape: bool  # a file resolves to NativeApp/NativeAppBundle


def classify(facts: RepoFacts) -> Classification:
    """Classify one repo by what its files resolve to, never by file name."""
    if not facts.headers and not facts.projects:
        return Classification(NO_PKL, [], None, None, False)
    bases = {b for p in facts.headers if (b := resolved_base(facts, p))}
    imports = set().union(*(legacy_imports(facts, p) for p in facts.headers))
    toolkit_projects = {
        d: uri
        for d, proj in facts.projects.items()
        for uri in proj.deps.values()
        if is_toolkit_uri(uri)
    }
    source = version = None
    if toolkit_projects:
        main = "contract" if "contract" in toolkit_projects else min(toolkit_projects)
        source = toolkit_source(toolkit_projects[main])
        version = uri_version(toolkit_projects[main])
    k001 = bool(bases & K001_MODULES)
    if any(p.package_name == TOOLKIT_PACKAGE for p in facts.projects.values()):
        cls = TOOLKIT_SOURCE
    elif not toolkit_projects and not bases:
        cls = NOT_APP_CONTRACT
    elif (bases & LEGACY_MODULES or imports) and APP_BASE in bases:
        cls = MIXED
    elif bases & LEGACY_MODULES or imports:
        cls = LEGACY
    elif APP_BASE in bases:
        cls = APP_PKL
    else:
        cls = NO_TOOLKIT_BASE
    return Classification(cls, sorted(bases), source, version, k001)


# ---------------------------------------------------------------------------
# Records, baseline and diff
# ---------------------------------------------------------------------------


@dataclass
class RepoRecord:
    """One repo in the census; the committed baseline holds these, minus nothing.

    Deliberately carries no file paths, owners or descriptions: the baseline is
    committed, and paths can name partners.
    """

    scope: str
    archived: bool
    classification: str
    bases: list[str]
    toolkit_source: str | None
    toolkit_version: str | None


def record_key(name: str, scope: str) -> str:
    """In-scope repos by name; off-fleet repos by a short hash of the name.

    Off-fleet names are not needed to answer the project's questions, and some
    could name a customer or partner. The hash still lets ``--diff-baseline``
    match an off-fleet repo across scans.
    """
    if scope == IN_SCOPE:
        return name
    return "sha256:" + hashlib.sha256(name.encode()).hexdigest()[:16]


@dataclass
class DiffResult:
    changed: list[tuple[str, str, str]]  # (label, field, "old -> new")
    added: list[tuple[str, str]]  # (label, classification)
    removed: list[tuple[str, str]]  # (key, baseline classification)
    unknown: list[str]  # live scan could not read the repo


def diff_records(
    baseline: Mapping[str, RepoRecord],
    live: Mapping[str, RepoRecord],
    labels: Mapping[str, str],
) -> DiffResult:
    """Compare a live scan with the baseline, key by key.

    A repo the live scan could not read is ``unknown``, never "lost its
    contract": a rate-limited tree must not read as a migration.
    """
    result = DiffResult([], [], [], [])
    for key in sorted(set(baseline) | set(live)):
        label = labels.get(key, key)
        old, new = baseline.get(key), live.get(key)
        if new is not None and new.classification == UNKNOWN:
            result.unknown.append(label)
        elif old is None and new is not None:
            if new.classification != NO_PKL:
                result.added.append((label, new.classification))
        elif new is None and old is not None:
            if old.classification != NO_PKL:
                result.removed.append((key, old.classification))
        elif old is not None and new is not None:
            for fld in ("classification", "scope", "archived", "toolkit_version"):
                a, b = getattr(old, fld), getattr(new, fld)
                if a != b:
                    result.changed.append((label, fld, f"{a} -> {b}"))
    return result


def load_baseline(path: Path) -> dict[str, RepoRecord]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {k: RepoRecord(**v) for k, v in data["repos"].items()}


# ---------------------------------------------------------------------------
# GitHub stages (all through _gh; cached on disk)
# ---------------------------------------------------------------------------


def _obj(value: JSON) -> JsonObj:
    return value if isinstance(value, dict) else {}


def _cached_json(path: Path, fetch: Callable[[], JSON]) -> JSON:
    if path.exists():
        cached: JSON = json.loads(path.read_text(encoding="utf-8"))
        return cached
    value = fetch()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return value


def enumerate_repos(cache: Path) -> list[JsonObj]:
    fields = "name,isArchived,isEmpty,visibility,pushedAt"
    listing = _cached_json(
        cache / "repos.json",
        lambda: _gh.gh_json(
            ["repo", "list", ORG, "--limit", str(REPO_LIST_LIMIT), "--json", fields]
        ),
    )
    repos = [_obj(r) for r in listing] if isinstance(listing, list) else []
    if len(repos) >= REPO_LIST_LIMIT:
        print(f"::warning::repo list hit --limit {REPO_LIST_LIMIT}; raise it")
    return [r for r in repos if isinstance(r.get("name"), str)]


def org_counts(cache: Path) -> JsonObj:
    def fetch() -> JSON:
        try:
            return _gh.gh_json(["api", f"orgs/{ORG}"])
        except _gh.GhError as exc:
            return {"error": str(exc)[:200]}

    org = _obj(_cached_json(cache / "org.json", fetch))
    return {
        k: org.get(k)
        for k in ("public_repos", "owned_private_repos", "total_private_repos")
    }


def fleet_names(cache: Path, fleet_file: Path | None) -> set[str]:
    if fleet_file is not None:
        raw: JSON = json.loads(fleet_file.read_text(encoding="utf-8"))
    else:
        raw = _cached_json(
            cache / "fleet.json",
            lambda: _gh.gh_json(
                ["api", FLEET_SOURCE, "-H", "Accept: application/vnd.github.raw"]
            ),
        )
    if not isinstance(raw, list) or not raw:
        raise SystemExit("fleet list is empty or not a JSON list")
    names = {str(_obj(e).get("repo", "")).split("/")[-1] for e in raw}
    return (names - {""}) | {TEMPLATE_REPO}


def wanted(path: str) -> bool:
    """The 2026-11-27 filter: ``*.pkl`` or a basename starting ``PklProject``."""
    return path.endswith(".pkl") or posixpath.basename(path).startswith("PklProject")


def _safe_path(path: str) -> bool:
    parts = path.split("/")
    return not path.startswith("/") and ".." not in parts and "" not in parts


def scan_tree(cache: Path, repo: JsonObj) -> JsonObj:
    """One recursive tree read.

    Status is ok, truncated, empty, no-default-tree or error.
    """
    name = str(repo["name"])
    dest = cache / "trees" / f"{name}.json"
    if dest.exists():
        cached = _obj(json.loads(dest.read_text(encoding="utf-8")))
        if cached.get("status") != "error":
            return cached
    result: JsonObj
    if repo.get("isEmpty"):
        result = {"status": "empty", "paths": []}
    else:
        try:
            tree = _obj(
                _gh.gh_json(["api", f"repos/{ORG}/{name}/git/trees/HEAD?recursive=1"])
            )
            entries = tree.get("tree")
            blobs: list[JSON] = [
                {"path": e["path"], "sha": e["sha"]}
                for e in (entries if isinstance(entries, list) else [])
                if isinstance(e, dict)
                and e.get("type") == "blob"
                and isinstance(e.get("path"), str)
                and wanted(str(e["path"]))
            ]
            status = "truncated" if tree.get("truncated") else "ok"
            result = {"status": status, "paths": blobs}
        except _gh.GhError as exc:
            if exc.status == 409 or "empty" in exc.stderr.lower():
                result = {"status": "empty", "paths": []}
            elif exc.status == 404:
                # A listed, non-empty repo whose HEAD has no tree: the default
                # branch was wiped. Nothing to scan, but not a read failure.
                result = {"status": "no-default-tree", "paths": []}
            else:
                result = {"status": "error", "error": str(exc)[:200], "paths": []}
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(result), encoding="utf-8")
    return result


_BLOB_QUERY = (
    "query($owner: String!, $name: String!, {vars}) {{ repository(owner: $owner, "
    "name: $name) {{ {fields} }} }}"
)


def fetch_blobs(cache: Path, name: str, paths: list[JsonObj]) -> tuple[int, int]:
    """Fetch every kept blob into ``files/<repo>/<path>``; (fetched, failed)."""
    root = cache / "files" / name
    valid = [
        p
        for p in paths
        if _safe_path(str(p.get("path"))) and _SHA.match(str(p.get("sha")))
    ]
    todo = [p for p in valid if not (root / str(p["path"])).exists()]
    done = len(valid) - len(todo)
    failed = len(paths) - len(valid)
    for i in range(0, len(todo), BLOB_BATCH):
        chunk = todo[i : i + BLOB_BATCH]
        query = _BLOB_QUERY.format(
            vars=", ".join(f"$o{j}: GitObjectID!" for j in range(len(chunk))),
            fields=" ".join(
                f"b{j}: object(oid: $o{j}) {{ ... on Blob {{ text isTruncated }} }}"
                for j in range(len(chunk))
            ),
        )
        args = ["api", "graphql", "-f", f"query={query}", "-f", f"owner={ORG}"]
        args += ["-f", f"name={name}"]
        for j, p in enumerate(chunk):
            args += ["-f", f"o{j}={p['sha']}"]
        try:
            answer = _gh.gh_json(args)
        except _gh.GhError as exc:
            # Counted as failed: the repo reads as unknown, and a re-run with
            # the same cache fetches only what is still missing.
            print(f"::warning::blob fetch for {name} failed: {str(exc)[:200]}")
            failed += len(chunk)
            continue
        repo = _obj(_obj(_obj(answer).get("data")).get("repository"))
        for j, p in enumerate(chunk):
            blob = _obj(repo.get(f"b{j}"))
            text = blob.get("text")
            if not isinstance(text, str) or blob.get("isTruncated"):
                failed += 1
                continue
            dest = root / str(p["path"])
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
            done += 1
    return done, failed


def read_files(cache: Path, name: str) -> dict[str, str]:
    root = cache / "files" / name
    if not root.is_dir():
        return {}
    return {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8", errors="replace")
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


# ---------------------------------------------------------------------------
# Detector cross-check
# ---------------------------------------------------------------------------


@dataclass
class Reconciliation:
    rule: str
    detector: list[str]
    census: list[str]

    @property
    def census_only(self) -> list[str]:
        return sorted(set(self.census) - set(self.detector))

    @property
    def detector_only(self) -> list[str]:
        return sorted(set(self.detector) - set(self.census))


def run_detectors(cache: Path, repos: Iterable[str]) -> dict[str, set[str]] | None:
    """Repos the shipped K001 and K008 detectors flag, or ``None`` if the
    conformance package is not importable."""
    # Imported here: the conformance workspace package is optional for the
    # scan itself, and the cross-check is skipped without it.
    try:
        from conformance.suite.checks import (  # noqa: PLC0415
            generated_freshness as gf,
        )
        from conformance.suite.checks._toolkit_baseline import (  # noqa: PLC0415
            load_baseline as load_toolkit_baseline,
        )
        from conformance.suite.checks.legacy_contract._scan import (  # noqa: PLC0415
            discover,
            scan_text,
        )
    except ImportError:
        return None
    toolkit = load_toolkit_baseline()
    flagged: dict[str, set[str]] = {"K001": set(), "K008": set()}
    for name in repos:
        root = cache / "files" / name
        if not root.is_dir():
            continue
        for path in discover(root):
            rel = path.relative_to(root).as_posix()
            text = path.read_text(encoding="utf-8", errors="replace")
            if any(f.rule_id == "K001" for f in scan_text(text, rel)):
                flagged["K001"].add(name)
        present = {p.relative_to(root).as_posix() for p in root.rglob("*")}
        findings = gf._scan_toolkit_dependency(root, present, toolkit)
        if any(f.rule_id == "K008" for f in findings):
            flagged["K008"].add(name)
    return flagged


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _count_table(rows: Mapping[str, RepoRecord], title: str) -> list[str]:
    counts = Counter((r.classification, r.archived) for r in rows.values())
    classes = sorted({c for c, _ in counts})
    lines = [f"### {title}", "", "| Classification | Active | Archived |", "|--|--|--|"]
    lines += [f"| {c} | {counts[(c, False)]} | {counts[(c, True)]} |" for c in classes]
    return [*lines, ""]


def render_markdown(report: JsonObj, records: Mapping[str, RepoRecord]) -> str:
    cov = _obj(report["coverage"])
    org = _obj(cov["org_reported"])
    lines = [
        f"# Pkl contract census, {report['scan_date']}",
        "",
        "## Coverage",
        "",
        f"* Repos enumerated (visible to this token): {cov['repos_enumerated']}",
        f"* Org reports: {org.get('public_repos', 'unknown')} public, "
        f"{org.get('owned_private_repos', 'unknown')} private owned",
        f"* Visibility gap (not scanned): {cov['visibility_gap']}",
        f"* Trees: {cov['tree_status']}",
        f"* Repos with Pkl: {cov['repos_with_pkl']}; Pkl files fetched: "
        f"{cov['pkl_files_fetched']}, failed: {cov['pkl_files_failed']}",
        f"* Errored: {', '.join(map(str, _list(cov['errored']))) or 'none'}",
        f"* Default branch has no tree (wiped): "
        f"{', '.join(map(str, _list(cov['no_default_tree']))) or 'none'}",
        f"* Blob fetch incomplete (classified unknown): "
        f"{', '.join(map(str, _list(cov['fetch_incomplete']))) or 'none'}",
        f"* Truncated (partial scan): "
        f"{', '.join(map(str, _list(cov['truncated']))) or 'none'}",
        "* Scope: default branch HEAD only",
        "",
        "## Classification",
        "",
    ]
    pkl = {k: r for k, r in records.items() if r.classification != NO_PKL}
    lines += _count_table(pkl, "Org-wide (repos with Pkl)")
    lines += _count_table(
        {k: r for k, r in records.items() if r.scope == IN_SCOPE},
        "In scope (fleet list + atlan-app-template)",
    )
    not_app = sorted(
        f"{k} ({r.classification}, {r.toolkit_version})"
        for k, r in records.items()
        if r.scope == IN_SCOPE and r.classification in (LEGACY, MIXED, NO_TOOLKIT_BASE)
    )
    lines += ["In-scope repos not on App.pkl:", ""]
    lines += [f"* {x}" for x in not_app] or ["* none"]
    versions = Counter(
        r.toolkit_version
        for r in records.values()
        if r.scope == IN_SCOPE and r.toolkit_version
    )
    lines += [
        "",
        "In-scope toolkit versions: "
        + ", ".join(
            f"{v} x{n}"
            for v, n in sorted(versions.items(), key=lambda kv: _vkey(kv[0]))
        ),
        "",
        "## Detector reconciliation",
        "",
    ]
    recon = report.get("reconciliation")
    if not isinstance(recon, list):
        lines.append("Skipped: the conformance package is not importable.")
    for item in recon if isinstance(recon, list) else []:
        r = _obj(item)
        lines.append(
            f"* {r['rule']}: detector {len(_list(r['detector']))} repos, census "
            f"{len(_list(r['census']))}. Census only: "
            f"{', '.join(map(str, _list(r['census_only']))) or 'none'}. Detector only: "
            f"{', '.join(map(str, _list(r['detector_only']))) or 'none'}."
        )
    diff = report.get("diff")
    if isinstance(diff, dict):
        lines += ["", f"## Changes since the baseline ({diff['baseline_date']})", ""]
        for heading, key in (
            ("Changed", "changed"),
            ("New", "added"),
            ("Gone", "removed"),
            ("Unknown (could not read)", "unknown"),
        ):
            entries = _list(diff[key])
            lines.append(f"**{heading}** ({len(entries)})")
            lines += [f"* {' | '.join(map(str, _list(e) or [e]))}" for e in entries]
            lines.append("")
    return "\n".join(lines) + "\n"


def _list(value: JSON) -> list[JSON]:
    return value if isinstance(value, list) else []


def _vkey(version: str) -> list[int]:
    return [int(x) if x.isdigit() else 0 for x in version.split(".")]


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------


def _today() -> str:
    return dt.datetime.now(dt.UTC).date().isoformat()


def run_census(
    cache: Path, fleet_file: Path | None
) -> tuple[JsonObj, dict[str, RepoRecord], dict[str, str]]:
    repos = enumerate_repos(cache)
    org = org_counts(cache)
    fleet = fleet_names(cache, fleet_file)
    for r in repos:
        if not _REPO_NAME.match(str(r["name"])):
            raise SystemExit(f"unexpected repo name {r['name']!r}")
    with ThreadPoolExecutor(WORKERS) as pool:
        trees = dict(
            zip(
                (str(r["name"]) for r in repos),
                pool.map(lambda r: scan_tree(cache, r), repos),
            )
        )
    with_pkl = {n: t for n, t in trees.items() if _list(t.get("paths"))}
    with ThreadPoolExecutor(WORKERS) as pool:
        fetched = list(
            pool.map(
                lambda item: fetch_blobs(
                    cache, item[0], [_obj(p) for p in _list(item[1]["paths"])]
                ),
                with_pkl.items(),
            )
        )
    archived = {str(r["name"]): bool(r.get("isArchived")) for r in repos}
    # A repo whose tree or blobs could not be read is unknown, not classified
    # on a partial file set.
    incomplete = {n for n, (_, failed) in zip(with_pkl, fetched) if failed}
    classified = {
        n: classify(facts_from_files(read_files(cache, n)))
        for n, t in trees.items()
        if t.get("status") != "error" and n not in incomplete
    }
    records: dict[str, RepoRecord] = {}
    labels: dict[str, str] = {}
    for name in sorted(set(trees) | fleet):
        scope = IN_SCOPE if name in fleet else OFF_FLEET
        c = classified.get(name, Classification(UNKNOWN, [], None, None, False))
        if c.classification == NO_PKL and scope == OFF_FLEET:
            continue
        key = record_key(name, scope)
        labels[key] = name
        records[key] = RepoRecord(
            scope=scope,
            archived=archived.get(name, False),
            classification=c.classification,
            bases=c.bases,
            toolkit_source=c.toolkit_source,
            toolkit_version=c.toolkit_version,
        )
    statuses = Counter(str(t.get("status")) for t in trees.values())
    visible = len(repos)
    pub, priv = org.get("public_repos"), org.get("owned_private_repos")
    gap: JSON = (
        pub + priv - visible
        if isinstance(pub, int) and isinstance(priv, int)
        else "unknown (org counts unavailable)"
    )

    def with_status(status: str) -> list[JSON]:
        return [n for n, t in sorted(trees.items()) if t.get("status") == status]

    not_visible: list[JSON] = [n for n in sorted(fleet - set(trees))]
    tree_status: JsonObj = {k: v for k, v in sorted(statuses.items())}
    coverage: JsonObj = {
        "repos_enumerated": visible,
        "org_reported": org,
        "visibility_gap": gap,
        "tree_status": tree_status,
        "errored": with_status("error"),
        "no_default_tree": with_status("no-default-tree"),
        "truncated": with_status("truncated"),
        "repos_with_pkl": len(with_pkl),
        "pkl_files_fetched": sum(d for d, _ in fetched),
        "pkl_files_failed": sum(f for _, f in fetched),
        "fleet_repos_in_scope": len(fleet),
        "fleet_repos_not_visible": not_visible,
        "fetch_incomplete": [n for n in sorted(incomplete)],
    }
    report: JsonObj = {
        "scan_date": _today(),
        "org": ORG,
        "coverage": coverage,
    }
    detected = run_detectors(cache, with_pkl)
    if detected is not None:
        census_k001 = sorted(
            n for n in with_pkl if n in classified and classified[n].k001_shape
        )
        census_k008 = sorted(
            n for n in with_pkl if _contract_source(cache, n) == "archived-repo"
        )
        report["reconciliation"] = [
            _recon_json(Reconciliation("K001", sorted(detected["K001"]), census_k001)),
            _recon_json(Reconciliation("K008", sorted(detected["K008"]), census_k008)),
        ]
    return report, records, labels


def _contract_source(cache: Path, name: str) -> str | None:
    """Toolkit source of ``contract/PklProject`` only: K008's own scope."""
    path = cache / "files" / name / "contract" / "PklProject"
    if not path.is_file():
        return None
    uris = [
        u
        for u in parse_pkl_project(path.read_text(encoding="utf-8")).deps.values()
        if is_toolkit_uri(u)
    ]
    return toolkit_source(uris[0]) if uris else None


def _recon_json(r: Reconciliation) -> JsonObj:
    return {
        "rule": r.rule,
        "detector": list(r.detector),
        "census": list(r.census),
        "census_only": list(r.census_only),
        "detector_only": list(r.detector_only),
    }


def _diff_json(diff: DiffResult, baseline_date: str) -> JsonObj:
    return {
        "baseline_date": baseline_date,
        "changed": [list(c) for c in diff.changed],
        "added": [list(a) for a in diff.added],
        "removed": [list(r) for r in diff.removed],
        "unknown": list(diff.unknown),
    }


def main(argv: list[str] | None = None) -> int:
    today = _today()
    default_cache = Path.home() / ".cache" / "atlan-pkl-census" / today
    parser = argparse.ArgumentParser(
        description="Org-wide census of app-contract-toolkit consumers."
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=default_cache,
        help="resumable cache; a new directory means a clean scan",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="where census.md and census.json go (default: the cache dir)",
    )
    parser.add_argument(
        "--fleet-file",
        type=Path,
        default=None,
        help="local connector-pulse repos.json instead of reading it from GitHub",
    )
    parser.add_argument(
        "--diff-baseline",
        action="store_true",
        help="list every repo whose classification changed since the baseline",
    )
    parser.add_argument("--baseline", type=Path, default=BASELINE_PATH)
    parser.add_argument(
        "--write-baseline",
        type=Path,
        default=None,
        help="write this scan's records as a new baseline file",
    )
    args = parser.parse_args(argv)

    report, records, labels = run_census(args.cache_dir, args.fleet_file)
    if args.diff_baseline:
        base_doc = _obj(json.loads(args.baseline.read_text(encoding="utf-8")))
        diff = diff_records(load_baseline(args.baseline), records, labels)
        report["diff"] = _diff_json(diff, str(base_doc.get("scan_date")))
    report["repos"] = {labels[k]: asdict(r) for k, r in sorted(records.items())}
    out = args.out_dir or args.cache_dir
    out.mkdir(parents=True, exist_ok=True)
    (out / "census.json").write_text(
        json.dumps(report, indent=1) + "\n", encoding="utf-8"
    )
    markdown = render_markdown(report, records)
    (out / "census.md").write_text(markdown, encoding="utf-8")
    if args.write_baseline is not None:
        write_baseline(args.write_baseline, report["scan_date"], records)
    print(markdown)
    print(f"Wrote {out / 'census.md'} and {out / 'census.json'}")
    return 0


def summarize(records: Mapping[str, RepoRecord]) -> dict[str, dict[str, int]]:
    """Counts per scope as ``"<classification> (active|archived)" -> n``."""
    out: dict[str, dict[str, int]] = {}
    for r in records.values():
        state = "archived" if r.archived else "active"
        bucket = out.setdefault(r.scope, {})
        label = f"{r.classification} ({state})"
        bucket[label] = bucket.get(label, 0) + 1
    return {s: dict(sorted(c.items())) for s, c in sorted(out.items())}


def write_baseline(
    path: Path, scan_date: JSON, records: Mapping[str, RepoRecord]
) -> None:
    doc = {
        "_comment": (
            "Pkl contract census baseline (FND-5545). Regenerate with "
            ".github/scripts/pkl_census.py --write-baseline. Off-fleet repos are "
            "keyed by a hash of their name; no file paths or owners by design."
        ),
        "scan_date": scan_date,
        "summary": summarize(records),
        "repos": {k: asdict(r) for k, r in sorted(records.items())},
    }
    path.write_text(json.dumps(doc, indent=1, sort_keys=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
