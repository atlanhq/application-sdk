"""K034 WorkerIdleCapacityPinned — worker scaling overrides that hold idle capacity.

The atlan-app chart scales a worker to zero when its queue is empty and lets
VPA size its requests. Four ``deploy`` overrides turn that off for the app's
worker on every tenant, and the reserved CPU and memory are billed while the
worker does nothing:

* ``keda.enabled: false`` — the worker never scales to zero;
* ``keda.minReplicaCount`` above 0 — that many workers always run;
* ``keda.cooldownPeriod`` above the chart's 300 s — each idle worker stays up
  that long after its last task;
* ``vpa.enabled: false`` or ``vpa.updateMode: Off`` — the requests stay at
  the fixed values in the contract.

Reported where the fix belongs, like K031: on the assignment inside the
``deploy`` block's ``keda { }`` / ``vpa { }`` in ``contract/**/*.pkl``, else on
the key under ``deploy.keda`` / ``deploy.vpa`` in ``atlan.yaml``. An app with
only ``atlan.yaml`` (no ``contract/``) is still checked. Server scaling
(``serverKeda``, ``serverScaling``, ``kedaHttpAddOn``) and worker pools are out
of scope.
"""

from __future__ import annotations

import re
import sys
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
from conformance.suite.schema.findings import Finding

SERIES = "K"
_RULE_ID = "K034"

__all__ = ["SERIES", "CHART_COOLDOWN_SECONDS", "discover", "main", "scan_all"]

CHART_COOLDOWN_SECONDS = 300

_YAML_FALSE = frozenset({"false", "False", "FALSE", "no", "No", "NO", "off", "Off"})
_BLOCK_NAME_RE = re.compile(r"^\s*(\w+)\s*$|(\w+)\s*=\s*new\s+[\w.]+(?:<[^{}]*>)?\s*$")
_PKL_ASSIGN_RE = re.compile(r"\b(\w+)\s*=\s*([^;{}]+?)\s*(?=;|}|$)")

_EFFECT = {
    "keda-disabled": (
        "keda.enabled is false: the worker never scales to zero, so its "
        "requests are billed on every tenant while it is idle."
    ),
    "min-replicas": (
        "keda.minReplicaCount is {value}: that many workers run on every tenant "
        "even when the queue is empty."
    ),
    "cooldown": (
        "keda.cooldownPeriod is {value} s, above the chart's "
        f"{CHART_COOLDOWN_SECONDS} s: each worker stays up that long after its "
        "last task. A running task already keeps its worker, so a long "
        "cooldown only adds idle time."
    ),
    "vpa-disabled": (
        "VPA is off ({value}): the worker's requests stay at the contract's "
        "fixed values instead of following what the app uses."
    ),
}
_FIX_CONTRACT = (
    " Remove the override from the contract's deploy block (the chart default "
    "applies), or keep it with a written reason in a conformance ignore "
    "directive; then regenerate atlan.yaml with the repo's generate task."
)
_FIX_GENERATED = (
    " Remove the override from the contract's deploy block (or bump "
    "contract-toolkit) and regenerate; atlan.yaml is generated, do not edit it."
    " Keep it only with a written reason in a conformance ignore directive."
)
_FIX_YAML_ONLY = (
    " Remove the override from atlan.yaml (the chart default applies), or keep "
    "it with a written reason in a conformance ignore directive."
)


def discover(root: Path) -> list[Path]:
    """``[root]`` for an app with ``atlan.yaml`` or a ``contract/`` pkl; else ``[]``."""
    return [root] if (root / "atlan.yaml").is_file() or contract_files(root) else []


def _int(value: str) -> int | None:
    try:
        return int(value.strip().strip("'\""))
    except ValueError:
        return None


def _classify(block: str, key: str, value: str) -> tuple[str, str] | None:
    """``(discriminator, shown value)`` when *key* in *block* holds idle capacity."""
    value = value.strip()
    if block == "keda":
        if key == "enabled" and value.strip("'\"") in _YAML_FALSE:
            return "keda-disabled", value
        number = _int(value)
        if key == "minReplicaCount" and number is not None and number > 0:
            return "min-replicas", str(number)
        if (
            key == "cooldownPeriod"
            and number is not None
            and number > CHART_COOLDOWN_SECONDS
        ):
            return "cooldown", str(number)
    if block == "vpa":
        bare = value.strip("'\"")
        if key == "enabled" and bare in _YAML_FALSE:
            return "vpa-disabled", "enabled: false"
        if key == "updateMode" and bare == "Off":
            return "vpa-disabled", "updateMode: Off"
    return None


def _yaml_hits(text: str) -> list[tuple[int, str, str]]:
    """``(line, discriminator, value)`` for each override under ``deploy.keda`` / ``deploy.vpa``."""
    path: list[tuple[int, str]] = []
    hits: list[tuple[int, str, str]] = []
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
        keys = [k for _, k in path]
        if len(keys) == 2 and keys[0] == "deploy":
            hit = _classify(keys[1], key, value)
            if hit is not None:
                hits.append((lineno, *hit))
        if not value:
            path.append((indent, key))
    return hits


def _contract_hits(text: str) -> list[tuple[int, str, str]]:
    """``(line, discriminator, value)`` for each override in a deploy ``keda { }`` / ``vpa { }``."""
    stack: list[str | None] = []
    raw_lines = text.splitlines()
    hits: list[tuple[int, str, str]] = []
    for lineno, code in enumerate(pkl_code_lines(text), start=1):
        raw = raw_lines[lineno - 1] if lineno <= len(raw_lines) else ""
        seg = 0
        for i, ch in enumerate(code + "\n"):
            if ch not in "{};\n":
                continue
            if ch == "{":
                m = _BLOCK_NAME_RE.search(code[seg:i])
                stack.append(m and (m.group(1) or m.group(2)))
            else:
                block = stack[-1] if stack else None
                if (
                    block in ("keda", "vpa")
                    and len(stack) >= 2
                    and stack[-2] == "deploy"
                ):
                    for am in _PKL_ASSIGN_RE.finditer(code, seg, i):
                        value = raw[am.end(1) : i].split("=", 1)[-1].strip()
                        hit = _classify(block, am.group(1), value)
                        if hit is not None:
                            hits.append((lineno, *hit))
                if ch == "}" and stack:
                    stack.pop()
            seg = i + 1
    return hits


def _message(discriminator: str, value: str, fix: str) -> str:
    return _EFFECT[discriminator].format(value=value) + fix


def _contract_findings(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for path in contract_files(root):
        text = safe_read_text(path)
        if text is None:
            continue
        directives = _parse_pkl_directives(text)
        for lineno, discriminator, value in _contract_hits(text):
            suppressed, justification = _make_pkl_finding_suppressed(
                rule_id=_RULE_ID, line=lineno, directives=directives
            )
            findings.append(
                Finding(
                    rule_id=_RULE_ID,
                    file=path.relative_to(root).as_posix(),
                    line=lineno,
                    column=1,
                    message=_message(discriminator, value, _FIX_CONTRACT),
                    discriminator=discriminator,
                    suppressed=suppressed,
                    suppression_justification=justification,
                )
            )
    return findings


def scan_all(paths: list[Path], root: Path) -> list[Finding]:
    """Emit K034 at the contract source when it sets the override, else at atlan.yaml."""
    if not paths:
        return []
    has_contract = bool(contract_files(root))
    findings = _contract_findings(root)
    if findings:
        return findings
    atlan = root / "atlan.yaml"
    if not atlan.is_file():
        return []
    text = safe_read_text(atlan) or ""
    suppressions = parse_toml_suppressions(text)
    fix = _FIX_GENERATED if has_contract else _FIX_YAML_ONLY
    return [
        make_toml_finding(
            rule_id=_RULE_ID,
            file="atlan.yaml",
            line=lineno,
            column=1,
            message=_message(discriminator, value, fix),
            suppressions=suppressions,
            discriminator=discriminator,
        )
        for lineno, discriminator, value in _yaml_hits(text)
    ]


main = make_cli_main(
    scan_all=scan_all,
    discover=discover,
    description="K034: worker scaling overrides that hold idle capacity.",
)


if __name__ == "__main__":
    sys.exit(main())
