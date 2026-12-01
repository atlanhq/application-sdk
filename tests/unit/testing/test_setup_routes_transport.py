"""Workflow-setup route check: waiting and transport behaviour against a live tenant.

Covers rollout lag, transient-error retries, the configmap read bypassing the
cache, declined redirects, waiting out a pod that is not answering yet, and
``TenantUnreachable`` staying its own ``SetupRouteError`` subclass.
"""

from __future__ import annotations

import email.message
import io
import urllib.error
import urllib.request
import urllib.response
from pathlib import Path
from typing import Any

import pytest

from application_sdk.testing import _setup_routes as setup_routes
from application_sdk.testing._setup_routes import (
    SetupRouteError,
    TenantRoutes,
    verify,
)
from tests.unit.testing._setup_routes_support import (
    _both_cards,
    _card_payload,
    _configmap_response,
    _form_schema,
    _write_bundle,
    _write_flat,
)


class _FakeClock:
    """A monotonic clock that advances only when the code under test sleeps.

    Installed with ``monkeypatch.setattr(setup_routes, "time", clock)``, which
    swaps the name *inside that module's namespace* rather than mutating the
    stdlib ``time`` module. That distinction matters twice over: patching
    ``time.monotonic`` globally is shared with the asyncio event loop and has
    made this suite flaky before, and patching only ``sleep`` while the
    deadline still reads the real clock turns every bounded wait into a busy
    spin — 62 seconds at 98% CPU for three tests, which is how this helper
    came to exist.

    Advancing on ``sleep`` also makes the elapsed time assertable, so a test
    can pin how long a wait actually lasted instead of only that it happened.
    """

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class TestRolloutLag:
    """FND-1680: the install verdict is not the pod's verdict.

    ``prepare-tenant`` resolves "the tenant runs the version under test" from
    LM's *catalog record*, which flips when the install lands — while the
    HelmRelease rollout that replaces the pod lags it. The aws leg measured the
    gap: ``verified: tenant runs sdr-test-634b735e`` at 12:50:02, and six
    seconds later the pod served ``extraction_method``, the spelling that
    connector had renamed to ``extraction-method`` two days before. Azure ran
    the identical assertions against the identical build and passed, because
    its pod had already rolled.

    So the form gets the same bounded wait the card lookup already had. Both
    halves are pinned here: that a lagging rollout is waited out, and that a
    shortfall which survives the window is still reported — and says it waited,
    so nobody reads a real contract break as flake.
    """

    @staticmethod
    def _sequenced(catalog: list[dict[str, Any]], bodies: list[dict[str, Any]]) -> Any:
        """Routes whose configmap answer changes between reads, as a rollout does."""

        class _Rolling:
            def __init__(self) -> None:
                self.reads = 0

            def catalog(self) -> list[dict[str, Any]]:
                return catalog

            def configmap(self, name: str) -> tuple[int, dict[str, Any]]:
                if name not in {"atlan-mysql", "mysql"}:
                    return 404, {}
                body = bodies[min(self.reads, len(bodies) - 1)]
                self.reads += 1
                return 200, body

        return _Rolling()

    def test_a_lagging_rollout_is_waited_out(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Stale form first, current form second: the leg passes, not flakes."""
        monkeypatch.setattr(setup_routes, "time", _FakeClock())
        _write_flat(tmp_path)
        stale = _configmap_response(
            # The previous image's spelling, exactly as aws served it.
            _form_schema("extraction_method", "credential-guid", "connection"),
            "atlan-mysql",
        )
        current = _configmap_response(
            _form_schema("extraction-method", "credential-guid", "connection"),
            "atlan-mysql",
        )
        routes = self._sequenced(
            [_card_payload("atlan-mysql", name="mysql", entrypoint="")],
            [stale, current],
        )

        report = verify(tmp_path, routes, wait_seconds=60)

        assert len(report) == 1
        assert "resolves" in report[0]
        assert routes.reads == 2

    def test_a_real_shortfall_still_fails_and_says_it_waited(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A contract that never reaches the tenant must not become a pass.

        The whole risk of adding a wait is that it converts a finding into
        patience. The message has to rule the lag out explicitly, or the next
        reader discounts a genuine break as one.
        """
        clock = _FakeClock()
        monkeypatch.setattr(setup_routes, "time", clock)
        _write_flat(tmp_path)
        stale = _configmap_response(
            _form_schema("extraction_method", "credential-guid", "connection"),
            "atlan-mysql",
        )
        routes = self._sequenced(
            [_card_payload("atlan-mysql", name="mysql", entrypoint="")], [stale]
        )

        with pytest.raises(SetupRouteError) as excinfo:
            verify(tmp_path, routes, wait_seconds=30)

        message = str(excinfo.value)
        assert "extraction-method" in message
        assert "Still true after 30s" in message
        assert "rollout lagging its catalog record" in message
        # It really polled rather than reporting the first read, and it really
        # spent the budget it says it spent.
        assert routes.reads > 1
        assert sum(clock.slept) >= 30

    def test_progress_names_the_entrypoint_it_is_waiting_on(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A silent wait is indistinguishable from a hang, per the CLI's own rule."""
        monkeypatch.setattr(setup_routes, "time", _FakeClock())
        _write_flat(tmp_path)
        stale = _configmap_response(_form_schema("nothing-declared"), "atlan-mysql")
        routes = self._sequenced(
            [_card_payload("atlan-mysql", name="mysql", entrypoint="")], [stale]
        )
        notes: list[str] = []

        with pytest.raises(SetupRouteError):
            verify(tmp_path, routes, wait_seconds=30, on_progress=notes.append)

        assert notes
        assert any("setup route not ready yet" in note for note in notes)
        assert all("mysql" in note for note in notes)


class TestTransientRetries:
    """FND-1680: one dropped packet must not decide the leg's verdict.

    The gcp leg died on ``GET /api/service/configmaps/atlan-openapi ... The
    read operation timed out`` while azure passed the identical assertions
    against the identical build minutes apart. That is network weather, not a
    broken setup route, and a check whose verdict tracks the weather gets
    ignored.

    These drive ``TenantRoutes.get`` over a fake opener and count attempts, so
    both halves are pinned: that a transient fault IS retried, and that an
    endpoint's genuine answer is NOT — retrying a 404 would make the negative
    control three times slower for the same verdict, and could dress a real
    rejection up as a flake.
    """

    @staticmethod
    def _routes() -> TenantRoutes:
        return TenantRoutes(base_url="https://tenant.example.invalid", bearer="t")

    @staticmethod
    def _install(monkeypatch: pytest.MonkeyPatch, responses: list[object]) -> list[int]:
        """Answer each successive open from *responses*; count the calls.

        A response entry that is an exception instance is raised; anything else
        is returned as the opened response.
        """
        calls: list[int] = []
        # Backoff is real time, and these exercise the retry path several times
        # over. `_FakeClock` swaps the module's own `time` reference, so the
        # stdlib clock the asyncio loop shares is left alone.
        monkeypatch.setattr(setup_routes, "time", _FakeClock())

        class _Opener:
            def open(self, request: object, timeout: object = None) -> object:
                calls.append(len(calls))
                answer = responses[min(len(calls) - 1, len(responses) - 1)]
                if isinstance(answer, BaseException):
                    raise answer
                return answer

        monkeypatch.setattr(setup_routes, "_OPENER", _Opener())
        return calls

    @staticmethod
    def _ok(payload: bytes = b'{"ok": true}') -> object:
        class _Response:
            status = 200

            def read(self) -> bytes:
                return payload

            def __enter__(self) -> "_Response":
                return self

            def __exit__(self, *exc: object) -> bool:
                return False

        return _Response()

    def test_a_read_timeout_is_retried_and_can_succeed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The gcp shape exactly: one timeout, then the tenant answers."""
        calls = self._install(
            monkeypatch,
            [TimeoutError("The read operation timed out"), self._ok()],
        )

        status, body = self._routes().get("/api/service/configmaps/atlan-openapi")

        assert (status, body) == (200, {"ok": True})
        assert len(calls) == 2

    def test_it_gives_up_after_the_bound_and_says_what_it_saw(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A genuine outage still fails — with the history, not just the last error."""
        calls = self._install(
            monkeypatch, [TimeoutError("The read operation timed out")]
        )

        with pytest.raises(SetupRouteError) as excinfo:
            self._routes().get("/api/service/configmaps/atlan-openapi")

        assert len(calls) == setup_routes._RETRY_ATTEMPTS
        message = str(excinfo.value)
        assert "after 3 attempts" in message
        assert "Earlier attempts" in message
        assert "TimeoutError" in message

    def test_a_404_is_answered_not_retried(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The negative control's premise: a rejection is an answer.

        Retrying it would triple the control's cost for an identical verdict
        and could present a real rejection as a transient fault.
        """
        calls = self._install(
            monkeypatch,
            [
                urllib.error.HTTPError(
                    "https://tenant.example.invalid/x", 404, "Not Found", None, None
                )
            ],
        )

        status, _ = self._routes().get("/api/service/configmaps/bogus")

        assert status == 404
        assert len(calls) == 1

    @pytest.mark.parametrize("status", (400, 403, 404))
    def test_no_rejection_status_is_retried(
        self, monkeypatch: pytest.MonkeyPatch, status: int
    ) -> None:
        """Every status the negative control accepts must cost exactly one call."""
        calls = self._install(
            monkeypatch,
            [
                urllib.error.HTTPError(
                    "https://tenant.example.invalid/x", status, "no", None, None
                )
            ],
        )

        assert self._routes().get("/x")[0] == status
        assert len(calls) == 1

    def test_a_502_is_retried(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A gateway blip in front of the tenant is weather, not a verdict."""
        calls = self._install(
            monkeypatch,
            [
                urllib.error.HTTPError(
                    "https://tenant.example.invalid/x", 502, "Bad Gateway", None, None
                ),
                self._ok(),
            ],
        )

        assert self._routes().get("/x")[0] == 200
        assert len(calls) == 2

    def test_a_persistent_502_is_returned_not_raised(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """After the bound it is the endpoint's answer, and callers report it.

        `catalog()` turns a non-200 into "check the token has marketplace read
        access", which is a better message than a transport error for a tenant
        that is answering, just badly.
        """
        calls = self._install(
            monkeypatch,
            [
                urllib.error.HTTPError(
                    "https://tenant.example.invalid/x", 503, "nope", None, None
                )
            ],
        )

        assert self._routes().get("/x")[0] == 503
        assert len(calls) == setup_routes._RETRY_ATTEMPTS

    def test_backoff_grows_between_attempts(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Doubling, not a fixed pause — a tenant mid-restart needs the later gap."""
        clock = _FakeClock()
        monkeypatch.setattr(setup_routes, "time", clock)
        slept = clock.slept

        class _Opener:
            def open(self, request: object, timeout: object = None) -> object:
                raise TimeoutError("still out")

        monkeypatch.setattr(setup_routes, "_OPENER", _Opener())

        with pytest.raises(SetupRouteError):
            self._routes().get("/x")

        # Two waits for three attempts, and the second is longer than the first.
        assert len(slept) == setup_routes._RETRY_ATTEMPTS - 1
        assert slept[1] > slept[0]


class TestConfigmapAsksPastTheCache:
    """FND-1725: the served form must come from the app pod, not LM's cache.

    ``TenantRoutes.configmap`` is the only path this check reads a served form
    through, so pinning the query string here is pinning the whole check's
    guarantee that it asserts against the build actually under test rather
    than whatever Local Marketplace cached at the last publish — see the
    module docstring.
    """

    def test_configmap_requests_source_app(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        requested: list[str] = []

        class _Response:
            status = 200

            def read(self) -> bytes:
                return b'{"ok": true}'

            def __enter__(self) -> "_Response":
                return self

            def __exit__(self, *exc: object) -> bool:
                return False

        class _Opener:
            def open(
                self, request: urllib.request.Request, timeout: object = None
            ) -> object:
                requested.append(request.full_url)
                return _Response()

        monkeypatch.setattr(setup_routes, "_OPENER", _Opener())

        routes = TenantRoutes(base_url="https://tenant.example.invalid", bearer="t")
        routes.configmap("atlan-openapi")

        assert requested == [
            "https://tenant.example.invalid/api/service/configmaps/atlan-openapi?source=app"
        ]


class TestRedirectsAreDeclined:
    """`urlopen` follows redirects by default, and that default is dangerous.

    A tenant that bounces an unauthenticated request to a login page would hand
    this check a 200 carrying HTML. A check built on "200 means the form is
    served" cannot tell that from success, and the negative control — the one
    assertion that certifies all the others — is exactly what it disarms.

    These drive urllib's REAL redirect dispatch over a fake transport rather
    than over a socket. `OpenerDirector` routes a 3xx through
    `HTTPErrorProcessor` to the redirect handler exactly as it would on the
    wire, so swapping only the transport leaves the behaviour under test
    untouched — and the unit tier bans sockets (`--disable-socket` on
    Linux/macOS; the guard is skipped on Windows only because
    ProactorEventLoop needs AF_INET internally, which is why a socket-based
    version of this passed there and failed everywhere else).

    `test_the_default_handler_would_have_followed_it` is the control that makes
    the rest mean something: it shows the redirect really was there to be
    followed, so a passing "stays a 302" cannot be a fake transport that simply
    never redirected.
    """

    _LOGIN = "http://127.0.0.1:1/sso"

    @classmethod
    def _transport(cls, first_status: int) -> type[urllib.request.HTTPHandler]:
        """A transport returning *first_status*, then a 200 at the login URL.

        Both hops are answered locally, so following the redirect is fully
        observable without a network.
        """
        login = cls._LOGIN

        class _Body(io.BytesIO):
            """A response body carrying `msg`.

            `HTTPRedirectHandler.http_error_302` reads `fp.msg` when it builds
            the follow-up request, and a bare `BytesIO` cannot carry attributes
            — so without this the control below fails inside urllib rather than
            demonstrating the redirect it exists to demonstrate.
            """

            msg = "Found"

        class _Fake(urllib.request.HTTPHandler):
            def http_open(self, req: urllib.request.Request) -> object:
                if req.full_url == login:
                    headers = email.message.Message()
                    headers["Content-Type"] = "text/html"
                    return urllib.response.addinfourl(
                        _Body(b"<html>sign in</html>"), headers, req.full_url, 200
                    )
                headers = email.message.Message()
                headers["Content-Type"] = "application/json"
                if 300 <= first_status < 400:
                    headers["Location"] = login
                response = urllib.response.addinfourl(
                    _Body(b'{"ok": true}'), headers, req.full_url, first_status
                )
                # addinfourl has no declared `msg`, but HTTPErrorProcessor
                # reads one off the response when it dispatches a non-2xx.
                response.msg = "Found"  # type: ignore[attr-defined] — addinfourl has no declared `msg`; HTTPErrorProcessor reads it on a non-2xx
                return response

        return _Fake

    def _get(
        self, monkeypatch: pytest.MonkeyPatch, opener: object
    ) -> tuple[int, object]:
        from application_sdk.testing import _setup_routes as module

        monkeypatch.setattr(module, "_OPENER", opener)
        routes = module.TenantRoutes.__new__(module.TenantRoutes)
        routes.base_url = "http://127.0.0.1:1"
        routes.bearer = "unused"
        return routes.get("/anything")

    def test_a_302_stays_a_302(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The finding, pinned: following it would report 200 for a login page."""
        from application_sdk.testing._setup_routes import _NoRedirect

        opener = urllib.request.build_opener(self._transport(302), _NoRedirect)

        status, _ = self._get(monkeypatch, opener)

        assert status == 302, (
            "the redirect was followed; a 302 to a login page would arrive as a "
            "200 and the negative control would certify nothing"
        )

    def test_the_default_handler_would_have_followed_it(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The control: without the override, the login page arrives as a 200.

        This is what makes the test above meaningful rather than vacuous — the
        redirect was genuinely there to be followed, and declining it is what
        changes the outcome.
        """
        opener = urllib.request.build_opener(self._transport(302))

        status, body = self._get(monkeypatch, opener)

        assert status == 200
        assert "sign in" in str(body)

    def test_a_200_is_still_a_200(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Declining redirects must not disturb the ordinary path."""
        from application_sdk.testing._setup_routes import _NoRedirect

        opener = urllib.request.build_opener(self._transport(200), _NoRedirect)

        status, body = self._get(monkeypatch, opener)

        assert status == 200
        assert body == {"ok": True}

    def test_the_shipped_opener_carries_the_handler(self) -> None:
        """The tests above build their own opener; this pins the real one.

        Without it they would prove `_NoRedirect` works while `TenantRoutes`
        quietly used a default opener.
        """
        from application_sdk.testing._setup_routes import _OPENER, _NoRedirect

        assert any(isinstance(h, _NoRedirect) for h in _OPENER.handlers)

    def test_a_redirect_is_not_a_valid_rejection(self) -> None:
        """The negative control must not accept a 3xx as "correctly rejected".

        A tenant redirecting every request would otherwise look like a tenant
        that discriminates unknown names, which is the vacuous state the
        control exists to detect.
        """
        from application_sdk.testing._setup_routes import _REJECTION_STATUSES

        for redirect in (301, 302, 303, 307, 308):
            assert redirect not in _REJECTION_STATUSES


class TestPodNotAnsweringIsWaitedOut:
    """FND-2057: three read timeouts are the start of a wait, not a verdict.

    ``atlan-teradata-app`` run 34957093020, one commit across three clouds: aws
    spent 103.6s on ``Verify workflow-setup routes`` and FAILED on three read
    timeouts, gcp spent 102.8s and failed the same way, and azure spent 61.5s
    and PASSED — then ran the full DAG green. Re-running the two failures passed
    with no code change.

    The azure leg is the tell: at 61.5s it was *also* waiting, it just landed
    inside a ~97s ceiling that two identical legs fell the wrong side of.
    Nothing about the route was broken on any of them.

    The mechanism was that ``TenantRoutes.get`` raised past ``_await_route``, so
    the one poll loop built to wait out reconcile lag never ran for the commonest
    shape of reconcile lag. Three things are pinned here, and the third is what
    keeps this from being a licence to hang: a pod that comes back is waited for,
    a pod that never comes back is reported *as a pod* and bounded, and a tenant
    that cannot be reached at all still fails at the first exhaustion because the
    catalog is read before any pod-served route.
    """

    @staticmethod
    def _routes(unreachable_reads: int) -> Any:
        """Routes whose POD-served reads time out *unreachable_reads* times.

        The catalog and the negative-control name keep answering throughout,
        which is not a convenience: that is what the live tenant did. Local
        Marketplace answers both without consulting the pod, which is why they
        came back promptly on the very legs whose pod reads were timing out.
        """

        class _ColdPod:
            def __init__(self) -> None:
                self.catalog_reads = 0
                self.asked: list[str] = []
                self.timeouts = 0

            def catalog(self) -> list[dict[str, Any]]:
                self.catalog_reads += 1
                return [_card_payload("atlan-mysql", name="mysql", entrypoint="")]

            def configmap(self, name: str) -> tuple[int, dict[str, Any]]:
                self.asked.append(name)
                if name not in {"atlan-mysql", "mysql"}:
                    return 404, {}
                if self.timeouts < unreachable_reads:
                    self.timeouts += 1
                    raise setup_routes.TenantUnreachable(
                        f"GET /api/service/configmaps/{name}?source=app could "
                        "not reach https://tenant.example.invalid after 3 "
                        "attempts over 97s: The read operation timed out. "
                        "Earlier attempts: ['TimeoutError: The read operation "
                        "timed out', 'TimeoutError: The read operation timed "
                        "out']."
                    )
                return 200, _configmap_response(
                    _form_schema("extraction-method", "credential-guid", "connection"),
                    "atlan-mysql",
                )

        return _ColdPod()

    def test_a_pod_that_reconciles_late_is_waited_for(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The failing legs' exact shape, now green.

        Two full transport exhaustions and then an answer — aws and gcp, had
        they been allowed the patience azure got by luck.
        """
        monkeypatch.setattr(setup_routes, "time", _FakeClock())
        _write_flat(tmp_path)
        routes = self._routes(unreachable_reads=2)

        report = verify(tmp_path, routes, wait_seconds=0, pod_wait_seconds=300)

        assert len(report) == 1
        assert "resolves" in report[0]
        assert routes.timeouts == 2

    def test_the_old_behaviour_would_have_failed_this(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The regression guard: with no unreachable budget, the leg still dies.

        Without this the test above could pass for the wrong reason — a fake
        that never really raised — and the fix could be reverted silently.
        ``pod_wait_seconds=0`` reproduces the pre-FND-2057 behaviour exactly:
        one read, and its exhaustion decides.
        """
        monkeypatch.setattr(setup_routes, "time", _FakeClock())
        _write_flat(tmp_path)
        routes = self._routes(unreachable_reads=2)

        with pytest.raises(SetupRouteError) as excinfo:
            verify(tmp_path, routes, wait_seconds=0, pod_wait_seconds=0)

        assert "never answered" in str(excinfo.value)
        assert routes.timeouts == 1

    def test_a_pod_that_never_answers_is_bounded_and_blamed_correctly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A real break must stay a finding, named as the pod's.

        The whole risk of adding a wait is that it converts a failure into
        patience, and the whole risk of the *message* is what happened in
        FND-2057: the old text reasoned about runner egress, so a day went into
        the VPN while all three legs had an identical, healthy tunnel. It must
        say pod, it must say what it waited, and it must not hang past its
        budget.
        """
        clock = _FakeClock()
        monkeypatch.setattr(setup_routes, "time", clock)
        _write_flat(tmp_path)
        routes = self._routes(unreachable_reads=10_000)

        with pytest.raises(SetupRouteError) as excinfo:
            verify(tmp_path, routes, wait_seconds=0, pod_wait_seconds=120)

        message = str(excinfo.value)
        assert "the app pod never answered" in message
        assert "Waited 120s" in message
        # Attributed, and attributed by the evidence that licenses it.
        assert "POD, not the tenant and not the runner" in message
        assert "negative control both answered" in message
        # Bounded: it really stopped, and it really spent the budget it claims.
        assert 120 <= sum(clock.slept) < 240
        # And it does NOT repeat the egress reasoning that misdirected FND-2057.
        assert "egress loss on the runner" not in message

    def test_progress_says_it_is_waiting_on_the_pod(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A silent wait is indistinguishable from a hang — the CLI's own rule."""
        monkeypatch.setattr(setup_routes, "time", _FakeClock())
        _write_flat(tmp_path)
        routes = self._routes(unreachable_reads=10_000)
        notes: list[str] = []

        with pytest.raises(SetupRouteError):
            verify(
                tmp_path,
                routes,
                wait_seconds=0,
                pod_wait_seconds=60,
                on_progress=notes.append,
            )

        assert notes
        assert any("app pod is not answering yet" in note for note in notes)
        assert any("reconciling onto the pod" in note for note in notes)

    def test_an_unreachable_tenant_still_fails_fast(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The wait must not cover the catalog, or a dead tenant hangs.

        This is the half that keeps the fix honest. The catalog is Local
        Marketplace's, not the pod's, and it is read *first* — so a tenant that
        is genuinely unreachable exhausts there, before any budget exists to
        spend, and reports in the same breath it always did.
        """
        clock = _FakeClock()
        monkeypatch.setattr(setup_routes, "time", clock)
        _write_flat(tmp_path)

        class _DeadTenant:
            def catalog(self) -> list[dict[str, Any]]:
                raise setup_routes.TenantUnreachable(
                    "GET /api/service/marketplace/apps could not reach "
                    "https://tenant.example.invalid after 3 attempts over 97s: "
                    "The read operation timed out. Earlier attempts: ['none']."
                )

            def configmap(self, name: str) -> tuple[int, dict[str, Any]]:
                raise AssertionError("the catalog must be read first")

        with pytest.raises(SetupRouteError) as excinfo:
            verify(tmp_path, _DeadTenant(), wait_seconds=120, pod_wait_seconds=300)

        assert "marketplace/apps could not reach" in str(excinfo.value)
        assert sum(clock.slept) == 0

    def test_one_budget_is_shared_across_entrypoints(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A down pod costs the budget once, not once per entry point.

        "Has the deployment reconciled onto the pod?" has one answer for the
        whole app. Charging it per entry point would make the wait a multiple of
        however many an app declares — 15 minutes for a three-entrypoint app
        against a pod that is simply down.
        """
        clock = _FakeClock()
        monkeypatch.setattr(setup_routes, "time", clock)
        _write_bundle(tmp_path)

        class _DownPod:
            def catalog(self) -> list[dict[str, Any]]:
                return _both_cards()

            def configmap(self, name: str) -> tuple[int, dict[str, Any]]:
                if name not in {"clickhouse-crawler", "clickhouse-miner"}:
                    return 404, {}
                raise setup_routes.TenantUnreachable(
                    f"GET /api/service/configmaps/{name}?source=app could not "
                    "reach https://tenant.example.invalid after 3 attempts "
                    "over 97s: The read operation timed out. Earlier attempts: "
                    "['none']."
                )

        with pytest.raises(SetupRouteError) as excinfo:
            verify(tmp_path, _DownPod(), wait_seconds=0, pod_wait_seconds=120)

        # Both entry points are reported, and the second one did not restart the
        # clock: total sleep stays inside one budget.
        assert str(excinfo.value).count("never answered its setup route") == 2
        assert 120 <= sum(clock.slept) < 240


class TestUnreachableIsItsOwnError:
    """``TenantUnreachable`` must stay a ``SetupRouteError`` subclass.

    The CLI shell in the ``sdr-e2e`` action is pinned ``@main`` while the SDK it
    imports is each connector's own version, and it catches ``SetupRouteError``
    by name. A sibling class would escape that handler as an unhandled traceback
    on every app on the day this merged — the same fleet-wide skew failure the
    shell's import probe exists to avoid.
    """

    def test_it_is_caught_as_a_setup_route_error(self) -> None:
        assert issubclass(setup_routes.TenantUnreachable, SetupRouteError)

    def test_transport_exhaustion_raises_the_subclass(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Driven through the real ``get``, not asserted on the class alone."""
        monkeypatch.setattr(setup_routes, "time", _FakeClock())

        class _Opener:
            def open(self, request: object, timeout: object = None) -> object:
                raise TimeoutError("The read operation timed out")

        monkeypatch.setattr(setup_routes, "_OPENER", _Opener())
        routes = TenantRoutes(base_url="https://tenant.example.invalid", bearer="t")

        with pytest.raises(setup_routes.TenantUnreachable) as excinfo:
            routes.get("/api/service/marketplace/apps")

        message = str(excinfo.value)
        assert "after 3 attempts" in message
        # The claim that three in a row rules out a transient fault was wrong,
        # and it is what sent FND-2057 at the VPN. It must not come back.
        assert "in a row is not" not in message
