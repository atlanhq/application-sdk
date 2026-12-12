"""The SDK clients' ``load()`` signatures against ``ClientInterface.load``.

``ClientInterface.load`` used to be ``(*args, **kwargs)``, which hid three
different credential contracts in its subclasses. It now names the one
argument, ``credentials``. The SDK subclasses that can match it exactly do;
``BaseClient`` (``load(self, **kwargs)``) and the SQL clients (``credentials``
required) keep their shapes until v4.0.0, because narrowing either would make
the connector overrides written against them fail a type check.
"""

import inspect

import pytest

import application_sdk.clients.azure.client  # noqa: F401 — registers AzureClient
import application_sdk.clients.base  # noqa: F401 — registers BaseClient
import application_sdk.clients.sql  # noqa: F401 — registers the SQL clients
from application_sdk.clients._interface import ClientInterface
from application_sdk.clients.azure.client import AzureClient
from application_sdk.clients.base import BaseClient
from application_sdk.clients.sql import AsyncBaseSQLClient, BaseSQLClient

#: SDK clients whose ``load`` still requires ``credentials``; drop each at v4.0.0.
_REQUIRED_CREDENTIALS_UNTIL_V4 = {BaseSQLClient, AsyncBaseSQLClient}
#: SDK clients whose ``load`` is still ``(self, **kwargs)``; drop at v4.0.0.
_KWARGS_ONLY_UNTIL_V4 = {BaseClient}
_NOT_YET_CONFORMING = _REQUIRED_CREDENTIALS_UNTIL_V4 | _KWARGS_ONLY_UNTIL_V4


def _sdk_subclasses() -> list[type[ClientInterface]]:
    """Every ``ClientInterface`` subclass defined in ``application_sdk``."""
    found: list[type[ClientInterface]] = []
    pending = list(ClientInterface.__subclasses__())
    while pending:
        cls = pending.pop()
        pending.extend(cls.__subclasses__())
        if cls.__module__.startswith("application_sdk.") and cls not in found:
            found.append(cls)
    return found


def _named(cls: type[ClientInterface]) -> list[inspect.Parameter]:
    """``load``'s parameters after ``self``, without the deprecated catch-alls."""
    params = list(inspect.signature(cls.load).parameters.values())[1:]
    return [
        p
        for p in params
        if p.kind
        not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
    ]


def test_the_walk_finds_every_known_sdk_client() -> None:
    """Guards the tests below against passing on an empty or partial list."""
    assert {BaseClient, BaseSQLClient, AsyncBaseSQLClient, AzureClient} <= set(
        _sdk_subclasses()
    )


def test_base_load_names_optional_credentials() -> None:
    (credentials,) = _named(ClientInterface)
    assert credentials.name == "credentials"
    assert credentials.default is None
    assert credentials.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD


@pytest.mark.parametrize(
    "cls",
    [c for c in _sdk_subclasses() if c not in _NOT_YET_CONFORMING],
    ids=lambda c: c.__qualname__,
)
def test_load_takes_the_base_credentials_contract(cls: type[ClientInterface]) -> None:
    """``credentials`` alone, optional, as the base declares it."""
    assert [(p.name, p.default, p.kind) for p in _named(cls)] == [
        (p.name, p.default, p.kind) for p in _named(ClientInterface)
    ]


def test_every_sdk_client_is_either_conforming_or_listed() -> None:
    """A new SDK client must take the base contract, not join the v4 lists."""
    conforming = [c for c in _sdk_subclasses() if c not in _NOT_YET_CONFORMING]
    assert AzureClient in conforming
    assert set(_sdk_subclasses()) - set(conforming) == _NOT_YET_CONFORMING


def test_base_client_load_takes_keywords_only_until_v4() -> None:
    """Callers' ``load(credentials=...)`` binds; a positional call never did."""
    params = list(inspect.signature(BaseClient.load).parameters.values())[1:]
    assert [(p.name, p.kind) for p in params] == [
        ("kwargs", inspect.Parameter.VAR_KEYWORD)
    ]


@pytest.mark.parametrize(
    "cls", sorted(_REQUIRED_CREDENTIALS_UNTIL_V4, key=lambda c: c.__name__)
)
def test_sql_load_takes_credentials_alone(cls: type[ClientInterface]) -> None:
    """Required for now, but the same single, positional-or-keyword argument."""
    (credentials,) = _named(cls)
    assert credentials.name == "credentials"
    assert credentials.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD


async def test_base_client_load_still_raises_until_overridden() -> None:
    from application_sdk.clients.sql_errors import AbstractClientLoadError

    class _Unimplemented(BaseClient):
        pass

    with pytest.raises(AbstractClientLoadError):
        await _Unimplemented().load(credentials={})
