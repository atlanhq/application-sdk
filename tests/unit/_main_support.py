"""Shared fakes and Temporal-config helpers for the run-mode tests of main.

``test_main_worker_mode.py``, ``test_main_handler_mode.py`` and
``test_main_combined_mode.py`` build their fake App class, async context
managers and non-default Temporal config from these.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest import mock
from unittest.mock import AsyncMock, patch

from application_sdk.main import AppConfig, _WorkerRuntime


def _make_async_cm() -> AsyncMock:
    """Return an AsyncMock that works as an `async with` context manager."""
    cm = AsyncMock()
    cm.__aenter__ = AsyncMock(return_value=cm)
    cm.__aexit__ = AsyncMock(return_value=None)
    return cm


@contextmanager
def _shutdown_wait_returns_at_once() -> Iterator[None]:
    """Make each ``_WorkerRuntime``'s own shutdown wait return immediately.

    The run modes block on ``shutdown_event.wait()``. Stubbing that one
    instance's ``wait`` lets them run the worker once and return, where
    patching ``asyncio.Event.wait`` on the class would also short-circuit every
    other waiter (the supervisor's poll-state observer, for one) and hide
    coordination regressions. The event itself stays unset, so code that reads
    ``is_set()`` sees no shutdown request.
    """
    original_init = _WorkerRuntime.__init__

    def init(self: _WorkerRuntime, *args: Any, **kwargs: Any) -> None:
        original_init(self, *args, **kwargs)
        self.shutdown_event.wait = AsyncMock(return_value=True)  # type: ignore[method-assign]

    with patch.object(_WorkerRuntime, "__init__", init):
        yield


def _fake_app_class() -> mock.MagicMock:
    """Build a fake App class with attributes the run modes read."""
    cls = mock.MagicMock()
    cls._app_name = "fake-app"
    cls._app_version = "1.0.0"
    cls.__name__ = "FakeApp"
    cls.__module__ = "fake_pkg.fake_app"
    return cls


_ACQUIRED_TOKEN = "api-key-xyz"


def _non_default_temporal_config(mode: str, *, auth_enabled: bool) -> AppConfig:
    """An AppConfig whose every Temporal connection field differs from its default.

    A connection kwarg that main.py drops or hardcodes back to its default
    (namespace "default", TLS off, no api_key) then fails the call assertion.
    """
    auth: dict[str, Any] = (
        {
            "auth_enabled": True,
            "auth_client_id": "cid",
            "auth_client_secret": "csec",
            "auth_token_url": "https://example.com/token",
            "auth_base_url": "https://example.com",
        }
        if auth_enabled
        else {}
    )
    return AppConfig(
        mode=mode,
        app_module="pkg:FakeApp",
        temporal_host="temporal.example.test:7233",
        temporal_namespace="tenant-namespace",
        tls_enabled=True,
        tls_server_root_ca_cert_path="/certs/ca.pem",
        tls_client_cert_path="/certs/client.pem",
        tls_client_private_key_path="/certs/client.key",
        tls_domain="temporal.example.test",
        enable_temporal_core_metrics=False,
        prometheus_bind_address="0.0.0.0:9999",
        **auth,
    )


def _assert_client_built_from_non_default_config(
    create_client: AsyncMock, *, data_converter: Any, api_key: str | None
) -> None:
    """The Temporal client was built once, from every field of
    ``_non_default_temporal_config`` plus the app's converter and the token."""
    assert data_converter is not None
    create_client.assert_awaited_once_with(
        "temporal.example.test:7233",
        "tenant-namespace",
        data_converter=data_converter,
        api_key=api_key,
        tls_enabled=True,
        tls_server_root_ca_cert_path="/certs/ca.pem",
        tls_client_cert_path="/certs/client.pem",
        tls_client_private_key_path="/certs/client.key",
        tls_domain="temporal.example.test",
        enable_prometheus=False,
        prometheus_bind_address="0.0.0.0:9999",
    )
