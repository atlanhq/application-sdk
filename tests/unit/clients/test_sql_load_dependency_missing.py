"""``load()`` types a missing package or unknown dialect as a packaging mistake.

Before FND-5469 a missing ``[sql]`` extra, a missing driver and a typo'd
dialect all surfaced as ``INTERNAL_SQL_CLIENT_CONNECT`` ("failed to connect for
an unclassified reason"), sending the author to check host, firewall and
credentials. Each case here blocks the import for real (a ``None`` entry in
``sys.modules`` makes ``import`` raise ``ModuleNotFoundError``) and lets the
real ``create_engine`` run, so the test exercises the path an author hits.
Nothing connects: each failure happens before a socket is opened.
"""

from __future__ import annotations

import sys

import pytest

from application_sdk.clients.models import DatabaseConfig
from application_sdk.clients.sql import AsyncBaseSQLClient, BaseSQLClient
from application_sdk.clients.sql_errors import SqlClientDependencyMissingError
from application_sdk.errors.categories import Audience, FailureCategory

_PASSWORD = "hunter2-not-a-real-secret"


def _client(
    cls: type[BaseSQLClient] | type[AsyncBaseSQLClient], url: str
) -> BaseSQLClient | AsyncBaseSQLClient:
    client = cls()
    client.DB_CONFIG = DatabaseConfig(
        template="unused://{username}", required=["username"], connect_args={}
    )
    client.get_sqlalchemy_connection_string = lambda: url  # type: ignore[method-assign]
    return client


def _block(monkeypatch: pytest.MonkeyPatch, module: str) -> None:
    """Make ``import <module>`` (and its submodules) fail as if not installed."""
    for name in [m for m in sys.modules if m == module or m.startswith(module + ".")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, module, None)


async def _load_error(
    client: BaseSQLClient | AsyncBaseSQLClient,
) -> SqlClientDependencyMissingError:
    with pytest.raises(SqlClientDependencyMissingError) as info:
        await client.load({"username": "svc", "password": _PASSWORD})
    return info.value


def _assert_packaging_error(err: SqlClientDependencyMissingError) -> None:
    assert err.code == "PRECONDITION_SQL_CLIENT_DEPENDENCY_MISSING"
    assert err.category is FailureCategory.PRECONDITION
    assert err.audience is Audience.APP_OWNER
    assert err.effective_retryable is False
    assert _PASSWORD not in err.message


_CLIENTS = [
    pytest.param(BaseSQLClient, id="sync"),
    pytest.param(AsyncBaseSQLClient, id="async"),
]


@pytest.mark.parametrize("cls", _CLIENTS)
async def test_missing_sql_extra_names_sqlalchemy_and_the_extra(
    cls: type[BaseSQLClient] | type[AsyncBaseSQLClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(cls, f"postgresql+psycopg://svc:{_PASSWORD}@db.invalid/x")
    _block(monkeypatch, "sqlalchemy")

    err = await _load_error(client)

    _assert_packaging_error(err)
    assert err.missing_module == "sqlalchemy"
    assert "'sqlalchemy'" in err.message
    assert "atlan-application-sdk[sql]" in err.message


@pytest.mark.parametrize("cls", _CLIENTS)
async def test_missing_driver_names_the_driver_and_the_extra(
    cls: type[BaseSQLClient] | type[AsyncBaseSQLClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(cls, f"postgresql+psycopg://svc:{_PASSWORD}@db.invalid/x")
    _block(monkeypatch, "psycopg")

    err = await _load_error(client)

    _assert_packaging_error(err)
    assert err.missing_module == "psycopg"
    assert "'psycopg'" in err.message
    assert "atlan-application-sdk[sql]" in err.message


@pytest.mark.parametrize("cls", _CLIENTS)
async def test_unknown_dialect_names_the_dialect(
    cls: type[BaseSQLClient] | type[AsyncBaseSQLClient],
) -> None:
    client = _client(cls, f"postgresqll://svc:{_PASSWORD}@db.invalid/x")

    err = await _load_error(client)

    _assert_packaging_error(err)
    assert err.missing_module is None
    assert "postgresqll" in err.message
    assert "DB_CONFIG.template" in err.message


@pytest.mark.parametrize("cls", _CLIENTS)
async def test_import_error_without_a_module_name_is_still_a_packaging_error(
    cls: type[BaseSQLClient] | type[AsyncBaseSQLClient],
) -> None:
    """An ``ImportError`` with no ``name`` keeps its text and names the extra."""
    client = _client(cls, f"postgresql+psycopg://svc:{_PASSWORD}@db.invalid/x")

    def _raise() -> str:
        raise ImportError("cannot load the native driver library")

    client.get_sqlalchemy_connection_string = _raise  # type: ignore[method-assign]

    err = await _load_error(client)

    _assert_packaging_error(err)
    assert err.missing_module is None
    assert "cannot load the native driver library" in err.message
    assert "atlan-application-sdk[sql]" in err.message
