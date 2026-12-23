"""F004 PreflightMetadataContractParity.

On the gate path ``PreflightInput.metadata`` is rebuilt from the extraction
input's ``model_dump()`` (``by_alias=False`` → field *names*, plus the
underscore→hyphen variant added by ``_config_from_snapshot``). A metadata key
read inside ``preflight_check`` that is absent from the union of every entrypoint
Input contract's field names is silently missing there, and a defensive
``.get(key, default)`` read passes vacuously with the wrong config. Field
*aliases* are deliberately not treated as allowed: ``model_dump`` does not emit
them, so a read via a differently-stemmed alias genuinely misses at runtime and
should fire.
"""

from __future__ import annotations

import ast

from conformance.suite.checks._ast_common import make_finding
from conformance.suite.checks._entrypoint_contract_fields import resolve_contract_fields
from conformance.suite.checks._sdk_contract_mixins import SDK_TEMPLATE_CONTRACT_FIELDS
from conformance.suite.checks.prescriptions._error_code_prefix import ClassRecord
from conformance.suite.checks.prescriptions._typed_boundaries import (
    _get_non_self_params,
)
from conformance.suite.schema.findings import Finding

from ._common import Registry, contracts_for_site, find_preflight_check_sites, norm_key

_F004 = "F004"


def scan(reg: Registry) -> list[Finding]:
    findings: list[Finding] = []
    for src, func in find_preflight_check_sites(reg):
        input_contracts = contracts_for_site(reg, src)
        if not input_contracts:
            continue
        allowed: set[str] = set()
        unresolved = False
        for name in input_contracts:
            rec = reg.by_name.get(name)
            if rec is None and name in SDK_TEMPLATE_CONTRACT_FIELDS:
                allowed.update(
                    norm_key(f.name) for f in SDK_TEMPLATE_CONTRACT_FIELDS[name]
                )
                continue
            if rec is None or _opts_into_extra_keys(name, reg, set()):
                unresolved = True
                break
            aliases = reg.aliases_by_rel.get(rec.file, {})
            for fi in resolve_contract_fields(rec.node, aliases, reg.by_name):
                allowed.add(norm_key(fi.name))
        if unresolved:
            continue
        params = _get_non_self_params(func)
        if not params:
            continue
        param = params[0].arg
        for key, node in _metadata_reads(func, param):
            if norm_key(key) not in allowed:
                findings.append(
                    make_finding(
                        filename=src.rel,
                        rule_id=_F004,
                        node=node,
                        message=(
                            f"preflight_check reads metadata key '{key}', which is not a "
                            f"field on any entrypoint Input contract "
                            f"({', '.join(sorted(input_contracts))}). On the gate path "
                            "metadata is rebuilt from the extraction input's model_dump, "
                            "so this key is silently absent and the read passes vacuously. "
                            "Declare it on the extraction input contract or stop reading it."
                        ),
                        directives=src.directives,
                    )
                )
    return findings


def _metadata_reads(
    func: ast.AsyncFunctionDef, param: str
) -> list[tuple[str, ast.AST]]:
    """Return ``(key, node)`` for literal ``<param>.metadata.get("k")`` / ``[...]`` reads."""
    reads: list[tuple[str, ast.AST]] = []
    for node in ast.walk(func):
        if isinstance(node, ast.Call) and _is_metadata_get(node, param):
            if node.args and _str_const(node.args[0]) is not None:
                reads.append((_str_const(node.args[0]), node))  # pyright: ignore[reportArgumentType]
        elif isinstance(node, ast.Subscript) and _is_metadata_attr(node.value, param):
            key = _str_const(node.slice)
            if key is not None:
                reads.append((key, node))
    return reads


def _is_metadata_get(call: ast.Call, param: str) -> bool:
    func = call.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "get"
        and _is_metadata_attr(func.value, param)
    )


def _is_metadata_attr(node: ast.expr, param: str) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "metadata"
        and isinstance(node.value, ast.Name)
        and node.value.id == param
    )


def _str_const(node: ast.expr) -> str | None:
    return (
        node.value
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        else None
    )


def _config_allows_extra(value: ast.expr) -> bool:
    """True if a ``model_config`` value opts into extra keys.

    Both pydantic v2 forms count and mirror the SDK runtime check
    (``base.py`` ``model_config.get("extra") == "allow"``): the
    ``ConfigDict(extra="allow")`` call and the dict literal ``{"extra": "allow"}``.
    """
    if isinstance(value, ast.Call):
        return any(
            kw.arg == "extra"
            and isinstance(kw.value, ast.Constant)
            and kw.value.value == "allow"
            for kw in value.keywords
        )
    if isinstance(value, ast.Dict):
        return any(
            isinstance(k, ast.Constant)
            and k.value == "extra"
            and isinstance(v, ast.Constant)
            and v.value == "allow"
            for k, v in zip(value.keys, value.values, strict=True)
        )
    return False


def _opts_into_extra_keys(name: str, reg: Registry, seen: set[str]) -> bool:
    """True if *name* or an in-repo ancestor keeps undeclared keys (``extra="allow"``).

    Only a genuine ``model_config`` opting into extras counts (``ConfigDict(extra="allow")``
    or ``{"extra": "allow"}``). Note that ``allow_unbounded_fields=True`` does NOT: it only
    skips payload-safety type validation (``application_sdk/contracts/base.py``
    ``__init_subclass__``); the extra policy stays pydantic-default ``"ignore"``, so
    undeclared metadata keys are still dropped — exactly the drift F004 must keep catching.
    """
    if name in seen:
        return False
    seen.add(name)
    rec: ClassRecord | None = reg.by_name.get(name)
    if rec is None:
        return False
    for stmt in rec.node.body:
        targets = (
            stmt.targets
            if isinstance(stmt, ast.Assign)
            else [stmt.target]
            if isinstance(stmt, ast.AnnAssign)
            else []
        )
        is_model_config = any(
            isinstance(t, ast.Name) and t.id == "model_config" for t in targets
        )
        if (
            is_model_config
            and stmt.value is not None
            and _config_allows_extra(stmt.value)
        ):
            return True
    return any(_opts_into_extra_keys(base, reg, seen) for base in rec.bases)
