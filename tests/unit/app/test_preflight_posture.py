"""``App.preflight_posture`` is the one preflight declaration (FND-4123).

The seven ``preflight_*`` ClassVars it replaces still work until v4.0.0: a class
that sets one gets its posture built from them and a DeprecationWarning, and a
class that declares a ``Posture`` gets the seven names set from it. Either way
the posture and the seven names agree, so a reader of either sees the same
setting.

Every test defines its class inside the test body: resolution runs from
``__init_subclass__``, so class definition is the act under test.
"""

from __future__ import annotations

import dataclasses
import warnings

import pytest

from application_sdk.app._app_config_validation import (
    LEGACY_POSTURE_FIELDS,
    config_problems,
)
from application_sdk.app.base import App
from application_sdk.execution._temporal.preflight_gate import (
    coerce_gate_mode,
    resolve_gate_mode,
)
from application_sdk.handler.contracts import PreflightGateMode
from application_sdk.preflight.policy import Posture

_MODES = ("preflight_gate_mode", "preflight_warmup_mode")


def _define(name: str = "PostureProbe", base: type[App] = App, **attrs: object):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        cls = type(name, (base,), attrs)
    deprecations = [
        w
        for w in caught
        if issubclass(w.category, DeprecationWarning)
        and "preflight_posture = Posture(...)" in str(w.message)
    ]
    return cls, deprecations


def _assert_agrees(cls: type[App]) -> None:
    """The posture and the seven deprecated names say the same thing."""
    posture = cls.preflight_posture
    for attr, field in LEGACY_POSTURE_FIELDS:
        legacy = getattr(cls, attr)
        if attr in _MODES:
            legacy = coerce_gate_mode(legacy)
        assert legacy == getattr(posture, field), attr


class TestDefaults:
    def test_posture_defaults_are_the_classvar_defaults(self) -> None:
        """Defaults equal today's: an app that declares nothing is unchanged."""
        assert App.preflight_posture == Posture()
        _assert_agrees(App)

    def test_every_deprecated_classvar_maps_to_a_distinct_field(self) -> None:
        fields = {f.name for f in dataclasses.fields(Posture)}
        mapped = [field for _, field in LEGACY_POSTURE_FIELDS]
        assert sorted(mapped) == sorted(fields)
        assert all(hasattr(App, attr) for attr, _ in LEGACY_POSTURE_FIELDS)

    def test_a_class_declaring_nothing_inherits_everything(self) -> None:
        cls, deprecations = _define()
        assert deprecations == []
        assert cls.preflight_posture is App.preflight_posture
        assert "preflight_posture" not in vars(cls)


class TestDeclaredPosture:
    def test_it_sets_the_deprecated_names(self) -> None:
        posture = Posture(
            gate_mode=PreflightGateMode.HARD,
            warmup_mode=PreflightGateMode.HARD,
            gate_timeout_seconds=250,
            gate_max_attempts=1,
            warmup_ceiling_seconds=1800,
            warmup_probe_timeout_seconds=20,
            verify_storage=True,
        )
        cls, deprecations = _define(preflight_posture=posture)
        assert deprecations == []
        assert cls.preflight_posture is posture
        # What the SDK readers outside the worker, and app tests, read.
        assert cls.preflight_gate_mode == "hard"
        assert cls.preflight_gate_timeout_seconds == 250
        assert cls.preflight_verify_storage is True
        _assert_agrees(cls)

    def test_the_gate_reads_it(self) -> None:
        cls, _ = _define(preflight_posture=Posture(gate_mode=PreflightGateMode.HARD))
        assert resolve_gate_mode(cls) is PreflightGateMode.HARD

    def test_a_valid_posture_reports_no_problem(self) -> None:
        cls, _ = _define(preflight_posture=Posture(gate_mode=PreflightGateMode.HARD))
        assert config_problems(cls) == []

    def test_a_string_mode_is_refused_at_construction(self) -> None:
        with pytest.raises(TypeError, match="PreflightGateMode"):
            Posture(gate_mode="hard")  # pyright: ignore[reportArgumentType]

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("gate_timeout_seconds", 1000),
            ("gate_max_attempts", 0),
            ("warmup_ceiling_seconds", 5),
            ("warmup_probe_timeout_seconds", 0),
        ],
    )
    def test_an_out_of_range_number_is_reported(self, field: str, value: int) -> None:
        cls, _ = _define(preflight_posture=Posture(**{field: value}))
        (problem,) = config_problems(cls)
        assert problem[0] == f"preflight_posture.{field}"
        assert problem[1] == value

    @pytest.mark.parametrize("declared", [{"gate_mode": "hard"}, None])
    def test_a_non_posture_is_reported_and_ignored(self, declared: object) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            cls = type("PostureProbe", (App,), {"preflight_posture": declared})
        assert any("is not a Posture" in str(w.message) for w in caught)
        assert cls.preflight_posture is App.preflight_posture
        assert "preflight_posture" not in vars(cls)
        # The gate reads the inherited posture rather than crashing on None.
        assert resolve_gate_mode(cls) is PreflightGateMode.SOFT

    def test_declared_with_a_deprecated_name_it_wins_and_is_reported(self) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            cls = type(
                "PostureProbe",
                (App,),
                {
                    "preflight_posture": Posture(gate_mode=PreflightGateMode.HARD),
                    "preflight_gate_timeout_seconds": 250,
                },
            )
        assert cls.preflight_posture.gate_timeout_seconds == 150
        assert cls.preflight_gate_timeout_seconds == 150
        messages = [str(w.message) for w in caught]
        # Reported once, at definition, as a bad declaration; no deprecation
        # warning, since the deprecated name is not what the class uses.
        (shadowed,) = [m for m in messages if "alongside" in m]
        assert "preflight_gate_timeout_seconds, which is ignored" in shadowed
        assert not any("preflight_posture = Posture(...)" in m for m in messages)


class TestDeprecatedClassVars:
    def test_they_build_the_posture_and_warn(self) -> None:
        cls, deprecations = _define(
            preflight_gate_mode="hard",
            preflight_gate_timeout_seconds=300,
            preflight_gate_max_attempts=1,
        )
        assert cls.preflight_posture == Posture(
            gate_mode=PreflightGateMode.HARD,
            gate_timeout_seconds=300,
            gate_max_attempts=1,
        )
        (warning,) = deprecations
        message = str(warning.message)
        assert "PostureProbe sets preflight_gate_mode" in message
        assert "gate_mode=..., gate_timeout_seconds=..., gate_max_attempts=..." in (
            message
        )
        assert "v4.0.0" in message
        _assert_agrees(cls)

    def test_the_warning_points_at_the_class_statement(self) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")

            class Probe(App):
                preflight_gate_mode = "hard"

        (hit,) = [w for w in caught if "preflight_posture = Posture" in str(w.message)]
        assert hit.filename == __file__
        assert Probe.preflight_posture.gate_mode is PreflightGateMode.HARD

    def test_vars_holds_only_what_the_author_wrote(self) -> None:
        """App tests assert ``"preflight_gate_timeout_seconds" not in vars(MyApp)``."""
        cls, _ = _define(preflight_gate_mode="hard")
        assert "preflight_gate_timeout_seconds" not in vars(cls)
        assert "preflight_gate_max_attempts" not in vars(cls)
        assert vars(cls)["preflight_gate_mode"] == "hard"

    @pytest.mark.parametrize(
        ("declared", "resolved"),
        [
            ("hard", PreflightGateMode.HARD),
            (" Hard ", PreflightGateMode.HARD),
            (PreflightGateMode.HARD, PreflightGateMode.HARD),
            ("hrad", PreflightGateMode.SOFT),
            (None, PreflightGateMode.SOFT),
        ],
    )
    def test_a_mode_is_coerced_as_the_gate_always_did(
        self, declared: object, resolved: PreflightGateMode
    ) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            cls, _ = _define(
                preflight_gate_mode=declared, preflight_warmup_mode=declared
            )
        assert cls.preflight_posture.gate_mode is resolved
        assert cls.preflight_posture.warmup_mode is resolved

    def test_a_bad_number_is_kept_for_the_worker_to_clamp(self) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            cls, _ = _define(preflight_gate_timeout_seconds=-5)
        assert cls.preflight_posture.gate_timeout_seconds == -5

    def test_no_warning_inside_the_workflow_sandbox(self) -> None:
        from unittest import mock

        with mock.patch(
            "application_sdk.app.base.workflow.unsafe.in_sandbox", return_value=True
        ):
            cls, deprecations = _define(preflight_gate_mode="hard")
        assert deprecations == []
        # Resolution still runs: the workflow reads the posture in the sandbox.
        assert cls.preflight_posture.gate_mode is PreflightGateMode.HARD


class TestInheritance:
    def test_a_deprecated_name_overrides_one_field_of_the_parent_posture(self) -> None:
        parent, _ = _define(
            "Parent",
            preflight_posture=Posture(
                gate_mode=PreflightGateMode.HARD, gate_timeout_seconds=250
            ),
        )
        child, deprecations = _define("Child", parent, preflight_gate_max_attempts=1)
        assert len(deprecations) == 1
        assert child.preflight_posture == Posture(
            gate_mode=PreflightGateMode.HARD,
            gate_timeout_seconds=250,
            gate_max_attempts=1,
        )
        _assert_agrees(child)

    def test_a_posture_replaces_the_parent_deprecated_names(self) -> None:
        parent, _ = _define("Parent", preflight_gate_mode="hard")
        child, _ = _define("Child", parent, preflight_posture=Posture())
        assert child.preflight_posture == Posture()
        assert child.preflight_gate_mode is PreflightGateMode.SOFT
        _assert_agrees(child)

    def test_a_subclass_declaring_nothing_keeps_the_parent_posture(self) -> None:
        parent, _ = _define("Parent", preflight_gate_mode="hard")
        child, deprecations = _define("Child", parent)
        assert deprecations == []
        assert child.preflight_posture is parent.preflight_posture
        _assert_agrees(child)
