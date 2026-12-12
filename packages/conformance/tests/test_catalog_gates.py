"""Catalog tests: orthogonal_gate wiring, fix_locus and the guidance fields.

Split from ``test_catalog.py`` to keep each module under the line limit.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from conformance.suite.schema import load_catalog
from conformance.suite.schema.catalog import RuleDefinition
from conformance.suite.schema.disposition import (
    EnforcementTier,
    FixLocus,
    RuleMechanism,
    RuleScope,
)

# ── orthogonal_gate wiring ────────────────────────────────────────────────
#
# A gate name is only useful if something implements it. Declaring
# ``orthogonal_gate="docker-buidl"`` on a rule, or adding a new gate name without
# a matching prose contract, otherwise fails *silently at remediation time*:
# ``orthogonal-gate.prose.md`` fails closed on an unknown value, so every fix for
# that rule reverts and residues with nothing to distinguish it from a genuinely
# un-fixable finding. These tests move that failure to CI.


def _gate_dispatch_prose() -> str:
    from importlib.resources import files

    return (
        files("conformance")
        .joinpath("programs/functions/orthogonal-gate.prose.md")
        .read_text()
    )


def test_every_declared_gate_is_dispatched_by_the_prose() -> None:
    """Each distinct orthogonal_gate value appears in the dispatch contract."""
    dispatch = _gate_dispatch_prose()
    declared = {r.orthogonal_gate for r in load_catalog() if r.orthogonal_gate}
    missing = sorted(g for g in declared if f'"{g}"' not in dispatch)
    assert not missing, (
        f"orthogonal_gate value(s) {missing} are declared on rules but never "
        "dispatched in programs/functions/orthogonal-gate.prose.md — the "
        "dispatcher fails closed, so every fix for those rules would revert"
    )


def test_delegating_gates_have_a_prose_contract() -> None:
    """A gate that delegates has a functions/<gate>-gate.prose.md to delegate to."""
    from importlib.resources import files

    # "tests" and "skip" are handled inline by the dispatcher; the rest delegate.
    inline = {"tests", "skip"}
    declared = {r.orthogonal_gate for r in load_catalog() if r.orthogonal_gate}
    for gate in sorted(declared - inline):
        contract = files("conformance").joinpath(
            f"programs/functions/{gate}-gate.prose.md"
        )
        assert contract.is_file(), (
            f"orthogonal_gate={gate!r} delegates, but "
            f"programs/functions/{gate}-gate.prose.md does not exist"
        )


def test_i_series_uses_the_docker_build_gate() -> None:
    """Every I-series rule is gated by an actual image build.

    The dockerfile area was propose-only precisely because no gate validated a
    Dockerfile change: ``"tests"`` is blind there (a Dockerfile edit cannot move
    the Python suite) and ``"skip"``'s parse check has no Dockerfile parser. If any
    I rule loses this gate, the area silently returns to accepting unverified
    fixes under ``--apply-unverifiable``.
    """
    i_rules = [r for r in load_catalog() if r.id.startswith("I")]
    assert i_rules, "no I-series rules found — the guard below would be vacuous"
    wrong = {
        r.id: r.orthogonal_gate for r in i_rules if r.orthogonal_gate != "docker-build"
    }
    assert not wrong, f"I-series rules not gated by docker-build: {wrong}"


def test_docker_build_is_accepted_by_the_model() -> None:
    """The Literal admits the gate name, and a typo fails at definition time."""
    rule = RuleDefinition(
        id="I999",
        name="Probe",
        tier=EnforcementTier.BLOCK,
        mechanism=RuleMechanism.STATIC,
        scope=RuleScope.APP,
        category="dockerfile-probe",
        orthogonal_gate="docker-build",
    )
    assert rule.orthogonal_gate == "docker-build"
    props = rule.to_reporting_descriptor().properties
    assert props["atlan/orthogonalGate"] == "docker-build"

    with pytest.raises(ValidationError):
        # model_validate, not the constructor: the typo is the point, and a
        # literal the type checker rejects would fail pyright, not the model.
        RuleDefinition.model_validate(
            {
                "id": "I998",
                "name": "Typo",
                "tier": EnforcementTier.BLOCK,
                "mechanism": RuleMechanism.STATIC,
                "scope": RuleScope.APP,
                "category": "dockerfile-probe",
                "orthogonal_gate": "docker-buidl",
            }
        )


# ── fix_locus and the guidance fields ────────────────────────────────────────


def test_redundant_fix_locus_is_rejected() -> None:
    """A locus that only restates ``scope`` cannot be constructed.

    ``scope`` already says which repos a rule runs against, and the fix normally
    lands in that repo's own source.  Spelling that out again put a token on
    half the catalog that told a reader nothing — and a field that is usually
    noise stops being read on the occasions it matters, which is exactly when
    the fix is in the toolkit or the contract.  Rejecting it in the model rather
    than here means it cannot creep back one rule at a time.
    """
    for scope, locus in (
        (RuleScope.APP, FixLocus.APP),
        (RuleScope.BOTH, FixLocus.APP),
        (RuleScope.SDK, FixLocus.SDK),
    ):
        with pytest.raises(ValidationError, match="only restates scope"):
            RuleDefinition(
                id="E999",
                name="RedundantLocus",
                tier=EnforcementTier.WARN,
                mechanism=RuleMechanism.STATIC,
                scope=scope,
                category="test",
                fix_locus=locus,
            )


def test_fix_locus_is_optional_and_defaults_to_none() -> None:
    """Unset is the normal case, and reads as "the repo under scan".

    That is also the more accurate default for a ``both``-scoped rule: a literal
    ``app`` would have been wrong every time the rule fired on the SDK.
    """
    rule = RuleDefinition(
        id="E999",
        name="NoLocus",
        tier=EnforcementTier.WARN,
        mechanism=RuleMechanism.STATIC,
        scope=RuleScope.BOTH,
        category="test",
    )
    assert rule.fix_locus is None


def test_declared_loci_are_surprising_ones() -> None:
    """Every locus the catalog does declare points away from the obvious place.

    The point of keeping the field at all is the minority of rules where an app
    engineer reading the finding would look in the wrong file.  This asserts the
    catalog holds that shape rather than drifting back to a per-rule restatement
    of ``scope``.
    """
    declared = {r.id: r.fix_locus for r in load_catalog() if r.fix_locus is not None}
    assert declared, (
        "the informative loci (contract/toolkit/packaging/ci/tests) are gone"
    )
    obvious = {
        r.id
        for r in load_catalog()
        if r.fix_locus is not None
        and r.fix_locus is (FixLocus.SDK if r.scope is RuleScope.SDK else FixLocus.APP)
    }
    assert not obvious, f"fix_locus restates scope on: {sorted(obvious)}"


def test_non_app_loci_explain_themselves() -> None:
    """A BLOCK rule the app cannot fix alone must say what to do instead.

    A ``contract``, ``toolkit`` or ``sdk`` locus means an app engineer reading
    the finding will look in the wrong place. A blocking finding with no route
    to a fix is what stalls a remediation lane indefinitely, so those rules have
    to carry at least one of ``canonical_reference`` / ``rule_interactions`` /
    ``terminal_state``.
    """
    needs_help = {FixLocus.TOOLKIT, FixLocus.SDK, FixLocus.CONTRACT}
    silent = [
        r.id
        for r in load_catalog()
        if r.fix_locus in needs_help
        and r.tier is EnforcementTier.BLOCK
        and not (r.canonical_reference or r.rule_interactions or r.terminal_state)
    ]
    assert not silent, (
        "BLOCK rules whose fix is not in the app must carry guidance "
        f"(canonical_reference / rule_interactions / terminal_state): {silent}"
    )
