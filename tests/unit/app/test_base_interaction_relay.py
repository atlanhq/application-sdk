"""Tests for the runtime interaction relay (BLDX-1283).

Covers ``@signal`` / ``@query`` / ``@update`` handlers declared on an App and
how the generated workflow class relays them to the App instance.
"""

from __future__ import annotations

from collections.abc import Sequence as _Seq
from datetime import UTC, datetime
from typing import Any as _Any
from unittest import mock

import pytest
from temporalio import workflow as _wf  # _wf._Definition used for relay assertions
from temporalio.common import RawValue as _RawValue

from application_sdk.app import query, signal, update
from application_sdk.app.base import (
    App,
)
from application_sdk.app.entrypoint import (
    EntryPointMetadata,
)
from application_sdk.app.task import task
from application_sdk.contracts.base import Input
from application_sdk.contracts.types import FileReference, StoreTarget
from application_sdk.execution._temporal.app_workflow import (
    generate_workflow_class,
)
from tests.unit.app._base_support import (  # noqa: F401
    _BLDXInput,
    _BLDXOutput,
    _reset_app_base_state,
)


class _RefInput(Input):
    """An @update payload carrying a ref (FND-3795)."""

    ref: FileReference


# =============================================================================
# Runtime interaction relay (BLDX-1283) — @signal / @query / @update on App
# =============================================================================


class TestWorkflowInteractionRelay:
    """Pin that @signal / @query / @update declared on an App subclass are
    lifted onto the generated wf_cls so the underlying runtime discovers them
    and `handle.execute_update(...)` / `handle.signal(...)` resolve to the
    App's methods at runtime.

    Pre-BLDX-1283 these interactions were silently dropped because the
    synthesized wf_cls only carried `run` — the runtime scans the generated
    class, not the App class, so decorators on App methods were invisible.
    """

    def _make_ep(self, input_type: type, output_type: type) -> EntryPointMetadata:
        return EntryPointMetadata(
            name="run",
            input_type=input_type,
            output_type=output_type,
            method_name="run",
            implicit=True,
        )

    def test_signal_interaction_is_registered_on_wf_cls(self) -> None:
        class _SignalApp(App):
            def __init__(self) -> None:
                self.ping_count: int = 0

            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

            @signal
            async def ping(self) -> None:
                self.ping_count += 1

        wf_cls = generate_workflow_class(
            _SignalApp, self._make_ep(_BLDXInput, _BLDXOutput)
        )

        defn = _wf._Definition.from_class(wf_cls)
        assert defn is not None
        assert "ping" in defn.signals

    def test_update_interaction_is_registered_on_wf_cls(self) -> None:
        class _UpdateApp(App):
            def __init__(self) -> None:
                self.state = "running"

            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

            @update
            async def pause_run(self, input: _BLDXInput) -> _BLDXOutput:
                self.state = f"paused:{input.value}"
                return _BLDXOutput(result=self.state)

        wf_cls = generate_workflow_class(
            _UpdateApp, self._make_ep(_BLDXInput, _BLDXOutput)
        )

        defn = _wf._Definition.from_class(wf_cls)
        assert defn is not None
        assert "pause_run" in defn.updates

    def test_query_interaction_is_registered_on_wf_cls(self) -> None:
        class _QueryApp(App):
            def __init__(self) -> None:
                self.counter = 7

            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

            @query
            def get_counter(self) -> _BLDXOutput:
                return _BLDXOutput(result=str(self.counter))

        wf_cls = generate_workflow_class(
            _QueryApp, self._make_ep(_BLDXInput, _BLDXOutput)
        )

        defn = _wf._Definition.from_class(wf_cls)
        assert defn is not None
        assert "get_counter" in defn.queries

    async def test_relay_delegates_to_shared_app_instance(self) -> None:
        """Interaction relay must mutate the same App instance _run sees, not a fresh one."""

        class _StateApp(App):
            def __init__(self) -> None:
                self.state = "init"

            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result=self.state)

            @update
            async def set_state(self, input: _BLDXInput) -> _BLDXOutput:
                self.state = input.value
                return _BLDXOutput(result=self.state)

        wf_cls = generate_workflow_class(
            _StateApp, self._make_ep(_BLDXInput, _BLDXOutput)
        )

        # Spin up a wf_cls instance (mirrors Temporal's per-run construction).
        wf_inst = wf_cls()
        assert isinstance(wf_inst._app_instance, _StateApp)
        assert wf_inst._app_instance.state == "init"

        # Drive the relay directly — the same path Temporal uses internally via
        # the rebound _UpdateDefinition.fn. State must mutate the very instance
        # _run will later read from.
        await wf_cls.set_state(wf_inst, _BLDXInput(value="paused"))
        assert wf_inst._app_instance.state == "paused"

    async def test_update_payload_cannot_carry_an_upstream_store_tag(self) -> None:
        """FND-3795: an @update argument comes from outside the run.

        ``FileReference.store`` picks the bucket the interceptor reads, so the
        relay demotes ``UPSTREAM`` before app code can hand the ref to a task.
        """
        seen: list[FileReference] = []

        class _RefApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="")

            @update
            async def take_ref(self, input: _RefInput) -> _BLDXOutput:
                seen.append(input.ref)
                return _BLDXOutput(result="")

        wf_cls = generate_workflow_class(
            _RefApp, self._make_ep(_BLDXInput, _BLDXOutput)
        )
        wf_inst = wf_cls()
        payload = _RefInput(
            ref=FileReference(
                storage_path="artifacts/other-run/",
                is_durable=True,
                store=StoreTarget.UPSTREAM,
            )
        )

        with mock.patch(
            "application_sdk.execution._temporal.app_workflow._safe_log"
        ) as log:
            await wf_cls.take_ref(wf_inst, payload)

        assert seen[0].store is StoreTarget.DEPLOYMENT
        assert seen[0].storage_path == "artifacts/other-run/"
        log.assert_called_once()

    def test_validator_is_preserved_through_relay(self) -> None:
        class _ValidatedApp(App):
            def __init__(self) -> None:
                self.state = ""

            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

            @update
            async def set_value(self, input: _BLDXInput) -> _BLDXOutput:
                self.state = input.value
                return _BLDXOutput(result=self.state)

            @set_value.validator
            def _validate(self, input: _BLDXInput) -> None:
                if not input.value:
                    raise ValueError("value must be non-empty")

        wf_cls = generate_workflow_class(
            _ValidatedApp, self._make_ep(_BLDXInput, _BLDXOutput)
        )

        defn = _wf._Definition.from_class(wf_cls)
        assert defn is not None
        update_defn = defn.updates["set_value"]
        assert update_defn.validator is not None

        # Bound validator must hit the App's _validate and surface the ValueError
        # — confirming the validator relay routes through _app_instance.
        wf_inst = wf_cls()
        with pytest.raises(ValueError, match="non-empty"):
            update_defn.bind_validator(wf_inst)(_BLDXInput(value=""))

    def test_dynamic_update_interaction_is_supported(self) -> None:
        # Define the class via exec with explicit globals so the
        # ``Sequence[RawValue]`` annotation in the dynamic-interaction signature
        # resolves at decoration time (the underlying runtime inspects
        # the annotation eagerly to validate dynamic-interaction shape under
        # ``from __future__ import annotations``).
        ns: dict[str, _Any] = {
            "update": update,
            "_Seq": _Seq,
            "_RawValue": _RawValue,
            "App": App,
            "_BLDXInput": _BLDXInput,
            "_BLDXOutput": _BLDXOutput,
        }
        exec(
            "class _DynamicApp(App):\n"
            "    def __init__(self):\n"
            "        self.last_call = ('', 0)\n"
            "    async def run(self, input: _BLDXInput) -> _BLDXOutput:\n"
            "        return _BLDXOutput(result='ok')\n"
            "    @update(dynamic=True)\n"
            "    async def fallback(self, name: str, args: _Seq[_RawValue]) -> None:\n"
            "        self.last_call = (name, len(args))\n",
            ns,
        )
        _DynamicApp = ns["_DynamicApp"]

        wf_cls = generate_workflow_class(
            _DynamicApp, self._make_ep(_BLDXInput, _BLDXOutput)
        )

        defn = _wf._Definition.from_class(wf_cls)
        assert defn is not None
        # Dynamic interactions are keyed by None in the registration map.
        assert None in defn.updates

    def test_app_without_interactions_yields_no_registrations(self) -> None:
        """Regression: apps that don't declare interactions must not gain spurious entries."""

        class _PlainApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

        wf_cls = generate_workflow_class(
            _PlainApp, self._make_ep(_BLDXInput, _BLDXOutput)
        )
        defn = _wf._Definition.from_class(wf_cls)
        assert defn is not None
        assert dict(defn.signals) == {}
        assert dict(defn.queries) == {}
        assert dict(defn.updates) == {}

    # ------------------------------------------------------------------
    # Contract enforcement tests
    # ------------------------------------------------------------------

    def test_signal_with_extra_params_raises_contract_error(self) -> None:
        """@signal with params other than self is rejected at class-definition time."""
        from application_sdk.errors.leaves import InvalidInputError

        class _BadSignalApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

            @signal
            async def ping(self, msg: str) -> None:
                pass

        with pytest.raises(InvalidInputError, match="no parameters besides self"):
            generate_workflow_class(
                _BadSignalApp, self._make_ep(_BLDXInput, _BLDXOutput)
            )

    def test_query_with_non_output_return_raises_contract_error(self) -> None:
        """@query returning a non-Output type is rejected."""
        from application_sdk.errors.leaves import InvalidInputError

        class _BadQueryApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

            @query
            def get_state(self) -> str:
                return "running"

        with pytest.raises(InvalidInputError, match="subclass of Output"):
            generate_workflow_class(
                _BadQueryApp, self._make_ep(_BLDXInput, _BLDXOutput)
            )

    def test_query_with_params_raises_contract_error(self) -> None:
        """@query with params other than self is rejected."""
        from application_sdk.errors.leaves import InvalidInputError

        class _BadQueryApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

            @query
            def get_value(self, key: str) -> _BLDXOutput:
                return _BLDXOutput(result=key)

        with pytest.raises(InvalidInputError, match="no parameters besides self"):
            generate_workflow_class(
                _BadQueryApp, self._make_ep(_BLDXInput, _BLDXOutput)
            )

    def test_update_with_non_input_param_raises_contract_error(self) -> None:
        """@update whose param is not an Input subclass is rejected."""
        from application_sdk.errors.leaves import InvalidInputError

        class _BadUpdateApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

            @update
            async def set_value(self, value: str) -> _BLDXOutput:
                return _BLDXOutput(result=value)

        with pytest.raises(InvalidInputError, match="subclass of Input"):
            generate_workflow_class(
                _BadUpdateApp, self._make_ep(_BLDXInput, _BLDXOutput)
            )

    def test_update_with_non_output_return_raises_contract_error(self) -> None:
        """@update returning a non-Output type is rejected."""
        from application_sdk.errors.leaves import InvalidInputError

        class _BadUpdateApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

            @update
            async def set_value(self, input: _BLDXInput) -> str:
                return input.value

        with pytest.raises(InvalidInputError, match="subclass of Output"):
            generate_workflow_class(
                _BadUpdateApp, self._make_ep(_BLDXInput, _BLDXOutput)
            )

    def test_update_with_wrong_param_count_raises_contract_error(self) -> None:
        """@update with 0 or 2+ params besides self is rejected."""
        from application_sdk.errors.leaves import InvalidInputError

        class _BadUpdateApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

            @update
            async def noop(self) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

        with pytest.raises(InvalidInputError, match="exactly one parameter"):
            generate_workflow_class(
                _BadUpdateApp, self._make_ep(_BLDXInput, _BLDXOutput)
            )

    def test_dynamic_interactions_skip_contract_enforcement(self) -> None:
        """Dynamic interactions (name=None) are exempt from contract enforcement."""
        ns: dict[str, _Any] = {
            "update": update,
            "_Seq": _Seq,
            "_RawValue": _RawValue,
            "App": App,
            "_BLDXInput": _BLDXInput,
            "_BLDXOutput": _BLDXOutput,
        }
        exec(
            "class _DynamicApp(App):\n"
            "    async def run(self, input: _BLDXInput) -> _BLDXOutput:\n"
            "        return _BLDXOutput(result='ok')\n"
            "    @update(dynamic=True)\n"
            "    async def fallback(self, name: str, args: _Seq[_RawValue]) -> None:\n"
            "        pass\n",
            ns,
        )
        _DynamicApp = ns["_DynamicApp"]
        # Must not raise despite non-Input/Output signature.
        wf_cls = generate_workflow_class(
            _DynamicApp, self._make_ep(_BLDXInput, _BLDXOutput)
        )
        defn = _wf._Definition.from_class(wf_cls)
        assert None in defn.updates

    def test_wf_init_creates_fresh_app_instance_per_run(self) -> None:
        """Each wf_cls() call constructs a fresh App instance (one per workflow run)."""

        class _IsolatedApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

        wf_cls = generate_workflow_class(
            _IsolatedApp, self._make_ep(_BLDXInput, _BLDXOutput)
        )
        inst_a = wf_cls()
        inst_b = wf_cls()
        assert inst_a._app_instance is not inst_b._app_instance

    def test_wf_init_binds_app_instance_to_run_in_workflow(self) -> None:
        """Inside a workflow, wf_cls() wraps @task methods and sets the run's
        context before any handler runs. Temporal applies signal/update jobs
        of the first activation (signal-with-start) after __init__ but before
        the run coroutine; an unwrapped task would run inline in workflow code.
        """

        class _TaskApp(App):
            @task
            async def do_work(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="x")  # pragma: no cover

            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")  # pragma: no cover

        wf_cls = generate_workflow_class(
            _TaskApp, self._make_ep(_BLDXInput, _BLDXOutput)
        )
        info_mock = mock.MagicMock(run_id="rid", workflow_id="wfid")
        with (
            mock.patch(
                "application_sdk.app.base.workflow.in_workflow", return_value=True
            ),
            mock.patch(
                "application_sdk.app.base.workflow.info", return_value=info_mock
            ),
            mock.patch(
                "application_sdk.app.base.workflow.patched", return_value=True
            ) as patched,
            mock.patch(
                "application_sdk.execution._temporal.app_workflow._safe_now",
                return_value=datetime(2025, 1, 1, tzinfo=UTC),
            ),
        ):
            wf_inst = wf_cls()

        patched.assert_called_once_with("atlan-sdk/early-run-binding")
        app_instance = wf_inst._app_instance
        # The instance attribute shadows the class's plain coroutine.
        assert "do_work" in vars(app_instance)
        assert app_instance._context is not None
        assert app_instance._context.run_id == "rid"
        assert app_instance._run_stored_refs is not None
        assert wf_inst._run_context_data == {
            "run_id": "rid",
            "workflow_id": "wfid",
            "correlation_id": "rid",
        }

    def test_wf_init_replaying_pre_marker_history_leaves_binding_to_run(
        self,
    ) -> None:
        """Replaying a history written before the early-binding marker existed
        (``patched`` is False), wf_cls() binds nothing, so _run binds as it
        did when that history was written and a first-activation handler
        replays the same commands."""

        class _TaskApp(App):
            @task
            async def do_work(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="x")  # pragma: no cover

            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")  # pragma: no cover

        wf_cls = generate_workflow_class(
            _TaskApp, self._make_ep(_BLDXInput, _BLDXOutput)
        )
        with (
            mock.patch(
                "application_sdk.app.base.workflow.in_workflow", return_value=True
            ),
            mock.patch("application_sdk.app.base.workflow.patched", return_value=False),
        ):
            wf_inst = wf_cls()

        assert "do_work" not in vars(wf_inst._app_instance)
        assert wf_inst._app_instance._context is None
        assert not hasattr(wf_inst, "_run_context_data")

    def test_wf_init_outside_workflow_leaves_binding_to_run(self) -> None:
        """Outside a workflow there is no run: wf_cls() only builds the instance."""

        class _TaskApp(App):
            @task
            async def do_work(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="x")  # pragma: no cover

            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")  # pragma: no cover

        wf_cls = generate_workflow_class(
            _TaskApp, self._make_ep(_BLDXInput, _BLDXOutput)
        )
        wf_inst = wf_cls()
        assert "do_work" not in vars(wf_inst._app_instance)
        assert wf_inst._app_instance._context is None
        assert not hasattr(wf_inst, "_run_context_data")
