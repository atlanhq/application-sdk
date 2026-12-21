"""
SQL client implementation for database connections.

This module provides SQL client classes for both synchronous and asynchronous
database operations, supporting batch processing and server-side cursors.
"""

import asyncio
import concurrent.futures
import contextlib
import contextvars
import datetime
import functools
import hashlib
import ipaddress
import math
import re
import string
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, TypeVar, Union, cast
from urllib.parse import quote, quote_plus

from application_sdk import _deprecation
from application_sdk._logging import get_logger
from application_sdk._runtime.offload import (
    CancelHandle,
    run_in_thread,
    submit_in_thread,
)
from application_sdk.clients._interface import ClientInterface
from application_sdk.clients._sql_failure_classifier import (
    SqlFailureKind,
    classify_sql_exception,
)
from application_sdk.clients.models import DatabaseConfig
from application_sdk.clients.sql_errors import (
    EngineNotInitializedError as _EngineNotInitializedError,
)
from application_sdk.clients.sql_errors import (
    InvalidSqlEngineTypeError,
    MissingSqlParamError,
    SqlAwsCredentialsError,
    SqlClientAuthFailedError,
    SqlClientConfigError,
    SqlClientConnectTimeoutError,
    SqlClientConnectUnclassifiedError,
    SqlClientDependencyMissingError,
    SqlClientSourceUnavailableError,
    SqlCredentialsParseError,
)
from application_sdk.clients.sql_errors import (
    SqlBindParameterError as _SqlBindParameterError,
)
from application_sdk.clients.sql_errors import (
    SqlDuplicateColumnError as _SqlDuplicateColumnError,
)
from application_sdk.clients.sql_errors import (
    SqlPandasResultError as _SqlPandasResultError,
)
from application_sdk.clients.sql_errors import (
    UnsupportedSqlCursorError as _UnsupportedSqlCursorError,
)
from application_sdk.clients.sql_typecasters import install_tolerant_text_decoder_hook
from application_sdk.common.aws_utils import (
    _RDS_AUTH_TOKEN_REFRESH_SECONDS,
    _sts_deadline,
    generate_aws_rds_token_with_iam_role,
    generate_aws_rds_token_with_iam_user,
)
from application_sdk.constants import (
    AWS_SESSION_NAME,
    SQL_CLIENT_CONNECT_TIMEOUT_SECONDS,
    USE_SERVER_SIDE_CURSOR,
)
from application_sdk.credentials.utils import parse_credentials_extra
from application_sdk.errors import AppError, sanitize_cause_repr

__all__ = [
    "AsyncBaseSQLClient",
    "BaseSQLClient",
    "EngineNotInitializedError",
    "SqlBindParameterError",
    "SqlBindValue",
    "SqlPandasResultError",
    "UnsupportedSqlCursorError",
]


logger = get_logger(__name__)

T = TypeVar("T")


SqlBindValue = (
    str
    | int
    | float
    | bool
    | Decimal
    | datetime.datetime
    | datetime.date
    | datetime.time
    | bytes
    | None
)
"""A value ``run_query`` can bind to a ``:name`` placeholder: a scalar every DB-API driver accepts."""

# SQL read just far enough to find placeholders: quoted text and comments are skipped whole, so a
# ``:name`` inside them stays literal; outside them, a ``:name`` placeholder by SQLAlchemy
# ``text()``'s own rule (not preceded by a colon, word character or backslash), or any other colon.
# Escaping and validating ``params`` both read the query through this pattern, so they cannot
# disagree on what is a bind. Quoting is standard SQL ('' doubles a quote; a backslash is literal)
# plus MySQL backtick identifiers and Postgres dollar quotes.
_SQL_COLON_SCAN = re.compile(
    r"""
      (?P<quoted>
          '[^']*(?:''[^']*)*'
        | "[^"]*(?:""[^"]*)*"
        | `[^`]*`
        | (?<!\w)\$(?P<tag>(?:[A-Za-z_]\w*)?)\$.*?\$(?P=tag)\$
        | --[^\n]*
        | /\*.*?\*/
      )
    | (?<![:\w\\]):(?P<name>\w+)
    | :
    """,
    re.DOTALL | re.VERBOSE,
)


def _escape_colons_for_text(
    query: str, bind_names: frozenset[str] = frozenset()
) -> str:
    """Backslash-escape literal colons so SQLAlchemy ``text()`` does not treat them as bind params.

    ``text()`` reads any ``:name`` as a required bind parameter and raises at compile time on
    colon-bearing SQL -- a regex ``(?:...)``, a ``::text`` cast, a ``'12:30:00'`` literal.
    SQLAlchemy strips the backslash before the driver, so the DB receives the literal colon.

    Every colon is escaped except a ``:name`` placeholder whose name is in ``bind_names``,
    the parameters the caller is binding. A colon inside quoted text or a comment is always
    escaped, so ``':name'`` stays a literal. Both colons of ``::`` are escaped, so ``x::name``
    is never taken for the bind ``:name`` while ``:name::type`` binds ``name`` and keeps the cast.
    """

    def escape(match: re.Match[str]) -> str:
        token = match.group(0)
        if match.group("name") in bind_names:
            return token
        return token.replace(":", "\\:")

    return _SQL_COLON_SCAN.sub(escape, query)


def _bound_params(
    query: str, params: Mapping[str, SqlBindValue] | None
) -> dict[str, SqlBindValue] | None:
    """``params`` checked against ``query``, or None when nothing is bound.

    Raises :class:`SqlBindParameterError` for a name that ``query`` never references as a
    ``:name`` placeholder outside quoted text and comments: executing anyway would run the query without that value, so a
    filter would silently not apply.
    """
    if not params:
        return None
    referenced = {
        m.group("name") for m in _SQL_COLON_SCAN.finditer(query) if m.group("name")
    }
    for name in params:
        if name not in referenced:
            raise _SqlBindParameterError(
                message=f"Bind parameter {name!r} is not referenced as a :name placeholder in the query"
            )
    return dict(params)


def _unique_column_names(names: Iterable[str]) -> list[str]:
    """``names`` as a list, or :class:`SqlDuplicateColumnError` if one repeats.

    ``run_query`` keys each row dict by these names, so a repeated name would
    keep only the last of its values and drop the rest without an error.
    """
    column_names = list(names)
    if len(set(column_names)) != len(column_names):
        duplicates = tuple(
            sorted({name for name in column_names if column_names.count(name) > 1})
        )
        raise _SqlDuplicateColumnError(
            message=(
                "SQL query result has duplicate column names "
                f"{', '.join(repr(name) for name in duplicates)}; alias them so "
                "each row keeps every column"
            ),
            duplicate_columns=duplicates,
        )
    return column_names


def _row_keys(names: Iterable[object]) -> list[str]:
    """The dict keys ``run_query`` gives each row: column names, lower-cased.

    Both clients key rows through this, so swapping ``sql_client_class``
    between :class:`BaseSQLClient` and :class:`AsyncBaseSQLClient` cannot
    change what ``row.get("database_name")`` finds. Lower-case is the contract
    the SQL templates read by: a source that reports ``DATABASE_NAME`` would
    otherwise make every such lookup return ``None`` and drop the row's value
    without an error.

    Raises:
        SqlDuplicateColumnError: If two names are equal once lower-cased.
    """
    return _unique_column_names(str(name).lower() for name in names)


@contextlib.contextmanager
def _query_errors() -> Iterator[None]:
    """The error policy both ``run_query`` implementations share.

    A typed :class:`AppError` keeps its own type and retryability. A
    cancellation is not a failure and passes through untouched. Any other
    exception comes from the driver (connect, execute or fetch) and is
    wrapped as :class:`SqlPandasResultError` with ``retryable=True``: the SDK
    has not classified it, so it must not override the activity's declared
    retry policy. A transient source-side condition (concurrent DDL, lock
    contention, a dropped connection) is indistinguishable from a permanent
    one here. See the SqlPandasResultError docstring.
    """
    try:
        yield
    except (AppError, concurrent.futures.CancelledError):
        raise
    # conformance: ignore[E004] exception re-raised immediately as typed SqlPandasResultError; cause chain preserved via `from e`
    except Exception as e:
        raise _SqlPandasResultError(
            message="Error executing SQL query", cause=e, retryable=True
        ) from e


if TYPE_CHECKING:
    import pandas as pd
    from sqlalchemy.engine import URL, Connection
    from sqlalchemy.engine.interfaces import DBAPICursor, Dialect, ExecutionContext
    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
    from sqlalchemy.orm import Session


@dataclass(frozen=True)
class _CancellableRead:
    """One cancellable read, as seen from the worker thread running it."""

    handle: CancelHandle
    cancel_cursor: "Callable[[DBAPICursor], None]"


#: The read the current worker thread is running, if it is cancellable. Set
#: only inside the thread (run_in_thread runs each call in its own copy of the
#: context), so it never leaks into the task or across calls.
_ACTIVE_READ: contextvars.ContextVar[_CancellableRead | None] = contextvars.ContextVar(
    "_ACTIVE_READ", default=None
)


@contextlib.contextmanager
def _reading(read: _CancellableRead) -> Iterator[None]:
    token = _ACTIVE_READ.set(read)
    try:
        yield
    finally:
        _ACTIVE_READ.reset(token)


def _register_cursor_for_cancel(
    conn: "Connection",
    cursor: "DBAPICursor",
    statement: str,
    parameters: object,
    context: "ExecutionContext | None",
    executemany: bool,
) -> None:
    """``before_cursor_execute`` listener: hand the cursor to the read's handle.

    Runs on the worker thread, at the first moment the DBAPI cursor exists.
    A statement on any other thread — or outside a cancellable read — is left
    alone.
    """
    read = _ACTIVE_READ.get()
    if read is None:
        return
    read.handle.set(functools.partial(read.cancel_cursor, cursor))
    if read.handle.requested:
        # The caller is already gone; the action fired on set. Don't start a
        # statement nobody is waiting for.
        raise concurrent.futures.CancelledError


def _install_cursor_cancel_listener(engine: object) -> None:
    """Attach the cursor listener to ``engine`` once; skip anything not an Engine.

    Done lazily on each read rather than in ``load()``, so a subclass that
    builds its own engine is covered too. An async engine's reads don't run
    on a worker thread, and a test double has no event surface.
    """
    from sqlalchemy import event  # noqa: PLC0415 — optional dep: sqlalchemy
    from sqlalchemy.engine import Engine  # noqa: PLC0415 — optional dep: sqlalchemy

    if not isinstance(engine, Engine):
        return
    if not event.contains(engine, "before_cursor_execute", _register_cursor_for_cancel):
        event.listen(engine, "before_cursor_execute", _register_cursor_for_cancel)


def _invalidate_if_cancelled(connection: "Connection", handle: CancelHandle) -> None:
    """Drop a connection whose statement was cancelled instead of pooling it.

    A cancelled connection may be mid-protocol, or carry server state the next
    borrower does not expect; and a pool that pings or re-runs session setup on
    checkout would pay a round trip to find out.
    """
    if handle.requested:
        connection.invalidate()


class _ChunksHoldingConnection(Iterator["pd.DataFrame"]):
    """*frames*, keeping *connection* checked out until they are done.

    A chunked ``read_sql_query`` reads each chunk lazily from the cursor, so the
    connection must stay open until the last one. Closing it as soon as the
    iterator was built (what a ``with`` around the call did) handed it back to
    the pool while its cursor was still being read: a server-side cursor could
    then share a connection with its next borrower, and a buffered one had
    already loaded the whole result, so ``chunksize`` saved nothing.

    Released on exhaustion, on a failed read, or on :meth:`close` — including a
    close before the first chunk, which a generator's ``finally`` would skip.
    Dropped instead of pooled when the read that closes it was cancelled.
    """

    def __init__(
        self, connection: "Connection", frames: Iterator["pd.DataFrame"]
    ) -> None:
        self._connection = connection
        self._frames = frames
        self._closed = False

    def __next__(self) -> "pd.DataFrame":
        if self._closed:
            raise StopIteration
        try:
            return next(self._frames)
        except BaseException:
            # StopIteration included: the last chunk is read, release now.
            self.close()
            raise

    def close(self) -> None:
        """Stop reading and release the connection; idempotent."""
        if self._closed:
            return
        self._closed = True
        try:
            close_frames = getattr(self._frames, "close", None)
            if close_frames is not None:
                close_frames()
        finally:
            read = _ACTIVE_READ.get()
            if read is not None:
                _invalidate_if_cancelled(self._connection, read.handle)
            self._connection.close()


#: What :meth:`_BatchedResults._next_frame` returns once the frames run out.
#: ``StopIteration`` cannot cross a future, so the end travels as a value.
_NO_MORE_FRAMES = object()


class _BatchedResults(Iterator["pd.DataFrame"], AsyncIterator["pd.DataFrame"]):
    """``get_batched_results``' return: the same frames, iterable either way.

    ``for frame in results`` behaves exactly as the plain iterator did, which
    is what every existing caller relies on. ``async for frame in results``
    fetches each chunk with ``run_in_thread`` instead, so the cursor read and
    the DataFrame build stay off the event loop. A cancel stops any further
    chunk being read and closes (and drops) the connection once the fetch in
    flight returns; that fetch itself is not interrupted, since the cursor's
    cancel is registered only at execute. The SDK's writers take the async
    path whenever it is offered.
    """

    def __init__(self, frames: Iterator["pd.DataFrame"], read: _CancellableRead):
        self._frames = frames
        self._read = read
        # Held by every fetch and by close: a close handed to the pool after a
        # cancel waits for the abandoned fetch instead of closing a generator
        # that is still running.
        self._in_use = threading.Lock()
        # Set when a failed or cancelled fetch has already handed close to a
        # thread; aclose then returns at once instead of waiting on that fetch.
        self._close_scheduled = False

    def __iter__(self) -> "_BatchedResults":
        return self

    def __next__(self) -> "pd.DataFrame":
        with self._in_use:
            return next(self._frames)

    def __aiter__(self) -> "_BatchedResults":
        return self

    def _next_frame(self) -> object:
        with self._in_use, _reading(self._read):
            return next(self._frames, _NO_MORE_FRAMES)

    def close(self) -> None:
        """Stop iterating and release the connection; idempotent."""
        close = getattr(self._frames, "close", None)
        if close is None:
            return
        with self._in_use, _reading(self._read):
            close()

    async def __anext__(self) -> "pd.DataFrame":
        try:
            frame = await run_in_thread(self._read.handle.bind(self._next_frame))
        except BaseException:
            # Cancelled or failed: release the connection once the fetch the
            # thread may still be running returns.
            self._close_scheduled = True
            submit_in_thread(self.close)
            raise
        if frame is _NO_MORE_FRAMES:
            raise StopAsyncIteration
        return cast("pd.DataFrame", frame)

    async def aclose(self) -> None:
        """Async counterpart of :meth:`close`, run off the event loop.

        Returns at once when a failed or cancelled fetch already scheduled the
        close: waiting would hold the caller (often unwinding a cancel) until
        the abandoned fetch returns.
        """
        if self._close_scheduled:
            return
        await run_in_thread(self.close)


#: The connect-timeout keyword of each driver that has no connect timeout by
#: default, so a black-holed host holds the connect (and its worker thread)
#: until the OS gives up. Drivers that already bound their connect (pymysql,
#: asyncpg, snowflake, pymssql, oracledb) are left alone so their bound is never
#: loosened, and so are drivers whose ``timeout`` bounds every socket read
#: (pg8000, redshift_connector): that would cut long queries short too.
_DRIVER_CONNECT_TIMEOUT_ARG: dict[str, str] = {
    "psycopg2": "connect_timeout",
    "psycopg": "connect_timeout",
    "mysqldb": "connect_timeout",
}

#: SQLAlchemy's default driver for a URL that names only the dialect.
_DIALECT_DEFAULT_DRIVER: dict[str, str] = {
    "postgresql": "psycopg2",
    "mysql": "mysqldb",
    "mariadb": "mysqldb",
}


def _connect_timeout_arg(connection_string: object) -> tuple[str, "URL"] | None:
    """The URL's driver connect-timeout keyword and the parsed URL, if it has one.

    None for a URL that does not parse or names a driver not in
    ``_DRIVER_CONNECT_TIMEOUT_ARG``.
    """
    from sqlalchemy.engine import make_url  # noqa: PLC0415 — optional dep: sqlalchemy
    from sqlalchemy.exc import ArgumentError  # noqa: PLC0415 — optional dep: sqlalchemy

    try:
        url = make_url(cast(Any, connection_string))
    except (ArgumentError, ValueError):
        return None
    # Read from the URL rather than ``get_driver_name()``, which imports the
    # dialect (and fails for one that is not installed).
    dialect, _, driver = url.drivername.lower().partition("+")
    driver = driver or _DIALECT_DEFAULT_DRIVER.get(dialect, "")
    arg = _DRIVER_CONNECT_TIMEOUT_ARG.get(driver)
    return None if arg is None else (arg, url)


def _with_connect_timeout(
    connection_string: object, connect_args: dict[str, Any], seconds: float
) -> dict[str, Any]:
    """``connect_args`` plus the driver's connect timeout, when it has none.

    Never overrides a value already set in ``connect_args`` or in the URL's
    query string. A URL that does not parse, or names a driver not in
    ``_DRIVER_CONNECT_TIMEOUT_ARG``, gets ``connect_args`` unchanged.
    """
    found = _connect_timeout_arg(connection_string)
    if found is None:
        return connect_args
    arg, url = found
    if arg in connect_args or arg in url.query:
        return connect_args
    return {**connect_args, arg: max(1, math.ceil(seconds))}


def _cap_next_connect_timeout(
    engine: object, connection_string: object, seconds: float
) -> None:
    """Cap the driver connect timeout of ``engine``'s next connect at ``seconds``.

    ``load()``'s ping starts after the connection string is built, which may
    have spent much of the budget on STS. With the full timeout from
    ``connect_args`` a black-holed connect would outlive ``load()`` and hold
    its worker thread past the deadline; capped at what is left, the thread is
    freed when ``load()`` gives up. Only the next connect (the ping) is capped:
    later connects keep the full value. A value of any size — ours, from
    ``connect_args`` or from the URL — is capped. Anything not an Engine (a
    test double), or a driver not in ``_DRIVER_CONNECT_TIMEOUT_ARG``, is left
    alone.
    """
    from sqlalchemy import event  # noqa: PLC0415 — optional dep: sqlalchemy
    from sqlalchemy.engine import Engine  # noqa: PLC0415 — optional dep: sqlalchemy

    found = _connect_timeout_arg(connection_string)
    if not isinstance(engine, Engine) or found is None:
        return
    arg, _ = found
    cap = max(1, math.ceil(seconds))

    def _cap(
        dialect: object, conn_rec: object, cargs: object, cparams: dict[str, Any]
    ) -> None:
        try:
            current = int(float(cparams.get(arg, cap)))
        except (TypeError, ValueError):
            return  # not a number: the driver will reject it on its own
        cparams[arg] = min(current, cap)

    event.listen(engine, "do_connect", _cap, once=True)


#: ``authType`` values whose password is a short-lived RDS IAM auth token.
_IAM_TOKEN_AUTH_TYPES = frozenset({"iam_user", "iam_role"})


class _FreshIamToken:
    """``do_connect`` listener: give every new connection an unexpired RDS IAM token.

    The engine's URL holds the token generated in ``load()``, and RDS accepts it
    for new connections for only 15 minutes. Any connect after that — a second
    pooled connection, a reconnect after pre-ping or after a cancelled read
    invalidated the connection — would fail auth. Once the token is
    ``_RDS_AUTH_TOKEN_REFRESH_SECONDS`` old, the connection string is built
    again through ``build`` (the client's ``get_sqlalchemy_connection_string``,
    so a connector's override is honoured), and every driver argument it
    changes is swapped into the connect. Only arguments still as the engine's
    URL set them are swapped: a ``connect_args`` value or another listener's
    change is kept.

    Arguments are compared through the dialect's own ``create_connect_args``,
    so the token reaches the driver under whatever keyword it takes
    (``password``, ``passwd``) without naming one here.

    ``build`` blocks (for IAM-role auth it runs an STS ``AssumeRole``). A sync
    engine connects on a worker thread, so it is called there. An async
    engine's connect runs on the event loop, inside SQLAlchemy's greenlet;
    with ``on_loop`` the build is offloaded through ``run_in_thread`` and
    awaited from that greenlet, so the loop stays free while STS answers.

    One refresh runs at a time: a connect that finds one in flight waits for
    it instead of calling STS again. The lock guards only the listener's
    state and is never held while waiting, so a connect on the loop cannot
    block it. A failed build propagates out of the connect that ran it,
    already typed; a connect that was waiting on it then tries itself.
    """

    def __init__(
        self,
        build: Callable[[], str],
        connection_string: str,
        issued_at: float,
        *,
        on_loop: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        from sqlalchemy.engine import make_url  # noqa: PLC0415 — optional dep: sqlalchemy

        self._build = build
        self._on_loop = on_loop
        self._clock = clock
        self._lock = threading.Lock()
        self._engine_url = make_url(connection_string)
        self._issued_at = issued_at
        #: The refresh in flight, if any; connects that find it wait on it.
        self._refreshing: concurrent.futures.Future[None] | None = None
        #: Positional and keyword driver arguments to swap in, by the URL that
        #: last refreshed them; empty while the engine's own token is fresh.
        self._cargs: dict[int, Any] = {}
        self._cparams: dict[str, Any] = {}
        #: The engine URL's own driver arguments, which a swap must still find.
        self._baseline: tuple[list[Any], dict[str, Any]] = ([], {})

    def _built_connection_string(self) -> str:
        if not self._on_loop:
            return self._build()
        from sqlalchemy.util import (  # noqa: PLC0415 — optional dep: sqlalchemy
            await_only,
        )

        return await_only(run_in_thread(self._build))

    def _wait(self, refreshing: "concurrent.futures.Future[None]") -> None:
        if not self._on_loop:
            refreshing.result()
            return
        from sqlalchemy.util import (  # noqa: PLC0415 — optional dep: sqlalchemy
            await_only,
        )

        # Shielded: wrap_future passes a cancel through to the wrapped future,
        # so a cancelled waiter would cancel the refresh every other connect
        # shares, and the owner's set_result would then raise.
        await_only(asyncio.shield(asyncio.wrap_future(refreshing)))

    def _stale(self) -> bool:
        with self._lock:
            return self._clock() - self._issued_at >= _RDS_AUTH_TOKEN_REFRESH_SECONDS

    def _refresh(self, dialect: "Dialect") -> None:
        """Rebuild the token, or wait for the refresh another connect started.

        A failed build raises here, out of the connect that ran it.
        """
        from sqlalchemy.engine import make_url  # noqa: PLC0415 — optional dep: sqlalchemy

        with self._lock:
            refreshing = self._refreshing
            if refreshing is None:
                refreshing = self._refreshing = concurrent.futures.Future()
                owner = True
            else:
                owner = False
        if not owner:
            self._wait(refreshing)
            return
        try:
            # Taken before the build, so the token's age is never understated.
            issued_at = self._clock()
            fresh = make_url(self._built_connection_string())
            old_args, old_params = dialect.create_connect_args(self._engine_url)
            new_args, new_params = dialect.create_connect_args(fresh)
            with self._lock:
                self._cargs = {
                    i: new
                    for i, (old, new) in enumerate(zip(old_args, new_args, strict=True))
                    if old != new
                }
                self._cparams = {
                    key: value
                    for key, value in new_params.items()
                    if old_params.get(key, _MISSING) != value
                }
                self._baseline = (list(old_args), dict(old_params))
                self._issued_at = issued_at
            logger.debug("Refreshed the RDS IAM auth token for new connections")
        finally:
            # Released whether or not the build succeeded: a waiter re-checks
            # the token's age, and refreshes itself if this one failed or was
            # cancelled, rather than inheriting another connect's error.
            with self._lock:
                self._refreshing = None
            refreshing.set_result(None)

    def __call__(
        self,
        dialect: "Dialect",
        conn_rec: object,
        cargs: list[Any],
        cparams: dict[str, Any],
    ) -> None:
        while self._stale():
            self._refresh(dialect)
        with self._lock:
            swap_args, swap_params = self._cargs, self._cparams
            old_args, old_params = self._baseline
        for i, value in swap_args.items():
            if i < len(cargs) and cargs[i] == old_args[i]:
                cargs[i] = value
        for key, value in swap_params.items():
            if cparams.get(key, _MISSING) == old_params.get(key, _MISSING):
                cparams[key] = value


#: Stands in for an absent driver argument, which no real value equals.
_MISSING = object()


def _install_iam_token_refresh(
    engine: object,
    client: "BaseSQLClient",
    connection_string: str,
    issued_at: float,
    *,
    on_loop: bool = False,
) -> None:
    """Refresh ``engine``'s RDS IAM token on new connections, for IAM auth only.

    ``engine`` is a sync Engine (an async engine's ``sync_engine``, with
    ``on_loop``: its connects run on the event loop); anything else, such as
    a test double, is left alone, as is every other ``authType``.
    """
    from sqlalchemy import event  # noqa: PLC0415 — optional dep: sqlalchemy
    from sqlalchemy.engine import Engine  # noqa: PLC0415 — optional dep: sqlalchemy

    if not isinstance(engine, Engine):
        return
    if client.credentials.get("authType") not in _IAM_TOKEN_AUTH_TYPES:
        return
    event.listen(
        engine,
        "do_connect",
        _FreshIamToken(
            client.get_sqlalchemy_connection_string,
            connection_string,
            issued_at,
            on_loop=on_loop,
        ),
    )


def _budget_left(budget: asyncio.Timeout) -> float:
    """Seconds until ``budget`` expires, measured on the running loop's clock."""
    return cast(float, budget.when()) - asyncio.get_running_loop().time()


def _load_budget_expired() -> SqlClientConnectTimeoutError:
    """The error for a ``load()`` that outran ``SQL_CLIENT_CONNECT_TIMEOUT_SECONDS``.

    Raised in place of the bare ``TimeoutError`` the expired budget leaves
    behind, which says nothing about what ran out of time.
    """
    return SqlClientConnectTimeoutError(
        message=(
            "SQL client did not connect to the source within "
            f"{SQL_CLIENT_CONNECT_TIMEOUT_SECONDS:g}s"
        )
    )


_SQL_EXTRA = "atlan-application-sdk[sql]"


def _missing_dependency(exc: Exception) -> SqlClientDependencyMissingError | None:
    """The typed error for a ``load()`` that failed on a missing package, if it did.

    Three packaging mistakes fail before anything is sent to the source: no
    ``[sql]`` extra (``sqlalchemy`` does not import), no driver for the URL's
    dialect (``create_engine`` cannot import ``psycopg``), or a dialect name
    SQLAlchemy has no plugin for (``NoSuchModuleError``). Each used to reach the
    author as an unclassified connect failure, pointing them at host, firewall
    and credentials.

    The message carries the module name and SQLAlchemy's plugin text, neither
    of which holds the connection string.
    """
    if isinstance(exc, ImportError):
        module = exc.name
        if module is not None and module.partition(".")[0] == "sqlalchemy":
            # ``from sqlalchemy.ext.asyncio import ...`` names the submodule.
            module = "sqlalchemy"
            message = (
                "Python module 'sqlalchemy' is not installed: install the "
                f"{_SQL_EXTRA} extra, which provides it"
            )
        elif module is not None:
            message = (
                f"Python module '{module}' needed to connect is not installed: "
                "add the package that provides it (usually the database driver "
                "the connection string names) to the app's dependencies, "
                f"alongside the {_SQL_EXTRA} extra"
            )
        else:
            message = (
                f"An import needed to connect failed ({exc.msg}): check the "
                f"app's dependencies and the {_SQL_EXTRA} extra"
            )
        return SqlClientDependencyMissingError(
            message=message, missing_module=module, cause=exc
        )
    try:
        from sqlalchemy.exc import (  # noqa: PLC0415 — optional dep: sqlalchemy
            NoSuchModuleError,
        )
    except ImportError:
        # No SQLAlchemy, yet the failure was not its ImportError: whatever it
        # is, it is not a dialect lookup, so the caller classifies it.
        return None
    if isinstance(exc, NoSuchModuleError):
        # args[0] is SQLAlchemy's own text ("Can't load plugin:
        # sqlalchemy.dialects:<name>"), without the error-page suffix str() adds.
        detail = exc.args[0] if exc.args else type(exc).__name__
        return SqlClientDependencyMissingError(
            message=(
                f"SQLAlchemy has no dialect for the connection string ({detail}): "
                "check the dialect name in DB_CONFIG.template, and install the "
                "package that provides the dialect if it is not built in"
            ),
            cause=exc,
        )
    return None


def _load_failure(exc: Exception) -> AppError:
    """Type a failed ``load()`` by its root cause instead of calling it auth.

    A missing package or unknown dialect is a packaging mistake, typed as
    such. Anything else is classified by the same reader
    ``SqlApp.prime_sql_auth`` uses. An unrecognised failure is reported as
    pending classification, not as a rejected password.

    No message carries driver text: SQLAlchemy embeds the connection string,
    password included. The driver error rides ``cause``, which serialises
    sanitised.
    """
    missing = _missing_dependency(exc)
    if missing is not None:
        return missing
    kind = classify_sql_exception(exc)
    if kind is SqlFailureKind.AUTH:
        return SqlClientAuthFailedError(cause=exc)
    if kind is SqlFailureKind.TIMEOUT:
        return SqlClientConnectTimeoutError(cause=exc)
    if kind is SqlFailureKind.SOURCE_UNAVAILABLE:
        return SqlClientSourceUnavailableError(cause=exc)
    return SqlClientConnectUnclassifiedError(cause=exc)


# A DNS name or IPv4 address: dot-separated labels of letters, digits, ``-``
# and ``_`` (seen in internal names), with an optional trailing dot. Nothing
# that can end the URL's host part (``/ ? # @ :``) or split it.
_URL_HOSTNAME = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\.?")
_URL_HOSTNAME_MAX_LEN = 253


def _template_fields(template: str) -> frozenset[str]:
    """The ``{name}`` fields a ``DatabaseConfig.template`` substitutes."""
    return frozenset(
        name for _, name, _, _ in string.Formatter().parse(template) if name
    )


def _is_ipv6_without_zone(text: str) -> bool:
    """Whether ``text`` is an IPv6 address with no zone id.

    A zone id (``fe80::1%eth0``) is free text, so it is refused.
    """
    if "%" in text:
        return False
    try:
        ipaddress.IPv6Address(text)
    except ValueError:
        # Not an address: the caller rejects the host with a typed error.
        # The value itself is form input, so it is not logged.
        logger.debug("Bracketed SQL host is not a valid IPv6 address")
        return False
    return True


def _url_host(value: object) -> str:
    """Return ``value`` if it is a hostname, IPv4 address or bracketed IPv6.

    The host cannot be percent-encoded like the other fields: SQLAlchemy's
    URL parser never decodes it, so an encoded host would reach the driver
    still encoded. It is validated instead, so a value carrying ``/`` or
    ``?`` cannot end the host part and start a path or query of its own.

    Raises:
        SqlCredentialsParseError: If ``value`` is none of those. The message
            never quotes the value.
    """
    host = str(value)
    if host.startswith("[") and host.endswith("]"):
        if _is_ipv6_without_zone(host[1:-1]):
            return host
    elif len(host) <= _URL_HOSTNAME_MAX_LEN and _URL_HOSTNAME.fullmatch(host):
        return host
    raise SqlCredentialsParseError(
        field="host",
        message=(
            "host must be a hostname, an IPv4 address or an IPv6 address in "
            "square brackets, with no scheme, port, path or query"
        ),
    )


def _url_port(value: object) -> str:
    """Return ``value`` as a port number between 1 and 65535.

    Accepts an ``int`` or a string of digits, the shapes a connection form
    sends.

    Raises:
        SqlCredentialsParseError: If ``value`` is not such a number. The
            message never quotes the value.
    """
    port: int | None = None
    if isinstance(value, int) and not isinstance(value, bool):
        port = value
    elif isinstance(value, str) and value.isascii() and value.isdigit():
        with contextlib.suppress(ValueError):
            port = int(value)
    if port is None or not 1 <= port <= 65535:
        raise SqlCredentialsParseError(
            field="port",
            message="port must be a whole number between 1 and 65535",
        )
    return str(port)


def _absent(value: object) -> bool:
    """Whether a required connection value counts as not supplied.

    ``None`` and other falsy values (``""``) do, as before; a numeric ``0``
    does not, so ``port: 0`` reaches ``_url_port`` and is rejected as out of
    range instead of being reported missing.
    """
    if isinstance(value, int) and not isinstance(value, bool):
        return False
    return not value


def _url_component(param: str, value: object, template_fields: frozenset[str]) -> str:
    """Make one ``DatabaseConfig.required`` value safe to put in the URL.

    Every value comes from the connection form, so none may add URL
    structure: ``host`` and ``port`` are validated (see ``_url_host`` and
    ``_url_port``); every other field is percent-encoded with ``safe=""``,
    which SQLAlchemy decodes back to the original value whether the field
    sits in the userinfo, the database path or a query value. ``host`` and
    ``port`` are only validated when the template uses them; a template that
    builds its target elsewhere (an Oracle DSN) gets the value untouched.
    """
    if param == "host" and param in template_fields:
        return _url_host(value)
    if param == "port" and param in template_fields:
        return _url_port(value)
    return quote(str(value), safe="")


class BaseSQLClient(ClientInterface):
    """SQL client for database operations.

    This class provides functionality for connecting to and querying SQL databases,
    with support for batch processing and server-side cursors.

    Attributes:
        connection: Database connection instance.
        engine: SQLAlchemy engine instance.
        credentials (Dict[str, Any]): Database credentials.
        resolved_credentials (Dict[str, Any]): Resolved credentials after reading from secret manager.
        use_server_side_cursor (bool): Whether to use server-side cursors.
    """

    connection = None
    engine = None
    credentials: dict[str, Any]
    resolved_credentials: dict[str, Any]
    use_server_side_cursor: bool = USE_SERVER_SIDE_CURSOR
    DB_CONFIG: DatabaseConfig | None = None

    def __init__(
        self,
        use_server_side_cursor: bool = USE_SERVER_SIDE_CURSOR,
        credentials: dict[str, Any] | None = None,
        chunk_size: int = 5000,
    ):
        """
        Initialize the SQL client.

        Args:
            use_server_side_cursor (bool, optional): Whether to use server-side cursors.
                Defaults to USE_SERVER_SIDE_CURSOR.
            credentials (Optional[Dict[str, Any]], optional): Database credentials.
                Defaults to None, which is treated as an empty dict.
        """
        self.use_server_side_cursor = use_server_side_cursor
        self.credentials = credentials if credentials is not None else {}
        self.resolved_credentials = {}
        self.chunk_size = chunk_size

    async def load(self, credentials: dict[str, Any]) -> None:
        """Load credentials and prepare engine for lazy connections.

        This method now only stores credentials and creates the engine without
        establishing a persistent connection. Connections are created on-demand.

        Args:
            credentials (Dict[str, Any]): Database connection credentials.

        Raises:
            SqlClientAuthFailedError: If the source rejected the credentials.
            SqlClientSourceUnavailableError: If the source could not be reached
                (DNS, refused or filtered connection, TLS).
            SqlClientConnectTimeoutError: If the connect or login timed out, or
                ``load()`` as a whole outran ``ATLAN_SQL_CLIENT_CONNECT_TIMEOUT_SECONDS``.
            SqlClientDependencyMissingError: If SQLAlchemy, the database
                driver, or the dialect could not be loaded.
            SqlClientConnectUnclassifiedError: If the failure matched none of
                the above.
            AppError: Any typed error raised while connecting, unchanged — e.g.
                ``MissingSqlParamError`` or ``SqlCredentialsParseError``.
        """
        if not self.DB_CONFIG:
            raise SqlClientConfigError()

        self.credentials = credentials  # Update the instance credentials
        budget = asyncio.timeout(SQL_CLIENT_CONNECT_TIMEOUT_SECONDS)
        try:
            from sqlalchemy import (  # noqa: PLC0415 — optional dep: sqlalchemy
                create_engine,
            )

            async with budget:
                # Offloaded: for IAM-role auth this runs an STS AssumeRole,
                # a network round trip that would otherwise block the loop.
                # Cancelling the await does not stop the thread, so the STS
                # call is fitted into the budget too.
                issued_at = time.monotonic()
                with _sts_deadline(_budget_left(budget)):
                    connection_string = await run_in_thread(
                        self.get_sqlalchemy_connection_string
                    )

                # Create engine but no persistent connection
                self.engine = create_engine(
                    connection_string,
                    connect_args=_with_connect_timeout(
                        connection_string,
                        self.DB_CONFIG.connect_args,
                        SQL_CLIENT_CONNECT_TIMEOUT_SECONDS,
                    ),
                    pool_pre_ping=self.DB_CONFIG.pool_pre_ping,
                )

                # Install a tolerant UTF-8 text decoder for psycopg2/psycopg3 so
                # query-history rows containing non-UTF-8 bytes (e.g. 0x96 from
                # Windows-1252 paste) yield a logged U+FFFD instead of raising
                # UnicodeDecodeError. psycopg3 is wired per connection; psycopg2 has
                # to be remapped once per process, before any connection is opened —
                # see sql_typecasters for why. Tracking: WARE-970, CONAT-767.
                install_tolerant_text_decoder_hook(self.engine)

                # The URL's IAM token expires; later connects need a fresh one.
                _install_iam_token_refresh(
                    self.engine, self, connection_string, issued_at
                )

                # Test connection briefly to validate credentials.
                # Wrapped in run_in_thread because SQLAlchemy's synchronous
                # engine.connect() blocks the event loop — critical for Temporal
                # activities where blocking starves the auto-heartbeat. run_in_thread
                # dispatches onto the SDK's dedicated pool rather than asyncio's
                # shared default executor, which Temporal's own scheduling also uses.
                # Capture engine in a local variable so the closure doesn't need to
                # re-read self.engine (which is typed Optional) and pyright can narrow it.
                _engine = self.engine

                def _ping() -> None:
                    with _engine.connect() as _:
                        pass  # Connection test successful

                # Cancelling the await does not stop the thread, so the driver
                # must give up by the deadline on its own.
                _cap_next_connect_timeout(
                    _engine, connection_string, _budget_left(budget)
                )
                await run_in_thread(_ping)

            # Don't store persistent connection
            self.connection = None

        # conformance: ignore[E004] exc_info omitted intentionally; SQLAlchemy embeds password in traceback; cause is sanitized and re-raised as typed error
        except Exception as e:
            # No exc_info here: SQLAlchemy errors embed the full connection
            # string (including the password) in their message, and the
            # traceback would print it verbatim into logs.
            logger.error(  # conformance: ignore[E005,L004,L009] exc_info would expose SQLAlchemy password; logs sanitized cause at failure site — raised typed error wraps only the raw unsanitized cause
                "Error loading SQL client: %s", sanitize_cause_repr(e)
            )
            if self.engine:
                self.engine.dispose()
                self.engine = None
            if budget.expired():
                raise _load_budget_expired() from e
            # Already typed (a MissingSqlParamError from building the
            # connection string, a connector's own leaf): keep its verdict.
            if isinstance(e, AppError):
                raise
            raise _load_failure(e) from e

    async def close(self) -> None:
        """Close the database connection."""
        if self.engine:
            self.engine.dispose()
            self.engine = None
        self.connection = None  # Should already be None, but ensure cleanup

    def cancel_cursor(self, dbapi_cursor: "DBAPICursor") -> None:
        """Stop the statement running on ``dbapi_cursor``. Default: do nothing.

        Called when the task awaiting a read (``get_results``,
        ``get_batched_results``, ``run_query``) is cancelled while the
        statement is still running on its worker thread. It runs on the SDK's
        ``sdk-cancel-`` pool — a third thread, concurrently with the blocked
        driver call — so override it only with a driver call documented as
        safe from another thread, e.g. ``dbapi_cursor.cancel()`` or
        ``dbapi_cursor.connection.cancel()``.

        DBAPI has no standard cancel, so the default is a no-op: the read
        still hands control back at once, and the statement runs to
        completion on its thread. Either way the connection is invalidated
        rather than returned to the pool.

        A failure is logged at WARNING and otherwise ignored. Never stop or
        suspend a warehouse here: that is not this statement's to stop.

        Args:
            dbapi_cursor: The driver's own cursor, as passed to SQLAlchemy's
                ``before_cursor_execute`` event.
        """

    def get_iam_user_token(self):
        """Get an IAM user token for AWS RDS database authentication.

        This method generates a temporary authentication token for IAM user-based
        authentication with AWS RDS databases. It requires AWS access credentials
        and database connection details.

        Returns:
            str: A temporary authentication token for database access.

        Raises:
            SqlCredentialsParseError: If required credentials (username or database) are missing.
        """
        extra = parse_credentials_extra(self.credentials)
        aws_access_key_id = self.credentials.get("username")
        aws_secret_access_key = self.credentials.get("password")
        host = self.credentials.get("host")
        user = extra.get("username")
        database = extra.get("database")
        if not user:
            raise SqlCredentialsParseError(
                field="username",
                message="username is required for IAM user authentication",
            )
        if not database:
            raise SqlCredentialsParseError(
                field="database",
                message="database is required for IAM user authentication",
            )

        port = self.credentials.get("port")
        region = self.credentials.get("region")
        token = generate_aws_rds_token_with_iam_user(
            aws_access_key_id=aws_access_key_id,
            aws_secret_access_key=aws_secret_access_key,
            host=host,
            user=user,
            port=port,
            region=region,
        )

        return token

    def get_iam_role_token(self):
        """Get an IAM role token for AWS RDS database authentication.

        This method generates a temporary authentication token for IAM role-based
        authentication with AWS RDS databases. It requires an AWS role ARN and
        database connection details.

        Returns:
            str: A temporary authentication token for database access.

        Raises:
            SqlAwsCredentialsError: If required credentials (aws_role_arn or database) are missing.
        """
        extra = parse_credentials_extra(self.credentials)
        aws_role_arn = extra.get("aws_role_arn")
        database = extra.get("database")
        external_id = extra.get("aws_external_id")

        if not aws_role_arn:
            raise SqlAwsCredentialsError(
                message="aws_role_arn is required for IAM role authentication",
            )
        if not database:
            raise SqlAwsCredentialsError(
                message="database is required for IAM role authentication",
            )

        session_name = AWS_SESSION_NAME
        username = self.credentials.get("username")
        host = self.credentials.get("host")
        port = self.credentials.get("port")
        region = self.credentials.get("region")

        token = generate_aws_rds_token_with_iam_role(
            role_arn=aws_role_arn,
            host=host,
            user=username,
            external_id=external_id,
            session_name=session_name,
            port=port,
            region=region,
        )
        return token

    def get_auth_token(self) -> str:
        """Get the appropriate authentication token based on auth type.

        This method determines the authentication type from credentials and returns
        the corresponding token. Supports basic auth, IAM user, and IAM role
        authentication methods.

        Returns:
            str: URL-encoded authentication token.

        Raises:
            SqlCredentialsParseError: If an invalid authentication type is specified.
        """
        authType = self.credentials.get("authType", "basic")  # Default to basic auth
        token = None

        match authType:
            case "iam_user":
                token = self.get_iam_user_token()
            case "iam_role":
                token = self.get_iam_role_token()
            case "basic":
                token = self.credentials.get("password")
            case _:
                raise SqlCredentialsParseError(field="authType", value_summary=authType)

        # Handle None values and ensure token is a string before encoding.
        # This token is interpolated into the userinfo of a SQLAlchemy URL,
        # which SQLAlchemy decodes with ``urllib.parse.unquote`` (percent-only).
        # ``quote_plus`` encodes space as ``+``, and ``unquote`` never turns
        # ``+`` back into a space, so a password containing a space would reach
        # the driver corrupted (CONNECT-361). ``quote`` encodes space as ``%20``,
        # which round-trips correctly. ``safe=""`` is required so that ``/`` in
        # the credential is also encoded (an unencoded ``/`` in userinfo would
        # otherwise break URL parsing). Query-string params below still use
        # ``quote_plus`` — SQLAlchemy decodes query values with ``+`` -> space.
        encoded_token = quote(str(token or ""), safe="")
        return encoded_token

    def add_connection_params(
        self, connection_string: str, source_connection_params: dict[str, Any]
    ) -> str:
        """Add additional connection parameters to a SQLAlchemy connection string.

        Args:
            connection_string (str): Base SQLAlchemy connection string.
            source_connection_params (Dict[str, Any]): Additional connection parameters
                to append to the connection string. Keys and values must be
                **raw, not pre-encoded** — both are URL-encoded here (via
                ``quote_plus``) to prevent ``&``/``=`` injection, so a
                pre-encoded value would be double-encoded.

        Returns:
            str: Connection string with additional parameters appended.
        """
        for key, value in source_connection_params.items():
            if "?" not in connection_string:
                connection_string += "?"
            else:
                connection_string += "&"
            # URL-encode so values containing &, =, or spaces can't inject
            # extra connection parameters (e.g. sslmode overrides).
            connection_string += f"{quote_plus(str(key))}={quote_plus(str(value))}"

        return connection_string

    def get_sqlalchemy_connection_string(self) -> str:
        """Generate a SQLAlchemy connection string for database connection.

        This method constructs a connection string using the configured database
        parameters and credentials. It handles different authentication methods
        and includes necessary connection parameters.

        Every ``DB_CONFIG.required`` value is made URL-safe before it is put
        into ``DB_CONFIG.template``: ``host`` and ``port`` are validated, and
        every other field is percent-encoded. Pass raw values, not
        pre-encoded ones, or they will be encoded twice.

        For ``authType`` ``iam_user`` and ``iam_role`` this is called again
        after ``load()``, each time the RDS IAM token it put in the URL is
        about to expire and a new connection is opened. It always runs on a
        worker thread, never the event loop, but not necessarily the one
        ``load()`` used. An override must therefore be safe to call repeatedly
        and from any thread, and return a fresh token each time.

        Returns:
            str: Complete SQLAlchemy connection string.

        Raises:
            SqlClientConfigError: If DB_CONFIG is not set.
            MissingSqlParamError: If required connection parameters are missing.
            SqlCredentialsParseError: If the template uses ``host`` and the
                value is not a hostname, IPv4 address or bracketed IPv6
                address, or uses ``port`` and the value is not a port number.
        """
        if not self.DB_CONFIG:
            raise SqlClientConfigError()

        extra = parse_credentials_extra(self.credentials)

        auth_token = self.get_auth_token()

        # Prepare parameters. Each value is made URL-safe before it is
        # substituted (the password already is, by get_auth_token), so a
        # connection-form value cannot add a driver parameter or override a
        # pinned default such as sslmode.
        template_fields = _template_fields(self.DB_CONFIG.template)
        param_values: dict[str, str] = {}
        for param in self.DB_CONFIG.required:
            if param == "password":
                param_values[param] = auth_token
            else:
                value = self.credentials.get(param)
                if _absent(value):
                    value = extra.get(param)
                if _absent(value):
                    raise MissingSqlParamError(field=param)
                param_values[param] = _url_component(param, value, template_fields)

        # Fill in base template
        conn_str = self.DB_CONFIG.template.format(**param_values)

        # Append defaults if not already in the template
        if self.DB_CONFIG.defaults:
            conn_str = self.add_connection_params(conn_str, self.DB_CONFIG.defaults)

        if self.DB_CONFIG.parameters:
            parameter_keys = self.DB_CONFIG.parameters
            parameter_values = {
                key: value
                for key in parameter_keys
                if (value := self.credentials.get(key) or extra.get(key)) is not None
            }
            if parameter_values:
                conn_str = self.add_connection_params(conn_str, parameter_values)

        return conn_str

    async def run_query(
        self,
        query: str,
        batch_size: int = 100000,
        params: Mapping[str, SqlBindValue] | None = None,
    ):
        """Execute a SQL query and return results in batches using lazy connections.

        This method creates a connection on-demand, executes the query in batches,
        and automatically closes the connection when done. This prevents memory
        leaks from persistent connections.

        Args:
            query (str): SQL query to execute.
            batch_size (int, optional): Number of records to fetch in each batch.
                Defaults to 100000.
            params (Mapping[str, SqlBindValue], optional): Values to bind to ``:name``
                placeholders in ``query``. The driver receives them as bound
                values, never as SQL text, so a user-supplied filter value cannot
                change the statement. Every name must appear in ``query``.

        Yields:
            List[Dict[str, Any]]: Batches of query results, where each result is
                a dictionary mapping lower-cased column names to values.

        Raises:
            EngineNotInitializedError: If engine is not initialized.
            SqlBindParameterError: If ``params`` does not match the query.
            SqlDuplicateColumnError: If two result columns have the same
                lower-cased name.
            SqlPandasResultError: If the driver fails to connect, execute or
                fetch. ``retryable=True``: the failure is unclassified, so the
                activity's declared retry policy decides.
        """
        if not self.engine:
            raise _EngineNotInitializedError()
        bound = _bound_params(query, params)

        logger.debug(
            "Running query (sha=%s, len=%d, bound=%d)",
            hashlib.sha256(query.encode("utf-8", errors="replace")).hexdigest()[:16],
            len(query),
            len(bound or {}),
        )

        _install_cursor_cancel_listener(self.engine)
        engine = self.engine
        # Driver calls, connect included, go through run_in_thread, so a cancelled caller stops
        # waiting at once — but the thread keeps using the connection until the
        # call returns. The lock keeps the close (below) from running on the
        # connection while an abandoned call still holds it. The cancel handle
        # is what makes that call return early: the listener registers the
        # cursor on it, and cancel_cursor() fires off both of those threads.
        in_use = threading.Lock()
        handle = CancelHandle()
        read = _CancellableRead(handle, self.cancel_cursor)
        opened: list[Connection] = []

        def _holding_connection(func: Callable[..., T]) -> Callable[..., T]:
            @functools.wraps(func)  # keeps the callee's name for run_in_thread's label
            def call(*args: Any) -> T:
                with in_use, _reading(read):
                    return func(*args)

            return call

        def _connect() -> "Connection":
            connection = engine.connect()
            if handle.requested:
                connection.close()
                raise concurrent.futures.CancelledError
            opened.append(connection)
            return connection

        def _close() -> None:
            for connection in opened:
                _invalidate_if_cancelled(connection, handle)
                connection.close()

        with _query_errors():
            try:
                connection = await run_in_thread(
                    handle.bind(_holding_connection(_connect))
                )
                if self.use_server_side_cursor:
                    connection = connection.execution_options(yield_per=batch_size)

                from sqlalchemy import text  # noqa: PLC0415 — optional dep: sqlalchemy

                statement = text(_escape_colons_for_text(query, frozenset(bound or ())))
                execute = handle.bind(_holding_connection(connection.execute))
                cursor = await run_in_thread(execute, statement, bound)
                if not cursor or not cursor.cursor:
                    raise _UnsupportedSqlCursorError()
                # PEP 249: each description entry is a sequence whose first item
                # is the column name. Some drivers return named tuples, but the
                # stock sqlite3 driver returns plain tuples with no ``.name``.
                column_names = _row_keys(
                    description[0] for description in cursor.cursor.description
                )

                fetchmany = handle.bind(_holding_connection(cursor.fetchmany))
                while True:
                    rows = await run_in_thread(fetchmany, batch_size)
                    if not rows:
                        break

                    results = [
                        dict(zip(column_names, row, strict=True)) for row in rows
                    ]
                    yield results
            except BaseException:
                # Cancellation, an early aclose(), or a failure. A driver call may
                # still be running, so closing here on the loop would block it on
                # that call; hand the close to the pool to run once the call ends.
                submit_in_thread(_holding_connection(_close))
                raise
            await run_in_thread(_holding_connection(_close))

        logger.info("Query execution completed")

    def _execute_pandas_query(
        self, conn, query, chunksize: int | None
    ) -> Union["pd.DataFrame", Iterator["pd.DataFrame"]]:
        """Run ``query`` through ``pd.read_sql_query`` on a SQLAlchemy connection.

        The query is colon-escaped and wrapped in ``text()``, and ``conn`` is
        passed to pandas as is. pandas takes the SQLAlchemy path only when the
        installed sqlalchemy meets its own minimum, so the ``[sql]`` extra's
        sqlalchemy floor is kept at or above the minimum of every pandas it
        allows.

        Args:
            conn: SQLAlchemy connection.
            query: The SQL query string.
            chunksize: Rows per frame, or None for a single frame.

        Returns:
            Union["pd.DataFrame", Iterator["pd.DataFrame"]]: Query results as DataFrame
                or iterator of DataFrames if chunked.
        """
        import pandas as pd  # noqa: PLC0415 — optional dep: pandas
        from sqlalchemy import text  # noqa: PLC0415 — optional dep: sqlalchemy

        return pd.read_sql_query(
            text(_escape_colons_for_text(query)), conn, chunksize=chunksize
        )

    def _read_sql_query(
        self, session: "Session", query: str, chunksize: int | None
    ) -> Union["pd.DataFrame", Iterator["pd.DataFrame"]]:
        """Execute SQL query using the provided session.

        Args:
            session: SQLAlchemy session for database operations.

        Returns:
            Union["pd.DataFrame", Iterator["pd.DataFrame"]]: Query results as DataFrame
                or iterator of DataFrames if chunked.
        """
        conn = session.connection()
        return self._execute_pandas_query(conn, query, chunksize=chunksize)

    def _execute_query(
        self, query: str, chunksize: int | None
    ) -> Union["pd.DataFrame", Iterator["pd.DataFrame"]]:
        """Execute SQL query using the provided engine and pandas.

        Returns:
            Union["pd.DataFrame", Iterator["pd.DataFrame"]]: Query results as DataFrame
                or iterator of DataFrames if chunked.
        """
        if not self.engine:
            raise _EngineNotInitializedError()

        if chunksize is None:
            with self.engine.connect() as conn:
                try:
                    return self._execute_pandas_query(conn, query, chunksize)
                finally:
                    read = _ACTIVE_READ.get()
                    if read is not None:
                        _invalidate_if_cancelled(conn, read.handle)

        # Chunked: the frames are read lazily from the cursor, so the
        # connection stays checked out until they are done, not until this
        # returns.
        conn = self.engine.connect()
        try:
            frames = self._execute_pandas_query(conn, query, chunksize)
        except BaseException:
            read = _ACTIVE_READ.get()
            if read is not None:
                _invalidate_if_cancelled(conn, read.handle)
            conn.close()
            raise
        read = _ACTIVE_READ.get()
        if read is not None and read.handle.requested:
            # The caller was cancelled during the execute and will never read
            # or close the result: drop the connection now rather than leave it
            # checked out until garbage collection pools it again.
            _invalidate_if_cancelled(conn, read.handle)
            conn.close()
            raise asyncio.CancelledError
        if not isinstance(frames, Iterator):
            # An override that materialised the result: nothing left to read.
            conn.close()
            return frames
        return _ChunksHoldingConnection(conn, frames)

    async def _execute_async_read_operation(
        self, query: str, chunksize: int | None
    ) -> Union["pd.DataFrame", Iterator["pd.DataFrame"]]:
        """Helper to execute async read operation with either async session or thread executor."""
        if isinstance(self.engine, str):
            raise InvalidSqlEngineTypeError()

        from sqlalchemy.ext.asyncio import (  # noqa: PLC0415 — optional dep: sqlalchemy
            AsyncEngine,
            AsyncSession,
        )

        async_session = None
        if self.engine and isinstance(self.engine, AsyncEngine):
            from sqlalchemy.orm import (  # noqa: PLC0415 — optional dep: sqlalchemy
                sessionmaker,
            )

            async_session = sessionmaker(
                self.engine, expire_on_commit=False, class_=AsyncSession
            )

        if async_session:
            async with async_session() as session:
                return await session.run_sync(
                    self._read_sql_query, query, chunksize=chunksize
                )
        else:
            # run_in_thread, not a per-call ThreadPoolExecutor: leaving that
            # executor's `with` block on cancellation calls shutdown(wait=True)
            # on the loop thread, which freezes the loop until the query ends.
            # The shared pool lets a cancelled read return at once while its
            # thread drains on its own — and the handle lets cancel_cursor()
            # cut that drain short at the driver.
            _install_cursor_cancel_listener(self.engine)
            handle = CancelHandle()
            read = _CancellableRead(handle, self.cancel_cursor)
            execute_query = self._execute_query

            @functools.wraps(execute_query)  # keeps the name for the hold label
            def _cancellable_query(
                query: str, chunksize: int | None
            ) -> Union["pd.DataFrame", Iterator["pd.DataFrame"]]:
                with _reading(read):
                    return execute_query(query, chunksize)

            return await run_in_thread(
                handle.bind(_cancellable_query), query, chunksize
            )

    async def get_batched_results(
        self,
        query: str,
    ) -> AsyncIterator["pd.DataFrame"] | Iterator["pd.DataFrame"]:
        """Get query results as batched pandas DataFrames asynchronously.

        The result is iterable both ways. ``async for frame in results`` reads
        each chunk off the event loop, and a cancel stops further reads and
        releases the connection once the chunk in flight returns; prefer it.
        ``for frame in results`` still works as it always has, but every chunk
        is then read on the iterating thread — the event loop, from async code.
        The query's connection stays checked out until the chunks are read or
        the result is closed (``close()`` / ``await aclose()``).

        Returns:
            AsyncIterator["pd.DataFrame"]: Async iterator yielding batches of query results.

        Raises:
            InvalidSqlEngineTypeError: If engine is a string instead of a SQLAlchemy engine.
            SqlPandasResultError: If there's an error executing the query.
        """
        try:
            # We cast to Iterator because passing chunk_size guarantees an Iterator return
            result = await self._execute_async_read_operation(query, self.chunk_size)
            frames = cast(Iterator["pd.DataFrame"], result)
            from sqlalchemy.ext.asyncio import (  # noqa: PLC0415 — optional dep: sqlalchemy
                AsyncEngine,
            )

            if isinstance(self.engine, AsyncEngine) or not isinstance(frames, Iterator):
                # An async engine's frames come off a greenlet-bound session;
                # pulling them on a worker thread is not supported there.
                return frames
            return _BatchedResults(
                frames, _CancellableRead(CancelHandle(), self.cancel_cursor)
            )
        except AppError:
            raise
        # conformance: ignore[E004] exception re-raised immediately as typed SqlPandasResultError; cause chain preserved via `from e`
        except Exception as e:
            # retryable=True: unclassified driver exception — do not override the
            # activity's declared retry policy. See SqlPandasResultError docstring.
            raise _SqlPandasResultError(
                message="Error reading batched data from SQL", cause=e, retryable=True
            ) from e

    async def get_results(self, query: str) -> "pd.DataFrame":
        """Get all query results as a single pandas DataFrame asynchronously.

        Returns:
            pd.DataFrame: Query results as a DataFrame.

        Raises:
            InvalidSqlEngineTypeError: If engine is a string instead of a SQLAlchemy engine.
            SqlPandasResultError: If there's an error executing the query.
        """
        try:
            result = await self._execute_async_read_operation(query, None)
            import pandas as pd  # noqa: PLC0415 — optional dep: pandas

            if isinstance(result, pd.DataFrame):
                return result
            raise _SqlPandasResultError(
                invariant="_execute_async_read_operation must return a pd.DataFrame"
            )
        except AppError:
            raise
        # conformance: ignore[E004] exception re-raised immediately as typed SqlPandasResultError; cause chain preserved via `from e`
        except Exception as e:
            # retryable=True: unclassified driver exception — do not override the
            # activity's declared retry policy. See SqlPandasResultError docstring.
            raise _SqlPandasResultError(cause=e, retryable=True) from e


class AsyncBaseSQLClient(BaseSQLClient):
    """Asynchronous SQL client for database operations.

    This class extends BaseSQLClient to provide asynchronous database operations,
    with support for batch processing and server-side cursors. It uses SQLAlchemy's
    async engine and connection interfaces for non-blocking database operations.

    Attributes:
        connection (AsyncConnection): Async database connection instance.
        engine (AsyncEngine): Async SQLAlchemy engine instance.
        credentials (Dict[str, Any]): Database credentials.
        use_server_side_cursor (bool): Whether to use server-side cursors.
    """

    connection: "AsyncConnection"
    engine: "AsyncEngine"

    async def load(self, credentials: dict[str, Any]) -> None:
        """Load credentials and prepare async engine for lazy connections.

        This method stores credentials and creates an async engine without establishing
        a persistent connection. Connections are created on-demand for better memory efficiency.

        Args:
            credentials (Dict[str, Any]): Database connection credentials including
                host, port, username, password, and other connection parameters.

        Raises:
            SqlClientConfigError: If DB_CONFIG is not set.
            SqlClientAuthFailedError: If the source rejected the credentials.
            SqlClientSourceUnavailableError: If the source could not be reached
                (DNS, refused or filtered connection, TLS).
            SqlClientConnectTimeoutError: If the connect or login timed out, or
                ``load()`` as a whole outran ``ATLAN_SQL_CLIENT_CONNECT_TIMEOUT_SECONDS``.
            SqlClientDependencyMissingError: If SQLAlchemy, the database
                driver, or the dialect could not be loaded.
            SqlClientConnectUnclassifiedError: If the failure matched none of
                the above.
            AppError: Any typed error raised while connecting, unchanged — e.g.
                ``MissingSqlParamError`` or ``SqlCredentialsParseError``.
        """
        self.credentials = credentials
        if not self.DB_CONFIG:
            raise SqlClientConfigError()

        budget = asyncio.timeout(SQL_CLIENT_CONNECT_TIMEOUT_SECONDS)
        try:
            from sqlalchemy.ext.asyncio import (  # noqa: PLC0415 — optional dep: sqlalchemy
                create_async_engine,
            )

            async with budget:
                # Offloaded: for IAM-role auth this runs an STS AssumeRole,
                # a network round trip that would otherwise block the loop.
                # Cancelling the await does not stop the thread, so the STS
                # call is fitted into the budget too.
                issued_at = time.monotonic()
                with _sts_deadline(_budget_left(budget)):
                    connection_string = await run_in_thread(
                        self.get_sqlalchemy_connection_string
                    )

                # Create async engine but no persistent connection
                self.engine = create_async_engine(
                    connection_string,
                    connect_args=_with_connect_timeout(
                        connection_string,
                        self.DB_CONFIG.connect_args,
                        SQL_CLIENT_CONNECT_TIMEOUT_SECONDS,
                    ),
                    pool_pre_ping=self.DB_CONFIG.pool_pre_ping,
                )

                # Same WARE-970 tolerant-decoder hook as the sync client. Async
                # engines surface DBAPI events on the underlying sync_engine.
                install_tolerant_text_decoder_hook(self.engine.sync_engine)

                # The URL's IAM token expires; later connects need a fresh one.
                _install_iam_token_refresh(
                    self.engine.sync_engine,
                    self,
                    connection_string,
                    issued_at,
                    on_loop=True,
                )

                # Test connection briefly to validate credentials
                async with self.engine.connect() as _:
                    pass  # Connection test successful

            # Don't store persistent connection
            self.connection = None

        # conformance: ignore[E004] exc_info omitted intentionally; SQLAlchemy embeds password in traceback; cause is sanitized and re-raised as typed error
        except Exception as e:
            # No exc_info here: SQLAlchemy errors embed the full connection
            # string (including the password) in their message, and the
            # traceback would print it verbatim into logs.
            logger.error(  # conformance: ignore[E005,L004,L009] exc_info would expose SQLAlchemy password; logs sanitized cause at failure site — raised typed error wraps only the raw unsanitized cause
                "Error establishing database connection: %s", sanitize_cause_repr(e)
            )
            if self.engine:
                await self.engine.dispose()
                self.engine = None
            if budget.expired():
                raise _load_budget_expired() from e
            # Already typed (a MissingSqlParamError from building the
            # connection string, a connector's own leaf): keep its verdict.
            if isinstance(e, AppError):
                raise
            raise _load_failure(e) from e

    async def close(self) -> None:
        """Close the async database connection and dispose of the engine."""
        if self.engine:
            await self.engine.dispose()
            self.engine = None
        self.connection = None

    async def run_query(
        self,
        query: str,
        batch_size: int = 100000,
        params: Mapping[str, SqlBindValue] | None = None,
    ):
        """Execute a SQL query asynchronously and return results in batches using lazy connections.

        This method creates an async connection on-demand, executes the query in batches,
        and automatically closes the connection when done. This prevents memory leaks
        from persistent connections.

        Args:
            query (str): SQL query to execute.
            batch_size (int, optional): Number of records to fetch in each batch.
                Defaults to 100000.
            params (Mapping[str, SqlBindValue], optional): Values to bind to ``:name``
                placeholders in ``query``, as for :meth:`BaseSQLClient.run_query`.

        Yields:
            List[Dict[str, Any]]: Batches of query results, where each result is
                a dictionary mapping lower-cased column names to values.

        Raises:
            EngineNotInitializedError: If engine is not initialized.
            SqlBindParameterError: If ``params`` does not match the query.
            SqlDuplicateColumnError: If two result columns have the same
                lower-cased name.
            SqlPandasResultError: If the driver fails to connect, execute or
                fetch (``retryable=True``), as for
                :meth:`BaseSQLClient.run_query`.
        """
        if not self.engine:
            raise _EngineNotInitializedError()
        bound = _bound_params(query, params)

        logger.debug(
            "Running query (sha=%s, len=%d, bound=%d)",
            hashlib.sha256(query.encode("utf-8", errors="replace")).hexdigest()[:16],
            len(query),
            len(bound or {}),
        )
        use_server_side_cursor = self.use_server_side_cursor

        # One policy with the sync client: connect, execute and fetch failures
        # are wrapped the same way, and the connection closes on any exit.
        with _query_errors():
            async with self.engine.connect() as connection:
                from sqlalchemy import text  # noqa: PLC0415 — optional dep: sqlalchemy

                if use_server_side_cursor:
                    connection = await connection.execution_options(
                        yield_per=batch_size
                    )

                statement = text(_escape_colons_for_text(query, frozenset(bound or ())))
                result = (
                    await connection.stream(statement, bound)
                    if use_server_side_cursor
                    else await connection.execute(statement, bound)
                )

                column_names = _row_keys(result.keys())

                while True:
                    rows = (
                        await result.fetchmany(batch_size)
                        if use_server_side_cursor
                        else result.cursor.fetchmany(batch_size)
                        if result.cursor
                        else None
                    )
                    if not rows:
                        break
                    yield [dict(zip(column_names, row, strict=True)) for row in rows]

        logger.info("Query execution completed")


if TYPE_CHECKING:
    # Served at runtime by the deprecation __getattr__ below; bound here so
    # type checkers see the real type and __all__ names a defined symbol.
    from application_sdk.clients.sql_errors import (
        EngineNotInitializedError,
        SqlBindParameterError,
        SqlPandasResultError,
        UnsupportedSqlCursorError,
    )

#: name -> (replacement, why). Importable from here only as a side effect
#: of an import; served once more, with a warning naming their home.
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "EngineNotInitializedError": (
        "application_sdk.clients.sql_errors.EngineNotInitializedError",
        "it was only ever re-exported here as a side effect of an import",
    ),
    "SqlBindParameterError": (
        "application_sdk.clients.sql_errors.SqlBindParameterError",
        "it was only ever re-exported here as a side effect of an import",
    ),
    "SqlPandasResultError": (
        "application_sdk.clients.sql_errors.SqlPandasResultError",
        "it was only ever re-exported here as a side effect of an import",
    ),
    "UnsupportedSqlCursorError": (
        "application_sdk.clients.sql_errors.UnsupportedSqlCursorError",
        "it was only ever re-exported here as a side effect of an import",
    ),
}

__getattr__ = _deprecation.deprecated_module_getattr(
    __name__, _DEPRECATED_CONSTANTS, remove_in="4.0.0"
)
