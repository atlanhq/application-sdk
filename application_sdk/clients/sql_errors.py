"""Typed error leaves for the SQL client family."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from application_sdk.credentials.errors import CredentialError, CredentialParseError

# Re-exported: importable from here before FND-4298 moved the connect timeout
# off AppTimeoutError (Symbol Removal Check).
from application_sdk.errors.categories import Audience as Audience
from application_sdk.errors.leaves import AppTimeoutError as AppTimeoutError
from application_sdk.errors.leaves import (
    AuthError,
    InternalError,
    InvalidInputError,
    PreconditionError,
    SourceUnavailableError,
    UnimplementedError,
)

__all__ = [
    "AbstractClientLoadError",
    "EngineNotInitializedError",
    "InvalidSqlEngineTypeError",
    "MissingSqlParamError",
    "SqlAwsCredentialsError",
    "SqlBindParameterError",
    "SqlClientAuthFailedError",
    "SqlClientConfigError",
    "SqlClientConnectTimeoutError",
    "SqlClientConnectUnclassifiedError",
    "SqlClientDependencyMissingError",
    "SqlClientSourceUnavailableError",
    "SqlCredentialsParseError",
    "SqlDuplicateColumnError",
    "SqlPandasResultError",
    "UnsupportedSqlCursorError",
]


@dataclass(kw_only=True)
class SqlClientConfigError(InternalError):
    """DB_CONFIG is not set on this SQL client subclass."""

    code: ClassVar[str] = "INTERNAL_SQL_DB_CONFIG_NOT_SET"
    message: str = "DB_CONFIG is not configured for this SQL client"
    component: str | None = "sql_client"


@dataclass(kw_only=True)
class SqlClientAuthFailedError(AuthError):
    """SQL database authentication failed."""

    code: ClassVar[str] = "AUTH_SQL_CLIENT_FAILED"
    message: str = "SQL client authentication failed"
    auth_method: str | None = "sql"


@dataclass(kw_only=True)
class SqlClientSourceUnavailableError(SourceUnavailableError):
    """The SQL client could not reach the source while connecting.

    DNS failure, refused or filtered connection, TLS handshake failure: the
    credentials were never checked, so this is not an authentication problem
    and an account unlock will not fix it.
    """

    code: ClassVar[str] = "SOURCE_UNAVAILABLE_SQL_CLIENT"
    message: str = "SQL client could not reach the source"
    suggested_action: str | None = (
        "Check DNS resolution, firewall and private-link rules, TLS "
        "configuration, and that the source is accepting connections from "
        "the worker network."
    )
    source_type: str | None = "sql"


@dataclass(kw_only=True)
class SqlClientConnectTimeoutError(SourceUnavailableError):
    """The SQL client's connect or login ran out of time waiting on the source.

    What times out is the driver's or the socket's own timeout, or ``load()``'s
    connect budget, spent building the connection string (an STS AssumeRole
    for IAM-role auth) and connecting: the clock ran out waiting for the
    customer's source or its auth path.

    ``SOURCE_UNAVAILABLE``, not ``TIMEOUT``, for the reason the network probe's
    ``SourceConnectTimeoutError`` is (ADR-0021): a source that never answers
    the connect cannot be told apart from one that is down. ``TIMEOUT`` is for
    a budget that says nothing about the source, and a hard preflight gate never
    blocks on it, so the same outage used to block when the probe saw it and
    pass when the client did (FND-4298).
    """

    code: ClassVar[str] = "SOURCE_UNAVAILABLE_SQL_CLIENT_CONNECT_TIMEOUT"
    message: str = "SQL client timed out connecting to the source"
    suggested_action: str | None = (
        "Check that the source is up and reachable from the worker network, "
        "and that the connection's login timeout suits the source."
    )
    source_type: str | None = "sql"
    operation: str | None = "sql_client_connect"


@dataclass(kw_only=True)
class SqlClientConnectUnclassifiedError(InternalError):
    """The SQL client failed to connect for a reason the classifier does not know.

    Raised instead of guessing at authentication. ``classification_pending``
    flags it so the driver error can be added to the shared SQL failure
    classifier rather than read at face value.
    """

    code: ClassVar[str] = "INTERNAL_SQL_CLIENT_CONNECT"
    message: str = "SQL client failed to connect for an unclassified reason"
    component: str | None = "sql_client"
    classification_pending: bool = True


@dataclass(kw_only=True)
class SqlClientDependencyMissingError(PreconditionError):
    """The SQL client cannot load SQLAlchemy, the database driver, or the dialect.

    A packaging mistake, not a connectivity failure: the app was installed
    without the ``atlan-application-sdk[sql]`` extra, without the driver
    package its connection string names (``psycopg``, ``pymysql``, ...), or
    with a dialect name SQLAlchemy has no plugin for. Nothing was sent to the
    source, so host, firewall and credentials are not the problem.

    ``PRECONDITION`` rather than ``DEPENDENCY_UNAVAILABLE``: nothing is down and
    no retry helps, an install or a fix to the app has to happen first.
    ``APP_OWNER`` because the app's packaging and ``DB_CONFIG`` are what is
    wrong, which the user filling in the connection form cannot change.

    Attributes:
        missing_module: The module that failed to import, or None for a
            dialect SQLAlchemy has no plugin for.
    """

    code: ClassVar[str] = "PRECONDITION_SQL_CLIENT_DEPENDENCY_MISSING"
    audience: ClassVar[Audience] = Audience.APP_OWNER
    message: str = "SQL client dependency is not installed"
    suggested_action: str | None = (
        "Install the atlan-application-sdk[sql] extra and the driver package "
        "for the connection string's dialect, and check the dialect name in "
        "the client's DB_CONFIG template."
    )
    missing_module: str | None = None


@dataclass(kw_only=True)
class SqlCredentialsParseError(CredentialParseError):
    """SQL credentials could not be parsed or are missing required fields.

    A :class:`~application_sdk.credentials.errors.CredentialParseError`, so it
    carries that class's code (``INVALID_INPUT_CREDENTIAL_PARSE``) and
    ``except CredentialError`` catches it. Before FND-4298 it had its own code,
    ``INVALID_INPUT_CREDENTIALS_PARSE``, one letter away from the shared one.
    """

    # Restated, not new: the code CredentialParseError carries. Conformance
    # P003 reads only a class's own body; test_errors pins the two equal.
    code: ClassVar[str] = "INVALID_INPUT_CREDENTIAL_PARSE"

    message: str = "SQL credentials parse error"


@dataclass(kw_only=True)
class SqlAwsCredentialsError(CredentialError):
    """AWS IAM credentials required for RDS authentication are missing.

    A :class:`~application_sdk.credentials.errors.CredentialError` (category
    ``AUTH``), so ``except CredentialError`` catches it.
    """

    code: ClassVar[str] = "AUTH_AWS_CREDENTIALS"
    message: str = "AWS IAM credentials are missing or incomplete"
    auth_method: str | None = "aws_iam"


@dataclass(kw_only=True)
class MissingSqlParamError(InvalidInputError):
    """A required SQL connection parameter is missing."""

    code: ClassVar[str] = "INVALID_INPUT_SQL_MISSING_PARAM"
    message: str = "Required SQL connection parameter is missing"


@dataclass(kw_only=True)
class EngineNotInitializedError(InternalError):
    """SQL engine is not initialized; call load() before running queries."""

    code: ClassVar[str] = "INTERNAL_SQL_ENGINE_NOT_INITIALIZED"
    message: str = "Engine is not initialized. Call load() first."
    component: str | None = "sql_engine"


@dataclass(kw_only=True)
class SqlBindParameterError(InternalError):
    """``run_query`` was given bind parameters it cannot apply.

    A name that is not an identifier, or one the query never references as
    ``:name``. Running anyway would execute the query without that value, so a
    filter meant to narrow the result would silently not apply.
    """

    code: ClassVar[str] = "INTERNAL_SQL_BIND_PARAMETER"
    message: str = "SQL bind parameters do not match the query"
    component: str | None = "sql_client"


@dataclass(kw_only=True)
class SqlDuplicateColumnError(InternalError):
    """A ``run_query`` result names two of its columns the same.

    Each row is a dict keyed by column name, so a repeated name would keep only
    the last value under that key and drop the others without a trace: a join
    that selects ``t.name`` and ``c.name`` without aliases would come back with
    one ``name``. The sync client lower-cases names first, so ``Id`` and ``ID``
    collide there too. Alias the columns so every name is distinct.
    """

    code: ClassVar[str] = "INTERNAL_SQL_DUPLICATE_COLUMN"
    message: str = "SQL query result has duplicate column names"
    suggested_action: str | None = (
        "Alias the columns in the query's SELECT list so that every result "
        "column has a distinct name."
    )
    component: str | None = "sql_client"
    duplicate_columns: tuple[str, ...] = ()


@dataclass(kw_only=True)
class UnsupportedSqlCursorError(UnimplementedError):
    """The current SQL engine or connection does not support cursors."""

    code: ClassVar[str] = "UNIMPLEMENTED_SQL_CURSOR_TYPE"
    message: str = "Cursor is not supported by this SQL engine"


@dataclass(kw_only=True)
class InvalidSqlEngineTypeError(InternalError):
    """The engine is a raw connection string, not a SQLAlchemy engine object."""

    code: ClassVar[str] = "INTERNAL_SQL_INVALID_ENGINE_TYPE"
    message: str = (
        "Engine should be an SQLAlchemy engine object, not a connection string"
    )
    component: str | None = "sql_engine"


@dataclass(kw_only=True)
class SqlPandasResultError(InternalError):
    """A SQL read operation failed to produce a valid pandas DataFrame result.

    Raised in two distinct situations, which differ in retryability:

    - **Invariant violation** (the read path returned a non-DataFrame). A bug in
      our code; retrying cannot help. Keeps the ``INTERNAL`` default
      ``retryable=False``.
    - **Catch-and-rewrap of an unclassified driver exception** at the query
      boundary. Here the SDK has *not* established what failed — a transient
      source-side condition (concurrent DDL, lock contention, a dropped
      connection) is wrapped identically to a permanent one. Those sites pass
      ``retryable=True`` explicitly, which does not assert "this will succeed on
      retry"; it declines to override the activity's own declared Temporal retry
      policy for an error we never classified. Asserting ``retryable=False``
      there marks the failure ``non_retryable`` on the wire and makes the
      activity's declared ``maximum_attempts`` dead code (CONAT-747).

    Errors that *are* classified never reach either site — the enclosing
    ``except AppError: raise`` clauses re-raise them with their own retryability.
    """

    code: ClassVar[str] = "INTERNAL_SQL_PANDAS"
    message: str = "Error reading data from SQL into a pandas DataFrame"
    component: str | None = "sql_pandas"


@dataclass(kw_only=True)
class AbstractClientLoadError(UnimplementedError):
    """load() called on a ClientInterface subclass that has not implemented it."""

    code: ClassVar[str] = "UNIMPLEMENTED_CLIENT_LOAD"
    message: str = "load method is not implemented"
