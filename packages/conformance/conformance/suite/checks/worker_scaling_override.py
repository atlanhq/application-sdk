"""K034 WorkerScalingOverride — the main worker overrides the platform's scaling defaults.

The platform decides how the main worker scales and how VPA sizes it (the
atlan-app chart, the tenant's profile, the marketplace's injected defaults). An
app-level override of those settings is not recommended, so the rule flags it:

* ``keda.enabled: false`` — the worker never scales to zero;
* a ``keda.minReplicaCount`` that keeps workers running while the queue is
  empty;
* any ``keda.cooldownPeriod`` — the platform's idle time no longer applies;
* ``vpa.enabled: false`` or ``vpa.updateMode: "Off"`` — the requests stay at
  fixed values.

The rule states no default values: those live in the platform and change there.
A deliberate override is kept with its reason in a suppression.

The rendered ``atlan.yaml`` decides what is reported: it is what deploys. For an
app with a ``contract/``, each finding anchors on the contract line that sets
the value — in the first pool's ``keda`` / ``vpa`` block or in a ``["keda"]`` /
``["vpa"]`` entry of ``overrides`` — so a suppression there survives
regeneration; when no such line is found it anchors on ``atlan.yaml``. Server
scaling (``serverKeda``, ``serverScaling``, ``kedaHttpAddOn``) and the other
worker pools are out of scope.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

from conformance.suite.checks._ast_common import (
    YAML_KV_RE,
    _make_pkl_finding_suppressed,
    _parse_pkl_directives,
    contract_files,
    make_cli_main,
    make_toml_finding,
    parse_toml_suppressions,
    pkl_code_lines,
    safe_read_text,
    strip_yaml_comment,
)
from conformance.suite.checks._ast_common._pkl import _block_name, pkl_mapping_keys
from conformance.suite.schema.findings import Finding

SERIES = "K"
_RULE_ID = "K034"

__all__ = ["SERIES", "discover", "main", "scan_all"]

_BOOL_FALSE = frozenset(
    {"false", "False", "FALSE", "n", "N", "no", "No", "NO", "off", "Off", "OFF"}
)
_PKL_MEMBER_RE = re.compile(
    r'(?:\[\s*"(?P<entry>\w+)"\s*\]|\b(?P<prop>\w+))\s*=\s*'
    r'(?P<value>"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|[^\s;{}/]+)'
)
_BLOCK_KIND = {"keda": "keda", "vpa": "vpa", "[keda]": "keda", "[vpa]": "vpa"}
_EMIT_OFF_RE = re.compile(r"\bemitAtlanYaml\s*=\s*false\b")

_EFFECT = {
    "keda-disabled": (
        "keda.enabled is false: the main worker never scales to zero and its "
        "requests are billed on every tenant while it is idle."
    ),
    "min-replicas": (
        "keda.minReplicaCount is {value}: that many main workers keep running on "
        "every tenant while the queue is empty."
    ),
    "cooldown": (
        "keda.cooldownPeriod is set to {value}: the main worker no longer follows "
        "the platform's idle time. A running task already keeps its worker, so a "
        "custom cooldown is not needed to protect a long task."
    ),
    "vpa-disabled": (
        "VPA is off ({value}): the main worker's requests stay fixed instead of "
        "following what the app uses."
    ),
}
_FIX = {
    "keda-disabled": "Not recommended: set keda.enabled to true.",
    "min-replicas": "Not recommended: remove keda.minReplicaCount.",
    "cooldown": (
        "Not recommended: remove keda.cooldownPeriod so the platform default applies."
    ),
    "vpa-disabled": (
        'Not recommended: set vpa.enabled to true and do not set updateMode "Off".'
    ),
}
_KEEP = " Keep a deliberate override with its reason in a conformance ignore directive."
_WHERE_CONTRACT = " Change it in the contract and regenerate atlan.yaml with the repo's generate task."
_WHERE_GENERATED = (
    " atlan.yaml is generated, do not edit it: change the contract's first pool "
    "or overrides and regenerate."
)
_WHERE_YAML_ONLY = " Change it in atlan.yaml."


@dataclass(frozen=True)
class _Hit:
    line: int
    discriminator: str
    value: str


def discover(root: Path) -> list[Path]:
    """``[root]`` for an app with an ``atlan.yaml``, else ``[]``."""
    return [root] if (root / "atlan.yaml").is_file() else []


def _int(value: str) -> int | None:
    try:
        return int(value)
    except ValueError:
        return None


def _classify(block: str, key: str, value: str) -> tuple[str, str] | None:
    """``(discriminator, shown value)`` when *key* = *value* in *block* overrides the platform.

    A quoted ``"false"`` is a non-empty string, which the chart reads as true,
    and an unquoted YAML ``Off`` loads as ``false``, which the chart replaces
    with ``Auto``: only an unquoted boolean disables, and only a quoted ``Off``
    turns VPA off.
    """
    if block not in ("keda", "vpa"):
        return None
    value = value.strip()
    quoted = len(value) >= 2 and value[0] == value[-1] and value[0] in "'\""
    bare = value[1:-1] if quoted else value
    if key == "enabled" and not quoted and bare in _BOOL_FALSE:
        return (
            ("keda-disabled", "false")
            if block == "keda"
            else ("vpa-disabled", "enabled: false")
        )
    if block == "keda":
        number = None if quoted else _int(bare)
        if key == "minReplicaCount" and number is not None and number > 0:
            return "min-replicas", str(number)
        if key == "cooldownPeriod" and bare:
            return "cooldown", bare
    if block == "vpa" and key == "updateMode" and quoted and bare == "Off":
        return "vpa-disabled", 'updateMode: "Off"'
    return None


def _flow_items(value: str) -> list[tuple[str, str]]:
    """``(key, value)`` pairs of a one-line flow mapping ``{a: b, c: d}`` with no nesting."""
    inner = value.strip()
    if not (inner.startswith("{") and inner.endswith("}")) or "{" in inner[1:-1]:
        return []
    items: list[tuple[str, str]] = []
    for part in inner[1:-1].split(","):
        key, sep, val = part.partition(":")
        if sep:
            items.append((key.strip().strip("'\""), val.strip()))
    return items


def _yaml_line_hits(keys: list[str], key: str, value: str, lineno: int) -> list[_Hit]:
    """The hits of one ``key: value`` line whose open mappings are *keys*."""
    if keys == ["deploy"] and key in ("keda", "vpa"):
        pairs = [(key, k, v) for k, v in _flow_items(value)]
    elif len(keys) == 2 and keys[0] == "deploy":
        pairs = [(keys[1], key, value)]
    else:
        return []
    return [
        _Hit(lineno, *hit)
        for block, k, v in pairs
        if (hit := _classify(block, k, v)) is not None
    ]


def _yaml_hits(text: str) -> list[_Hit]:
    """Each override under ``deploy.keda`` / ``deploy.vpa`` of *text*."""
    path: list[tuple[int, str]] = []
    hits: list[_Hit] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        m = YAML_KV_RE.match(raw)
        if m is None:
            continue
        indent = len(m.group("indent"))
        while path and path[-1][0] >= indent:
            path.pop()
        key = m.group("key")
        value = strip_yaml_comment(m.group("value")).strip()
        hits.extend(_yaml_line_hits([k for _, k in path], key, value, lineno))
        if not value:
            path.append((indent, key))
    return hits


def _worker_block(stack: list[str | None], first_pool: str | None) -> str | None:
    """``keda`` / ``vpa`` when *stack* ends in a block that configures the main worker."""
    kind = _BLOCK_KIND.get(stack[-1] or "") if stack else None
    if kind is None or "deploy" not in stack:
        return None
    pool = f"[{first_pool}]" if first_pool is not None else None
    if stack[-1] in ("keda", "vpa"):
        return kind if stack[-3:-1] == ["pools", pool] else None
    if len(stack) >= 2 and stack[-2] == "overrides":
        owner = stack[-3] if len(stack) >= 3 else None
        if owner == "deploy" or stack[-4:-2] == ["pools", pool]:
            return kind
    return None


def _member_hits(
    kind: str, raw: str, code: str, seg: int, end: int, lineno: int
) -> list[_Hit]:
    """The hits among the members written between *seg* and *end* of one line."""
    hits: list[_Hit] = []
    for m in _PKL_MEMBER_RE.finditer(raw, seg, end):
        start = m.start() if m.group("entry") else m.start("prop")
        if code[start] == " ":
            continue
        hit = _classify(kind, m.group("entry") or m.group("prop"), m.group("value"))
        if hit is not None:
            hits.append(_Hit(lineno, *hit))
    return hits


def _contract_hits(text: str) -> tuple[list[_Hit], list[int]]:
    """Main-worker overrides in *text*, and the lines of its typed ``vpa`` blocks."""
    keys = pkl_mapping_keys(text, "pools", within="deploy")
    first_pool = keys[0][0] if keys else None
    raw_lines = text.splitlines()
    stack: list[str | None] = []
    hits: list[_Hit] = []
    vpa_blocks: list[int] = []
    for lineno, code in enumerate(pkl_code_lines(text), start=1):
        raw = raw_lines[lineno - 1] if lineno <= len(raw_lines) else ""
        seg = 0
        for i, ch in enumerate(code + "\n"):
            if ch not in "{};\n":
                continue
            if ch == "{":
                stack.append(_block_name(code, raw, seg, i))
                if stack[-1] == "vpa" and _worker_block(stack, first_pool) == "vpa":
                    vpa_blocks.append(lineno)
            else:
                kind = _worker_block(stack, first_pool)
                if kind is not None:
                    hits.extend(_member_hits(kind, raw, code, seg, i, lineno))
                if ch == "}" and stack:
                    stack.pop()
            seg = i + 1
    return hits, vpa_blocks


def _atlan_yaml_generated(root: Path) -> bool:
    """True when a contract renders ``atlan.yaml`` (it does unless it sets ``emitAtlanYaml = false``)."""
    files = contract_files(root)
    if not files:
        return False
    for path in files:
        text = safe_read_text(path) or ""
        if any(_EMIT_OFF_RE.search(code) for code in pkl_code_lines(text)):
            return False
    return True


def _message(hit: _Hit, where: str) -> str:
    return (
        _EFFECT[hit.discriminator].format(value=hit.value)
        + " "
        + _FIX[hit.discriminator]
        + where
        + _KEEP
    )


def _contract_anchor(root: Path, hit: _Hit) -> tuple[Path, int] | None:
    """The contract line that produces *hit*, if one can be found."""
    typed_vpa: tuple[Path, int] | None = None
    for path in contract_files(root):
        text = safe_read_text(path)
        if text is None:
            continue
        hits, vpa_blocks = _contract_hits(text)
        for h in hits:
            # The value tells vpa.enabled: false from updateMode "Off": a
            # contract line whose value the rendered atlan.yaml does not carry
            # was overridden and is not the anchor.
            if h.discriminator == hit.discriminator and h.value == hit.value:
                return path, h.line
        if vpa_blocks and typed_vpa is None:
            typed_vpa = (path, vpa_blocks[0])
    return typed_vpa if hit.discriminator == "vpa-disabled" else None


def scan_all(paths: list[Path], root: Path) -> list[Finding]:
    """Emit K034 for each override the rendered atlan.yaml carries."""
    if not paths:
        return []
    atlan = root / "atlan.yaml"
    text = safe_read_text(atlan) or ""
    suppressions = parse_toml_suppressions(text)
    generated = _atlan_yaml_generated(root)
    directives: dict[Path, dict] = {}
    anchored: set[tuple[Path, int, str]] = set()
    findings: list[Finding] = []
    for hit in _yaml_hits(text):
        anchor = _contract_anchor(root, hit) if generated else None
        if anchor is None:
            where = _WHERE_GENERATED if generated else _WHERE_YAML_ONLY
            findings.append(
                make_toml_finding(
                    rule_id=_RULE_ID,
                    file="atlan.yaml",
                    line=hit.line,
                    column=1,
                    message=_message(hit, where),
                    suppressions=suppressions,
                    discriminator=hit.discriminator,
                )
            )
            continue
        path, line = anchor
        if (path, line, hit.discriminator) in anchored:
            continue
        anchored.add((path, line, hit.discriminator))
        if path not in directives:
            directives[path] = _parse_pkl_directives(safe_read_text(path) or "")
        suppressed, justification = _make_pkl_finding_suppressed(
            rule_id=_RULE_ID, line=line, directives=directives[path]
        )
        findings.append(
            Finding(
                rule_id=_RULE_ID,
                file=path.relative_to(root).as_posix(),
                line=line,
                column=1,
                message=_message(hit, _WHERE_CONTRACT),
                discriminator=hit.discriminator,
                suppressed=suppressed,
                suppression_justification=justification,
            )
        )
    return findings


main = make_cli_main(
    scan_all=scan_all,
    discover=discover,
    description="K034: the main worker overrides the platform's scaling defaults.",
)


if __name__ == "__main__":
    sys.exit(main())
