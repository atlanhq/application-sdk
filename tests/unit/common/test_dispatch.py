"""The shared dispatch-ID resolver both dispatch paths call.

The invariant lives in one function so it is testable in one place: the ID
Temporal runs under and the ``Input.workflow_id`` the workflow reads are the
same value, whoever supplied it.
"""

from __future__ import annotations

import re
from unittest import mock

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from application_sdk.common.dispatch import (
    StampFailurePolicy,
    resolve_dispatch_workflow_id,
    validate_workflow_id,
)
from application_sdk.common.errors import InvalidWorkflowIdError


class _WfInput:
    workflow_id: str = ""

    def config_hash(self) -> str:
        return "cfghash"


class TestResolveDispatchWorkflowId:
    def test_explicit_id_wins_and_is_stamped(self) -> None:
        inp = _WfInput()

        resolved = resolve_dispatch_workflow_id(
            inp, "my-app", explicit_workflow_id="caller-wf-id"
        )

        assert resolved == "caller-wf-id"
        assert inp.workflow_id == "caller-wf-id"

    def test_input_supplied_id_wins_when_no_explicit(self) -> None:
        inp = _WfInput()
        inp.workflow_id = "input-wf-id"

        assert resolve_dispatch_workflow_id(inp, "my-app") == "input-wf-id"

    def test_mints_the_handler_shape_and_stamps(self) -> None:
        inp = _WfInput()

        resolved = resolve_dispatch_workflow_id(inp, "my-app")

        assert re.fullmatch(r"my-app-cfghash-[0-9a-f]{8}", resolved)
        assert inp.workflow_id == resolved

    def test_two_mints_differ(self) -> None:
        first = resolve_dispatch_workflow_id(_WfInput(), "my-app")
        second = resolve_dispatch_workflow_id(_WfInput(), "my-app")

        assert first != second

    def test_input_without_config_hash_still_mints(self) -> None:
        class _Bare:
            workflow_id: str = ""

        inp = _Bare()

        resolved = resolve_dispatch_workflow_id(inp, "my-app")

        assert re.fullmatch(r"my-app-[0-9a-f]{8}", resolved)
        assert inp.workflow_id == resolved

    def test_rejected_stamp_warns_instead_of_passing_silently(self) -> None:
        """No memo fallback exists here: a swallowed stamp reproduces the
        exact workflow_id divergence the resolver exists to rule out, so it
        must leave a trace a test suite can find."""

        class _Frozen:
            __slots__ = ()

        with mock.patch(
            "application_sdk.observability.logger_adaptor.get_logger"
        ) as get_logger:
            resolved = resolve_dispatch_workflow_id(
                _Frozen(), "my-app", on_stamp_failure=StampFailurePolicy.WARN
            )

        assert re.fullmatch(r"my-app-[0-9a-f]{8}", resolved)
        warning = get_logger.return_value.warning
        warning.assert_called_once()
        assert "rejected the workflow_id stamp" in warning.call_args.args[0]


class TestStampFailurePolicy:
    """The handler refuses a dispatch it cannot stamp; the kit backend
    tolerates the test doubles it deliberately accepts. Warning on both would
    let the production path dispatch a run whose ``workflow_id`` diverges from
    the ID Temporal runs it under — the divergence this module exists to close,
    downgraded to a log line."""

    def test_default_propagates_an_attribute_error(self) -> None:
        class _Frozen:
            __slots__ = ()

        with pytest.raises(AttributeError):
            resolve_dispatch_workflow_id(_Frozen(), "my-app")

    def test_default_propagates_a_validation_error(self) -> None:
        class _FrozenModel(BaseModel):
            model_config = ConfigDict(frozen=True)

            workflow_id: str = ""

        with pytest.raises(ValidationError):
            resolve_dispatch_workflow_id(_FrozenModel(), "my-app")

    def test_warn_dispatches_a_frozen_model_unchanged(self) -> None:
        class _FrozenModel(BaseModel):
            model_config = ConfigDict(frozen=True)

            workflow_id: str = ""

        inp = _FrozenModel()

        with mock.patch(
            "application_sdk.observability.logger_adaptor.get_logger"
        ) as get_logger:
            resolved = resolve_dispatch_workflow_id(
                inp, "my-app", on_stamp_failure=StampFailurePolicy.WARN
            )

        assert resolved.startswith("my-app-")
        assert inp.workflow_id == ""
        get_logger.return_value.warning.assert_called_once()

    def test_a_bare_string_still_selects_the_policy(self) -> None:
        """Untyped callers exist; ``StrEnum`` members equal their values, so a
        bare ``"warn"`` must reach the same branch the member does."""

        class _Frozen:
            __slots__ = ()

        with mock.patch("application_sdk.observability.logger_adaptor.get_logger"):
            resolved = resolve_dispatch_workflow_id(
                _Frozen(),
                "my-app",
                on_stamp_failure="warn",  # type: ignore[arg-type]
            )

        assert resolved.startswith("my-app-")

    def test_an_unknown_policy_fails_loudly(self) -> None:
        """The value is coerced rather than compared: a typo must not fall
        through to the *less* strict branch and dispatch a divergent run."""
        with pytest.raises(ValueError, match="not a valid StampFailurePolicy"):
            resolve_dispatch_workflow_id(
                _WfInput(),
                "my-app",
                on_stamp_failure="Warn",  # type: ignore[arg-type]
            )


_ESCAPING_IDS = [
    "../../x/workflows/y",
    "..",
    ".",
    "wf/..",
    "a/./b",
    "..\\..\\x",
    "a\\.\\b",
]


class TestValidateWorkflowId:
    """FND-5449: a caller's ID never moves the run out of its own tree."""

    @pytest.mark.parametrize("workflow_id", _ESCAPING_IDS)
    def test_a_dot_segment_is_refused(self, workflow_id: str) -> None:
        with pytest.raises(InvalidWorkflowIdError) as excinfo:
            validate_workflow_id(workflow_id)
        if len(workflow_id) > 2:  # "." and ".." are in the fixed message
            assert workflow_id not in str(excinfo.value)

    @pytest.mark.parametrize(
        "workflow_id", ["wf-123", "a/b", "a..b", "..a", "a.", "v1.2.3", "a//b"]
    )
    def test_ids_without_a_dot_segment_pass_unchanged(self, workflow_id: str) -> None:
        """Only a whole ``.``/``..`` segment climbs; a ``/`` alone only nests."""
        assert validate_workflow_id(workflow_id) == workflow_id

    def test_a_non_string_is_refused(self) -> None:
        with pytest.raises(InvalidWorkflowIdError):
            validate_workflow_id(123)

    @pytest.mark.parametrize("workflow_id", _ESCAPING_IDS)
    def test_resolve_refuses_an_explicit_id_before_stamping(
        self, workflow_id: str
    ) -> None:
        inp = _WfInput()
        with pytest.raises(InvalidWorkflowIdError):
            resolve_dispatch_workflow_id(
                inp, "my-app", explicit_workflow_id=workflow_id
            )
        assert inp.workflow_id == ""

    def test_resolve_refuses_an_input_carried_id(self) -> None:
        """The backend path supplies the ID on the input; it is checked too."""
        inp = _WfInput()
        inp.workflow_id = "../../x/workflows/y"
        with pytest.raises(InvalidWorkflowIdError):
            resolve_dispatch_workflow_id(
                inp, "my-app", on_stamp_failure=StampFailurePolicy.WARN
            )

    @pytest.mark.parametrize("workflow_id", [0, False, 0.0, [], {}])
    def test_resolve_refuses_a_falsey_non_string_explicit_id(
        self, workflow_id: object
    ) -> None:
        """A falsey non-string is a supplied value, not an absent one."""
        inp = _WfInput()
        with pytest.raises(InvalidWorkflowIdError):
            resolve_dispatch_workflow_id(
                inp,
                "my-app",
                explicit_workflow_id=workflow_id,  # type: ignore[arg-type]
            )
        assert inp.workflow_id == ""

    def test_resolve_refuses_a_falsey_non_string_input_id(self) -> None:
        inp = _WfInput()
        inp.workflow_id = 0  # type: ignore[assignment]
        with pytest.raises(InvalidWorkflowIdError):
            resolve_dispatch_workflow_id(inp, "my-app")

    def test_a_none_id_is_refused_not_minted(self) -> None:
        """The ID identifies the run: a null is refused, not read as absent."""
        inp = _WfInput()
        inp.workflow_id = None  # type: ignore[assignment]
        with pytest.raises(InvalidWorkflowIdError):
            resolve_dispatch_workflow_id(inp, "my-app")
        with pytest.raises(InvalidWorkflowIdError):
            resolve_dispatch_workflow_id(
                _WfInput(),
                "my-app",
                explicit_workflow_id=None,  # type: ignore[arg-type]
            )
