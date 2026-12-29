#!/usr/bin/env python3
"""Generated-artifact freshness check driver (BLDX-1414).

Regenerates the contract artifacts from the *committed* pkl root + lock and
fails if the working tree changed: the committed ``app/generated/**`` /
``atlan.yaml`` / ``app.yaml`` are stale, were hand-edited, or include files the
contract no longer produces.

Two workflows run it on app repos:

  * ``conformance-reusable.yaml``, inside the required ``suite / Conformance
    Gate`` (FND-6585). This is the one that blocks a merge.
  * ``generated-freshness.yaml``, on pull requests that touch the contract. It
    has ``pull-requests: write``, which the gate does not, so it owns the sticky
    comment.

It is the only check that can prove *content* freshness: the static conformance
rules K003/K004/K005 catch a stale lock, a missing output, or a stripped
provenance banner, but a hand-edit that keeps the banner is invisible to them.
Lock drift is owned by K003, so this check does **not** re-resolve; it
regenerates from the committed lock and diffs the outputs.

Why a script and not inlined YAML (per docs/standards/ci.md): it carries the
conditional logic (opt-out, missing-contract skip, eval-failure decision, drift
decision) and is unit-tested in
``.github/scripts/tests/test_check_generated_freshness.py``.

Exit codes:
  * 0 — artifacts are fresh, there is no Pkl contract in contract/, or the
        caller opted out (``--check-freshness false``).
  * 1 — anything else: drift; a contract that does not regenerate (a Pkl project
        without ``contract/app.pkl`` included); or a check that could not run
        (``pkl``, the pinned ruff or ``git`` failed). The last used to pass with
        a warning. A required gate must not turn green because its tool is
        missing, so it fails and says the tool is the problem.

The regeneration itself is reused verbatim from ``renovate_pkl_sync`` (same
``pkl eval`` invocation, the same ``uvx ruff`` formatting of generated Python,
and the same ``OUTPUT_PATHS``), so a renovate sync and this check can never
disagree about what "regenerated" means.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

# Reuse the exact regeneration primitive + output list the renovate sync uses,
# so "regenerate" means the same thing in both places.
sys.path.insert(0, str(Path(__file__).parent))
import renovate_pkl_sync  # noqa: E402
from pkl_contract_layout import (  # noqa: E402
    GENERATED_DIR,
    RESERVED_GENERATED_SUBDIRS,
    UVX_RUFF,
)
from regenerate_contract import opted_out_root_files  # noqa: E402
from renovate_pkl_sync import (  # noqa: E402
    OUTPUT_PATHS,
    RegenerationStatus,
    eval_roots,
    regenerate_tree,
)

# What the diff looks at: every generated output, minus the subdirectories no
# contract emits into (``app/generated/frontend``, built by the playground CLI).
DIFF_PATHSPECS = [
    *OUTPUT_PATHS,
    *(f":(exclude){GENERATED_DIR}/{name}" for name in RESERVED_GENERATED_SUBDIRS),
]

# An annotation shows only its first lines; the log carries the whole list.
_MAX_ANNOTATED_PATHS = 10


@dataclass(frozen=True)
class Drift:
    """How the committed tree differs from a fresh regeneration."""

    differs: tuple[str, ...] = ()
    """Committed, and the contract produces different content."""
    uncommitted: tuple[str, ...] = ()
    """The contract produces it, but it is not committed."""
    leftover: tuple[str, ...] = ()
    """Committed, but the contract no longer produces it."""

    def __bool__(self) -> bool:
        return bool(self.differs or self.uncommitted or self.leftover)


@dataclass(frozen=True)
class Freshness:
    """Outcome of ``check_freshness``.

    ``status`` is one of:
      * ``"clean"``           — regeneration produced no changes.
      * ``"na"``              — no Pkl contract, so nothing to check.
      * ``"drift"``           — see ``drift``.
      * ``"not-regenerated"`` — the contract does not regenerate; ``regeneration``
                                says at which step it stopped.
      * ``"cannot-check"``    — a tool failed; ``problem`` says which.
    """

    status: Literal["clean", "na", "drift", "not-regenerated", "cannot-check"]
    drift: Drift = Drift()
    regeneration: RegenerationStatus = "ok"
    problem: str = ""


def _pkl_runtime_label() -> str:
    """A human-readable label for the pkl that just ran, for the error message.

    Best-effort by design: this is called only on the failure path, to say which
    pkl produced the failure, and an unreadable banner must not replace the real
    eval error with an error about reading a version.
    """
    try:
        result = subprocess.run(["pkl", "--version"], text=True, capture_output=True)
    except OSError:
        return "an unidentifiable pkl (could not run 'pkl --version')"
    if result.returncode != 0:
        return "an unidentifiable pkl ('pkl --version' failed)"
    banner = result.stdout.strip().splitlines()
    return banner[0] if banner else "an unidentifiable pkl (empty version banner)"


def _git_lines(*args: str) -> list[str]:
    """stdout lines of a git query. Raises ``RuntimeError`` when git fails, so a
    broken git is never read as "no changes"."""
    result = subprocess.run(["git", *args], text=True, capture_output=True)
    if result.returncode != 0:
        raise RuntimeError(f"'git {args[0]}' failed: {result.stderr.strip()}")
    return [line for line in result.stdout.splitlines() if line.strip()]


def _drift() -> Drift:
    """What regeneration changed, created or removed under the generated outputs.

    ``--exclude-standard`` is deliberately omitted from the untracked lookup: a
    ``.gitignore`` rule covering the outputs would otherwise hide a brand-new
    generated file from this check, silently defeating the "never committed"
    case it exists to catch. ``--no-renames`` keeps a moved file as one leftover
    and one uncommitted file.
    """
    differs: list[str] = []
    leftover: list[str] = []
    for line in _git_lines(
        "diff", "--name-status", "--no-renames", "--", *DIFF_PATHSPECS
    ):
        status, path = line.split("\t", 1)
        (leftover if status == "D" else differs).append(path)
    uncommitted = _git_lines("ls-files", "--others", "--", *DIFF_PATHSPECS)
    return Drift(
        differs=tuple(sorted(differs)),
        uncommitted=tuple(sorted(uncommitted)),
        leftover=tuple(sorted(leftover)),
    )


def _pinned_ruff_runs() -> bool:
    """Whether the ruff that formats generated Python can run here. Formatting is
    best-effort in the shared regeneration, so without this a failed ruff
    download would be reported as stale artifacts."""
    try:
        return renovate_pkl_sync.run([*UVX_RUFF, "--version"]).returncode == 0
    except OSError:
        return False


def check_freshness(contract_dir: str = "contract") -> Freshness:
    """Regenerate in place and compare with what is committed."""
    # Ask eval_roots, not for app.pkl: a Pkl project WITHOUT app.pkl must reach
    # the regeneration, which fails it as an error, instead of passing as "na"
    # here. The skip has to be decided by the same discovery the regeneration
    # uses, or the two disagree about what "nothing to generate" means.
    if not eval_roots(contract_dir):
        print(
            f"::notice::No evaluable pkl root in {contract_dir}/ — "
            "no generated artifacts to check."
        )
        return Freshness("na")

    try:
        # Also runs the app's contract/post-generate.sh if present, so this check
        # and the renovate sync agree on what "freshly generated" means.
        result = regenerate_tree(contract_dir)
    except (OSError, subprocess.CalledProcessError) as exc:
        return Freshness("cannot-check", problem=f"could not regenerate: {exc}")

    if not result.placed:
        if result.leftover:
            return Freshness("drift", drift=Drift(leftover=result.leftover))
        return Freshness("not-regenerated", regeneration=result.status)

    try:
        drift = _drift()
    except (OSError, RuntimeError) as exc:
        return Freshness("cannot-check", problem=str(exc))

    # swap_outputs only copies root files, so one the contract stopped emitting
    # leaves no diff. A contract can also ask the toolkit not to emit it
    # (emitAtlanYaml / emitAppYaml = false), which is supported.
    missing = list(result.missing_root_files)
    if missing:
        opted_out = opted_out_root_files(contract_dir, missing)
        lost = tuple(name for name in missing if name not in opted_out)
        drift = Drift(
            drift.differs, drift.uncommitted, tuple(sorted({*drift.leftover, *lost}))
        )

    if not drift:
        return Freshness("clean")
    if not _pinned_ruff_runs():
        return Freshness(
            "cannot-check",
            problem=f"'{' '.join(UVX_RUFF)}', which formats generated Python, did not run",
        )
    return Freshness("drift", drift=drift)


_NOT_REGENERATED: dict[str, str] = {
    "no-app-pkl": "contract/ is a Pkl project without contract/app.pkl, the only "
    "root the toolkit regenerates.",
    "swap-refused": "'pkl eval' ran, but it produced no artifacts that belong in "
    "app/generated/.",
    "post-generate-failed": "contract/post-generate.sh failed, so the app's real "
    "output is unknown.",
}


def _report_not_regenerated(status: RegenerationStatus) -> None:
    if status in _NOT_REGENERATED:
        print(
            "::error title=Contract does not regenerate::"
            f"{_NOT_REGENERATED[status]} The reason is in the log above."
        )
        return
    # Name BOTH causes, and name the pkl version. The message used to assert
    # a single one ("almost certainly stale — a toolkit bump merged without
    # regenerating"), which misdirected the FND-1864 report outright: the
    # contract was fine and freshly generated, and the eval failed only
    # because this runner's pkl was four minor versions behind the
    # contributor's and rejected syntax theirs accepted. A gate whose value
    # is that a local run predicts it must say which pkl it ran.
    print(
        "::error title=Contract does not regenerate::'pkl eval' failed "
        f"with {_pkl_runtime_label()}, so the committed generated artifacts "
        f"cannot be verified. Two causes, both worth checking: (1) VERSION SKEW "
        f"— pkl is a language, and syntax your local pkl accepts can be "
        f"rejected here (backslash line-continuations inside a multi-line "
        f"string are valid from 0.28 on and an 'Invalid character escape "
        f"sequence' before it); render with this exact version via "
        f"'python -m application_sdk.dev.pkl run -- eval --project-dir contract "
        f"-m . contract/app.pkl'. (2) A STALE CONTRACT — a toolkit bump merged "
        f"without regenerating. The eval error itself is logged above; fix it, "
        f"then commit the refreshed output."
    )


def _annotated(paths: tuple[str, ...]) -> str:
    more = len(paths) - _MAX_ANNOTATED_PATHS
    return ", ".join(paths[:_MAX_ANNOTATED_PATHS]) + (
        f" (+{more} more, listed in the log)" if more > 0 else ""
    )


def _report_drift(drift: Drift) -> None:
    changed = (*drift.differs, *drift.uncommitted)
    if changed:
        print(
            "::error title=Generated artifacts are out of date::"
            f"Not what contract/app.pkl generates: {_annotated(changed)}. "
            "Do not edit generated files: change the contract, run "
            "'uv run poe generate' and commit the result."
        )
    if drift.leftover:
        print(
            "::error title=Leftover generated files::contract/app.pkl no longer "
            f"generates {_annotated(drift.leftover)}. Delete them and commit: "
            "'uv run poe generate' only writes files, it never removes one."
        )
    for heading, paths in (
        ("Differ from a fresh regeneration:", drift.differs),
        ("Generated by the contract but not committed:", drift.uncommitted),
        ("Not generated by the contract, delete them:", drift.leftover),
    ):
        if paths:
            print(heading)
            for path in paths:
                print(f"  - {path}")
    print(
        "On a pull request this checks your branch merged with its base. If you "
        "cannot reproduce it locally, merge the base branch first."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--contract-dir",
        default="contract",
        help="Directory containing PklProject and app.pkl (default: contract).",
    )
    parser.add_argument(
        "--check-freshness",
        choices=["true", "false"],
        default="true",
        help="'true' (default) to run the check; 'false' to opt out (e.g. an app "
        "with hand-maintained generated config). Mirrors renovate-pkl-sync's "
        "regenerate-contract opt-out.",
    )
    args = parser.parse_args(argv)

    if args.check_freshness != "true":
        print(
            "::notice::Generated-artifact freshness check opted out (check-freshness=false)."
        )
        return 0

    result = check_freshness(args.contract_dir)
    if result.status == "na":
        return 0
    if result.status == "clean":
        print("Generated artifacts are up to date.")
        return 0
    if result.status == "drift":
        _report_drift(result.drift)
    elif result.status == "not-regenerated":
        _report_not_regenerated(result.regeneration)
    else:
        print(
            "::error title=Freshness check could not run::"
            f"{result.problem}. This is a tooling failure, not a stale artifact: "
            "re-run the job."
        )
    return 1


if __name__ == "__main__":
    sys.exit(main())
