"""Unit tests for Temporal data converter configuration."""

from __future__ import annotations

import math
import warnings
from typing import Annotated, ClassVar

import pytest
from pydantic import (
    BaseModel,
    PlainSerializer,
    create_model,
    field_serializer,
    model_serializer,
)
from temporalio.client import Client as _TemporalClientImpl
from temporalio.client import WorkflowFailureError as _TemporalWorkflowFailureErrorImpl
from temporalio.contrib.pydantic import (
    PydanticPayloadConverter,
    pydantic_data_converter,
)
from temporalio.converter import BinaryNullPayloadConverter, DataConverter
from temporalio.exceptions import ActivityError as _TemporalActivityErrorImpl
from temporalio.exceptions import ApplicationError as _TemporalApplicationErrorImpl
from temporalio.exceptions import CancelledError as _TemporalCancelledErrorImpl
from temporalio.exceptions import ChildWorkflowError as _TemporalChildWorkflowErrorImpl
from temporalio.exceptions import TerminatedError as _TemporalTerminatedErrorImpl
from temporalio.exceptions import TimeoutError as _TemporalTimeoutErrorImpl

from application_sdk.contracts.base import HeartbeatDetails, Input, Output, Record
from application_sdk.contracts.types import MaxItems
from application_sdk.execution import (
    ApplicationError,
    TemporalActivityError,
    TemporalApplicationError,
    TemporalCancelledError,
    TemporalChildWorkflowError,
    TemporalClient,
    TemporalTerminatedError,
    TemporalTimeoutError,
    TemporalWorkflowFailureError,
    create_data_converter_for_app,
)
from application_sdk.execution._temporal.converter import create_data_converter


class _ConverterInput(Input):
    name: str = "test"
    count: int = 0


class _ConverterOutput(Output):
    result: str = ""
    success: bool = True


def _assert_round_trips(converter: DataConverter) -> None:
    """A dict and a contract survive to_payloads/from_payloads unchanged."""
    contract = _ConverterInput(name="x", count=3)
    payloads = converter.payload_converter.to_payloads([{"k": 1}, contract])
    decoded = converter.payload_converter.from_payloads(
        payloads, [dict, _ConverterInput]
    )
    assert decoded == [{"k": 1}, contract]


class TestPublicSurface:
    """Smoke tests for the application_sdk.execution public surface."""

    def test_temporal_client_is_exported(self) -> None:
        assert TemporalClient is _TemporalClientImpl

    def test_temporal_workflow_failure_error_is_exported(self) -> None:
        assert TemporalWorkflowFailureError is _TemporalWorkflowFailureErrorImpl

    def test_temporal_activity_error_is_exported(self) -> None:
        assert TemporalActivityError is _TemporalActivityErrorImpl

    def test_temporal_application_error_is_exported(self) -> None:
        assert TemporalApplicationError is _TemporalApplicationErrorImpl

    def test_raw_application_error_matches_only_the_temporal_alias(self) -> None:
        error = _TemporalApplicationErrorImpl("boom", type="PreflightFailed")
        assert isinstance(error, TemporalApplicationError)
        assert not isinstance(error, ApplicationError)

    def test_temporal_cancelled_error_is_exported(self) -> None:
        assert TemporalCancelledError is _TemporalCancelledErrorImpl

    def test_temporal_child_workflow_error_is_exported(self) -> None:
        assert TemporalChildWorkflowError is _TemporalChildWorkflowErrorImpl

    def test_temporal_terminated_error_is_exported(self) -> None:
        assert TemporalTerminatedError is _TemporalTerminatedErrorImpl

    def test_temporal_timeout_error_is_exported(self) -> None:
        assert TemporalTimeoutError is _TemporalTimeoutErrorImpl

    def test_temporal_error_reexports_are_in_dunder_all(self) -> None:
        from application_sdk import execution

        assert {
            "TemporalWorkflowFailureError",
            "TemporalActivityError",
            "TemporalApplicationError",
            "TemporalCancelledError",
            "TemporalChildWorkflowError",
            "TemporalTerminatedError",
            "TemporalTimeoutError",
        } <= set(execution.__all__)

    def test_workflow_failure_error_cause_dispatches_via_match_case(self) -> None:
        """Pins the docs/concepts/apps.md example -- `match e.cause: case
        TemporalActivityError(): ...` must actually dispatch on the re-exported
        types via structural pattern matching, not just type-check in isolation."""
        activity_error = TemporalActivityError(
            "activity failed",
            scheduled_event_id=1,
            started_event_id=2,
            identity="test-worker",
            activity_type="my_activity",
            activity_id="1",
            retry_state=None,
        )
        failure = TemporalWorkflowFailureError(cause=activity_error)

        match failure.cause:
            case TemporalActivityError():
                matched = "activity"
            case TemporalCancelledError():
                matched = "cancelled"
            case _:
                matched = "other"

        assert matched == "activity"

    def test_workflow_failure_error_cause_falls_through_to_catch_all_for_unrecognized_cause(
        self,
    ) -> None:
        """A cause outside the re-exported family -- e.g.
        temporalio.exceptions.ApplicationError, which is what surfaces when
        run()/@entrypoint itself raises directly rather than an activity -- must
        still be reachable via the documented `case _:` catch-all, not silently
        dropped by a `match` with no fallback branch."""
        from temporalio.exceptions import (
            ApplicationError as _TemporalApplicationErrorImpl,
        )

        failure = TemporalWorkflowFailureError(
            cause=_TemporalApplicationErrorImpl("boom")
        )

        match failure.cause:
            case TemporalActivityError():
                matched = "activity"
            case TemporalCancelledError():
                matched = "cancelled"
            case _:
                matched = "other"

        assert matched == "other"

    def test_create_data_converter_for_app_is_exported(self) -> None:
        from application_sdk.execution._temporal.converter import (
            create_data_converter_for_app as _internal,
        )

        assert create_data_converter_for_app is _internal


class TestCreateDataConverter:
    """Tests for create_data_converter()."""

    def test_returns_data_converter_instance(self) -> None:
        converter = create_data_converter()
        assert isinstance(converter, DataConverter)

    def test_returns_pydantic_converter_without_warning(self) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            converter = create_data_converter(additional_converters=None)
        assert issubclass(converter.payload_converter_class, PydanticPayloadConverter)
        assert converter is create_data_converter()

    def test_additional_converters_warn_and_still_round_trip(self) -> None:
        # Before FND-4091 this raised AttributeError on temporalio >= 1.35
        # (and "no known converter" on older releases) for any non-empty list.
        with pytest.warns(DeprecationWarning, match=r"additional_converters.*v4\.0\.0"):
            converter = create_data_converter(
                additional_converters=[BinaryNullPayloadConverter()]
            )
        assert converter is create_data_converter()
        _assert_round_trips(converter)

    def test_empty_additional_converters_still_warn(self) -> None:
        with pytest.warns(DeprecationWarning, match="additional_converters"):
            converter = create_data_converter(additional_converters=[])
        assert converter is create_data_converter()

    def test_two_calls_return_independent_instances(self) -> None:
        converter1 = create_data_converter()
        converter2 = create_data_converter()
        # Both are valid DataConverter instances
        assert isinstance(converter1, DataConverter)
        assert isinstance(converter2, DataConverter)


class TestCreateDataConverterForApp:
    """Tests for create_data_converter_for_app()."""

    def test_returns_data_converter_for_app_without_custom_converters(self) -> None:
        from application_sdk.app.base import App

        class _SampleApp(App):
            async def run(self, input: _ConverterInput) -> _ConverterOutput:
                return _ConverterOutput()

        converter = create_data_converter_for_app(_SampleApp)
        assert isinstance(converter, DataConverter)

    def test_returns_data_converter_for_app_with_no_payload_converters_attr(
        self,
    ) -> None:
        from application_sdk.app.base import App

        class _PlainApp(App):
            async def run(self, input: _ConverterInput) -> _ConverterOutput:
                return _ConverterOutput()

        # No payload_converters defined
        assert not hasattr(_PlainApp, "payload_converters")
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            converter = create_data_converter_for_app(_PlainApp)
        assert converter is create_data_converter()

    def test_app_payload_converters_declared_none_still_warns(self) -> None:
        from application_sdk.app.base import App

        class _NoneConverterApp(App):
            payload_converters = None

            async def run(self, input: _ConverterInput) -> _ConverterOutput:
                return _ConverterOutput()

        with pytest.warns(DeprecationWarning, match=r"App\.payload_converters"):
            converter = create_data_converter_for_app(_NoneConverterApp)
        assert converter is create_data_converter()

    def test_app_payload_converters_warn_and_still_round_trip(self) -> None:
        from application_sdk.app.base import App

        class _ConverterApp(App):
            payload_converters: ClassVar[list[type[BinaryNullPayloadConverter]]] = [
                BinaryNullPayloadConverter
            ]

            async def run(self, input: _ConverterInput) -> _ConverterOutput:
                return _ConverterOutput()

        # This is the production path (main.py builds the worker's converter
        # here); before FND-4091 it raised AttributeError at worker startup.
        with pytest.warns(
            DeprecationWarning, match=r"App\.payload_converters.*v4\.0\.0"
        ):
            converter = create_data_converter_for_app(_ConverterApp)
        assert converter is create_data_converter()
        _assert_round_trips(converter)


class TestNonFiniteFloatsRoundTrip:
    """NaN and +/-Infinity survive the payload converter on every contract base.

    Pydantic's default writes them as ``null``: a ``float`` field then fails
    to decode in the workflow and a ``float | None`` field comes back
    ``None``.
    """

    @pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
    @pytest.mark.parametrize("base", [Input, Output, HeartbeatDetails, Record])
    def test_float_and_optional_float_fields_keep_the_value(
        self, base: type[BaseModel], value: float
    ) -> None:
        model_cls = create_model(
            f"_NonFinite{base.__name__}",
            __base__=base,
            x=(float, ...),
            y=(float | None, None),
        )
        extra = {"id": "r-1"} if base is Record else {}
        original = model_cls(x=value, y=value, **extra)
        converter = create_data_converter().payload_converter

        (decoded,) = converter.from_payloads(
            converter.to_payloads([original]), [model_cls]
        )

        for name in ("x", "y"):
            got = getattr(decoded, name)
            assert got is not None
            if math.isnan(value):
                assert math.isnan(got)
            else:
                assert got == value


class _NestedStats(BaseModel):
    """A plain ``BaseModel``: Pydantic's default config writes NaN as ``null``."""

    required: float
    optional: float | None = None


class _NestedStatsOutput(Output):
    stats: _NestedStats


class _NestedStatsInput(Input):
    stats: _NestedStats


def _same_float(got: float | None, want: float) -> bool:
    if got is None:
        return False
    return math.isnan(got) if math.isnan(want) else got == want


class TestNonFiniteFloatsInNestedModels:
    """NaN and +/-Infinity survive in a plain ``BaseModel`` nested in a contract.

    A nested model serializes with its own class's serializer, so the
    contract bases' ``ser_json_inf_nan`` does not reach it: the required
    field failed to decode and the optional one came back ``None``.
    """

    @pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
    @pytest.mark.parametrize("contract", [_NestedStatsOutput, _NestedStatsInput])
    def test_nested_float_fields_keep_the_value(
        self, contract: type[_NestedStatsOutput | _NestedStatsInput], value: float
    ) -> None:
        original = contract(stats=_NestedStats(required=value, optional=value))
        converter = create_data_converter().payload_converter

        (decoded,) = converter.from_payloads(
            converter.to_payloads([original]), [contract]
        )

        assert _same_float(decoded.stats.required, value)
        assert _same_float(decoded.stats.optional, value)

    def test_nested_model_in_a_plain_dict_keeps_the_value(self) -> None:
        converter = create_data_converter().payload_converter

        (decoded,) = converter.from_payloads(
            converter.to_payloads([{"k": [_NestedStats(required=math.nan)]}]),
            [dict[str, list[_NestedStats]]],
        )

        assert math.isnan(decoded["k"][0].required)
        assert decoded["k"][0].optional is None

    def test_wire_matches_temporal_converter_when_all_floats_are_finite(
        self,
    ) -> None:
        # A real ``None`` next to a nested model: the restore path must not
        # rewrite payloads that hold no non-finite float.
        value = _NestedStatsOutput(stats=_NestedStats(required=1.5))
        ours = create_data_converter().payload_converter.to_payloads([value])
        theirs = pydantic_data_converter.payload_converter.to_payloads([value])

        assert ours[0].data == theirs[0].data

    def test_real_none_beside_a_nested_nan_stays_none(self) -> None:
        value = _NestedStatsInput(stats=_NestedStats(required=math.inf, optional=None))
        converter = create_data_converter().payload_converter

        (decoded,) = converter.from_payloads(
            converter.to_payloads([value]), [_NestedStatsInput]
        )

        assert decoded.stats.required == math.inf
        assert decoded.stats.optional is None


class _JsonNullsInfinity(BaseModel):
    """A JSON-only serializer that writes +/-Infinity as ``null`` on purpose."""

    limit: float | None = None

    @field_serializer("limit", when_used="json")
    def _limit(self, value: float | None) -> float | None:
        return None if value is not None and math.isinf(value) else value


class _AnnotatedNull(BaseModel):
    limit: Annotated[
        float | None, PlainSerializer(lambda v: None, when_used="json")
    ] = None


class _ModelSerializerNull(BaseModel):
    limit: float | None = None

    @model_serializer(mode="plain", when_used="json")
    def _dump(self) -> dict[str, float | None]:
        return {"limit": None}


class _SerializerNullsOutput(Output):
    by_field: _JsonNullsInfinity
    by_annotation: _AnnotatedNull
    by_model: _ModelSerializerNull


class _NestedSet(BaseModel):
    values: Annotated[set[float], MaxItems(4)]


class _NestedSetInput(Input):
    stats: _NestedSet


class TestNonFiniteFloatsKeepCustomSerializers:
    """Only floats that pydantic's own serializer nulled are restored."""

    def test_an_intentional_null_from_a_custom_serializer_stays_null(self) -> None:
        value = _SerializerNullsOutput(
            by_field=_JsonNullsInfinity(limit=math.inf),
            by_annotation=_AnnotatedNull(limit=math.inf),
            by_model=_ModelSerializerNull(limit=math.inf),
        )
        ours = create_data_converter().payload_converter.to_payloads([value])
        theirs = pydantic_data_converter.payload_converter.to_payloads([value])

        assert ours[0].data == theirs[0].data

    @pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
    def test_a_non_finite_member_of_a_nested_set_keeps_the_value(
        self, value: float
    ) -> None:
        original = _NestedSetInput(stats=_NestedSet(values={1.0, value}))
        converter = create_data_converter().payload_converter

        (decoded,) = converter.from_payloads(
            converter.to_payloads([original]), [_NestedSetInput]
        )

        assert 1.0 in decoded.stats.values
        others = [v for v in decoded.stats.values if v != 1.0]
        assert len(others) == 1
        assert _same_float(others[0], value)
