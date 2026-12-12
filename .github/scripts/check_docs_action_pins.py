"""Fail when a YAML example in docs/ pins a third-party action to a mutable ref.

Conformance rule C001 (block tier) requires every `uses:` outside the atlanhq/
org to name a full 40-hex commit SHA. The unit-tests-gate reference template
taught `actions/checkout@v4` and two other tag pins, so an app that copied it
got a workflow the SDK's own conformance suite blocks (FND-6171).

Every ```yaml / ```yml block in a tracked docs/**/*.md file is read with
`_doc_blocks` (the reader the Python docs checks use) and scanned with the
conformance package's own C001 matcher (`scan_text`), so docs and app
workflows are judged by one reader: atlanhq/ refs, local `./` actions,
`docker://` refs and `${{ ... }}` templated refs are exempt here exactly as
they are in C001.

One exemption is the docs' own: a ref written as an angle-bracket placeholder
(`actions/checkout@<sha>`) names no version, so a reader cannot run it as
copied and must fill in a SHA. There is no per-block opt-out: an example that
shows a mutable pin on purpose spells it as a placeholder.

Usage: check_docs_action_pins.py [FILE.md ...]
With no arguments, checks every Markdown file under docs/ that `git ls-files`
lists. Exits 1 and prints `path:line: message` per finding.
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from _doc_blocks import iter_code_blocks
from conformance.suite.checks.actions_pinning import iter_uses, scan_text

_YAML_TAGS = frozenset({"yaml", "yml"})

#: The ref of `uses: owner/action@<sha>`: a placeholder, not a pin anyone can run.
_PLACEHOLDER_REF = re.compile(r"<[^<>]+>")


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.message}"


def find_violations(path: str, text: str) -> list[Violation]:
    """Return a violation per C001 finding in a YAML block of *text*."""
    violations: list[Violation] = []
    for block in iter_code_blocks(text, _YAML_TAGS):
        placeholders = {
            use.line
            for use in iter_uses(block.body, path)
            if _PLACEHOLDER_REF.fullmatch(use.raw_ref.rpartition("@")[2])
        }
        for finding in scan_text(block.body, path):
            if finding.line in placeholders:
                continue
            violations.append(
                Violation(path, block.first_line + finding.line - 1, finding.message)
            )
    return violations


def tracked_docs() -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", "docs/*.md"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [p for p in listed.split("\0") if p]


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    paths = args or tracked_docs()
    if not paths:
        print("git ls-files listed no docs/ Markdown files; run from the repo root")
        return 1
    violations = [
        violation
        for path in paths
        for violation in find_violations(path, Path(path).read_text(encoding="utf-8"))
    ]
    for violation in violations:
        print(violation)
    if violations:
        print(
            f"\n{len(violations)} action(s) in doc examples pinned to a mutable "
            "ref. Pin each to a full commit SHA with the tag as a comment "
            "(`uses: actions/checkout@<40-hex> # v7.0.1`), as conformance rule "
            "C001 requires, or write the ref as a placeholder (`@<sha>`)."
        )
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
