"""The marketplace name, and where P074 reports the names that come from it.

The marketplace name is the contract's top-level ``name = "..."`` in
``contract/app.pkl``. ``atlan.yaml``'s ``name:`` is generated from it, so it is
read only when there is no contract, or the contract sets no literal top-level
name. A stale ``atlan.yaml`` therefore never decides what the other names are
compared with.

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

_PKL_NAME_RE = re.compile(r'^name\s*=\s*"(?P<value>[^"]*)"')
_PKL_ANY_NAME_RE = re.compile(r"^name\s*=")
_YAML_NAME_RE = re.compile(r"^name\s*:(?P<value>[^#\n]*)")


@dataclass(frozen=True)
class ContractAnchor:
    """The marketplace name, and the line every contract-derived P074 finding is
    reported on: the line that declares it."""

    file: str
    line: int
    text: str
    is_pkl: bool
    #: The declared marketplace name; ``""`` when declared empty.
    name: str
    #: ``(line, value)`` of ``atlan.yaml``'s name when the anchor is the
    #: contract, so the two can be compared; ``None`` otherwise.
    yaml_name: tuple[int, str] | None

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


def _declared(text: str, pattern: re.Pattern[str]) -> tuple[int, str] | None:
    """``(line, value)`` of the first top-level name declaration, or ``None``."""
    for lineno, line in enumerate(text.splitlines(), start=1):
        m = pattern.match(line)
        if m is not None:
            value = m.group("value").strip()
            if len(value) >= 2 and value[0] in "\"'" and value[0] == value[-1]:
                value = value[1:-1]
            return lineno, value
    return None


def _first_line(text: str, pattern: re.Pattern[str]) -> int:
    for lineno, line in enumerate(text.splitlines(), start=1):
        if pattern.match(line):
            return lineno
    return 1


def _read(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def resolve_anchor(root: Path) -> ContractAnchor | None:
    """The marketplace name of the repo at *root* and where to report on it.

    The name is ``contract/app.pkl``'s literal top-level ``name``, else
    ``atlan.yaml``'s. The anchor is the contract's top-level ``name =`` line
    whenever there is a contract, even when that line is not a literal (a
    bundle's ``name = Bundle.name``): ``atlan.yaml`` is regenerated from the
    contract, so a suppression written there would not survive. ``None`` means
    neither file declares a name: not an app, so there is nothing to derive from.
    """
    pkl_text = _read(root / "contract" / "app.pkl")
    yaml_text = _read(root / "atlan.yaml")
    pkl_name = _declared(pkl_text, _PKL_NAME_RE) if pkl_text is not None else None
    yaml_name = _declared(yaml_text, _YAML_NAME_RE) if yaml_text is not None else None
    name = pkl_name or yaml_name
    if name is None:
        return None
    if pkl_text is not None:
        return ContractAnchor(
            file="contract/app.pkl",
            line=pkl_name[0] if pkl_name else _first_line(pkl_text, _PKL_ANY_NAME_RE),
            text=pkl_text,
            is_pkl=True,
            name=name[1],
            yaml_name=yaml_name,
        )
    assert yaml_text is not None
    return ContractAnchor(
        file="atlan.yaml",
        line=name[0],
        text=yaml_text,
        is_pkl=False,
        name=name[1],
        yaml_name=None,
    )
