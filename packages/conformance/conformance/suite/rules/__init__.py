"""Rule catalog — typed Python rule definitions, one module per ID series.

CATALOG is a MappingProxyType[str, RuleDefinition] keyed by rule ID.
O(1) lookup via get_rule(rule_id). Duplicate IDs raise ValueError at import time.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from conformance.suite.rules.app_name_alignment import (
    RULES as _APP_NAME_ALIGNMENT_RULES,
)
from conformance.suite.rules.atomic_publish import RULES as _ATOMIC_PUBLISH_RULES
from conformance.suite.rules.catalog_seam import RULES as _CATALOG_SEAM_RULES
from conformance.suite.rules.ci import RULES as _CI_RULES
from conformance.suite.rules.client_lifecycle import RULES as _CLIENT_LIFECYCLE_RULES
from conformance.suite.rules.client_seam import RULES as _CLIENT_SEAM_RULES
from conformance.suite.rules.contract_toolkit import RULES as _CONTRACT_TOOLKIT_RULES
from conformance.suite.rules.credential_seam import RULES as _CREDENTIAL_SEAM_RULES
from conformance.suite.rules.dependency import RULES as _D_RULES
from conformance.suite.rules.deprecation import RULES as _B_RULES
from conformance.suite.rules.determinism import RULES as _DETERMINISM_RULES
from conformance.suite.rules.dockerfile import RULES as _I_RULES
from conformance.suite.rules.entrypoint import RULES as _ENTRYPOINT_RULES
from conformance.suite.rules.entrypoint_alignment import RULES as _EP_ALIGNMENT_RULES
from conformance.suite.rules.error_handling import RULES as _E_RULES
from conformance.suite.rules.error_seam import RULES as _ERROR_SEAM_RULES
from conformance.suite.rules.fetch_failure_wiring import (
    RULES as _FETCH_FAILURE_WIRING_RULES,
)
from conformance.suite.rules.httpx_proxy import RULES as _HTTPX_PROXY_RULES
from conformance.suite.rules.logging import RULES as _L_RULES
from conformance.suite.rules.offload_cancel import RULES as _OFFLOAD_CANCEL_RULES
from conformance.suite.rules.optimizations import RULES as _O_RULES
from conformance.suite.rules.orchestration import RULES as _ORCHESTRATION_RULES
from conformance.suite.rules.persistence_seam import RULES as _PERSISTENCE_SEAM_RULES
from conformance.suite.rules.portability import RULES as _PORTABILITY_RULES
from conformance.suite.rules.preflight import RULES as _PREFLIGHT_RULES
from conformance.suite.rules.prescriptions import RULES as _P_RULES
from conformance.suite.rules.retry_ladder import RULES as _RETRY_LADDER_RULES
from conformance.suite.rules.run_scratch import RULES as _RUN_SCRATCH_RULES
from conformance.suite.rules.sdr import RULES as _SDR_RULES
from conformance.suite.rules.security import RULES as _S_RULES
from conformance.suite.rules.storage import RULES as _STORAGE_RULES
from conformance.suite.rules.tests import RULES as _T_RULES
from conformance.suite.rules.transform_templates import (
    RULES as _TRANSFORM_TEMPLATE_RULES,
)
from conformance.suite.schema.catalog import RuleDefinition


def _combine_rules(*series: tuple[RuleDefinition, ...]) -> dict[str, RuleDefinition]:
    """Combine rule series, raising ValueError on duplicate IDs. Used by tests."""
    result: dict[str, RuleDefinition] = {}
    for rules in series:
        for rule in rules:
            if rule.id in result:
                raise ValueError(f"duplicate rule ID: {rule.id!r}")
            result[rule.id] = rule
    return result


_ALL_SERIES: tuple[tuple[RuleDefinition, ...], ...] = (
    _E_RULES,
    _L_RULES,
    _CI_RULES,
    _D_RULES,
    _I_RULES,
    _O_RULES,
    _P_RULES,
    _PREFLIGHT_RULES,
    _ORCHESTRATION_RULES,
    _ERROR_SEAM_RULES,
    _DETERMINISM_RULES,
    _ENTRYPOINT_RULES,
    _STORAGE_RULES,
    _CLIENT_SEAM_RULES,
    _CATALOG_SEAM_RULES,
    _CLIENT_LIFECYCLE_RULES,
    _OFFLOAD_CANCEL_RULES,
    _HTTPX_PROXY_RULES,
    _RUN_SCRATCH_RULES,
    _PERSISTENCE_SEAM_RULES,
    _CREDENTIAL_SEAM_RULES,
    _EP_ALIGNMENT_RULES,
    _APP_NAME_ALIGNMENT_RULES,
    _SDR_RULES,
    _TRANSFORM_TEMPLATE_RULES,
    _T_RULES,
    _B_RULES,
    _CONTRACT_TOOLKIT_RULES,
    _S_RULES,
    _PORTABILITY_RULES,
    _ATOMIC_PUBLISH_RULES,
    _RETRY_LADDER_RULES,
    _FETCH_FAILURE_WIRING_RULES,
)


def _build_catalog() -> MappingProxyType[str, RuleDefinition]:
    return MappingProxyType(_combine_rules(*_ALL_SERIES))


CATALOG: Mapping[str, RuleDefinition] = _build_catalog()


def load_catalog() -> list[RuleDefinition]:
    """Return all rules in definition order (preserves ruleIndex for SARIF)."""
    return list(CATALOG.values())


def get_rule(rule_id: str) -> RuleDefinition:
    """O(1) lookup by rule ID. Raises KeyError if not found."""
    return CATALOG[rule_id]


def assert_registry_consistent(
    *,
    check_series: frozenset[str] | None = None,
    meta_series: frozenset[str] | None = None,
) -> None:
    """Validate sibling registries against the rule catalog (the single source).

    The catalog (``CATALOG`` / ``_ALL_SERIES``) is authoritative for which rule
    series exist.  The two sibling registries relate to it differently, so this
    is one helper with two checks rather than one equality:

    * ``check_series`` — the runner's registered checkers — must be a **subset**
      of the rule series.  A series may ship rule definitions + docs before its
      checker is implemented (the L-series today), so equality would be wrong.
    * ``meta_series`` — the doc generator's ``SeriesMeta`` prefixes — must
      **equal** the rule series: every defined series is expected to be
      documented, and an orphan ``SeriesMeta`` would render an empty doc.

    Each call site passes only the registry it owns; the other stays ``None``.
    Raises :class:`RuntimeError` on drift.
    """
    rule_series = frozenset(rule_id[0] for rule_id in CATALOG)
    if check_series is not None and not check_series <= rule_series:
        raise RuntimeError(
            "conformance registry drift: checker series "
            f"{sorted(check_series - rule_series)} have no rule definitions in "
            "the catalog (add them to conformance.suite.rules)"
        )
    if meta_series is not None and meta_series != rule_series:
        raise RuntimeError(
            "rule-doc registry drift: series with rules but no SeriesMeta="
            f"{sorted(rule_series - meta_series)}; SeriesMeta with no rules="
            f"{sorted(meta_series - rule_series)}"
        )
