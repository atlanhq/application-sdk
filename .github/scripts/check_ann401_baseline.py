#!/usr/bin/env python3
"""Hold ruff's ANN401 (``typing.Any`` in a signature) to a baseline that only shrinks.

Why (FND-4301)
--------------
``Any`` in a parameter or return annotation switches type checking off at the
exact boundary a consumer types against. ``application_sdk`` had ~490 such
sites when ANN401 was enabled, so turning the rule on in ruff's ``select``
would have made every pre-commit run red. Instead this check runs ruff with
``--select ANN401`` over ``application_sdk/`` and compares the count per file
with ``.github/scripts/ann401_baseline.json``:

* a file's count ABOVE its baseline fails: a new ``Any`` in a signature.
  Annotate it with the real type, ``object`` (for a value the function only
  passes on or inspects), a ``TypeVar``, or a ``Protocol``.
* a file's count BELOW its baseline also fails, asking for ``--update``. Slack
  left in the baseline would let a later ``Any`` in the same file through.

The baseline is the only suppression. ruff runs with ``--isolated``, so no
configuration file is read: no ``ignore`` / ``extend-ignore``, no
``per-file-ignores`` / ``extend-per-file-ignores``, no ``exclude``, no nested
``ruff.toml``, and no flake8-annotations option (``allow-star-arg-any``) can
hide a site. ``--ignore-noqa`` does the same for ``# noqa: ANN401``.

The counts are per file, not per site: swapping one ``Any`` for another in the
same file nets zero and passes. The ratchet stops a file from GROWING its
count; review is what catches a like-for-like swap.

Comparing against the PR's own baseline is not enough: a PR could add an
``Any`` and raise the baseline in the same change. So, given ``--base-sha``,
the PR's baseline is also compared with the base revision's, and any file
whose count RISES fails. A file renamed in the PR carries its base count to
the new path. A base revision with no baseline (the PR that introduces it) is
measured instead: ruff runs on the base tree in a temporary ``git worktree``.

A run in which ruff reports no ANN401 is accepted only if ruff still reports
the rule on a canary with a known ``Any`` signature, so a ruff that stopped
reporting ANN401 cannot match an emptied baseline, while a fully paid-down
tree can.

Usage:
    python .github/scripts/check_ann401_baseline.py                  # check (local)
    python .github/scripts/check_ann401_baseline.py --base-sha SHA   # check vs a base (CI: $ANN401_BASELINE_BASE_SHA)
    python .github/scripts/check_ann401_baseline.py --update         # rewrite baseline
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import cast

# Run as a script, so its own directory is sys.path[0] and this resolves. The
# base-revision git handling and the ruff runner are shared, so a fix to them
# reaches every baseline gate (FND-5643).
from _baseline_gate import (
    BaseRevisionError,
    RuffRunError,
    Runner,
    _git,
    base_worktree,
    read_base_baseline,
    renamed_paths,
    ruff_findings,
    run_ruff,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE_REL = ".github/scripts/ann401_baseline.json"
#: Read when ``--base-sha`` is not given, so the pre-commit hook (whose arguments
#: are fixed) is still held to the base revision's baseline in CI's required
#: ``Pre-commit Checks`` job. Empty (a push to main, a local run) means no base
#: comparison.
BASE_SHA_ENV = "ANN401_BASELINE_BASE_SHA"
SOURCE_DIR = "application_sdk"
RULE = "ANN401"
#: ``--isolated`` reads no config, so the target version is passed explicitly.
#: Held equal to ``requires-python`` by the test suite.
TARGET_VERSION = "py311"
#: A signature ANN401 must flag twice (parameter and return).
CANARY = "from typing import Any\n\n\ndef f(x: Any) -> Any:\n    return x\n"
UPDATE_COMMAND = (
    "uv run --frozen python .github/scripts/check_ann401_baseline.py --update"
)

#: Repo-relative file -> ANN401 count.
Counts = dict[str, int]
#: (file, line, column, message) for one finding.
Violation = tuple[str, int, int, str]


def measure(tree: Path = REPO_ROOT) -> tuple[Counts, list[Violation]]:
    """ANN401 findings under ``tree/application_sdk``, counted per file.

    ``--isolated``: no config file can suppress, exclude or re-scope a finding.
    """
    stdout = run_ruff(
        tree, [f"--target-version={TARGET_VERSION}", f"--select={RULE}", SOURCE_DIR]
    )
    return parse_report(stdout, tree)


def parse_report(stdout: str, tree: Path) -> tuple[Counts, list[Violation]]:
    """ruff's ``--output-format=json`` -> per-file counts and the findings."""
    root = tree.resolve()
    violations: list[Violation] = []
    for item in ruff_findings(stdout):
        if item.get("code") != RULE:
            continue
        location = cast("dict[str, int]", item["location"])
        rel = Path(str(item["filename"])).resolve().relative_to(root).as_posix()
        violations.append(
            (rel, location["row"], location["column"], str(item["message"]))
        )
    counts = Counter(file for file, _, _, _ in violations)
    return dict(sorted(counts.items())), sorted(violations)


def ruff_reports_ann401(
    measure_tree: Callable[[Path], tuple[Counts, list[Violation]]] = measure,
) -> bool:
    """Whether ruff, as this check runs it, flags a known ``Any`` signature."""
    with tempfile.TemporaryDirectory(prefix="ann401-canary-") as tmp:
        source = Path(tmp) / SOURCE_DIR
        source.mkdir()
        (source / "canary.py").write_text(CANARY, encoding="utf-8")
        return measure_tree(Path(tmp))[0] == {f"{SOURCE_DIR}/canary.py": 2}


def render_baseline(counts: Mapping[str, int]) -> str:
    return json.dumps(dict(sorted(counts.items())), indent=2) + "\n"


def parse_baseline(text: str) -> Counts:
    loaded: object = json.loads(text)
    if not isinstance(loaded, dict):
        raise ValueError("baseline is not a JSON object")
    doc = cast("dict[object, object]", loaded)
    if not all(
        isinstance(k, str) and isinstance(n, int) and not isinstance(n, bool) and n > 0
        for k, n in doc.items()
    ):
        raise ValueError("baseline is not a file -> positive count map")
    return cast("Counts", doc)


def compare(
    baseline: Mapping[str, int], actual: Mapping[str, int]
) -> tuple[list[str], list[str]]:
    """(counts above the baseline, counts below it), one line per file."""
    above: list[str] = []
    below: list[str] = []
    for file in sorted(baseline.keys() | actual.keys()):
        was, now = baseline.get(file, 0), actual.get(file, 0)
        if now > was:
            above.append(f"{file}: {now} > baseline {was}")
        elif now < was:
            below.append(f"{file}: {now} < baseline {was}")
    return above, below


def raised_since_base(
    base: Mapping[str, int], head: Mapping[str, int], renames: Mapping[str, str]
) -> list[str]:
    """Files whose head-baseline count exceeds the base's (renames carried)."""
    carried: Counter[str] = Counter()
    for file, n in base.items():
        carried[renames.get(file, file)] += n
    return [
        f"{file}: baseline {n} > base revision's {carried.get(file, 0)}"
        for file, n in sorted(head.items())
        if n > carried.get(file, 0)
    ]


def base_tree_counts(
    base_sha: str,
    git: Runner = _git,
    measure_tree: Callable[[Path], tuple[Counts, list[Violation]]] = measure,
) -> Counts:
    """ANN401 on the base revision's own tree, for a base with no baseline."""
    with base_worktree(base_sha, git, "ann401-base-") as tree:
        return measure_tree(tree)[0]


def check_base(
    base_sha: str,
    head: Mapping[str, int],
    git: Runner = _git,
    measure_tree: Callable[[Path], tuple[Counts, list[Violation]]] = measure,
) -> bool:
    """Print and return whether the PR's baseline rises above the base's."""
    try:
        base = read_base_baseline(base_sha, BASELINE_REL, parse_baseline, git)
        source = f"the base revision's {BASELINE_REL}"
        if base is None:
            print(
                f"No {BASELINE_REL} at base {base_sha}: this PR introduces it. "
                "Comparing it with ruff's ANN401 findings on the base tree."
            )
            source = "ruff's ANN401 findings on the base tree"
            base = base_tree_counts(base_sha, git, measure_tree)
        renames = renamed_paths(base_sha, git, SOURCE_DIR)
    except (BaseRevisionError, RuffRunError) as exc:
        print(f"::error::{exc}")
        return True
    raised = raised_since_base(base, head, renames)
    if raised:
        print(
            f"::error::{len(raised)} ANN401 baseline count(s) rose above {source}. "
            "Type the new signature instead of raising the baseline."
        )
        for line in raised:
            print(f"  + {line}")
    return bool(raised)


def _offenders(lines: list[str], violations: list[Violation]) -> list[str]:
    files = {line.split(":", 1)[0] for line in lines}
    return [
        f"    {f}:{row}:{col} {msg}" for f, row, col, msg in violations if f in files
    ]


def main(
    argv: Sequence[str] | None = None,
    baseline_path: Path = REPO_ROOT / BASELINE_REL,
    measure_tree: Callable[[Path], tuple[Counts, list[Violation]]] = measure,
    git: Runner = _git,
) -> int:
    parser = argparse.ArgumentParser(
        description="Hold ruff ANN401 counts to a shrink-only per-file baseline."
    )
    parser.add_argument(
        "--update", action="store_true", help="rewrite the baseline from this run"
    )
    parser.add_argument(
        "--base-sha",
        help=(
            "base revision whose baseline this PR's baseline may not exceed "
            f"(default: ${BASE_SHA_ENV}, when set and non-empty)"
        ),
    )
    args = parser.parse_args(argv)

    try:
        actual, violations = measure_tree(REPO_ROOT)
    except RuffRunError as exc:
        print(f"::error::{exc}")
        return 2
    if not actual and not ruff_reports_ann401(measure_tree):
        print(
            f"::error::ruff no longer reports {RULE}, even on a known `Any` signature"
        )
        return 2

    if args.update:
        baseline_path.write_text(render_baseline(actual), encoding="utf-8")
        print(f"Wrote {baseline_path.name}: {sum(actual.values())} {RULE} sites")
        return 0

    baseline = parse_baseline(baseline_path.read_text(encoding="utf-8"))
    failed = False
    base_sha: str | None = args.base_sha
    if base_sha is None:
        base_sha = os.environ.get(BASE_SHA_ENV) or None
    if base_sha is not None:
        failed = check_base(base_sha, baseline, git, measure_tree)
    above, below = compare(baseline, actual)
    print(
        f"{RULE} in {SOURCE_DIR}/: {sum(actual.values())} sites "
        f"(baseline {sum(baseline.values())})"
    )
    if above:
        print(
            f"::error::{len(above)} file(s) have more `Any` in a signature than "
            f"{BASELINE_REL} allows. Annotate the real type (or `object`, a "
            "TypeVar, a Protocol); do not raise the baseline."
        )
        for line in above:
            print(f"  + {line}")
        print(*_offenders(above, violations), sep="\n")
    if below:
        print(
            f"::error::{len(below)} file(s) have fewer ANN401 sites than the "
            f"baseline. Lock the improvement in: {UPDATE_COMMAND}"
        )
        for line in below:
            print(f"  - {line}")
    return 1 if above or below or failed else 0


if __name__ == "__main__":
    sys.exit(main())
