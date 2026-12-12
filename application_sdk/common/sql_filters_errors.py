"""Typed error leaves for the SQL filters module."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from application_sdk.errors.leaves import (
    InternalError,
    InvalidInputError,
    InvalidInputValueError,
)

__all__ = [
    "DuplicateSqlQueryKeyError",
    "InvalidSqlFilterError",
    "InvalidSqlFilterValueError",
]


@dataclass(kw_only=True)
class InvalidSqlFilterError(InvalidInputError):
    """Filter input could not be parsed as valid JSON."""

    code: ClassVar[str] = "INVALID_INPUT_SQL_FILTER_JSON"
    message: str = "Invalid filter JSON"
    field: str | None = "filter"


@dataclass(kw_only=True)
class InvalidSqlFilterValueError(InvalidInputValueError):
    """A filter value was refused before SQL substitution on a raw-dict path.

    Raised by ``prepare_query``, ``prepare_filters`` and
    ``get_database_names`` when a filter fails the SQL deny-list or the
    regex-structure check. The value is the customer's own configuration, so
    the audience is ``USER``. Still a ``ValueError`` so callers that guarded
    the earlier bare ``ValueError`` keep working. The message names the
    problem, never the value.
    """

    code: ClassVar[str] = "INVALID_INPUT_SQL_FILTER_VALUE"
    message: str = "Filter value rejected"
    field: str | None = "filter"


@dataclass(kw_only=True)
class DuplicateSqlQueryKeyError(InternalError, ValueError):
    """Two ``.sql`` files under one ``read_sql_files`` directory map to one key.

    ``read_sql_files`` keys each query by its upper-cased file name without
    the extension, so ``a/fetch.sql`` and ``b/FETCH.sql`` both become
    ``FETCH``. Loading both would keep whichever file was read last, which
    depends on the filesystem. The files ship with the app, so the app team
    must rename one or split them into separate directories. Still a
    ``ValueError`` so callers can catch it without importing the SDK's error
    hierarchy.
    """

    code: ClassVar[str] = "INTERNAL_DUPLICATE_SQL_QUERY_KEY"
    message: str = "Two SQL files map to the same query key"
