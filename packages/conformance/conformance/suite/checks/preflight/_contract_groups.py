"""F016: group an app's entrypoints by the input contract each one takes.

A preflight scenario drives the handler with one input contract, so it proves
the same thing for every entrypoint that takes that contract. F016 asks for
each app-owned scenario once per distinct contract, not once per
``@entrypoint``.

An entrypoint's contract is the declaration its first parameter's annotation
resolves to, read the way K027 reads it for the contract ledger: through
imports (absolute, relative, ``import x as y``, ``from pkg import module``),
module-level rebindings, string annotations and ``Optional``/``Annotated``
wrappers, to the in-repo ``ClassDef`` that declares it. An SDK class imported
by name is the same contract wherever it is imported from the same module.

Grouping fails closed: an entrypoint whose contract does not resolve — no
annotation, a re-export the reader does not follow, anything else — stands
alone and owes the full matrix, so an app never owes fewer scenarios than its
contracts justify.
"""

from __future__ import annotations

import ast
from collections.abc import Sequence
from dataclasses import dataclass

from conformance.suite.checks.manifest_contract._entrypoint_class_names import (
    _index_module,
    _is_sdk_module,
    _module_name,
    _ModuleInfo,
    _Resolver,
    _unwrap,
)
from conformance.suite.checks.prescriptions._typed_boundaries import (
    _get_non_self_params,
)

from ._common import Registry, iter_entrypoints

#: The entrypoint an app with no ``@entrypoint`` owes the matrix for.
DEFAULT_ENTRYPOINT = "default"


@dataclass(frozen=True)
class ContractGroup:
    """Entrypoints that take one input contract, in name order."""

    entrypoints: tuple[str, ...]
    #: ``module:Class`` the group's entrypoints share; ``None`` when the
    #: contract did not resolve and the group is a single entrypoint.
    contract: str | None = None

    @property
    def representative(self) -> str:
        """The entrypoint a missing scenario is reported under."""
        return self.entrypoints[0]


def _sdk_contract(info: _ModuleInfo, expr: ast.expr) -> tuple[str, str] | None:
    """``(module, name)`` for a bare name imported from the SDK, else ``None``."""
    if not isinstance(expr, ast.Name):
        return None
    if expr.id in info.classes or expr.id in info.rebinds:
        return None
    origin = info.from_imports.get(expr.id)
    if origin is not None and _is_sdk_module(origin[0]):
        return origin
    return None


def _contract_of(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    info: _ModuleInfo | None,
    resolver: _Resolver,
) -> str | None:
    params = _get_non_self_params(func)
    if info is None or not params or params[0].annotation is None:
        return None
    expr = _unwrap(params[0].annotation)
    decl = resolver.resolve_expr(info.rel, expr)
    if decl is not None:
        return f"{_module_name(decl[0])[0]}:{decl[1]}"
    sdk = _sdk_contract(info, expr)
    return f"{sdk[0]}:{sdk[1]}" if sdk is not None else None


def contract_groups(reg: Registry) -> tuple[ContractGroup, ...]:
    """The app's entrypoints, grouped by the input contract each one takes.

    An app with no ``@entrypoint`` is one group, ``default``. An entrypoint
    name declared twice with different contracts, or once with an unresolved
    one, stands alone.
    """
    modules: dict[str, _ModuleInfo] = {}
    by_rel: dict[str, _ModuleInfo] = {}
    for src in reg.sources:
        rel = src.rel.replace("\\", "/")
        module, is_package = _module_name(rel)
        info = _ModuleInfo(rel=rel, module=module, is_package=is_package, tree=src.tree)
        _index_module(info)
        modules[module] = info
        by_rel[src.rel] = info
    resolver = _Resolver(modules)

    contracts: dict[str, set[str | None]] = {}
    for name, func, src in iter_entrypoints(reg):
        contracts.setdefault(name, set()).add(
            _contract_of(func, by_rel.get(src.rel), resolver)
        )
    if not contracts:
        return (ContractGroup((DEFAULT_ENTRYPOINT,)),)

    shared: dict[str, list[str]] = {}
    groups: list[ContractGroup] = []
    for name, found in contracts.items():
        contract = next(iter(found)) if len(found) == 1 else None
        if contract is None:
            groups.append(ContractGroup((name,)))
        else:
            shared.setdefault(contract, []).append(name)
    groups.extend(
        ContractGroup(tuple(sorted(names)), contract)
        for contract, names in shared.items()
    )
    return tuple(sorted(groups, key=lambda g: g.representative))


def group_of(groups: Sequence[ContractGroup]) -> dict[str, ContractGroup]:
    """Each entrypoint name → the group it belongs to."""
    return {entry: group for group in groups for entry in group.entrypoints}
