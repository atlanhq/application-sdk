"""Group changed files into review units — deterministically.

Grouping is done in code rather than by a model call, so it costs nothing
and never varies between runs:

- A PR that fits one bundle's budget (`max_files`, `max_diff_tokens`) is one
  bundle: the whole change in one context, the cheapest possible review.
- Otherwise files cluster by their module directory in the reviewed repo's
  layout (`Layout`) — a test file joins the cluster of the source it tests
  (`tests/unit/x/test_y.py` ↔ `application_sdk/x/y.py` for lens, `app/x/y.py`
  for a connector app); in a connector app the contract is one cluster, and so
  are the root build files — and clusters are packed into as few bundles as
  the limits allow.
- No bundle passes `max_files` or `max_diff_tokens`, so no single sub-review
  can blow its context. A file whose diff alone is over `max_diff_tokens` is
  split at hunk boundaries into parts that fit, each a bundle file of its own
  (same path, some of its hunks). A hunk is never split: one hunk that is over
  the limit on its own is the only thing that goes into a bundle over it, alone.
- A file whose diff is longer than the prompt shows in a shared bundle
  (`RENDER_MAX_LINES`) is never cut: it gets a bundle of its own and is shown
  whole (`Bundle.whole`). Cut, its first lines would be read and the rest
  silently omitted, or a guard and its use would land in different reviews.
  The file's size is bounded by `select.select_files`, so a whole one fits the
  context; a bundle that reaches the context ceiling anyway is marked shallow,
  which makes the review incomplete.

Each bundle is reviewed by its own bounded agent with isolated context, so a
large PR degrades into more small reviews, not one huge unstable one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .diff import FileDiff, Hunk
from .llm import estimate_tokens

# The most diff lines a file shows in a bundle shared with other files.
RENDER_MAX_LINES = 600


@dataclass
class Bundle:
    label: str
    files: list[FileDiff] = field(default_factory=list)
    # One file too long for a shared bundle, shown whole (never cut, never capped).
    whole: bool = False

    def render(self, fd: FileDiff) -> str:
        """`fd` as this bundle's prompt shows it: whole in a `whole` bundle, else
        up to `RENDER_MAX_LINES` lines."""
        return fd.render(max_lines=None if self.whole else RENDER_MAX_LINES)

    @property
    def paths(self) -> list[str]:
        return [f.path for f in self.files]

    @property
    def changed_lines(self) -> int:
        return sum(f.additions + f.deletions for f in self.files)

    def diff_tokens(self) -> int:
        return sum(estimate_tokens(f.render()) for f in self.files)


@dataclass(frozen=True)
class Layout:
    """Where a reviewed repo keeps its source, so a file can be clustered with
    the files of its module."""

    # The package directory a module path is taken under: `application_sdk`
    # (lens) or `app` (a connector app).
    source_root: str
    # Directories of tests/ that name a tier or mirror the source root, not a module.
    test_tiers: tuple[str, ...] = ("unit", "integration", "e2e", "functional")
    # A directory reviewed as one cluster (a connector app's Pkl `contract`).
    one_cluster: tuple[str, ...] = ()
    # Root build files (`Dockerfile*`, `pyproject.toml`) cluster together.
    build_cluster: bool = False
    # The source root is a public Python API that other repositories import, so
    # a changed public symbol under it is flagged (`context.public_api`).
    public: bool = False


_BUILD_KEY = "build"


def _module_key(path: str, layout: Layout) -> str:
    """The cluster a file belongs to, in the reviewed repo's layout."""
    p = PurePosixPath(path)
    parts = list(p.parts)
    if parts and parts[0] == "tests":
        # tests/unit/extract/test_tables.py -> extract ; tests/unit/test_main.py -> main
        rest = [x for x in parts[1:-1] if x not in layout.test_tiers]
        stem = p.stem.removeprefix("test_")
        return "/".join(rest) or stem
    if parts and parts[0] == layout.source_root:
        # app/extract/tables.py -> extract ; app/main.py -> main
        return "/".join(parts[1:-1]) or p.stem
    if parts and parts[0] in layout.one_cluster:
        return parts[0]
    if len(parts) >= 3 and parts[0] == ".github":
        return "/".join(parts[:2])
    if (
        layout.build_cluster
        and len(parts) == 1
        and (p.name.startswith("Dockerfile") or p.name == "pyproject.toml")
    ):
        return _BUILD_KEY
    return "/".join(parts[:-1]) or p.stem


def group(
    files: list[FileDiff],
    layout: Layout,
    *,
    max_files: int = 8,
    max_diff_tokens: int = 9000,
) -> list[Bundle]:
    """As few bundles as the limits allow, related files kept together.

    Every bundle pays the static prefix and its own tool loop, and files
    split across bundles lose each other's context — so a PR that fits one
    bundle's budget IS one bundle (measured: a 5-file, 91-line PR had been
    split three ways by a file-count rule). Past that, module clusters are
    packed greedily, in path order, up to the limits."""
    if not files:
        return []
    # Too long to show in a shared bundle: a bundle of its own, shown whole.
    long = [f for f in files if _rendered_lines(f) > RENDER_MAX_LINES]
    whole = [Bundle(f"whole/{f.path}", [f], whole=True) for f in long]
    files = [f for f in files if f not in long]
    if not files:
        return whole
    total = sum(estimate_tokens(f.render()) for f in files)
    if len(files) <= max_files and total <= max_diff_tokens:
        return [Bundle("change", list(files)), *whole]

    by_key: dict[str, Bundle] = {}
    for f in (part for fd in files for part in _parts(fd, max_diff_tokens)):
        key = _module_key(f.path, layout)
        by_key.setdefault(key, Bundle(key)).files.append(f)

    clusters: list[Bundle] = []
    for key in sorted(by_key):
        clusters.extend(_split(by_key[key], max_files, max_diff_tokens))

    out: list[Bundle] = []
    for c in clusters:
        last = out[-1] if out else None
        if (
            last
            and len(last.files) + len(c.files) <= max_files
            and last.diff_tokens() + c.diff_tokens() <= max_diff_tokens
        ):
            last.files.extend(c.files)
            last.label = f"{last.label}+{c.label}"
        else:
            out.append(Bundle(c.label, list(c.files)))
    return out + whole


def _rendered_lines(f: FileDiff) -> int:
    """How many lines the prompt would show for `f` uncapped (hunk headers included)."""
    return sum(1 + len(h.lines) for h in f.hunks)


def _parts(f: FileDiff, max_tokens: int) -> list[FileDiff]:
    """`f` as diffs of consecutive whole hunks, each within `max_tokens`.

    A file within the limit is returned as it is. Over it, hunks are packed in
    order until the next one would pass the limit. A single hunk over the limit
    is a part of its own: a hunk is the smallest unit a comment is placed in,
    and a cut one would lose the context its lines are read against."""
    if len(f.hunks) < 2 or estimate_tokens(f.render()) <= max_tokens:
        return [f]
    groups: list[list[Hunk]] = [[]]
    used = 0
    for h in f.hunks:
        t = estimate_tokens(FileDiff(path=f.path, hunks=[h]).render())
        if groups[-1] and used + t > max_tokens:
            groups.append([])
            used = 0
        groups[-1].append(h)
        used += t
    return [
        FileDiff(
            path=f.path,
            old_path=f.old_path,
            status=f.status,
            is_binary=f.is_binary,
            hunks=hunks,
        )
        for hunks in groups
    ]


def _split(b: Bundle, max_files: int, max_tokens: int) -> list[Bundle]:
    chunks: list[Bundle] = []
    cur = Bundle(b.label)
    cur_tokens = 0
    for f in b.files:
        t = estimate_tokens(f.render())
        if cur.files and (len(cur.files) >= max_files or cur_tokens + t > max_tokens):
            chunks.append(cur)
            cur = Bundle(f"{b.label}#{len(chunks) + 1}")
            cur_tokens = 0
        cur.files.append(f)
        cur_tokens += t
    if cur.files:
        chunks.append(cur)
    return chunks
