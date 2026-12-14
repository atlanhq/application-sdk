"""Unit tests for :class:`application_sdk.testing.e2e.route.RouteE2ETest`."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Iterator
from typing import Any, ClassVar

import httpx
import pytest

from application_sdk.credentials.oauth import OAuthTokenError, OAuthTokenService
from application_sdk.credentials.types import OAuthClientCredential
from application_sdk.testing.e2e import route as route_mod
from application_sdk.testing.e2e._errors import (
    MissingHarnessClassAttrError,
    MissingHarnessEnvError,
    OffTenantRequestError,
    RouteBuildMismatchError,
    RouteNotReadyError,
)
from application_sdk.testing.e2e.route import EXPECTED_BUILD_ENV, RouteE2ETest
from tests.unit.private_stdlib import private_stdlib

BASE_URL = "https://tenant.example.com"
API_KEY = "e2e-key"
CLIENT_ID = "e2e-client"
CLIENT_SECRET = "e2e-client-secret"
SCOPE = "demo-app-scope"


def _suite(
    handler: Callable[[httpx.Request], httpx.Response],
    **attrs: Any,
) -> type[RouteE2ETest]:
    """A RouteE2ETest subclass whose clients answer from *handler*."""

    class Suite(RouteE2ETest):
        ingress_path: ClassVar[str] = "/demo-app/api"

        def _client(
            self,
            *,
            base_url: str,
            timeout: httpx.Timeout,
            auth: httpx.Auth | None = None,
        ) -> httpx.Client:
            return httpx.Client(
                transport=httpx.MockTransport(handler),
                base_url=base_url,
                timeout=timeout,
                auth=auth,
            )

    for name, value in attrs.items():
        setattr(Suite, name, value)
    return Suite


@pytest.fixture
def tenant_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("ATLAN_BASE_URL", f"{BASE_URL}/")
    monkeypatch.setenv("ATLAN_API_KEY", API_KEY)
    yield


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    """Freeze time: ``sleep`` advances a fake clock instead of waiting."""
    now = [0.0]
    with private_stdlib(route_mod, "time") as local_time:
        monkeypatch.setattr(local_time, "monotonic", lambda: now[0])
        monkeypatch.setattr(
            local_time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds)
        )
        yield now


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"path": request.url.path})


class TestSetup:
    def test_missing_tenant_env_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ATLAN_BASE_URL", raising=False)
        monkeypatch.setenv("ATLAN_API_KEY", API_KEY)
        with pytest.raises(MissingHarnessEnvError):
            _suite(_ok)().setup_method(None)

    @pytest.mark.usefixtures("tenant_env")
    def test_unset_ingress_path_is_refused(self) -> None:
        with pytest.raises(MissingHarnessClassAttrError) as raised:
            _suite(_ok, ingress_path="")().setup_method(None)
        assert raised.value.field == "ingress_path"

    @pytest.mark.usefixtures("tenant_env")
    @pytest.mark.parametrize(
        "ingress", ["/demo-app/api", "demo-app/api/", " /demo-app/api/ "]
    )
    def test_api_sends_below_the_ingress_with_the_api_key(self, ingress: str) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200)

        suite = _suite(handler, ingress_path=ingress)()
        suite.setup_method(None)
        suite.api.get("/v1/state")
        suite.anonymous.get("/demo-app/index.html")
        suite.teardown_method(None)

        assert str(seen[0].url) == f"{BASE_URL}/demo-app/api/v1/state"
        assert seen[0].headers["Authorization"] == f"Bearer {API_KEY}"
        assert str(seen[1].url) == f"{BASE_URL}/demo-app/index.html"
        assert "Authorization" not in seen[1].headers
        assert suite.base_url == BASE_URL

    @pytest.mark.usefixtures("tenant_env")
    @pytest.mark.parametrize(
        "target",
        [
            "https://attacker.example/collect",
            "http://tenant.example.com/demo-app/api/v1/state",
            "https://tenant.example.com:8443/demo-app/api/v1/state",
        ],
    )
    def test_api_refuses_to_send_the_key_off_the_tenant(self, target: str) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200)

        suite = _suite(handler)()
        suite.setup_method(None)
        with pytest.raises(OffTenantRequestError) as raised:
            suite.api.get(target)
        suite.teardown_method(None)

        assert seen == []
        assert raised.value.tenant_origin == BASE_URL
        assert API_KEY not in str(raised.value)

    @pytest.mark.usefixtures("tenant_env")
    def test_api_signs_an_absolute_url_on_the_tenant(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200)

        suite = _suite(handler)()
        suite.setup_method(None)
        suite.api.get(f"{BASE_URL}:443/other-app/api/v1/state")
        suite.teardown_method(None)

        assert seen[0].headers["Authorization"] == f"Bearer {API_KEY}"

    @pytest.mark.usefixtures("tenant_env")
    def test_absolute_off_tenant_readiness_path_fails_setup_unsent(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200)

        suite = _suite(handler, readiness_path="https://attacker.example/ready")()
        with pytest.raises(OffTenantRequestError):
            suite.setup_method(None)
        assert seen == []
        assert suite.api.is_closed
        assert suite.anonymous.is_closed


class _FakeTokens:
    """Stands in for ``OAuthTokenService``: counts mints, or fails each one."""

    def __init__(self, fail: Exception | None = None) -> None:
        self.calls = 0
        self._fail = fail

    async def get_token(self, *, force_refresh: bool = False) -> str:
        del force_refresh
        self.calls += 1
        if self._fail is not None:
            raise self._fail
        return f"scoped-token-{self.calls}"


def _scoped_suite(
    handler: Callable[[httpx.Request], httpx.Response],
    tokens: _FakeTokens,
    credentials: list[OAuthClientCredential],
    **attrs: Any,
) -> type[RouteE2ETest]:
    """A ``_suite`` whose scoped tokens come from *tokens*, recording the ask."""
    base = _suite(handler, **attrs)

    class Scoped(base):  # type: ignore[valid-type,misc]
        def _token_service(
            self, credential: OAuthClientCredential
        ) -> OAuthTokenService:
            credentials.append(credential)
            return tokens  # type: ignore[return-value]

    return Scoped


@pytest.fixture
def oauth_env(tenant_env: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    del tenant_env
    monkeypatch.setenv("SDR_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("SDR_CLIENT_SECRET", CLIENT_SECRET)
    yield


class TestOAuthScopes:
    @pytest.mark.usefixtures("oauth_env")
    def test_off_by_default_signs_with_the_api_key_and_mints_nothing(self) -> None:
        seen: list[httpx.Request] = []
        tokens, asked = _FakeTokens(), []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200)

        suite = _scoped_suite(handler, tokens, asked)()
        suite.setup_method(None)
        suite.api.get("/v1/state")
        suite.teardown_method(None)

        assert seen[0].headers["Authorization"] == f"Bearer {API_KEY}"
        assert (asked, tokens.calls) == ([], 0)

    @pytest.mark.usefixtures("oauth_env")
    def test_scoped_suite_signs_with_a_token_from_the_tenant_keycloak(self) -> None:
        seen: list[httpx.Request] = []
        tokens, asked = _FakeTokens(), []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200)

        suite = _scoped_suite(handler, tokens, asked, oauth_scopes=(SCOPE,))()
        suite.setup_method(None)
        assert tokens.calls == 1
        suite.api.get("/v1/state")
        suite.anonymous.get("/demo-app/index.html")
        suite.teardown_method(None)

        (credential,) = asked
        assert credential.token_url == (
            f"{BASE_URL}/auth/realms/default/protocol/openid-connect/token"
        )
        assert credential.scopes == (SCOPE,)
        assert credential.client_id == CLIENT_ID
        assert credential.client_secret == CLIENT_SECRET
        assert seen[0].headers["Authorization"] == "Bearer scoped-token-2"
        assert "Authorization" not in seen[1].headers

    @pytest.mark.usefixtures("oauth_env")
    def test_each_request_asks_the_service_so_an_expiring_token_renews(
        self,
    ) -> None:
        seen: list[str] = []
        tokens = _FakeTokens()

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers["Authorization"])
            return httpx.Response(200)

        suite = _scoped_suite(handler, tokens, [], oauth_scopes=(SCOPE,))()
        suite.setup_method(None)
        suite.api.get("/v1/a")
        suite.api.get("/v1/b")
        suite.teardown_method(None)

        assert seen == ["Bearer scoped-token-2", "Bearer scoped-token-3"]

    @pytest.mark.usefixtures("oauth_env")
    def test_readiness_probe_signs_with_the_scoped_token(
        self, clock: list[float]
    ) -> None:
        del clock
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers["Authorization"])
            return httpx.Response(200)

        _scoped_suite(
            handler, _FakeTokens(), [], oauth_scopes=(SCOPE,), readiness_path="/up"
        )().setup_method(None)

        assert seen == ["Bearer scoped-token-2"]

    @pytest.mark.usefixtures("tenant_env")
    @pytest.mark.parametrize(
        ("present", "field"),
        [
            ({}, "SDR_CLIENT_ID,SDR_CLIENT_SECRET"),
            ({"SDR_CLIENT_ID": CLIENT_ID}, "SDR_CLIENT_SECRET"),
            ({"SDR_CLIENT_SECRET": CLIENT_SECRET}, "SDR_CLIENT_ID"),
        ],
    )
    def test_scoped_suite_without_the_oauth_pair_is_refused(
        self,
        monkeypatch: pytest.MonkeyPatch,
        present: dict[str, str],
        field: str,
    ) -> None:
        monkeypatch.delenv("SDR_CLIENT_ID", raising=False)
        monkeypatch.delenv("SDR_CLIENT_SECRET", raising=False)
        for name, value in present.items():
            monkeypatch.setenv(name, value)
        tokens, asked = _FakeTokens(), []
        suite = _scoped_suite(_ok, tokens, asked, oauth_scopes=(SCOPE,))()

        with pytest.raises(MissingHarnessEnvError) as raised:
            suite.setup_method(None)
        suite.teardown_method(None)

        assert raised.value.field == field
        assert (asked, tokens.calls) == ([], 0)

    @pytest.mark.usefixtures("oauth_env")
    def test_a_refused_token_exchange_fails_setup_before_any_request(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200)

        refused = OAuthTokenError("Token exchange failed (HTTP 401)")
        suite = _scoped_suite(
            handler, _FakeTokens(fail=refused), [], oauth_scopes=(SCOPE,)
        )()

        with pytest.raises(OAuthTokenError):
            suite.setup_method(None)
        suite.teardown_method(None)

        assert seen == []

    @pytest.mark.usefixtures("oauth_env")
    def test_scoped_token_is_refused_off_the_tenant(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200)

        suite = _scoped_suite(handler, _FakeTokens(), [], oauth_scopes=(SCOPE,))()
        suite.setup_method(None)
        with pytest.raises(OffTenantRequestError) as raised:
            suite.api.get("https://attacker.example/collect")
        suite.teardown_method(None)

        assert seen == []
        assert "scoped OAuth token" in str(raised.value)
        assert "scoped-token" not in str(raised.value)

    @pytest.mark.usefixtures("oauth_env")
    def test_an_async_test_can_call_the_scoped_api(self) -> None:
        # An ``async def`` test calls the sync client with its loop running on
        # this thread, where the sync bridge refuses to run.
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200)

        suite = _scoped_suite(handler, _FakeTokens(), [], oauth_scopes=(SCOPE,))()
        suite.setup_method(None)

        async def an_async_test() -> int:
            return suite.api.get("/v1/state").status_code

        try:
            assert asyncio.run(an_async_test()) == 200
        finally:
            suite.teardown_method(None)

        assert seen[0].headers["Authorization"] == "Bearer scoped-token-2"

    @pytest.mark.usefixtures("oauth_env")
    @pytest.mark.parametrize("refused", [False, True])
    def test_the_token_worker_thread_does_not_outlive_the_test(
        self, refused: bool
    ) -> None:
        tokens = _FakeTokens(fail=OAuthTokenError("refused") if refused else None)
        suite = _scoped_suite(
            lambda _: httpx.Response(200), tokens, [], oauth_scopes=(SCOPE,)
        )()

        if refused:
            with pytest.raises(OAuthTokenError):
                suite.setup_method(None)
        else:
            suite.setup_method(None)
            suite.api.get("/v1/state")
            suite.teardown_method(None)

        assert not [
            t for t in threading.enumerate() if t.name.startswith("route-e2e-oauth")
        ]


@pytest.mark.usefixtures("tenant_env")
class TestReadiness:
    def test_no_readiness_path_sends_nothing_at_setup(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200)

        _suite(handler)().setup_method(None)
        assert seen == []

    def test_waits_through_unready_answers_then_passes(
        self, clock: list[float]
    ) -> None:
        answers = iter([503, 502, 200])
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            return httpx.Response(next(answers))

        _suite(handler, readiness_path="/v1/state")().setup_method(None)
        assert seen == ["/demo-app/api/v1/state"] * 3
        assert clock[0] == 10.0

    def test_readiness_is_checked_once_per_class(self, clock: list[float]) -> None:
        del clock
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            return httpx.Response(200)

        suite_cls = _suite(handler, readiness_path="/v1/state")
        suite_cls().setup_method(None)
        suite_cls().setup_method(None)
        assert len(seen) == 1

    def test_never_ready_raises_with_the_last_answer(self, clock: list[float]) -> None:
        suite_cls = _suite(
            lambda request: httpx.Response(404),
            readiness_path="/v1/state",
            readiness_timeout_seconds=12.0,
            readiness_interval_seconds=5.0,
        )
        with pytest.raises(RouteNotReadyError) as raised:
            suite_cls().setup_method(None)
        err = raised.value
        assert err.url == f"{BASE_URL}/demo-app/api/v1/state"
        assert err.attempts == 3
        assert err.last_error == "HTTP 404"
        assert clock[0] == 10.0
        assert not suite_cls._route_ready

    def test_after_a_readiness_failure_the_class_fails_at_once(
        self, clock: list[float]
    ) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            return httpx.Response(503)

        suite_cls = _suite(
            handler,
            readiness_path="/v1/state",
            readiness_timeout_seconds=12.0,
            readiness_interval_seconds=5.0,
        )
        with pytest.raises(RouteNotReadyError):
            suite_cls().setup_method(None)
        waited, asked = clock[0], len(seen)
        with pytest.raises(RouteNotReadyError) as again:
            suite_cls().setup_method(None)
        assert (clock[0], len(seen)) == (waited, asked)
        assert again.value.last_error == "HTTP 503"

    def test_a_readiness_failure_closes_the_clients(self, clock: list[float]) -> None:
        del clock
        suite = _suite(
            lambda request: httpx.Response(503),
            readiness_path="/v1/state",
            readiness_timeout_seconds=6.0,
            readiness_interval_seconds=5.0,
        )()
        with pytest.raises(RouteNotReadyError):
            suite.setup_method(None)
        assert suite.api.is_closed
        assert suite.anonymous.is_closed

    def test_a_2xx_after_the_deadline_does_not_count(self, clock: list[float]) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            clock[0] += 13.0
            return httpx.Response(200)

        suite_cls = _suite(
            handler,
            readiness_path="/v1/state",
            readiness_timeout_seconds=12.0,
            readiness_interval_seconds=5.0,
        )
        with pytest.raises(RouteNotReadyError) as raised:
            suite_cls().setup_method(None)
        assert raised.value.last_error == "HTTP 200 after the deadline"
        assert raised.value.attempts == 1
        assert not suite_cls._route_ready

    def test_each_probe_timeout_is_cut_to_the_time_left(
        self, clock: list[float]
    ) -> None:
        del clock
        read_timeouts: list[float] = []

        def handler(request: httpx.Request) -> httpx.Response:
            read_timeouts.append(request.extensions["timeout"]["read"])
            return httpx.Response(503)

        suite_cls = _suite(
            handler,
            readiness_path="/v1/state",
            readiness_timeout_seconds=12.0,
            readiness_interval_seconds=5.0,
            request_timeout_seconds=30.0,
        )
        with pytest.raises(RouteNotReadyError):
            suite_cls().setup_method(None)
        assert read_timeouts == [12.0, 7.0, 2.0]

    def test_a_stalled_probe_ends_the_wait_at_the_deadline(
        self, clock: list[float]
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            clock[0] += request.extensions["timeout"]["read"]
            raise httpx.ReadTimeout("timed out", request=request)

        suite_cls = _suite(
            handler,
            readiness_path="/v1/state",
            readiness_timeout_seconds=12.0,
            readiness_interval_seconds=5.0,
            request_timeout_seconds=30.0,
        )
        with pytest.raises(RouteNotReadyError) as raised:
            suite_cls().setup_method(None)
        assert clock[0] == 12.0
        assert raised.value.attempts == 1
        assert raised.value.last_error == "ReadTimeout: timed out"

    def test_transport_errors_count_as_not_ready(self, clock: list[float]) -> None:
        del clock

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        suite_cls = _suite(
            handler,
            readiness_path="/v1/state",
            readiness_timeout_seconds=6.0,
            readiness_interval_seconds=5.0,
        )
        with pytest.raises(RouteNotReadyError) as raised:
            suite_cls().setup_method(None)
        assert raised.value.last_error == "ConnectError: connection refused"


@pytest.mark.usefixtures("tenant_env")
class TestCleanup:
    def test_cleanups_run_last_added_first(self) -> None:
        order: list[str] = []
        suite = _suite(_ok)()
        suite.setup_method(None)
        suite.add_cleanup(order.append, "first")
        suite.add_cleanup(order.append, "second")
        suite.teardown_method(None)
        assert order == ["second", "first"]
        assert suite.api.is_closed
        assert suite.anonymous.is_closed

    def test_one_failing_cleanup_still_runs_the_rest_and_is_raised(self) -> None:
        order: list[str] = []

        def boom() -> None:
            raise RuntimeError("delete failed")

        suite = _suite(_ok)()
        suite.setup_method(None)
        suite.add_cleanup(order.append, "first")
        suite.add_cleanup(boom)
        suite.add_cleanup(order.append, "third")
        with pytest.raises(RuntimeError, match="delete failed"):
            suite.teardown_method(None)
        assert order == ["third", "first"]
        assert suite.api.is_closed

    def test_several_failing_cleanups_raise_together(self) -> None:
        def boom(message: str) -> None:
            raise RuntimeError(message)

        suite = _suite(_ok)()
        suite.setup_method(None)
        suite.add_cleanup(boom, "a")
        suite.add_cleanup(boom, "b")
        with pytest.raises(ExceptionGroup) as raised:
            suite.teardown_method(None)
        assert sorted(str(e) for e in raised.value.exceptions) == ["a", "b"]

    def test_teardown_after_failed_setup_does_not_mask_the_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ATLAN_API_KEY")
        suite = _suite(_ok)()
        with pytest.raises(MissingHarnessEnvError):
            suite.setup_method(None)
        suite.teardown_method(None)


@pytest.mark.usefixtures("tenant_env")
class TestAssertStatus:
    def _response(self, status: int, **kwargs: Any) -> httpx.Response:
        request = httpx.Request("PUT", f"{BASE_URL}/demo-app/api/v1/steps/x")
        return httpx.Response(status, request=request, **kwargs)

    def test_returns_the_response_for_chaining(self) -> None:
        suite = _suite(_ok)()
        response = self._response(200, json={"a": 1})
        assert suite.assert_status(response) is response
        assert suite.assert_status(response).json() == {"a": 1}

    def test_accepts_the_expected_non_200_status(self) -> None:
        suite = _suite(_ok)()
        response = self._response(204)
        assert suite.assert_status(response, status=204) is response

    def test_wrong_status_names_method_path_and_body(self) -> None:
        suite = _suite(_ok)()
        with pytest.raises(AssertionError) as raised:
            suite.assert_status(self._response(422, text="bad answer"))
        message = str(raised.value)
        assert "PUT /demo-app/api/v1/steps/x returned 422, expected 200" in message
        assert "bad answer" in message


def test_run_label(monkeypatch: pytest.MonkeyPatch) -> None:
    suite = _suite(_ok)()
    monkeypatch.setenv("GITHUB_RUN_ID", "12345")
    assert suite.run_label == "e2e run 12345"
    monkeypatch.delenv("GITHUB_RUN_ID")
    assert suite.run_label == "e2e run local"


def test_route_base_is_exported_from_the_e2e_package() -> None:
    from application_sdk.testing import e2e
    from application_sdk.testing.e2e import RouteE2ETest as exported

    assert exported is RouteE2ETest
    assert "RouteE2ETest" in e2e.__all__
    assert e2e.route is route_mod


BUILD = "sdr-test-1234abcd-9f8e7d6c"
OLD_BUILD = "sdr-test-0000beef-11112222"


def _from(build: str | None, status: int = 200) -> httpx.Response:
    headers = {} if build is None else {"X-Atlan-Build-Id": build}
    return httpx.Response(status, headers=headers)


@pytest.fixture
def expected_build(tenant_env: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    del tenant_env
    monkeypatch.setenv(EXPECTED_BUILD_ENV, BUILD)
    yield


@pytest.mark.usefixtures("expected_build")
class TestBuildCheck:
    """FND-6348: the suite proves which build answers, through the ingress."""

    def test_without_readiness_path_probes_the_ingress_root(
        self, clock: list[float]
    ) -> None:
        del clock
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            # Any status counts without a readiness_path: a GET on a POST-only
            # route still proves which pod answered.
            return _from(BUILD, 405)

        _suite(handler)().setup_method(None)
        assert seen == ["/demo-app/api/"]

    def test_waits_through_the_old_build_then_passes(self, clock: list[float]) -> None:
        answers = iter([_from(None), _from(OLD_BUILD), _from(BUILD)])
        _suite(lambda request: next(answers))().setup_method(None)
        assert clock[0] == 10.0

    def test_no_header_ever_fails_closed(self, clock: list[float]) -> None:
        del clock
        suite_cls = _suite(
            lambda request: _from(None),
            readiness_timeout_seconds=12.0,
            readiness_interval_seconds=5.0,
        )
        with pytest.raises(RouteBuildMismatchError) as raised:
            suite_cls().setup_method(None)
        err = raised.value
        assert err.expected_build == BUILD
        assert err.served_build is None
        assert "X-Atlan-Build-Id" in str(err)
        assert not suite_cls._route_ready

    def test_another_build_to_the_end_names_both(self, clock: list[float]) -> None:
        del clock
        suite_cls = _suite(
            lambda request: _from(OLD_BUILD),
            readiness_timeout_seconds=12.0,
            readiness_interval_seconds=5.0,
        )
        with pytest.raises(RouteBuildMismatchError) as raised:
            suite_cls().setup_method(None)
        assert raised.value.served_build == OLD_BUILD
        assert OLD_BUILD in str(raised.value) and BUILD in str(raised.value)
        # The class stops, like any readiness failure.
        with pytest.raises(RouteBuildMismatchError):
            suite_cls().setup_method(None)

    def test_right_build_but_never_2xx_is_not_ready_not_mismatch(
        self, clock: list[float]
    ) -> None:
        del clock
        suite_cls = _suite(
            lambda request: _from(BUILD, 503),
            readiness_path="/v1/state",
            readiness_timeout_seconds=12.0,
            readiness_interval_seconds=5.0,
        )
        with pytest.raises(RouteNotReadyError) as raised:
            suite_cls().setup_method(None)
        assert not isinstance(raised.value, RouteBuildMismatchError)

    def test_readiness_needs_both_2xx_and_the_build(self, clock: list[float]) -> None:
        answers = iter([_from(OLD_BUILD, 200), _from(BUILD, 503), _from(BUILD, 200)])
        _suite(
            lambda request: next(answers), readiness_path="/v1/state"
        )().setup_method(None)
        assert clock[0] == 10.0

    def test_a_later_response_from_another_build_fails(
        self, clock: list[float]
    ) -> None:
        del clock
        answers = iter([_from(BUILD), _from(OLD_BUILD)])
        suite = _suite(lambda request: next(answers))()
        suite.setup_method(None)
        with pytest.raises(RouteBuildMismatchError) as raised:
            suite.api.post("/events")
        assert raised.value.served_build == OLD_BUILD

    def test_a_later_response_without_the_header_is_not_checked(
        self, clock: list[float]
    ) -> None:
        del clock
        answers = iter([_from(BUILD), _from(None, 401)])
        suite = _suite(lambda request: next(answers))()
        suite.setup_method(None)
        assert suite.anonymous.post("/demo-app/api/events").status_code == 401

    def test_another_build_outside_the_ingress_is_not_checked(
        self, clock: list[float]
    ) -> None:
        del clock
        answers = iter([_from(BUILD), _from(OLD_BUILD)])
        suite = _suite(lambda request: next(answers))()
        suite.setup_method(None)
        assert suite.anonymous.get("/other-app/page").status_code == 200

    def test_unset_checks_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv(EXPECTED_BUILD_ENV)
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return _from(OLD_BUILD)

        suite = _suite(handler)()
        suite.setup_method(None)
        assert seen == []
        assert suite.api.get("/x").status_code == 200
