"""The two old-path shims, ``clients.ssl_utils`` and ``storage._obstore_config``.

Each deprecated name still resolves, to the very object at its new home, and
warns; the names kept on purpose do not warn; and the stdlib modules and private
helpers the shims used to bind are gone.
"""

from __future__ import annotations

import importlib
import subprocess
import sys
import warnings

import pytest

_SSL_SHIM = "application_sdk.clients.ssl_utils"
_SSL_HOME = "application_sdk.common.ssl_utils"
_OBSTORE_SHIM = "application_sdk.storage._obstore_config"
_OBSTORE_HOME = "application_sdk._obstore_config"

_DEPRECATED: list[tuple[str, str, str, str]] = (
    [
        (_SSL_SHIM, name, _SSL_HOME, name)
        for name in (
            "CERT_FILE_EXTENSIONS",
            "SSL_CERT_DIR",
            "get_certificate_files",
            "get_custom_ca_cert_bytes",
            "get_ssl_cert_dir",
            "logger",
        )
    ]
    + [
        (_SSL_SHIM, "get_logger", "application_sdk.common.logger", "get_logger"),
        (
            _OBSTORE_SHIM,
            "get_logger",
            "application_sdk.observability.logger_adaptor",
            "get_logger",
        ),
    ]
    + [
        (_OBSTORE_SHIM, name, _OBSTORE_HOME, name)
        for name in (
            "AzureStoreSettings",
            "GCSStoreSettings",
            "S3StoreSettings",
            "build_azure_store",
            "build_gcs_store",
            "build_s3_store",
            "log_obstore_config",
            "logger",
            "make_azure_store",
            "make_gcs_store",
            "make_s3_store",
            "obstore_client_options",
            "obstore_retry_config",
        )
    ]
)


@pytest.mark.parametrize(
    ("shim", "name", "home", "attr"),
    _DEPRECATED,
    ids=[f"{s.rsplit('.', 1)[-1]}.{n}" for s, n, _, _ in _DEPRECATED],
)
def test_deprecated_name_warns_and_is_the_same_object(
    shim: str, name: str, home: str, attr: str
) -> None:
    module = importlib.import_module(shim)
    with pytest.warns(DeprecationWarning, match=rf"^{name} is deprecated;.*v4\.0\.0"):
        value = getattr(module, name)
    assert value is getattr(importlib.import_module(home), attr)


@pytest.mark.parametrize(
    "name", ["get_ssl_context", "create_ssl_context_with_custom_certs"]
)
def test_ssl_names_the_clients_package_exports_do_not_warn(name: str) -> None:
    """``application_sdk.clients`` exports these two, so they stay plain
    re-exports: a deprecated alias would make B001 flag the package import."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        shim = importlib.import_module(_SSL_SHIM)
        clients = importlib.import_module("application_sdk.clients")
        value = getattr(shim, name)
    assert value is getattr(importlib.import_module(_SSL_HOME), name)
    assert getattr(clients, name) is value


@pytest.mark.parametrize(
    "name",
    ["os", "ssl", "functools", "_get_default_ca_bundle_path", "_read_default_ca_certs"],
)
def test_ssl_shim_no_longer_binds_stdlib_or_private_names(name: str) -> None:
    with pytest.raises(AttributeError):
        getattr(importlib.import_module(_SSL_SHIM), name)


@pytest.mark.parametrize("shim", [_SSL_SHIM, _OBSTORE_SHIM])
@pytest.mark.parametrize("name", ["get_logger", "logger"])
def test_logger_notices_point_at_the_api_safe_get_logger(shim: str, name: str) -> None:
    """The notice must name a module the API-only wheel ships:
    ``application_sdk.common.logger``, not ``observability.logger_adaptor``."""
    module = importlib.import_module(shim)
    with pytest.warns(DeprecationWarning) as record:
        getattr(module, name)
    message = str(record[0].message)
    assert "application_sdk.common.logger.get_logger" in message
    assert "observability.logger_adaptor" not in message


@pytest.mark.parametrize("shim", [_SSL_SHIM, _OBSTORE_SHIM])
def test_importing_a_shim_does_not_warn(shim: str) -> None:
    """Only access warns: a bare import (and the package ``__init__`` that
    imports ``get_ssl_context`` through the clients shim) stays silent."""
    result = subprocess.run(
        [sys.executable, "-W", "error::DeprecationWarning", "-c", f"import {shim}"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
