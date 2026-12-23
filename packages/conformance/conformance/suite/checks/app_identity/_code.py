"""P074 over Python source: the registered App name and log calls.

* **Registered App name.** Every leaf App-family class must register ``app``.
  The SDK registers ``cls.name``, or the kebab-cased class name when ``name`` is
  unset (``PowerBIApp`` registers ``power-bi-app``), and that name prefixes every
  workflow and activity type the class registers. This replaces P025, which
  compared the class with ``atlan.yaml`` only for a one-class repo. A bundle is
  checked too: every tile's App registers the same name. A system app that
  registers one of the seven exempt workflow types (ADR-0026 rule 5) passes.
* **No log call passes ``app_name``.** The framework stamps ``app`` and the step
  name on every record (ADR-0026 rule 3). A caller that passes ``app_name=``,
  puts it in ``extra=`` or binds it overrides the step name the run page reads.

Both take the usual ``# conformance: ignore[P074] <reason>`` directive.
"""

from __future__ import annotations

import ast

from conformance.suite.checks._ast_common import _IgnoreDirective, make_finding
from conformance.suite.checks.app_name_alignment._code_app_name import CodeAppNameScan
from conformance.suite.checks.logging._constants import LOG_METHODS, LOGGER_NAMES
from conformance.suite.schema.findings import Finding

from ._derivation import SYSTEM_WORKFLOW_OWNERS
from ._rule import ADR, RULE_ID, SUPPRESSION_POLICY

_STAMPED_KEY = "app_name"
_LOG_CALL_METHODS = LOG_METHODS | {"log", "bind", "contextualize"}


def check_app_classes(
    code: CodeAppNameScan,
    app: str,
    directives_by_file: dict[str, dict[int, _IgnoreDirective]],
) -> list[Finding]:
    """P074 findings for leaf App classes that do not register *app*."""
    findings: list[Finding] = []
    for info in code.unresolvable:
        findings.append(
            make_finding(
                filename=info.filename,
                rule_id=RULE_ID,
                node=info.node,
                message=(
                    f"App class '{info.class_name}' sets 'name' to a non-literal "
                    f"value, so its registered name cannot be checked against the "
                    f"marketplace name '{app}'. Write it as a literal: "
                    f'name: ClassVar[str] = "{app}". See {ADR}. {SUPPRESSION_POLICY}'
                ),
                directives=directives_by_file.get(info.filename, {}),
            )
        )
    for info in code.resolved:
        if info.resolved_name == app:
            continue
        if SYSTEM_WORKFLOW_OWNERS.get(info.resolved_name or "") == app:
            # A system app registers its declared workflow type (publish's
            # ``PublishWorkflow``): ADR-0026 rule 5 keeps those seven as they are,
            # for the app that owns each one and no other.
            continue
        findings.append(
            make_finding(
                filename=info.filename,
                rule_id=RULE_ID,
                node=info.node,
                message=(
                    f"App class '{info.class_name}' registers '{info.resolved_name}' "
                    f"(its 'name', or its kebab-cased class name when no 'name' is "
                    f"set on it or a base), but the registered App name is the marketplace "
                    f"name '{app}'. Every workflow and activity type the class "
                    f"registers starts with it, and so does its object-store prefix. "
                    f'Declare name: ClassVar[str] = "{app}" on the class. An '
                    f"existing app renames in one pinned switch-over release "
                    f"(ADR-0026 rule 6). See {ADR}. (Replaces P025.) "
                    f"{SUPPRESSION_POLICY} Suppress with "
                    f"'# conformance: ignore[{RULE_ID}] <M5 issue> <reason>' on the "
                    f"class line."
                ),
                directives=directives_by_file.get(info.filename, {}),
            )
        )
    return findings


def _is_log_receiver(func: ast.Attribute) -> bool:
    obj = func.value
    if isinstance(obj, ast.Name):
        return obj.id in LOGGER_NAMES or obj.id == "logging"
    if isinstance(obj, ast.Attribute):
        return obj.attr in LOGGER_NAMES
    return False


def _passes_app_name(call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg == _STAMPED_KEY:
            return True
        if kw.arg == "extra" and isinstance(kw.value, ast.Dict):
            for key in kw.value.keys:
                if isinstance(key, ast.Constant) and key.value == _STAMPED_KEY:
                    return True
    return False


def check_log_calls(
    tree: ast.AST, filename: str, directives: dict[int, _IgnoreDirective]
) -> list[Finding]:
    """P074 findings for log calls that pass ``app_name`` themselves."""
    findings: list[Finding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr not in _LOG_CALL_METHODS:
            continue
        if not _is_log_receiver(func) or not _passes_app_name(node):
            continue
        findings.append(
            make_finding(
                filename=filename,
                rule_id=RULE_ID,
                node=node,
                message=(
                    f"This '{func.attr}' call passes 'app_name' itself. The "
                    f"framework stamps 'app' and the step name ('app_name') on "
                    f"every log record, and no call site may set or override "
                    f"either one (ADR-0026 rule 3): an override files the record "
                    f"under a name the run page never reads. Remove the "
                    f"'app_name' argument. See {ADR}. {SUPPRESSION_POLICY}"
                ),
                directives=directives,
            )
        )
    return findings
