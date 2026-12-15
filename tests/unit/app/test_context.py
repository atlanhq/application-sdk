"""Tests for application_sdk.app.context public contracts.

These tests guard against the BLDX-1129 bug class:
- runtime errors caused by inline imports referencing renamed/removed symbols,
- contract drift between AppContext / TaskExecutionContext and their dependencies,
- silently swallowed failures inside helpers.

Side effects (Temporal, secret store, state store, observability ContextVars)
are mocked. The tests attach to public contracts only; no internal helpers
are exercised directly except where the public surface delegates to them.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from unittest.mock import MagicMock, patch

import pytest
from temporalio.testing import ActivityEnvironment

from application_sdk._runtime.offload import run_in_thread
from application_sdk.app.base_errors import (
    SecretStoreNotConfiguredError,
    StateStoreNotConfiguredError,
)
from application_sdk.app.context import (
    AppContext,
    AppMetadata,
    ChildAppContext,
    TaskExecutionContext,
    _is_atlan_logger,
    _utc_now,
    _WorkflowSafeLogger,
)
from application_sdk.constants import APPLICATION_NAME
from application_sdk.contracts.base import HeartbeatDetails
from application_sdk.execution.heartbeat import NoopHeartbeatController
from application_sdk.observability.context import (
    ExecutionContext,
    set_execution_context,
)
from application_sdk.observability.correlation import (
    CorrelationContext,
    set_correlation_context,
)
from application_sdk.testing.mocks import (
    MockCredentialStore,
    MockHeartbeatController,
    MockSecretStore,
    MockStateStore,
)
from tests.unit.conftest import RecordingProgressTracker

# ---------------------------------------------------------------------------
# AppMetadata
# ---------------------------------------------------------------------------


class TestAppMetadata:
    def test_defaults_are_independent_instances(self) -> None:
        """Default factory must not be shared mutable state across instances."""
        a = AppMetadata()
        b = AppMetadata()
        a.tags.append("x")
        a.properties["k"] = "v"
        assert b.tags == []
        assert b.properties == {}

    def test_explicit_values_round_trip(self) -> None:
        m = AppMetadata(tags=["t1"], properties={"k": "v"})
        assert m.tags == ["t1"]
        assert m.properties == {"k": "v"}


# ---------------------------------------------------------------------------
# AppContext: identity, defaults, properties
# ---------------------------------------------------------------------------


class TestAppContextIdentity:
    def test_workflow_id_default_is_local_sentinel(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        assert ctx.workflow_id == "local-no-temporal"

    def test_workflow_id_empty_string_raises(self) -> None:
        with pytest.raises(ValueError, match="workflow_id"):
            AppContext(app_name="a", app_version="1", workflow_id="")

    def test_correlation_id_defaults_to_run_id(self) -> None:
        ctx = AppContext(app_name="a", app_version="1", run_id="run-42")
        assert ctx.correlation_id == "run-42"

    def test_correlation_id_preserved_when_explicit(self) -> None:
        ctx = AppContext(
            app_name="a",
            app_version="1",
            run_id="run-1",
            correlation_id="trace-abc",
        )
        assert ctx.correlation_id == "trace-abc"

    def test_run_id_str_alias(self) -> None:
        ctx = AppContext(app_name="a", app_version="1", run_id="X")
        assert ctx.run_id_str == "X" == ctx.run_id

    def test_run_id_default_is_unique(self) -> None:
        a = AppContext(app_name="a", app_version="1")
        b = AppContext(app_name="a", app_version="1")
        assert a.run_id != b.run_id
        assert isinstance(a.run_id, str) and len(a.run_id) > 0

    def test_started_at_is_utc_aware(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        assert ctx.started_at.tzinfo is not None

    def test_is_cancelled_default_false(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        assert ctx.is_cancelled() is False

    def test_is_cancelled_reflects_internal_flag(self) -> None:
        ctx = AppContext(app_name="a", app_version="1", _cancelled=True)
        assert ctx.is_cancelled() is True

    async def test_is_cancelled_reaches_the_offloaded_thread_when_its_activity_is_cancelled(
        self,
    ) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        environment = ActivityEnvironment()
        started = threading.Event()
        stopped_on_cancel = threading.Event()

        def blocking_work() -> None:
            started.set()
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if ctx.is_cancelled():
                    stopped_on_cancel.set()
                    return
                time.sleep(0.01)

        async def activity_body() -> None:
            await run_in_thread(blocking_work)

        running = asyncio.ensure_future(environment.run(activity_body))
        assert await asyncio.to_thread(started.wait, 30)
        assert ctx.is_cancelled() is False
        environment.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

        assert await asyncio.to_thread(stopped_on_cancel.wait, 30)

    def test_storage_returns_configured_store(self) -> None:
        sentinel = object()
        ctx = AppContext(app_name="a", app_version="1", _storage=sentinel)  # type: ignore[arg-type]
        assert ctx.storage is sentinel

    def test_storage_returns_none_by_default(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        assert ctx.storage is None

    def test_upstream_storage_returns_configured_store(self) -> None:
        sentinel = object()
        ctx = AppContext(app_name="a", app_version="1", _upstream_storage=sentinel)  # type: ignore[arg-type]
        assert ctx.upstream_storage is sentinel

    def test_upstream_storage_returns_none_by_default(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        assert ctx.upstream_storage is None

    def test_single_store_true_when_no_upstream_binding(self) -> None:
        ctx = AppContext(app_name="a", app_version="1", _storage=object())  # type: ignore[arg-type]
        assert ctx.single_store is True

    def test_single_store_true_when_upstream_aliases_deployment(self) -> None:
        """The in-cluster wiring: both store names on one Dapr component."""
        sentinel = object()
        ctx = AppContext(
            app_name="a",
            app_version="1",
            _storage=sentinel,  # type: ignore[arg-type]
            _upstream_storage=sentinel,  # type: ignore[arg-type]
        )
        assert ctx.single_store is True

    def test_single_store_false_when_upstream_is_a_distinct_store(self) -> None:
        """Real SDR: a second component pointing at Atlan's bucket."""
        ctx = AppContext(
            app_name="a",
            app_version="1",
            _storage=object(),  # type: ignore[arg-type]
            _upstream_storage=object(),  # type: ignore[arg-type]
        )
        assert ctx.single_store is False

    def test_single_store_raises_in_workflow_code(self) -> None:
        """Workflow-side AppContext holds no stores — refuse, do not guess.

        ``app/base.py``'s ``_run`` wrapper builds the workflow-side context
        without ``_storage`` / ``_upstream_storage``; only activities receive
        them.  The shared predicate would answer ``True`` for both-None, so a
        real two-store SDR deployment would read as single-store in workflow
        code.  Patch Temporal's own ``in_workflow`` (what the guard consults
        through ``in_temporal_workflow``) rather than the SDK helper, so the
        test exercises the real chain.
        """
        from application_sdk.app.base_errors import SingleStoreUnknownInWorkflowError

        # The exact shape base.py builds workflow-side: no store handles.
        ctx = AppContext(app_name="a", app_version="1", run_id="r")

        with patch("temporalio.workflow.in_workflow", return_value=True):
            with pytest.raises(SingleStoreUnknownInWorkflowError) as exc_info:
                _ = ctx.single_store

        # The message must send the reader to the fix, not just name the rule.
        assert "@task" in (exc_info.value.suggested_action or "")

    def test_single_store_answers_outside_workflow_code(self) -> None:
        """The guard is scoped to workflow code — activities still get a verdict."""
        sentinel = object()
        ctx = AppContext(
            app_name="a",
            app_version="1",
            _storage=sentinel,  # type: ignore[arg-type]
            _upstream_storage=sentinel,  # type: ignore[arg-type]
        )

        with patch("temporalio.workflow.in_workflow", return_value=False):
            assert ctx.single_store is True


# ---------------------------------------------------------------------------
# AppContext: state store contract
# ---------------------------------------------------------------------------


class TestAppContextStateStore:
    async def test_save_state_namespaces_key(self) -> None:
        store = MockStateStore()
        ctx = AppContext(
            app_name="myapp", app_version="1", run_id="r1", _state_store=store
        )
        await ctx.save_state("foo", {"x": 1})
        assert store.get_save_calls() == [("myapp:r1:foo", {"x": 1})]

    async def test_load_state_namespaces_key(self) -> None:
        store = MockStateStore()
        await store.save("myapp:r1:foo", {"x": 1})
        ctx = AppContext(
            app_name="myapp", app_version="1", run_id="r1", _state_store=store
        )
        assert await ctx.load_state("foo") == {"x": 1}
        assert store.get_load_calls() == ["myapp:r1:foo"]

    async def test_load_state_returns_none_when_missing(self) -> None:
        ctx = AppContext(app_name="a", app_version="1", _state_store=MockStateStore())
        assert await ctx.load_state("nope") is None

    async def test_save_state_without_store_raises(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        with pytest.raises(StateStoreNotConfiguredError) as exc_info:
            await ctx.save_state("k", {})
        assert exc_info.value.message == "No state store configured"

    async def test_load_state_without_store_raises(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        with pytest.raises(StateStoreNotConfiguredError) as exc_info:
            await ctx.load_state("k")
        assert exc_info.value.message == "No state store configured"


# ---------------------------------------------------------------------------
# AppContext: secret store contract
# ---------------------------------------------------------------------------


class TestAppContextSecretStore:
    async def test_get_secret_delegates_to_store(self) -> None:
        ss = MockSecretStore({"db_password": "hunter2"})
        ctx = AppContext(app_name="a", app_version="1", _secret_store=ss)
        assert await ctx.get_secret("db_password") == "hunter2"
        assert ss.get_get_calls() == ["db_password"]

    async def test_get_secret_without_store_raises(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        with pytest.raises(SecretStoreNotConfiguredError) as exc_info:
            await ctx.get_secret("anything")
        assert exc_info.value.message == "No secret store configured"

    async def test_get_secret_optional_returns_none_when_no_store(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        assert await ctx.get_secret_optional("anything") is None

    async def test_get_secret_optional_delegates_when_store_present(self) -> None:
        ss = MockSecretStore({"k": "v"})
        ctx = AppContext(app_name="a", app_version="1", _secret_store=ss)
        assert await ctx.get_secret_optional("k") == "v"
        assert await ctx.get_secret_optional("missing") is None
        assert ss.get_get_optional_calls() == ["k", "missing"]


# ---------------------------------------------------------------------------
# AppContext: credential resolution
# ---------------------------------------------------------------------------


class TestAppContextCredentialResolution:
    async def test_resolve_credential_returns_typed_credential(self) -> None:
        cred_store = MockCredentialStore()
        ref = cred_store.add_basic("svc", username="u", password="p")
        ctx = AppContext(
            app_name="a", app_version="1", _secret_store=cred_store.secret_store
        )
        result = await ctx.resolve_credential(ref)
        # We don't pin the exact class, just the credential contract:
        assert getattr(result, "username", None) == "u"
        assert getattr(result, "password", None) == "p"

    async def test_resolve_credential_raw_returns_dict(self) -> None:
        cred_store = MockCredentialStore()
        ref = cred_store.add_api_key("svc", api_key="abc")
        ctx = AppContext(
            app_name="a", app_version="1", _secret_store=cred_store.secret_store
        )
        raw = await ctx.resolve_credential_raw(ref)
        assert isinstance(raw, dict)
        assert raw.get("api_key") == "abc"
        assert raw.get("type") == "api_key"

    async def test_resolve_credential_without_store_raises(self) -> None:
        cred_store = MockCredentialStore()
        ref = cred_store.add_basic("svc", username="u", password="p")
        ctx = AppContext(app_name="a", app_version="1")
        with pytest.raises(SecretStoreNotConfiguredError) as exc_info:
            await ctx.resolve_credential(ref)
        assert exc_info.value.message == "No secret store configured"

    async def test_resolve_credential_raw_without_store_raises(self) -> None:
        cred_store = MockCredentialStore()
        ref = cred_store.add_basic("svc", username="u", password="p")
        ctx = AppContext(app_name="a", app_version="1")
        with pytest.raises(SecretStoreNotConfiguredError) as exc_info:
            await ctx.resolve_credential_raw(ref)
        assert exc_info.value.message == "No secret store configured"


# ---------------------------------------------------------------------------
# AppContext: logger property + log_* convenience wrappers
# ---------------------------------------------------------------------------


class TestAppContextLogger:
    def test_logger_is_lazy_and_memoized(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        assert ctx._logger is None
        first = ctx.logger
        second = ctx.logger
        assert first is second
        assert isinstance(first, _WorkflowSafeLogger)

    def test_logger_carries_app_context(self) -> None:
        ctx = AppContext(
            app_name="myapp",
            app_version="1",
            run_id="r1",
            correlation_id="c1",
        )
        logger = ctx.logger
        assert logger._context["app_name"] == "myapp"
        assert logger._context["run_id"] == "r1"
        assert logger._context["correlation_id"] == "c1"

    def test_log_info_delegates(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        fake_logger = MagicMock()
        ctx._logger = fake_logger
        ctx.log_info("hello", k="v")
        fake_logger.info.assert_called_once_with("hello", k="v")

    def test_log_debug_delegates(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        fake_logger = MagicMock()
        ctx._logger = fake_logger
        ctx.log_debug("d", x=1)
        fake_logger.debug.assert_called_once_with("d", x=1)

    def test_log_warning_delegates(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        fake_logger = MagicMock()
        ctx._logger = fake_logger
        ctx.log_warning("w")
        fake_logger.warning.assert_called_once_with("w")

    def test_log_error_delegates(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        fake_logger = MagicMock()
        ctx._logger = fake_logger
        ctx.log_error("oops", code=500)
        fake_logger.error.assert_called_once_with("oops", code=500)


# ---------------------------------------------------------------------------
# _WorkflowSafeLogger: bind() and activity-context (loguru) path
# ---------------------------------------------------------------------------


@pytest.fixture
def reset_execution_context():
    """Ensure execution-context ContextVar is reset around each test."""
    set_execution_context(ExecutionContext())
    yield
    set_execution_context(ExecutionContext())


class TestWorkflowSafeLoggerBind:
    def test_bind_returns_new_instance(self) -> None:
        log = _WorkflowSafeLogger("n", "app", "run", "corr")
        bound = log.bind(extra="x")
        assert bound is not log
        assert isinstance(bound, _WorkflowSafeLogger)

    def test_bind_merges_context_without_mutating_original(self) -> None:
        log = _WorkflowSafeLogger("n", "app", "run", "corr")
        bound = log.bind(extra="x")
        assert bound._context["extra"] == "x"
        assert bound._context["app_name"] == "app"
        assert "extra" not in log._context


@pytest.fixture
def loguru_records() -> Iterator[list[dict]]:
    """Capture full records (extra, level, function, file) from real loguru."""
    from loguru import logger as real_loguru

    records: list[dict] = []
    sink_id = real_loguru.add(lambda m: records.append(m.record), level="DEBUG")
    yield records
    real_loguru.remove(sink_id)


def _activity_execution_context(app_name: str = "app-crawler") -> ExecutionContext:
    return ExecutionContext(
        execution_type="activity",
        workflow_id="wf-1",
        workflow_run_id="wf-run-1",
        workflow_type="CrawlerWorkflow",
        namespace="default",
        task_queue="tq",
        attempt=3,
        activity_id="act-1",
        activity_type="fetch_tables",
        app_name=app_name,
    )


class TestWorkflowSafeLoggerActivityPath:
    """Outside a workflow, records go through the SDK logger (``get_logger``)."""

    def test_task_record_carries_activity_identity_and_entrypoint_app_name(
        self, reset_execution_context, loguru_records
    ) -> None:
        """FND-6151: ``self.logger`` in a task stamps what the SDK logger does."""
        set_execution_context(_activity_execution_context())
        ctx = AppContext(app_name="app", app_version="1", run_id="run-1")
        ctx.logger.info("fetched %d tables", 4, schema="s")
        record = loguru_records[-1]
        extra = record["extra"]
        assert record["message"] == "fetched 4 tables"
        assert extra["workflow_id"] == "wf-1"
        assert extra["workflow_run_id"] == "wf-run-1"
        assert extra["activity_type"] == "fetch_tables"
        assert extra["activity_id"] == "act-1"
        assert extra["attempt"] == "3"
        assert extra["in_activity"] == "true"
        assert extra["app_name"] == "app-crawler"
        assert "deployment_name" in extra
        assert "source" in extra
        assert extra["logger_name"] == "app.app"
        assert extra["run_id"] == "run-1"
        assert extra["schema"] == "s"

    def test_app_name_falls_back_to_the_process_name_without_an_entrypoint_name(
        self, reset_execution_context, loguru_records
    ) -> None:
        """No entrypoint name: the SDK logger's own fallback, as for any record."""
        set_execution_context(_activity_execution_context(app_name=""))
        _WorkflowSafeLogger("n", "app", "run", "corr").info("hi")
        assert loguru_records[-1]["extra"]["app_name"] == APPLICATION_NAME

    def test_a_callers_app_name_never_replaces_the_entrypoint_name(
        self, reset_execution_context, loguru_records
    ) -> None:
        """ADR-0025: the run page reads a step's logs by its entrypoint
        ``app_name``, so no keyword, ``extra=`` or ``bind()`` value replaces it."""
        set_execution_context(_activity_execution_context())
        log = _WorkflowSafeLogger("n", "app", "run", "corr")
        log.info("hi", app_name="mine")
        log.info("hi", extra={"app_name": "manual"})
        log.bind(app_name="bound").info("hi")
        AppContext(app_name="app", app_version="1").logger.bind(app_name="manual").info(
            "hi"
        )
        assert [r["extra"]["app_name"] for r in loguru_records[-4:]] == [
            "app-crawler"
        ] * 4

    def test_bound_field_wins_over_the_contexts_default(
        self, reset_execution_context, loguru_records
    ) -> None:
        """F-706422: a value chosen with ``bind()`` is the caller's, not a default."""
        set_execution_context(_activity_execution_context())
        _WorkflowSafeLogger("n", "app", "run", "corr").bind(run_id="manual").info("hi")
        assert loguru_records[-1]["extra"]["run_id"] == "manual"

    def test_extra_fields_are_flattened_and_win_over_the_contexts_default(
        self, reset_execution_context, loguru_records
    ) -> None:
        set_execution_context(_activity_execution_context())
        log = _WorkflowSafeLogger("n", "app", "run", "corr")
        log.info("hi", extra={"run_id": "manual", "table": "t"})
        extra = loguru_records[-1]["extra"]
        assert extra["run_id"] == "manual"
        assert extra["table"] == "t"
        assert "extra" not in extra

    def test_keyword_wins_over_extra_and_bound(
        self, reset_execution_context, loguru_records
    ) -> None:
        set_execution_context(_activity_execution_context())
        log = _WorkflowSafeLogger("n", "app", "run", "corr").bind(table="bound")
        log.info("hi", table="kw", extra={"table": "extra"})
        assert loguru_records[-1]["extra"]["table"] == "kw"

    def test_bound_correlation_id_wins_over_contextvar(
        self, reset_execution_context, loguru_records
    ) -> None:
        set_correlation_context(CorrelationContext(correlation_id="ctxvar-corr"))
        try:
            _WorkflowSafeLogger("n", "app", "run", "frozen").bind(
                correlation_id="bound"
            ).info("hi")
        finally:
            set_correlation_context(CorrelationContext(correlation_id=""))
        assert loguru_records[-1]["extra"]["correlation_id"] == "bound"

    def test_record_is_attributed_to_the_task_code(
        self, reset_execution_context, loguru_records
    ) -> None:
        """file/function name the caller, not context.py or logger_adaptor.py."""
        ctx = AppContext(app_name="app", app_version="1")
        ctx.logger.info("direct")
        ctx.log_info("helper")
        ctx.logger.bind(k="v").warning("bound")
        assert [(r["function"], r["file"].path) for r in loguru_records[-3:]] == [
            ("test_record_is_attributed_to_the_task_code", __file__)
        ] * 3

    def test_printf_style_args_are_formatted(
        self, reset_execution_context, loguru_records
    ) -> None:
        _WorkflowSafeLogger("n", "app", "run", "corr").info("processed %d records", 5)
        assert loguru_records[-1]["message"] == "processed 5 records"

    def test_correlation_id_pulled_from_contextvar_when_not_in_kwargs(
        self, reset_execution_context, loguru_records
    ) -> None:
        set_correlation_context(CorrelationContext(correlation_id="ctxvar-corr"))
        try:
            _WorkflowSafeLogger("n", "app", "run", "frozen").info("hi")
        finally:
            set_correlation_context(CorrelationContext(correlation_id=""))
        assert loguru_records[-1]["extra"]["correlation_id"] == "ctxvar-corr"

    def test_explicit_correlation_id_kwarg_wins(
        self, reset_execution_context, loguru_records
    ) -> None:
        set_correlation_context(CorrelationContext(correlation_id="ctxvar-corr"))
        try:
            _WorkflowSafeLogger("n", "app", "run", "").info(
                "hi", correlation_id="explicit"
            )
        finally:
            set_correlation_context(CorrelationContext(correlation_id=""))
        assert loguru_records[-1]["extra"]["correlation_id"] == "explicit"

    def test_each_level_maps_to_its_loguru_level(
        self, reset_execution_context, loguru_records
    ) -> None:
        log = _WorkflowSafeLogger("n", "app", "run", "corr")
        log.debug("d")
        log.info("i")
        log.warning("w")
        log.error("e")
        assert [r["level"].name for r in loguru_records[-4:]] == [
            "DEBUG",
            "INFO",
            "WARNING",
            "ERROR",
        ]


@pytest.fixture
def loguru_messages():
    """Capture rendered messages from the real loguru logger."""
    from loguru import logger as real_loguru

    messages: list[str] = []
    sink_id = real_loguru.add(
        lambda m: messages.append(m.record["message"]), level="DEBUG"
    )
    yield messages
    real_loguru.remove(sink_id)


@pytest.fixture
def correlation_set():
    set_correlation_context(CorrelationContext(correlation_id="ctxvar-corr"))
    yield
    set_correlation_context(CorrelationContext(correlation_id=""))


class TestWorkflowSafeLoggerBraces:
    """Braces that are not format placeholders must never reach str.format."""

    def test_printf_arg_with_braces_under_correlation(
        self, reset_execution_context, correlation_set, loguru_messages
    ) -> None:
        log = _WorkflowSafeLogger("n", "app", "run", "")
        log.info("payload %s", {"k": 1})
        assert loguru_messages[-1] == "payload {'k': 1}"

    def test_literal_braces_under_correlation(
        self, reset_execution_context, correlation_set, loguru_messages
    ) -> None:
        log = _WorkflowSafeLogger("n", "app", "run", "")
        log.info("sql {x} and {0}")
        assert loguru_messages[-1] == "sql {x} and {0}"

    def test_printf_arg_with_braces_and_user_kwargs(
        self, reset_execution_context, correlation_set, loguru_messages
    ) -> None:
        log = _WorkflowSafeLogger("n", "app", "run", "")
        log.info("row %s", '{"a": 1}', table="t")
        assert loguru_messages[-1] == 'row {"a": 1}'

    def test_printf_arg_with_braces_without_correlation(
        self, reset_execution_context, loguru_messages
    ) -> None:
        log = _WorkflowSafeLogger("n", "app", "run", "")
        log.info("payload %s", {"k": 1})
        assert loguru_messages[-1] == "payload {'k': 1}"

    def test_fstring_with_braces_and_exc_info(
        self, reset_execution_context, correlation_set, loguru_messages
    ) -> None:
        log = _WorkflowSafeLogger("n", "app", "run", "")
        err = KeyError("{credentialGuid}")
        log.error(f"failed: {err}", exc_info=True)
        assert loguru_messages[-1] == "failed: '{credentialGuid}'"

    def test_fstring_with_braces_and_context_kwarg(
        self, reset_execution_context, correlation_set, loguru_messages
    ) -> None:
        log = _WorkflowSafeLogger("n", "app", "run", "")
        log.info(f"done { ({'a': 1}) }", records=3)
        assert loguru_messages[-1] == "done {'a': 1}"

    def test_keyword_arguments_are_context_not_placeholders(
        self, reset_execution_context, correlation_set, loguru_messages
    ) -> None:
        log = _WorkflowSafeLogger("n", "app", "run", "")
        log.info("n={n}", n=3)
        assert loguru_messages[-1] == "n={n}"


class TestWorkflowSafeLoggerExcInfo:
    def test_exc_info_records_the_active_exception(
        self, reset_execution_context
    ) -> None:
        from loguru import logger as real_loguru

        records: list = []
        sink_id = real_loguru.add(lambda m: records.append(m.record), level="DEBUG")
        try:
            log = _WorkflowSafeLogger("n", "app", "run", "")
            try:
                raise ValueError("boom")
            except ValueError:
                log.error("probe failed", exc_info=True)
        finally:
            real_loguru.remove(sink_id)
        assert records[-1]["message"] == "probe failed"
        assert records[-1]["exception"] is not None
        assert records[-1]["exception"].type is ValueError
        assert "exc_info" not in records[-1]["extra"]


# ---------------------------------------------------------------------------
# _WorkflowSafeLogger: workflow-context path (BLDX-1129 contract drift)
# ---------------------------------------------------------------------------


class TestWorkflowSafeLoggerWorkflowPath:
    """In workflow context, _log routes to _workflow.logger.

    Two branches matter:
    - Atlan logger (duck-typed via process + logger_name): receives kwargs flat.
    - Stdlib logger fallback: kwargs packed into ``extra=`` to avoid TypeError.
    """

    @pytest.fixture(autouse=True)
    def _in_temporal_workflow(self) -> Iterator[None]:
        # Workflow-ness is Temporal's own ContextVar (in_temporal_workflow),
        # which only a real workflow sets; stand it in.
        with patch(
            "application_sdk.app.context.in_temporal_workflow", return_value=True
        ):
            yield

    def test_in_workflow_uses_workflow_logger_stdlib_fallback(
        self, reset_execution_context
    ) -> None:
        # Build a stdlib-style logger (NO process/logger_name attrs).
        fake_wf_logger = MagicMock(spec=logging.Logger)
        # spec=Logger ensures hasattr(.., 'process') would normally be True,
        # but the duck-type check requires BOTH process and logger_name.
        # Defensive: explicitly remove logger_name.
        if hasattr(fake_wf_logger, "logger_name"):
            del fake_wf_logger.logger_name

        with patch("application_sdk.app.context._workflow") as wf_mod:
            wf_mod.logger = fake_wf_logger
            log = _WorkflowSafeLogger("n", "app", "run", "corr")
            log.info("hello", user_field="x")

        fake_wf_logger.info.assert_called_once()
        _args, kwargs = fake_wf_logger.info.call_args
        # Stdlib path: arbitrary kwargs go inside `extra`.
        assert "extra" in kwargs
        assert kwargs["extra"].get("user_field") == "x"
        assert kwargs["extra"].get("app_name") == "app"
        # Stdlib path must NOT pass user_field as a top-level kwarg.
        assert "user_field" not in kwargs

    def test_in_workflow_uses_workflow_logger_atlan_path(
        self, reset_execution_context
    ) -> None:
        # AtlanLoggerAdapter shape: has both process and logger_name attrs.
        fake_atlan_logger = MagicMock()
        fake_atlan_logger.process = MagicMock()
        fake_atlan_logger.logger_name = "atlan"

        with patch("application_sdk.app.context._workflow") as wf_mod:
            wf_mod.logger = fake_atlan_logger
            log = _WorkflowSafeLogger("n", "app", "run", "corr")
            log.info("hello", user_field="x")

        fake_atlan_logger.info.assert_called_once()
        _args, kwargs = fake_atlan_logger.info.call_args
        # Atlan path: arbitrary kwargs are passed flat.
        assert kwargs.get("user_field") == "x"
        assert kwargs.get("app_name") == "app"
        assert "extra" not in kwargs

    def test_in_workflow_stdlib_handles_exc_info(self, reset_execution_context) -> None:
        fake_wf_logger = MagicMock(spec=logging.Logger)
        if hasattr(fake_wf_logger, "logger_name"):
            del fake_wf_logger.logger_name

        with patch("application_sdk.app.context._workflow") as wf_mod:
            wf_mod.logger = fake_wf_logger
            log = _WorkflowSafeLogger("n", "app", "run", "corr")
            log.error("boom", exc_info=True, extra_field="y")

        _args, kwargs = fake_wf_logger.error.call_args
        assert kwargs.get("exc_info") is True
        assert kwargs["extra"].get("extra_field") == "y"


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------


class TestModuleHelpers:
    def test_utc_now_is_timezone_aware(self) -> None:
        assert _utc_now().tzinfo is not None

    def test_is_atlan_logger_duck_type(self) -> None:
        class Atlan:
            def process(self):
                return None

            logger_name = "x"

        class NotAtlan:
            def process(self):
                return None

        assert _is_atlan_logger(Atlan()) is True
        assert _is_atlan_logger(NotAtlan()) is False
        assert _is_atlan_logger(object()) is False

    def test_workflow_routing_follows_temporal_not_execution_context(
        self, reset_execution_context
    ) -> None:
        """Routing reads Temporal's ContextVar, not the ExecutionContext one.

        Workflow code that runs before ExecutionContextInterceptor sees no
        ExecutionContext; it must still log through ``workflow.logger``. And a
        stale ExecutionContext claiming "workflow" outside one must not.
        """
        fake_wf_logger = MagicMock()
        fake_wf_logger.process = MagicMock()
        fake_wf_logger.logger_name = "atlan"

        # In a workflow, before the interceptor set the ExecutionContext.
        with (
            patch(
                "application_sdk.app.context.in_temporal_workflow", return_value=True
            ),
            patch("application_sdk.app.context._workflow") as wf_mod,
        ):
            wf_mod.logger = fake_wf_logger
            _WorkflowSafeLogger("n", "app", "run", "corr").info("pre-interceptor")
        fake_wf_logger.info.assert_called_once()

        # Outside a workflow, with an ExecutionContext that says "workflow".
        fake_wf_logger.reset_mock()
        set_execution_context(ExecutionContext(execution_type="workflow"))
        with patch("application_sdk.app.context._workflow") as wf_mod:
            wf_mod.logger = fake_wf_logger
            _WorkflowSafeLogger("n", "app", "run", "corr").info("not a workflow")
        fake_wf_logger.info.assert_not_called()


# ---------------------------------------------------------------------------
# ChildAppContext
# ---------------------------------------------------------------------------


class TestChildAppContext:
    def test_correlation_id_inherits_from_parent(self) -> None:
        parent = AppContext(
            app_name="p", app_version="1", run_id="rp", correlation_id="trace"
        )
        child = ChildAppContext(parent=parent, child_app_name="kid")
        assert child.correlation_id == "trace"

    def test_parent_run_id_property(self) -> None:
        parent = AppContext(app_name="p", app_version="1", run_id="rp")
        child = ChildAppContext(parent=parent, child_app_name="kid")
        assert child.parent_run_id == "rp"

    def test_correlation_id_tracks_parent_mutation(self) -> None:
        """Property reads through to parent, so updates propagate."""
        parent = AppContext(
            app_name="p", app_version="1", run_id="rp", correlation_id="a"
        )
        child = ChildAppContext(parent=parent, child_app_name="kid")
        parent.correlation_id = "b"
        assert child.correlation_id == "b"


# ---------------------------------------------------------------------------
# TaskExecutionContext: heartbeat + run_in_thread (BLDX-1129 inline-import)
# ---------------------------------------------------------------------------


class _DemoHeartbeat(HeartbeatDetails):
    """Test-only HeartbeatDetails subclass."""

    chunk_idx: int = 0
    loaded_count: int = 0


class TestTaskExecutionContextHeartbeat:
    def _build(self, hb=None) -> TaskExecutionContext:
        ctx = AppContext(app_name="a", app_version="1")
        return TaskExecutionContext(
            app_context=ctx,
            task_name="t",
            heartbeat_controller=hb or MockHeartbeatController(),
        )

    def test_heartbeat_delegates_to_controller(self) -> None:
        hb = MockHeartbeatController()
        tec = self._build(hb)
        tec.heartbeat(1, 100)
        assert hb.get_heartbeat_calls() == [(1, 100)]

    def test_heartbeat_marks_progress(
        self, progress_marks: RecordingProgressTracker
    ) -> None:
        """A manual beat marks progress for the stall watchdog (ADR-0018).

        The docs tell an author to beat inside a custom loop the SDK cannot see
        into *instead of* declaring a hold, so a beat that reached Temporal but
        not the tracker would leave that advice false-killing at the tail.
        """
        tec = self._build()
        tec.heartbeat(1, 100)
        assert progress_marks.labels == ["task.heartbeat"]

    def test_heartbeat_marks_progress_with_heartbeating_disabled(
        self, progress_marks: RecordingProgressTracker
    ) -> None:
        """...including on a task whose ``heartbeat_timeout_seconds`` is None.

        There the controller is a no-op and the stall watchdog is the only thing
        bounding a wedged attempt, so it is the case where the beat matters most.
        """
        tec = self._build(NoopHeartbeatController())
        tec.heartbeat(1, 100)
        assert progress_marks.labels == ["task.heartbeat"]

    def test_get_last_heartbeat_details_delegates(self) -> None:
        hb = MockHeartbeatController()
        tec = self._build(hb)
        tec.heartbeat("a", "b")
        assert tec.get_last_heartbeat_details() == ("a", "b")

    def test_get_heartbeat_details_returns_none_when_empty(self) -> None:
        tec = self._build()
        assert tec.get_heartbeat_details(_DemoHeartbeat) is None

    def test_get_heartbeat_details_returns_instance_unchanged(self) -> None:
        hb = MockHeartbeatController()
        tec = self._build(hb)
        original = _DemoHeartbeat(chunk_idx=7, loaded_count=42)
        tec.heartbeat(original)
        out = tec.get_heartbeat_details(_DemoHeartbeat)
        assert out is original

    def test_get_heartbeat_details_reconstructs_from_dict(self) -> None:
        """Temporal returns dicts on retry — must reconstruct via cls(**filtered)."""
        hb = MockHeartbeatController()
        tec = self._build(hb)
        # Simulate Temporal serialization: heartbeat detail came back as dict.
        hb._details = ({"chunk_idx": 3, "loaded_count": 10},)
        out = tec.get_heartbeat_details(_DemoHeartbeat)
        assert isinstance(out, _DemoHeartbeat)
        assert out.chunk_idx == 3
        assert out.loaded_count == 10

    def test_get_heartbeat_details_ignores_unknown_keys(self) -> None:
        """Forward-compat: extra keys from a newer version must be silently dropped."""
        hb = MockHeartbeatController()
        tec = self._build(hb)
        hb._details = (
            {"chunk_idx": 5, "loaded_count": 1, "future_field": "ignore-me"},
        )
        out = tec.get_heartbeat_details(_DemoHeartbeat)
        assert isinstance(out, _DemoHeartbeat)
        assert out.chunk_idx == 5

    def test_get_heartbeat_details_uses_defaults_for_missing_keys(self) -> None:
        """Backward-compat: missing fields fall back to dataclass defaults."""
        hb = MockHeartbeatController()
        tec = self._build(hb)
        hb._details = ({"chunk_idx": 9},)  # loaded_count missing
        out = tec.get_heartbeat_details(_DemoHeartbeat)
        assert isinstance(out, _DemoHeartbeat)
        assert out.chunk_idx == 9
        assert out.loaded_count == 0  # default

    def test_get_heartbeat_details_returns_none_for_unknown_type(self) -> None:
        """When detail is neither cls instance nor dict, returns None."""
        hb = MockHeartbeatController()
        tec = self._build(hb)
        hb._details = ("a-bare-string",)
        assert tec.get_heartbeat_details(_DemoHeartbeat) is None


class TestTaskExecutionContextRunInThread:
    """Guards the BLDX-1129 bug class.

    ``run_in_thread`` used to be imported inline at call time, so a rename of the
    offloaded symbol surfaced only when a task actually offloaded something —
    exactly the failure mode BLDX-1129 wants caught. Since FND-316 / ADR-0019 the
    primitive lives in ``application_sdk._runtime.offload`` and ``context.py``
    imports it at module scope, so a rename now fails at import. These tests keep
    the behavioural half of the guard, and
    :meth:`test_run_in_thread_delegates_to_the_substrate_primitive` pins the
    delegation itself.
    """

    async def test_run_in_thread_executes_sync_function(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        tec = TaskExecutionContext(
            app_context=ctx,
            task_name="t",
            heartbeat_controller=MockHeartbeatController(),
        )
        result = await tec.run_in_thread(lambda x: x * 2, 21)
        assert result == 42

    async def test_run_in_thread_propagates_exceptions(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        tec = TaskExecutionContext(
            app_context=ctx,
            task_name="t",
            heartbeat_controller=MockHeartbeatController(),
        )

        def boom() -> None:
            raise ValueError("expected")

        with pytest.raises(ValueError, match="expected"):
            await tec.run_in_thread(boom)

    async def test_run_in_thread_passes_args_and_kwargs(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        tec = TaskExecutionContext(
            app_context=ctx,
            task_name="t",
            heartbeat_controller=MockHeartbeatController(),
        )

        def add(a: int, b: int, *, mult: int = 1) -> int:
            return (a + b) * mult

        result = await tec.run_in_thread(add, 2, 3, mult=10)
        assert result == 50

    async def test_run_in_thread_forwards_a_func_cancel_kwarg(self) -> None:
        """No keyword is the SDK's: ``cancel=`` reaches func."""
        ctx = AppContext(app_name="a", app_version="1")
        tec = TaskExecutionContext(
            app_context=ctx,
            task_name="t",
            heartbeat_controller=MockHeartbeatController(),
        )
        token = object()

        def execute(sql: str, *, cancel: object) -> object:
            return cancel

        assert await tec.run_in_thread(execute, "SELECT 1", cancel=token) is token

    def test_run_in_thread_delegates_to_the_substrate_primitive(self) -> None:
        """``context.py`` offloads through the substrate, not a private copy.

        The BLDX-1129 guard, restated for the module-scope import: the name
        ``context.py`` calls must be the one sanctioned primitive, so a task's
        offload lands on the SDK's blocking pool and inside its auto-hold. A
        local re-implementation would satisfy every behavioural test above while
        losing both.

        Since FND-4109 the name is ``_run_in_thread_passthrough``: the same
        substrate body as ``run_in_thread``, without the ``offload_timeout``
        keyword the module-level function keeps for itself, so every keyword
        still reaches ``func`` through this wrapper.
        """
        from application_sdk._runtime import offload
        from application_sdk.app import context as context_module

        assert (
            context_module._run_in_thread_passthrough
            is offload._run_in_thread_passthrough
        )


# ---------------------------------------------------------------------------
# Smoke: dataclass typing for AppContext (catches accidental field renames)
# ---------------------------------------------------------------------------


@dataclass
class _SmokeProbe:
    """Just here to make sure the dataclass fields we depend on still exist."""


class TestAppContextDataclassFields:
    def test_required_fields_present(self) -> None:
        # If any of these fields is renamed/removed, every dependent test
        # explodes — but this single assert points at the contract directly.
        ctx = AppContext(app_name="a", app_version="1")
        for attr in (
            "app_name",
            "app_version",
            "run_id",
            "correlation_id",
            "parent_run_id",
            "started_at",
            "metadata",
            "execution_id_prefix",
        ):
            assert hasattr(ctx, attr), f"missing AppContext field: {attr}"
