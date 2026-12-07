"""RDS IAM token refresh on new BaseSQLClient connections.

Covers minting a fresh IAM token when a pooled connection is opened after the
cached one has aged, sharing one refresh across concurrent connects, and
leaving non-IAM auth untouched.
"""

from typing import Any
from unittest.mock import patch

import pytest

from application_sdk.clients.models import DatabaseConfig
from application_sdk.clients.sql import (
    BaseSQLClient,
)
from application_sdk.clients.sql_errors import (
    SqlAwsCredentialsError,
)
from tests.unit._doubles import FakeClock, StopConnect, record_connect_params

# --- RDS IAM token refresh on new connections ---------------------------------


def _connect_params(engine: Any) -> dict[str, Any]:
    seen = record_connect_params(engine)
    with pytest.raises(StopConnect):
        engine.raw_connection()
    from sqlalchemy import event

    for fn in list(engine.dialect.dispatch.do_connect):
        if getattr(fn, "__name__", "") == "_record":
            event.remove(engine, "do_connect", fn)
    return seen[0]


def _url(token: str) -> str:
    return f"postgresql+psycopg2://iam_user:{token}@127.0.0.1:1/db"


class _Tokens:
    """A connection-string builder that issues a new token on every call."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        return _url(f"token-{self.calls}")


class TestFreshIamToken:
    @pytest.fixture(autouse=True)
    def _psycopg2(self) -> None:
        pytest.importorskip("psycopg2")

    def _engine(self, connect_args: dict[str, Any] | None = None) -> Any:
        from sqlalchemy import create_engine

        return create_engine(_url("token-0"), connect_args=connect_args or {})

    def _listen(self, engine: Any, tokens: _Tokens, clock: FakeClock) -> None:
        from sqlalchemy import event

        from application_sdk.clients.sql import _FreshIamToken

        event.listen(
            engine,
            "do_connect",
            _FreshIamToken(tokens, _url("token-0"), clock.now, clock=clock),
        )

    def test_keeps_the_engine_token_while_it_is_fresh(self) -> None:
        engine, tokens, clock = self._engine(), _Tokens(), FakeClock()
        self._listen(engine, tokens, clock)
        clock.now += 9 * 60

        assert _connect_params(engine)["password"] == "token-0"
        assert tokens.calls == 0

    def test_a_connect_after_the_token_ages_gets_a_new_one(self) -> None:
        engine, tokens, clock = self._engine(), _Tokens(), FakeClock()
        self._listen(engine, tokens, clock)
        clock.now += 10 * 60

        params = _connect_params(engine)

        assert params["password"] == "token-1"
        # Everything else is as the engine URL set it.
        assert params["user"] == "iam_user"
        assert params["host"] == "127.0.0.1"
        assert params["dbname"] == "db"

    def test_the_new_token_is_reused_until_it_ages_too(self) -> None:
        engine, tokens, clock = self._engine(), _Tokens(), FakeClock()
        self._listen(engine, tokens, clock)
        clock.now += 11 * 60
        assert _connect_params(engine)["password"] == "token-1"

        clock.now += 9 * 60
        assert _connect_params(engine)["password"] == "token-1"
        assert tokens.calls == 1

        clock.now += 60
        assert _connect_params(engine)["password"] == "token-2"

    def test_a_connect_args_password_is_left_alone(self) -> None:
        engine, tokens, clock = (
            self._engine({"password": "from-connect-args"}),
            _Tokens(),
            FakeClock(),
        )
        self._listen(engine, tokens, clock)
        clock.now += 11 * 60

        assert _connect_params(engine)["password"] == "from-connect-args"

    def test_a_failed_build_fails_the_connect(self) -> None:
        engine, clock = self._engine(), FakeClock()

        def _fail() -> str:
            raise SqlAwsCredentialsError(message="no role")

        from sqlalchemy import event

        from application_sdk.clients.sql import _FreshIamToken

        event.listen(
            engine,
            "do_connect",
            _FreshIamToken(_fail, _url("token-0"), clock.now, clock=clock),
        )
        clock.now += 11 * 60
        with pytest.raises(SqlAwsCredentialsError):
            engine.raw_connection()


def test_concurrent_connects_share_one_refresh() -> None:
    """Connects that find a refresh in flight wait for it instead of calling STS again."""
    pytest.importorskip("psycopg2")
    import threading

    from sqlalchemy import create_engine, event

    from application_sdk.clients.sql import _FreshIamToken

    clock = FakeClock()
    started, release = threading.Event(), threading.Event()
    calls: list[int] = []

    def _build() -> str:
        calls.append(1)
        started.set()
        assert release.wait(10)
        return _url("token-1")

    engine = create_engine(_url("token-0"))
    event.listen(
        engine,
        "do_connect",
        _FreshIamToken(_build, _url("token-0"), clock.now, clock=clock),
    )
    seen = record_connect_params(engine)
    clock.now += 11 * 60

    def _connect() -> None:
        with pytest.raises(StopConnect):
            engine.raw_connection()

    first = threading.Thread(target=_connect)
    first.start()
    assert started.wait(10)
    second = threading.Thread(target=_connect)
    second.start()
    release.set()
    first.join(10)
    second.join(10)

    assert len(calls) == 1
    assert [p["password"] for p in seen] == ["token-1", "token-1"]


def test_a_connect_waiting_on_a_failed_refresh_tries_itself() -> None:
    pytest.importorskip("psycopg2")
    from sqlalchemy import create_engine, event

    from application_sdk.clients.sql import _FreshIamToken

    clock = FakeClock()
    outcomes = iter([SqlAwsCredentialsError(message="sts down"), _url("token-1")])

    def _build() -> str:
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    engine = create_engine(_url("token-0"))
    event.listen(
        engine,
        "do_connect",
        _FreshIamToken(_build, _url("token-0"), clock.now, clock=clock),
    )
    clock.now += 11 * 60
    with pytest.raises(SqlAwsCredentialsError):
        engine.raw_connection()
    assert _connect_params(engine)["password"] == "token-1"


class _IamClient(BaseSQLClient):
    DB_CONFIG = DatabaseConfig(template="unused://{host}", required=["host"])

    def __init__(self) -> None:
        super().__init__()
        self.tokens = _Tokens()

    def get_sqlalchemy_connection_string(self) -> str:
        return self.tokens()


def _refresh_listener(engine: Any) -> Any:
    from application_sdk.clients.sql import _FreshIamToken

    found = [
        fn
        for fn in engine.dialect.dispatch.do_connect
        if isinstance(fn, _FreshIamToken)
    ]
    return found[0] if found else None


async def _load_without_ping(
    client: BaseSQLClient, credentials: dict[str, Any]
) -> None:
    """``load()`` with a real engine, building the URL but skipping the ping's socket."""

    async def _run(fn: Any, *args: Any) -> Any:
        return fn(*args) if fn == client.get_sqlalchemy_connection_string else None

    with patch("application_sdk.clients.sql.run_in_thread", side_effect=_run):
        await client.load(credentials)


@pytest.mark.parametrize("auth_type", ["iam_user", "iam_role"])
async def test_load_refreshes_an_aged_iam_token_on_new_connections(
    auth_type: str,
) -> None:
    pytest.importorskip("psycopg2")
    client = _IamClient()
    await _load_without_ping(client, {"host": "h", "authType": auth_type})
    engine = client.engine
    assert engine is not None
    listener = _refresh_listener(engine)
    assert listener is not None

    assert _connect_params(engine)["password"] == "token-1"
    # Age the token load() baked into the engine URL past the refresh point.
    listener._issued_at -= 11 * 60
    assert _connect_params(engine)["password"] == "token-2"
    await client.close()


@pytest.mark.parametrize(
    "credentials", [{"host": "h"}, {"host": "h", "authType": "basic"}]
)
async def test_load_leaves_non_iam_auth_alone(credentials: dict[str, Any]) -> None:
    pytest.importorskip("psycopg2")
    client = _IamClient()
    await _load_without_ping(client, credentials)
    assert client.engine is not None
    assert _refresh_listener(client.engine) is None
    await client.close()
