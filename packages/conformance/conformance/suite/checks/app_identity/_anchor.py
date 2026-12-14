"""Where P074 reports the names that come from the contract.

The marketplace name and every name in a generated manifest come from
``contract/app.pkl``: that is where a fix goes, and where an outlier writes its
suppression. A generated manifest is JSON and has no comment syntax, so a
finding anchored there could never be suppressed. These findings therefore
anchor on the contract's top-level ``name =`` line, and the message names the
artifact and node the value was read from.

Without a ``contract/app.pkl`` (an app not yet on the toolkit), they anchor on
``atlan.yaml``'s ``name:`` line, which takes a ``#`` directive.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from conformance.suite.checks._ast_common import (
    _make_pkl_finding_suppressed,
    _parse_pkl_directives,
)
from conformance.suite.checks._ast_common._toml_suppress import (
    _is_suppressed,
    parse_toml_suppressions,
)
from conformance.suite.schema.findings import Finding

from ._rule import RULE_ID

_PKL_NAME_RE = re.compile(r'^name\s*=\s*"')
_YAML_NAME_RE = re.compile(r"^name\s*:")


@dataclass(frozen=True)
class ContractAnchor:
    """The line every contract-derived P074 finding is reported on."""

    file: str
    line: int
    text: str
    is_pkl: bool

    def finding(self, *, message: str, discriminator: str) -> Finding:
        """Build a P074 finding at this anchor, honouring its suppressions."""
        if self.is_pkl:
            suppressed, justification = _make_pkl_finding_suppressed(
                rule_id=RULE_ID,
                line=self.line,
                directives=_parse_pkl_directives(self.text),
            )
        else:
            suppressed, justification = _is_suppressed(
                parse_toml_suppressions(self.text), RULE_ID, self.line, discriminator
            )
        return Finding(
            rule_id=RULE_ID,
            file=self.file,
            line=self.line,
            column=1,
            message=message,
            discriminator=discriminator,
            suppressed=suppressed,
            suppression_justification=justification,
        )

    @property
    def directive(self) -> str:
        """The suppression directive an outlier writes at this anchor."""
        prefix = "//" if self.is_pkl else "#"
        return f"{prefix} conformance: ignore[{RULE_ID}] <M5 issue> <reason>"


def _first_line(text: str, pattern: re.Pattern[str]) -> int:
    for lineno, line in enumerate(text.splitlines(), start=1):
        if pattern.match(line):
            return lineno
    return 1


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def resolve_anchor(root: Path) -> ContractAnchor | None:
    """The contract anchor for the repo at *root*, or ``None`` with no contract."""
    pkl = root / "contract" / "app.pkl"
    if pkl.is_file():
        text = _read(pkl)
        if text is not None:
            return ContractAnchor(
                file="contract/app.pkl",
                line=_first_line(text, _PKL_NAME_RE),
                text=text,
                is_pkl=True,
            )
    yaml = root / "atlan.yaml"
    if yaml.is_file():
        text = _read(yaml)
        if text is not None:
            return ContractAnchor(
                file="atlan.yaml",
                line=_first_line(text, _YAML_NAME_RE),
                text=text,
                is_pkl=False,
            )
    return None
