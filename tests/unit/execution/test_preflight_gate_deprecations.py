"""The deprecated compatibility surface #3685 removed without a cycle.

3.36.0 shipped seven names gone from ``preflight_gate``. Every consumer that
imported one broke on ``ImportError`` at its next lock refresh — 15 repos, all in
test suites — with no ``DeprecationWarning`` and no migration window. These tests
pin the restored surface on two axes:

* **value parity** — each alias resolves to exactly what the pre-3.36.0 name held,
  so a consumer on the shim behaves identically to one on 3.35.0;
* **the nudge** — each access or call emits a ``DeprecationWarning`` naming the
  replacement and the removal version, because a shim that migrates nobody just
  moves the same breakage to 3.40.0.

The literals here are transcribed from the module at ``v3.35.0``, not from the
current source, so they keep their meaning if the replacements are refactored
again: a test asserting ``alias == replacement`` would pass even if both drifted
off the value consumers actually depend on.
"""

from __future__ import annotations

import warnings

import pytest

from application_sdk.constants import PREFLIGHT_GATE_MODE_ENV
from application_sdk.errors.base import AppError
from application_sdk.errors.categories import FailureCategory
from application_sdk.errors.leaves import (
    AuthError,
    CancelledError,
    DependencyUnavailableError,
    RateLimitedError,
    ResourceExhaustedError,
    SourceUnavailableError,
)
from application_sdk.execution._temporal import preflight_gate
from application_sdk.execution._temporal.preflight_gate import (
    DEPRECATED_FAIL_OPEN_REMOVED_IN,
    GATE_ATTEMPTS_DEFAULT,
    GATE_ATTEMPTS_MAX,
    GATE_ATTEMPTS_MIN,
    GATE_TIMEOUT_DEFAULT_SECONDS,
    GATE_TIMEOUT_MAX_SECONDS,
    GATE_TIMEOUT_MIN_SECONDS,
    PreflightClassification,
    PreflightGateMode,
)

# Transcribed from application_sdk/execution/_temporal/preflight_gate.py at v3.35.0.
_V3_35_CLASSIFICATION_VERDICT = "verdict"
_V3_35_GATE_BROKEN_CATEGORIES = frozenset(
    {
        FailureCategory.DEPENDENCY_UNAVAILABLE,
        FailureCategory.RATE_LIMITED,
        FailureCategory.RESOURCE_EXHAUSTED,
        FailureCategory.CANCELLED,
    }
)

_DEPRECATED_CONSTANT_NAMES = (
    "_GATE_BROKEN_CATEGORIES",
    "CLASSIFICATION_VERDICT",
)

# Removed in FND-4111: no consumer used them (FND-4110's audit), so they went
# before the rest of the 3.40.0 set. ``UNVERIFIABLE_CHECK_NAME`` lives on in
# ``handler.contracts``; only the ``preflight_gate`` alias is gone.
_REMOVED_CONSTANT_NAMES = (
    "CLASSIFICATION_GATE_BROKEN",
    "CLASSIFICATION_SOURCE_UNVERIFIABLE",
    "GATE_RETRY",
    "UNVERIFIABLE_CHECK_NAME",
)


class TestDeprecatedConstantValues:
    """Each alias still holds exactly what 3.35.0 held."""

    def test_classification_verdict_keeps_its_wire_value(self) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            assert (
                preflight_gate.CLASSIFICATION_VERDICT == _V3_35_CLASSIFICATION_VERDICT
            )

    def test_classification_aliases_are_the_str_value_not_the_enum(self) -> None:
        """3.35.0 held plain strings; a consumer may serialise or compare them.

        Handing back the ``PreflightClassification`` member instead would pass an
        ``==`` against the string on a ``str``-mixin enum but change ``type()``,
        ``json.dumps`` and dict-key identity for everyone on the shim.
        """
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            value = preflight_gate.CLASSIFICATION_VERDICT
        assert type(value) is str
        assert value == PreflightClassification.VERDICT.value

    def test_gate_broken_categories_is_the_same_four_members(self) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            assert (
                preflight_gate._GATE_BROKEN_CATEGORIES == _V3_35_GATE_BROKEN_CATEGORIES
            )


class TestRemovedConstants:
    """The aliases FND-4111 removed are gone, not silently served."""

    @pytest.mark.parametrize("name", _REMOVED_CONSTANT_NAMES)
    def test_removed_alias_raises_attribute_error(self, name: str) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            with pytest.raises(AttributeError, match="no attribute"):
                getattr(preflight_gate, name)

    def test_unverifiable_check_name_stays_in_contracts(self) -> None:
        from application_sdk.handler.contracts import UNVERIFIABLE_CHECK_NAME

        assert UNVERIFIABLE_CHECK_NAME == "preflightVerdict"


class TestDeprecationNudge:
    """A shim that warns nobody just moves the same breakage to 3.40.0."""

    @pytest.mark.parametrize("name", _DEPRECATED_CONSTANT_NAMES)
    def test_every_constant_access_warns(self, name: str) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            getattr(preflight_gate, name)
        assert len(caught) == 1
        assert issubclass(caught[0].category, DeprecationWarning)

    @pytest.mark.parametrize("name", _DEPRECATED_CONSTANT_NAMES)
    def test_every_constant_notice_names_target_and_removal(self, name: str) -> None:
        """B002's two requirements, asserted at the notice a caller actually sees."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            getattr(preflight_gate, name)
        message = str(caught[0].message)
        assert "use " in message
        assert f"removed in v{DEPRECATED_FAIL_OPEN_REMOVED_IN}" in message

    def test_deprecated_functions_warn_when_called(self) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            preflight_gate.resolve_gate_budget_seconds(30)
            preflight_gate.resolve_gate_attempts(2)
            preflight_gate._is_gate_broken(ValueError("x"))
        assert len(caught) == 3
        assert all(issubclass(c.category, DeprecationWarning) for c in caught)

    def test_unknown_attribute_still_raises(self) -> None:
        """``__getattr__`` must not turn every typo into a silent ``None``."""
        with pytest.raises(AttributeError, match="no attribute"):
            _ = preflight_gate.definitely_not_a_gate_symbol


class TestDeprecatedEnforceKeyword:
    """The ``enforce`` keyword #3685 replaced with ``mode``.

    Not a removed *name*, so the blast-radius count built from names missed it —
    `build_preflight_gate_activity` still exists, it just rejects the keyword
    every caller passes. One live caller is known (a connector's gate test
    passing ``enforce=False``); on `log_gate_posture` ``enforce`` was
    keyword-*required*, so every caller of it passed one.
    """

    def test_builder_accepts_the_live_caller_shape(self) -> None:
        """The exact call shape found in a connector's gate test."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            activity = preflight_gate.build_preflight_gate_activity(
                object(),  # type: ignore[arg-type]
                "teradata",
                enforce=False,
                budget_seconds=30,
                attempts=2,
            )
        assert callable(activity)
        assert len(caught) == 1
        assert issubclass(caught[0].category, DeprecationWarning)

    @pytest.mark.parametrize(
        ("enforce", "enforces"),
        [(True, True), (False, False)],
    )
    def test_enforce_maps_onto_the_posture_it_meant(
        self, enforce: bool, enforces: bool
    ) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            resolved = preflight_gate._mode_from_deprecated_enforce(
                callable_name="t", mode=None, enforce=enforce, default=None
            )
        assert resolved.enforces is enforces

    def test_log_gate_posture_accepts_the_deprecated_keyword(self) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            preflight_gate.log_gate_posture("app", enforce=True, budget_seconds=30)
        assert len(caught) == 1
        assert issubclass(caught[0].category, DeprecationWarning)

    def test_notice_names_target_and_removal(self) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            preflight_gate.log_gate_posture("app", enforce=False, budget_seconds=30)
        message = str(caught[0].message)
        assert "use mode=" in message
        assert f"removed in v{DEPRECATED_FAIL_OPEN_REMOVED_IN}" in message

    def test_both_spellings_is_a_type_error(self) -> None:
        """Silently picking a winner would hide a half-finished migration."""
        with pytest.raises(TypeError, match="both 'mode' and the deprecated"):
            preflight_gate.log_gate_posture(
                "app",
                mode=PreflightGateMode.HARD,
                enforce=True,
                budget_seconds=30,
            )

    def test_mode_stays_required_where_it_was(self) -> None:
        """``mode`` only carries a default so an ``enforce`` caller can omit it."""
        with pytest.raises(TypeError, match="missing required keyword"):
            preflight_gate.log_gate_posture("app", budget_seconds=30)

    def test_builder_still_defaults_to_soft(self) -> None:
        """Omitting both kept v3.35.0's ``enforce=False`` default."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            resolved = preflight_gate._mode_from_deprecated_enforce(
                callable_name="build_preflight_gate_activity",
                mode=None,
                enforce=None,
                default=PreflightGateMode.SOFT,
            )
        assert resolved is PreflightGateMode.SOFT
        assert resolved.enforces is False
        assert caught == []

    def test_mode_alone_does_not_warn(self) -> None:
        """Callers already migrated pay nothing."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            preflight_gate.log_gate_posture(
                "app", mode=PreflightGateMode.HARD, budget_seconds=30
            )
        assert caught == []


class TestDeprecatedResolvers:
    """The two resolvers still clamp and return a bare int, as 3.35.0 did."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (30, 30),
            # Out of range clamps to the bound; only an unusable declaration
            # falls back to the default. 3.35.0 drew the line the same way.
            (GATE_TIMEOUT_MAX_SECONDS + 1, GATE_TIMEOUT_MAX_SECONDS),
            (0, GATE_TIMEOUT_MIN_SECONDS),
            ("not-a-number", GATE_TIMEOUT_DEFAULT_SECONDS),
            (None, GATE_TIMEOUT_DEFAULT_SECONDS),
        ],
    )
    def test_budget_clamps_and_returns_an_int(self, raw: object, expected: int) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            resolved = preflight_gate.resolve_gate_budget_seconds(raw)
        assert resolved == expected
        assert type(resolved) is int

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (1, 1),
            (GATE_ATTEMPTS_MAX + 1, GATE_ATTEMPTS_MAX),
            (0, GATE_ATTEMPTS_MIN),
            ("nope", GATE_ATTEMPTS_DEFAULT),
            (None, GATE_ATTEMPTS_DEFAULT),
        ],
    )
    def test_attempts_clamps_and_returns_an_int(
        self, raw: object, expected: int
    ) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            resolved = preflight_gate.resolve_gate_attempts(raw)
        assert resolved == expected
        assert type(resolved) is int


class TestDeprecatedIsGateBroken:
    """The predicate still splits errors exactly where 3.35.0 split them."""

    @pytest.mark.parametrize(
        "exc",
        [
            DependencyUnavailableError(message="dapr down"),
            RateLimitedError(message="429"),
            ResourceExhaustedError(message="no disk"),
            CancelledError(message="cancelled"),
        ],
    )
    def test_plumbing_categories_are_gate_broken(self, exc: AppError) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            assert preflight_gate._is_gate_broken(exc) is True

    @pytest.mark.parametrize(
        "exc",
        [
            SourceUnavailableError(message="source down"),
            AuthError(message="bad creds"),
            ValueError("untyped handler crash"),
        ],
    )
    def test_source_and_untyped_failures_are_not(self, exc: BaseException) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            assert preflight_gate._is_gate_broken(exc) is False

    def test_agrees_with_the_published_category_set(self) -> None:
        """The predicate and the set it was built from cannot drift apart."""
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            categories = preflight_gate._GATE_BROKEN_CATEGORIES
            broken = preflight_gate._is_gate_broken(
                DependencyUnavailableError(message="x")
            )
        assert FailureCategory.DEPENDENCY_UNAVAILABLE in categories
        assert broken is True


class TestResolveGateEnforcementShim:
    """The tenth symbol #3685 removed, missed by the first restore pass.

    It lived in ``worker`` rather than ``preflight_gate``, so the name-level diff
    that found the other nine never saw it. Consumers import it directly and got
    an ``ImportError`` -- two app repos failed their SDK bump on exactly that.
    """

    @staticmethod
    def _app(mode: object) -> type:
        return type("_App", (), {"preflight_gate_mode": mode})

    def test_hard_declares_enforcement(self) -> None:
        from application_sdk.execution._temporal.worker import _resolve_gate_enforcement

        assert _resolve_gate_enforcement(self._app("hard")) is True

    @pytest.mark.parametrize("mode", ["soft", "HARDLY", "", None])
    def test_everything_else_is_soft(self, mode: object) -> None:
        """Blocking stays a deliberate opt-in; a typo never aborts a run."""
        from application_sdk.execution._temporal.worker import _resolve_gate_enforcement

        assert _resolve_gate_enforcement(self._app(mode)) is False

    def test_undeclared_app_is_soft(self) -> None:
        from application_sdk.execution._temporal.worker import _resolve_gate_enforcement

        assert _resolve_gate_enforcement(None) is False

    def test_it_warns_like_the_other_nine(self) -> None:
        from application_sdk.execution._temporal.worker import _resolve_gate_enforcement

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            _resolve_gate_enforcement(self._app("hard"))
        assert len(caught) == 1
        assert issubclass(caught[0].category, DeprecationWarning)
        message = str(caught[0].message)
        assert "resolve_gate_mode" in message
        assert f"removed in v{DEPRECATED_FAIL_OPEN_REMOVED_IN}" in message

    def test_it_tracks_the_enum_rather_than_reimplementing_it(self) -> None:
        """The shim must not drift from the posture the gate actually applies."""
        from application_sdk.app.base import App
        from application_sdk.execution._temporal.preflight_gate import resolve_gate_mode
        from application_sdk.execution._temporal.worker import _resolve_gate_enforcement

        for mode in ("hard", "soft", "nonsense", None):
            # A real App subclass: resolve_gate_mode reads the posture the
            # class builds from the deprecated ClassVar, the shim the ClassVar.
            with pytest.warns(DeprecationWarning, match="preflight_gate_mode"):
                app = type("_App", (App,), {"preflight_gate_mode": mode})
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                enforces = _resolve_gate_enforcement(app)
            assert enforces is resolve_gate_mode(app).enforces


class TestResolveGateEnforcementEnvLever:
    """The shim must resolve exactly as 3.35 did, env precedence included.

    The first restore returned the declared posture alone, reasoning that #3685
    had made the lever inert for the gate. Apps test *this function*, not the
    gate: atlan-dbt-app and atlan-cosmosdb-app both assert the env var can
    downgrade to soft without an app release, and both went red on a lock
    refresh that carried the shim. A compatibility shim that changes behaviour
    is the break it exists to prevent.
    """

    @staticmethod
    def _app(mode: object) -> type:
        return type("_App", (), {"preflight_gate_mode": mode})

    @pytest.fixture(autouse=True)
    def _clear_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv(PREFLIGHT_GATE_MODE_ENV, raising=False)

    def test_env_soft_overrides_a_declared_hard(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Ops revert to soft without an app release -- the asserted contract."""
        from application_sdk.execution._temporal.worker import _resolve_gate_enforcement

        monkeypatch.setenv(PREFLIGHT_GATE_MODE_ENV, "soft")
        assert _resolve_gate_enforcement(self._app("hard")) is False

    def test_env_hard_overrides_a_declared_soft(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from application_sdk.execution._temporal.worker import _resolve_gate_enforcement

        monkeypatch.setenv(PREFLIGHT_GATE_MODE_ENV, "hard")
        assert _resolve_gate_enforcement(self._app("soft")) is True

    def test_an_empty_value_is_not_an_override(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Empty falls through to the declared attribute, as 3.35 did."""
        from application_sdk.execution._temporal.worker import _resolve_gate_enforcement

        monkeypatch.setenv(PREFLIGHT_GATE_MODE_ENV, "")
        assert _resolve_gate_enforcement(self._app("hard")) is True

    def test_a_whitespace_value_IS_an_override_and_resolves_soft(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Faithful to 3.35, which tested truthiness before stripping.

        "   " is truthy, so it takes the override branch and fails the == "hard"
        comparison. Pinned because it is the kind of edge a rewrite silently
        "tidies" into falling through -- which would be a behaviour change in a
        shim whose only job is not to have one.
        """
        from application_sdk.execution._temporal.worker import _resolve_gate_enforcement

        monkeypatch.setenv(PREFLIGHT_GATE_MODE_ENV, "   ")
        assert _resolve_gate_enforcement(self._app("hard")) is False

    def test_a_malformed_value_resolves_soft(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Only the literal "hard" enforces; blocking stays deliberate."""
        from application_sdk.execution._temporal.worker import _resolve_gate_enforcement

        monkeypatch.setenv(PREFLIGHT_GATE_MODE_ENV, "HARDLY")
        assert _resolve_gate_enforcement(self._app("hard")) is False

    def test_unset_env_reads_the_declared_posture(self) -> None:
        from application_sdk.execution._temporal.worker import _resolve_gate_enforcement

        assert _resolve_gate_enforcement(self._app("hard")) is True
        assert _resolve_gate_enforcement(self._app("soft")) is False


# The ``handler._preflight_outcome`` names ``preflight_gate`` re-exported as
# ``X as X`` after FND-3280 moved them (FND-4122). Listed by hand, not read from
# the module, so a name dropped from the shim fails here instead of vanishing.
_OUTCOME_REEXPORT_NAMES = (
    "_CLIENT_FAULT_CATEGORIES",
    "_INTERACTIVE_ROW_IS_LOUD",
    "_LOG_ROW_IS_ONLY_CHANNEL",
    "EMPTY_CHECK_MATRIX",
    "FAILURE_AUDIENCE_KEY",
    "FAILURE_CHECK_KEY",
    "FAILURE_MESSAGE_KEY",
    "FAILURE_SUGGESTED_ACTION_KEY",
    "GATE_BLOCKING_CATEGORIES",
    "GATE_RETRIED_CATEGORIES",
    "INTERACTIVE_RAISE_OUTCOMES",
    "PREFLIGHT_FALLBACK_CODE",
    "PreflightRowOutcome",
    "PreflightSurface",
    "_attributed_check",
    "_check_matrix_json",
    "_failure_fields",
    "_fallback_failure",
    "_fallback_message",
    "_is_client_fault",
    "_log_row_is_only_channel",
    "_primary_failure",
    "_proceeded_failure",
    "_stamped",
    "emit_preflight_check_outcome",
    "emit_preflight_crash_outcome",
    "rows_outside_tiers",
    "warn_if_partial",
)
_OUTCOME_REEXPORT_REMOVED_IN = "3.65.0"
# Where each notice sends a caller, when it is not the name's
# ``handler._preflight_outcome`` home: the two category sets have a public home.
_OUTCOME_REEXPORT_TARGETS = {
    "GATE_BLOCKING_CATEGORIES": "application_sdk.preflight.policy.BLOCKING",
    "GATE_RETRIED_CATEGORIES": "application_sdk.preflight.policy.RETRIED",
}
# The attribution helpers have no replacement to import: the notice tells a
# caller what to assert on instead.
_OUTCOME_REEXPORT_MIGRATIONS = {
    "_attributed_check": "assert on your handler's own PreflightOutput instead",
    "_primary_failure": "assert on your handler's own PreflightOutput instead",
}
# The four names apps still use keep the v4.0.0 horizon instead of 3.65.0: the
# category sets' public home first ships in 3.64.0, and nothing public replaces
# the two attribution helpers yet.
_OUTCOME_REEXPORT_REMOVED_IN_OVERRIDES = {
    "GATE_BLOCKING_CATEGORIES": "4.0.0",
    "GATE_RETRIED_CATEGORIES": "4.0.0",
    "_attributed_check": "4.0.0",
    "_primary_failure": "4.0.0",
}


class TestDeprecatedOutcomeReexports:
    """The ``_preflight_outcome`` re-exports still import, and each one warns."""

    @pytest.mark.parametrize("name", _OUTCOME_REEXPORT_NAMES)
    def test_access_returns_the_object_from_its_home(self, name: str) -> None:
        """The same object, not a copy, so a patch at the home reaches it."""
        from application_sdk.handler import _preflight_outcome

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            served = getattr(preflight_gate, name)
        assert served is getattr(_preflight_outcome, name)

    @pytest.mark.parametrize("name", _OUTCOME_REEXPORT_NAMES)
    def test_access_warns_with_target_and_its_own_removal(self, name: str) -> None:
        """B002's two parts, and each name's own horizon, not the older aliases' 3.40.0."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            getattr(preflight_gate, name)
        assert len(caught) == 1
        assert issubclass(caught[0].category, DeprecationWarning)
        message = str(caught[0].message)
        assert message.startswith(f"{preflight_gate.__name__}.{name} is deprecated;")
        target = _OUTCOME_REEXPORT_TARGETS.get(
            name, f"application_sdk.handler._preflight_outcome.{name}"
        )
        removed_in = _OUTCOME_REEXPORT_REMOVED_IN_OVERRIDES.get(
            name, _OUTCOME_REEXPORT_REMOVED_IN
        )
        migration = _OUTCOME_REEXPORT_MIGRATIONS.get(name, f"use {target} instead")
        assert migration in message
        assert message.endswith(f"removed in v{removed_in}.")

    @pytest.mark.parametrize("name", sorted(_OUTCOME_REEXPORT_TARGETS))
    def test_the_category_sets_are_their_public_policy_sets(self, name: str) -> None:
        """The notice's target holds the very object the alias serves."""
        import importlib

        module, _, attr = _OUTCOME_REEXPORT_TARGETS[name].rpartition(".")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            served = getattr(preflight_gate, name)
        assert served is getattr(importlib.import_module(module), attr)

    @pytest.mark.parametrize("name", _OUTCOME_REEXPORT_NAMES)
    def test_from_import_warns_at_the_importing_line(self, name: str) -> None:
        """The form every consumer in the audit used: ``from ... import X``."""
        consumer = compile(
            f"from application_sdk.execution._temporal.preflight_gate import {name}",
            "<consumer>",
            "exec",
        )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            # A fixed import statement, run as a consumer module would run it.
            exec(consumer, {})
        assert len(caught) == 1
        # Attributed to the consumer's own line, not to the shim or importlib.
        assert caught[0].filename == "<consumer>"

    @pytest.mark.parametrize("name", _OUTCOME_REEXPORT_NAMES)
    def test_the_name_is_not_bound_on_the_module(self, name: str) -> None:
        """A real binding would resolve before ``__getattr__`` and never warn."""
        assert name not in vars(preflight_gate)

    def test_the_gate_itself_reaches_none_of_them(self) -> None:
        """The SDK's own import of the gate must not trip its own shim.

        A fresh import under ``error`` fails if any module-level code reads a
        deprecated name through ``preflight_gate``.
        """
        import importlib
        import sys

        from application_sdk.execution import _temporal

        # The fresh import rebinds the parent package's attribute as well as
        # sys.modules. Restore both, or ``from ..._temporal import
        # preflight_gate`` in a later test gets a second module object whose
        # classes are not the ones the dotted import returns.
        saved = sys.modules.pop(preflight_gate.__name__)
        saved_attr = _temporal.preflight_gate
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", DeprecationWarning)
                importlib.import_module(preflight_gate.__name__)
        finally:
            sys.modules[preflight_gate.__name__] = saved
            _temporal.preflight_gate = saved_attr
        assert _temporal.preflight_gate is sys.modules[preflight_gate.__name__]
