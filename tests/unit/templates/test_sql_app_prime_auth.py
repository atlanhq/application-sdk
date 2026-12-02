"""SqlApp prime_sql_auth (BLDX-1295): the serial auth probe run before the
parallel extract burst, its timeouts, retries and reported outcomes.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from application_sdk.errors.categories import Audience
from application_sdk.templates.contracts.sql_metadata import (
    ExtractionInput,
    ExtractionTaskInput,
    ExtractionTaskOutput,
    PrimeAuthOutput,
    TransformOutput,
)
from application_sdk.templates.sql_app import SqlApp
from application_sdk.templates.sql_app_errors import (
    SqlProbeTimeoutError,
)
from tests.unit.templates._sql_app_support import (
    FakeSQLClient,
    app_fixture,  # noqa: F401
)

# ---------------------------------------------------------------------------
# prime_sql_auth (BLDX-1295) — Argo parity: serial probe before parallel burst
# ---------------------------------------------------------------------------


class TestPrimeSqlAuth:
    """BLDX-1295 — pre-warm SQL auth cache before parallel extract burst.

    Background:
        v3's parallel-activity execution model fans out
        ``extract_databases / extract_schemas / extract_tables /
        extract_columns`` simultaneously. Each opens its own SQL client
        and authenticates against the source — concurrently. For sources
        whose first-auth handshake is expensive or race-prone (MySQL 8's
        ``caching_sha2_password`` is the canonical example: requires
        TLS or RSA exchange when the server-side cache is cold), N
        parallel cold-cache auth attempts can each fail and stack on
        the per-user ``failed_login_attempts`` counter — tripping
        ``FAILED_LOGIN_ATTEMPTS`` lockouts on the customer's source.

        The fix is one serial probe activity, ``prime_sql_auth``,
        invoked by ``run()`` before the ``asyncio.gather(...)`` of
        extracts. One connection, one ``SELECT 1``, primes the
        server's auth cache, then parallel extracts take the fast path.

        Argo's serial extract pipeline never exposed this — only v3's
        parallel model does.
    """

    @staticmethod
    def _build_input() -> ExtractionTaskInput:
        return ExtractionTaskInput(
            workflow_id="wf-test",
            output_path="/tmp/test",
            output_prefix="/tmp",
            exclude_filter="",
            include_filter="",
            temp_table_regex="",
        )

    # ── Direct task behaviour ────────────────────────────────────────────

    async def test_prime_sql_auth_issues_select_1(self, app):
        """The probe must execute a single ``SELECT 1`` query — that's the
        whole point: a no-op query that nonetheless forces the connection
        + auth handshake, populating the server-side cache."""
        fake = FakeSQLClient(rows=[{"1": 1}])
        with patch.object(SqlApp, "_init_sql_client", new=AsyncMock(return_value=fake)):
            result = await app.prime_sql_auth(self._build_input())

        assert fake.last_query == "SELECT 1"
        assert isinstance(result, PrimeAuthOutput)
        assert result.duration_ms >= 0.0  # observability field populated

    async def test_prime_sql_auth_closes_client(self, app):
        """The probe must close its client. A leaked connection would
        defeat the priming intent — the cache is primed by *completed*
        connections, not held-open ones."""
        fake = FakeSQLClient(rows=[{"1": 1}])
        close_mock = AsyncMock(wraps=fake.close)
        fake.close = close_mock  # type: ignore[method-assign]

        with patch.object(SqlApp, "_init_sql_client", new=AsyncMock(return_value=fake)):
            await app.prime_sql_auth(self._build_input())

        close_mock.assert_awaited_once()

    async def test_prime_sql_auth_closes_client_even_on_failure(self, app):
        """When the probe query itself raises (network blip, intermittent
        auth fail), the client must still be closed so the connection
        doesn't leak — otherwise repeated failures pile up sockets.

        Note: post-review (PR #1835), prime_sql_auth catches the probe
        exception and returns ``PrimeAuthOutput(success=False, ...)``
        rather than re-raising. We still assert the inner ``client.close()``
        was awaited so the connection is released cleanly before the
        structured failure is reported upward.
        """

        class _ExplodingClient(FakeSQLClient):
            async def run_query(self, query, batch_size=100000):
                raise RuntimeError("boom")  # simulate auth/network failure

            async def get_results(self, query):
                raise RuntimeError("boom")

        fake = _ExplodingClient()
        close_mock = AsyncMock(wraps=fake.close)
        fake.close = close_mock  # type: ignore[method-assign]

        with patch.object(SqlApp, "_init_sql_client", new=AsyncMock(return_value=fake)):
            result = await app.prime_sql_auth(self._build_input())

        close_mock.assert_awaited_once()
        # Failure is now returned as data, not raised.
        assert isinstance(result, PrimeAuthOutput)
        assert result.success is False
        assert result.error_type == "RuntimeError"
        assert result.error_message is not None and "boom" in result.error_message

    async def test_prime_sql_auth_returns_failure_when_init_raises(self, app):
        """If client construction itself raises (e.g. credential resolution
        failed, host unresolvable), ``prime_sql_auth`` still reports the
        failure as structured data rather than letting Temporal retry —
        retrying that on the auth-cache probe path stacks the source's
        ``failed_login_attempts`` counter and is the exact behaviour the
        prime exists to avoid. Pinned by the PR #1835 reviewer's request."""

        async def _exploding_init(_self, _input):
            raise ConnectionError("could not resolve host 'mysql.bad'")

        with patch.object(SqlApp, "_init_sql_client", new=_exploding_init):
            result = await app.prime_sql_auth(self._build_input())

        assert result.success is False
        assert result.error_type == "ConnectionError"
        assert (
            result.error_message is not None
            and "could not resolve host" in result.error_message
        )

    async def test_prime_sql_auth_truncates_long_error_message(self, app):
        """Driver error strings can be huge (full server response dumps).
        The contract field caps at 500 chars + ellipsis so the
        ``PrimeAuthOutput`` envelope stays bounded in activity-event
        payloads."""

        long_message = "x" * 2000

        class _ExplodingClient(FakeSQLClient):
            async def get_results(self, query):
                raise RuntimeError(long_message)

        fake = _ExplodingClient()
        with patch.object(SqlApp, "_init_sql_client", new=AsyncMock(return_value=fake)):
            result = await app.prime_sql_auth(self._build_input())

        assert result.success is False
        assert result.error_message is not None
        assert len(result.error_message) == 501  # 500 chars + ellipsis
        assert result.error_message.endswith("…")

    async def test_prime_sql_auth_redacts_secrets_in_logged_traceback(self, app):
        """The failure log keeps traceback frames for diagnosis but must
        redact connection-string credentials. ``exc_info=True`` would render
        the SQLAlchemy cause message verbatim and leak the URL password into
        worker logs; we format + redact the traceback instead."""

        class _LeakyClient(FakeSQLClient):
            async def get_results(self, query):
                raise RuntimeError(
                    "auth failed for postgresql://admin:s3cr3t@db.host:5432/prod"
                )

        fake = _LeakyClient()
        with (
            patch.object(SqlApp, "_init_sql_client", new=AsyncMock(return_value=fake)),
            patch("application_sdk.templates._sql_app_prime.logger") as mock_logger,
        ):
            result = await app.prime_sql_auth(self._build_input())

        assert result.success is False
        mock_logger.error.assert_called_once()
        logged = " ".join(str(arg) for arg in mock_logger.error.call_args.args)
        # Traceback frames preserved for the long-tail diagnosis ...
        assert "Traceback" in logged
        # ... but the password is gone and userinfo is collapsed to ***@.
        assert "s3cr3t" not in logged
        assert "postgresql://***@db.host" in logged

    # ── Budget ──────────────────────────────────────────────────────────

    def test_budget_is_120s_and_retry_stays_1(self):
        from application_sdk.app.task import get_task_metadata

        meta = get_task_metadata(SqlApp.prime_sql_auth)
        assert meta is not None
        assert meta.timeout_seconds == 120
        assert meta.retry_max_attempts == 1, (
            "raising the budget must not disturb the load-bearing "
            "retry_max_attempts=1 — activity retry here would re-stack "
            "failed_login_attempts on the source"
        )

    # ── Bug-reproduction via call ordering ──────────────────────────────

    async def test_reproduces_parallel_auth_burst_when_prime_skipped(self):
        """BUG REPRO (pre-fix shape): drive the real ``SqlApp.run()`` with
        ``prime_sql_auth`` patched to a no-op, and observe ``_init_sql_client``
        being entered concurrently by the four real ``extract_*``
        activities. ``max_active >= 2`` here is meaningful — it proves
        the *SDK's* extract fan-out actually overlaps on init, which is
        exactly the cold-auth-burst race BLDX-1295 was filed for. (An
        earlier version of this test was vacuous: it awaited four bare
        helpers via ``asyncio.gather`` and never went through ``run()``.
        Pinned by application-sdk#1835 mothership comment-3287630369.)
        """
        from unittest.mock import MagicMock

        active = 0
        max_active = 0

        async def _counting_init(self_, input_):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            try:
                # Hold the client init open briefly so concurrent enters
                # are observable on the wall clock.
                await asyncio.sleep(0.02)
                return FakeSQLClient(rows=[{"x": 1}])
            finally:
                active -= 1

        async def _fake_extract(_self, input_):
            # Each real extract_* path normally goes through
            # _init_sql_client. Reproduce that here so the counter
            # observes the parallel burst — and return a minimal
            # ExtractionTaskOutput so run()'s downstream wiring
            # (transform threading) doesn't blow up.
            await _counting_init(_self, input_)
            return ExtractionTaskOutput(
                typename="x", total_record_count=0, raw_file=None
            )

        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"

        mock_wf_info = MagicMock(workflow_id="wf-burst", run_id="run-burst")

        with (
            patch.object(SqlApp, "_resolve_credential_ref", return_value=None),
            patch(
                "application_sdk.templates.sql_app._temporal_workflow.info",
                return_value=mock_wf_info,
            ),
            # Simulate the pre-fix path: prime is a no-op so it does
            # NOT serialise the first connection.
            patch.object(
                SqlApp,
                "prime_sql_auth",
                new=AsyncMock(return_value=PrimeAuthOutput(duration_ms=0.0)),
            ),
            # Real extract_* tasks each enter _counting_init — that's
            # the parallel burst we want to expose.
            patch.object(SqlApp, "extract_databases", new=_fake_extract),
            patch.object(SqlApp, "extract_schemas", new=_fake_extract),
            patch.object(SqlApp, "extract_tables", new=_fake_extract),
            patch.object(SqlApp, "extract_columns", new=_fake_extract),
            patch.object(
                SqlApp,
                "transform_databases",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
            patch.object(
                SqlApp,
                "transform_schemas",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
            patch.object(
                SqlApp,
                "transform_tables",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
            patch.object(
                SqlApp,
                "transform_columns",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
        ):
            await app.run(ExtractionInput(output_path="/tmp/test"))

        # Genuine evidence: with the prime stubbed out, the four
        # extract_* activities all entered _init_sql_client at the
        # same time. That is precisely the BLDX-1295 cold-auth burst
        # the prime_sql_auth task exists to prevent.
        assert max_active >= 2, (
            f"Expected the pre-fix shape (no real prime) to produce "
            f"overlapping _init_sql_client entries, but only saw "
            f"max_active={max_active}"
        )

    async def test_run_invokes_prime_sql_auth_before_extracts(self):
        """FIX PIN: ``SqlApp.run()`` must call ``prime_sql_auth`` exactly
        once, before any ``extract_*`` activity fires. Without this
        ordering, the parallel extract burst hits cold-cache and can
        trigger the lockout cycle. With it, the cache is primed once
        and parallel extracts take the fast path."""
        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"

        call_order: list[str] = []

        def _record_prime(_inp):
            call_order.append("prime_sql_auth")
            return PrimeAuthOutput(duration_ms=1.0)

        def _make_extract_recorder(name: str):
            def _record(_inp):
                call_order.append(name)
                return ExtractionTaskOutput(
                    typename=name.removeprefix("extract_"),
                    total_record_count=1,
                    raw_file=None,
                )

            return _record

        mock_wf_info = MagicMock(workflow_id="wf-1", run_id="run-1")

        with (
            patch.object(SqlApp, "_resolve_credential_ref", return_value=None),
            patch(
                "application_sdk.templates.sql_app._temporal_workflow.info",
                return_value=mock_wf_info,
            ),
            patch.object(
                SqlApp,
                "prime_sql_auth",
                new=AsyncMock(side_effect=_record_prime),
            ),
            patch.object(
                SqlApp,
                "extract_databases",
                new=AsyncMock(side_effect=_make_extract_recorder("extract_databases")),
            ),
            patch.object(
                SqlApp,
                "extract_schemas",
                new=AsyncMock(side_effect=_make_extract_recorder("extract_schemas")),
            ),
            patch.object(
                SqlApp,
                "extract_tables",
                new=AsyncMock(side_effect=_make_extract_recorder("extract_tables")),
            ),
            patch.object(
                SqlApp,
                "extract_columns",
                new=AsyncMock(side_effect=_make_extract_recorder("extract_columns")),
            ),
            patch.object(
                SqlApp,
                "transform_databases",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
            patch.object(
                SqlApp,
                "transform_schemas",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
            patch.object(
                SqlApp,
                "transform_tables",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
            patch.object(
                SqlApp,
                "transform_columns",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
        ):
            await app.run(ExtractionInput(output_path="/tmp/test"))

        assert call_order[0] == "prime_sql_auth", (
            f"prime_sql_auth must run first; got order: {call_order}"
        )
        assert call_order.count("prime_sql_auth") == 1, (
            f"prime_sql_auth must run exactly once; got order: {call_order}"
        )
        for ext in (
            "extract_databases",
            "extract_schemas",
            "extract_tables",
            "extract_columns",
        ):
            assert call_order.index(ext) > 0, (
                f"{ext} must run after prime_sql_auth; got order: {call_order}"
            )

    async def test_prime_failure_short_circuits_run(self):
        """When ``prime_sql_auth`` reports ``success=False`` (credential
        failure, network unreachable), ``run()`` must abort BEFORE the
        parallel extract burst. Otherwise we'd flood the source with N
        parallel auth-failure attempts — the exact behaviour the prime
        is meant to prevent.

        Post-review (PR #1835): prime returns structured failure
        instead of raising. ``run()`` translates it into a typed
        ``AuthError`` that names the prime step + the underlying
        driver error + a recommended fix path.
        """
        from application_sdk.errors.leaves import AuthError

        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"

        extract_called = AsyncMock(
            return_value=ExtractionTaskOutput(
                typename="db", total_record_count=0, raw_file=None
            )
        )

        with (
            patch.object(SqlApp, "_resolve_credential_ref", return_value=None),
            patch.object(
                SqlApp,
                "prime_sql_auth",
                new=AsyncMock(
                    return_value=PrimeAuthOutput(
                        duration_ms=12.3,
                        success=False,
                        error_type="OperationalError",
                        error_message="(1045, \"Access denied for user 'foo'@'1.2.3.4'\")",
                    ),
                ),
            ),
            patch.object(SqlApp, "extract_databases", new=extract_called),
            patch.object(SqlApp, "extract_schemas", new=extract_called),
            patch.object(SqlApp, "extract_tables", new=extract_called),
            patch.object(SqlApp, "extract_columns", new=extract_called),
        ):
            with pytest.raises(AuthError) as exc_info:
                await app.run(ExtractionInput(output_path="/tmp/test"))

        extract_called.assert_not_called()

        # The raised AuthError must carry actionable context — the prime
        # step is named, the underlying driver error is surfaced as
        # failure_reason, and the suggestion mentions FAILED_LOGIN_ATTEMPTS
        # so an operator knows what to check before retrying.
        err = exc_info.value
        assert "rejected by source" in err.message.lower()
        assert "OperationalError" in err.message
        assert err.failure_reason and "Access denied" in err.failure_reason
        assert err.auth_method == "sql_client"
        assert err.suggested_action and "FAILED_LOGIN_ATTEMPTS" in err.suggested_action

    async def test_prime_failure_yields_auth_error_with_no_temporal_retry(self):
        """Pin the BLDX-1295 retry-semantics decision: the structured
        AuthError raised by ``run()`` on prime failure is
        ``effective_retryable=False``. This is what stops Temporal from
        auto-retrying the run-level activity and stacking the source's
        ``failed_login_attempts`` counter on each retry — the original
        ``@task(retry_max_attempts=3)`` on the prime itself was the
        bug; this test pins that we don't reintroduce auto-retry on the
        failure path.
        """
        from application_sdk.errors.leaves import AuthError

        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"

        with (
            patch.object(SqlApp, "_resolve_credential_ref", return_value=None),
            patch.object(
                SqlApp,
                "prime_sql_auth",
                new=AsyncMock(
                    return_value=PrimeAuthOutput(
                        duration_ms=10.0,
                        success=False,
                        error_type="OperationalError",
                        error_message="Access denied",
                    ),
                ),
            ),
            patch.object(SqlApp, "extract_databases", new=AsyncMock()),
            patch.object(SqlApp, "extract_schemas", new=AsyncMock()),
            patch.object(SqlApp, "extract_tables", new=AsyncMock()),
            patch.object(SqlApp, "extract_columns", new=AsyncMock()),
        ):
            with pytest.raises(AuthError) as exc_info:
                await app.run(ExtractionInput(output_path="/tmp/test"))

        assert exc_info.value.effective_retryable is False

    @pytest.mark.parametrize(
        "error_type,error_message",
        [
            ("TimeoutError", "operation timed out after 60s"),
            ("AsyncioTimeoutError", "deadline exceeded"),
            ("OperationalError", "(2013) Lost connection during query — timed out"),
        ],
    )
    async def test_prime_timeout_raises_a_source_timeout(
        self, error_type, error_message
    ):
        """Probe failures classified as timeouts must surface as a timeout
        — NOT ``AuthError`` — so the on-call's ``suggested_action`` is
        "check network reachability" rather than "run ACCOUNT UNLOCK".
        Pinned by application-sdk#1835 mothership comment-3287630230 (HIGH).
        A ``SourceUnavailableError``, as every connect timeout is (FND-4298).
        """
        from application_sdk.errors.leaves import SourceUnavailableError

        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"

        with (
            patch.object(SqlApp, "_resolve_credential_ref", return_value=None),
            patch.object(
                SqlApp,
                "prime_sql_auth",
                new=AsyncMock(
                    return_value=PrimeAuthOutput(
                        duration_ms=60_000.0,
                        success=False,
                        error_type=error_type,
                        error_message=error_message,
                    ),
                ),
            ),
            patch.object(SqlApp, "extract_databases", new=AsyncMock()),
            patch.object(SqlApp, "extract_schemas", new=AsyncMock()),
            patch.object(SqlApp, "extract_tables", new=AsyncMock()),
            patch.object(SqlApp, "extract_columns", new=AsyncMock()),
        ):
            with pytest.raises(SourceUnavailableError) as exc_info:
                await app.run(ExtractionInput(output_path="/tmp/test"))

        err = exc_info.value
        assert isinstance(err, SqlProbeTimeoutError)
        assert err.operation == "prime_sql_auth"
        # The leaf has no structured ``failure_reason`` field — the driver
        # message is inlined into ``message`` instead.
        assert error_message in err.message
        assert err.suggested_action and "network reachability" in err.suggested_action
        # Routes to the customer, not Atlan. Only the driver's and the
        # socket's clocks can reach this branch, so the source owns the
        # timeout.
        assert err.audience is Audience.USER
        assert err.effective_retryable is True

    @pytest.mark.parametrize(
        "error_type,error_message",
        [
            ("ConnectionRefusedError", "[Errno 111] Connection refused"),
            ("gaierror", "[Errno -2] Name or service not known"),
            ("SSLError", "[SSL: CERTIFICATE_VERIFY_FAILED]"),
            (
                "OperationalError",
                "(2003) Can't connect to MySQL server on 'db.example.com'",
            ),
        ],
    )
    async def test_prime_network_failure_raises_source_unavailable(
        self, error_type, error_message
    ):
        """Probe failures that look like network / DNS / TLS /
        connection-refused must surface as ``SourceUnavailableError``
        (audience=USER) — the customer owns the source, so the failure
        routes to the connector owner, not Atlan infra ops. The on-call
        guidance must NOT suggest a credentials check (the credentials
        path was never exercised) and must NOT suggest ACCOUNT UNLOCK
        (no failed login attempts were made). Pinned by
        application-sdk#1835 mothership comment-3287630230 (HIGH).
        """
        from application_sdk.errors.categories import Audience
        from application_sdk.errors.leaves import SourceUnavailableError

        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"

        with (
            patch.object(SqlApp, "_resolve_credential_ref", return_value=None),
            patch.object(
                SqlApp,
                "prime_sql_auth",
                new=AsyncMock(
                    return_value=PrimeAuthOutput(
                        duration_ms=50.0,
                        success=False,
                        error_type=error_type,
                        error_message=error_message,
                    ),
                ),
            ),
            patch.object(SqlApp, "extract_databases", new=AsyncMock()),
            patch.object(SqlApp, "extract_schemas", new=AsyncMock()),
            patch.object(SqlApp, "extract_tables", new=AsyncMock()),
            patch.object(SqlApp, "extract_columns", new=AsyncMock()),
        ):
            with pytest.raises(SourceUnavailableError) as exc_info:
                await app.run(ExtractionInput(output_path="/tmp/test"))

        err = exc_info.value
        # Routes to the customer/connector owner, not Atlan infra ops.
        assert err.audience is Audience.USER
        assert err.source_type == "sql"
        assert err.network_error == error_message
        # Must steer the operator toward network/DNS investigation, and
        # explicitly NOT toward auth-lockout work. The classifier's
        # actual phrasing is "this is not a lockout situation — do not
        # run ACCOUNT UNLOCK" (a helpful disclaimer), so check the
        # positive guidance is network-shaped.
        assert err.suggested_action and "DNS" in err.suggested_action
        assert (
            err.suggested_action and "FAILED_LOGIN_ATTEMPTS" not in err.suggested_action
        )

    async def test_prime_unknown_error_class_falls_back_to_internal(self):
        """Last-resort: a driver throws an unrecognised exception class.
        The classifier must NOT swallow it as auth — it returns
        ``InternalError`` so the on-call sees "unclassified" and knows
        to inspect worker logs (where ``exc_info=True`` preserves the
        full traceback). Pinned by application-sdk#1835 mothership
        comment-3287630230 (HIGH).
        """
        from application_sdk.errors.leaves import InternalError

        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"

        with (
            patch.object(SqlApp, "_resolve_credential_ref", return_value=None),
            patch.object(
                SqlApp,
                "prime_sql_auth",
                new=AsyncMock(
                    return_value=PrimeAuthOutput(
                        duration_ms=10.0,
                        success=False,
                        error_type="WeirdVendorSpecificError",
                        error_message="something we have never seen before",
                    ),
                ),
            ),
            patch.object(SqlApp, "extract_databases", new=AsyncMock()),
            patch.object(SqlApp, "extract_schemas", new=AsyncMock()),
            patch.object(SqlApp, "extract_tables", new=AsyncMock()),
            patch.object(SqlApp, "extract_columns", new=AsyncMock()),
        ):
            with pytest.raises(InternalError) as exc_info:
                await app.run(ExtractionInput(output_path="/tmp/test"))

        err = exc_info.value
        assert "unclassified" in err.message.lower()
        assert (
            err.suggested_action and "_classify_probe_strings" in err.suggested_action
        )
