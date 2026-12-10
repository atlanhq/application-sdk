"""Unit tests for the main entry point: AppConfig, argument parsing,
``main()`` and ``run_main``, signal, loop-exception and excepthook handlers,
observability flush, CLI startup errors and the inline-import safety net.

The run modes live beside it in ``test_main_<mode>_mode.py``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
from typing import Any
from unittest import mock
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from application_sdk.main import (
    AppConfig,
    _derive_service_name,
    _flush_observability,
    _install_excepthook,
    _install_graceful_signal_handlers,
    _log_process_memory_baseline,
    _loop_exception_handler,
    _parse_workflow_max_timeout_hours,
    main,
    parse_args,
    run_main,
)
from application_sdk.main_errors import (
    MissingAppModuleError,
    MultiAppModuleError,
    UnknownModeError,
)
from tests.unit.private_stdlib import private_stdlib


class TestDeriveServiceName:
    """Tests for _derive_service_name()."""

    def test_pascal_case_to_kebab(self) -> None:
        result = _derive_service_name("my_package.apps:MyAppExtractor")
        assert result == "my-app-extractor"

    def test_single_word(self) -> None:
        result = _derive_service_name("pkg:Greeter")
        assert result == "greeter"

    def test_no_colon_returns_fallback(self) -> None:
        result = _derive_service_name("my_package.apps")
        assert result == "application-sdk"

    def test_consecutive_uppercase(self) -> None:
        result = _derive_service_name("pkg:SQLExtractor")
        assert result == "sql-extractor"

    def test_openapi_consecutive_uppercase(self) -> None:
        result = _derive_service_name("app.connector:OpenAPIConnector")
        assert result == "open-api-connector"

    def test_empty_string_returns_fallback(self) -> None:
        result = _derive_service_name("")
        assert result == "application-sdk"


class TestAppConfigFromArgsAndEnv:
    """Tests for AppConfig.from_args_and_env()."""

    def _make_args(self, **kwargs: object) -> argparse.Namespace:
        defaults = {
            "mode": None,
            "app": None,
            "handler": None,
            "temporal_host": None,
            "temporal_namespace": None,
            "task_queue": None,
            "handler_host": None,
            "handler_port": None,
            "log_level": None,
            "service_name": None,
        }
        defaults.update(kwargs)
        return argparse.Namespace(**defaults)

    def test_mode_from_args(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ATLAN_APP_MODE", raising=False)
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        args = self._make_args(mode="worker", app="pkg:App")
        config = AppConfig.from_args_and_env(args)
        assert config.mode == "worker"

    def test_mode_from_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ATLAN_APP_MODE", "handler")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.mode == "handler"

    def test_empty_env_values_keep_their_defaults(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """FND-5223: an empty value used to replace the default."""
        monkeypatch.setenv("ATLAN_APP_MODE", "handler")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        for key in (
            "ATLAN_TEMPORAL_NAMESPACE",
            "ATLAN_HANDLER_HOST",
            "ATLAN_LOG_LEVEL",
        ):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("ATLAN_WORKFLOW_NAMESPACE", "")
        monkeypatch.setenv("ATLAN_APP_HTTP_HOST", " ")
        monkeypatch.setenv("LOG_LEVEL", "")
        config = AppConfig.from_args_and_env(self._make_args())
        assert config.temporal_namespace == "default"
        assert config.handler_host == "0.0.0.0"
        assert config.log_level == "INFO"

    def test_app_module_from_args(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ATLAN_APP_MODULE", raising=False)
        monkeypatch.setenv("ATLAN_APP_MODE", "worker")
        args = self._make_args(mode="worker", app="my_pkg.apps:MyApp")
        config = AppConfig.from_args_and_env(args)
        assert config.app_module == "my_pkg.apps:MyApp"

    def test_app_module_from_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ATLAN_APP_MODULE", "env_pkg:EnvApp")
        monkeypatch.setenv("ATLAN_APP_MODE", "worker")
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.app_module == "env_pkg:EnvApp"

    def test_legacy_application_mode_local_defaults_combined(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ATLAN_APP_MODE", raising=False)
        monkeypatch.setenv("APPLICATION_MODE", "LOCAL")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        config = AppConfig.from_args_and_env(self._make_args())
        assert config.mode == "combined"

    def test_legacy_application_mode_worker(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ATLAN_APP_MODE", raising=False)
        monkeypatch.setenv("APPLICATION_MODE", "WORKER")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        config = AppConfig.from_args_and_env(self._make_args())
        assert config.mode == "worker"

    def test_legacy_application_mode_server(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ATLAN_APP_MODE", raising=False)
        monkeypatch.setenv("APPLICATION_MODE", "SERVER")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        config = AppConfig.from_args_and_env(self._make_args())
        assert config.mode == "handler"

    def test_legacy_application_mode_unset_defaults_combined(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ATLAN_APP_MODE", raising=False)
        monkeypatch.delenv("APPLICATION_MODE", raising=False)
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        # With neither var set the fallback resolves to "combined"
        config = AppConfig.from_args_and_env(self._make_args())
        assert config.mode == "combined"

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("worker", "worker"),
            (" Server ", "handler"),
            ("local", "combined"),
            ("combined", "combined"),
            ("HANDLER", "handler"),
        ],
    )
    def test_legacy_application_mode_is_case_insensitive_and_accepts_v3_names(
        self, monkeypatch: pytest.MonkeyPatch, value: str, expected: str
    ) -> None:
        monkeypatch.delenv("ATLAN_APP_MODE", raising=False)
        monkeypatch.setenv("APPLICATION_MODE", value)
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        config = AppConfig.from_args_and_env(self._make_args())
        assert config.mode == expected

    def test_unrecognised_legacy_application_mode_warns_and_runs_combined(
        self, monkeypatch: pytest.MonkeyPatch, loguru_capture: list[dict]
    ) -> None:
        monkeypatch.delenv("ATLAN_APP_MODE", raising=False)
        monkeypatch.setenv("APPLICATION_MODE", "bogus")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        config = AppConfig.from_args_and_env(self._make_args())
        assert config.mode == "combined"
        warnings = [r for r in loguru_capture if r["level"].name == "WARNING"]
        assert any("APPLICATION_MODE='bogus'" in r["message"] for r in warnings)

    def test_recognised_legacy_application_mode_does_not_warn(
        self, monkeypatch: pytest.MonkeyPatch, loguru_capture: list[dict]
    ) -> None:
        monkeypatch.delenv("ATLAN_APP_MODE", raising=False)
        monkeypatch.setenv("APPLICATION_MODE", "WORKER")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        AppConfig.from_args_and_env(self._make_args())
        assert not any("APPLICATION_MODE" in r["message"] for r in loguru_capture)

    def test_atlan_app_mode_takes_precedence(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_APP_MODE", "handler")
        monkeypatch.setenv("APPLICATION_MODE", "WORKER")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        config = AppConfig.from_args_and_env(self._make_args())
        assert config.mode == "handler"

    def test_missing_app_module_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ATLAN_APP_MODULE", raising=False)
        monkeypatch.setenv("ATLAN_APP_MODE", "worker")
        args = self._make_args(mode="worker")
        with pytest.raises(MissingAppModuleError) as exc_info:
            AppConfig.from_args_and_env(args)
        assert exc_info.value.code == "INVALID_INPUT_APP_MODULE_MISSING"

    def test_app_module_parsed_from_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ATLAN_APP_MODE", "worker")
        monkeypatch.setenv("ATLAN_APP_MODULE", "app.primary:PrimaryApp")
        config = AppConfig.from_args_and_env(self._make_args())
        assert config.app_module == "app.primary:PrimaryApp"

    def test_single_app_module_is_stripped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_APP_MODE", "worker")
        monkeypatch.setenv("ATLAN_APP_MODULE", "  app.main:MyApp  ")
        config = AppConfig.from_args_and_env(self._make_args())
        assert config.app_module == "app.main:MyApp"

    def test_temporal_host_from_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ATLAN_APP_MODE", "worker")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.setenv("ATLAN_TEMPORAL_HOST", "temporal.prod:7233")
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.temporal_host == "temporal.prod:7233"

    @pytest.mark.parametrize(
        ("flag", "atlan_env"),
        [
            (None, None),
            ("flag-name", None),
            (None, "env-name"),
            ("flag-name", "env-name"),
        ],
    )
    def test_service_name_is_the_name_telemetry_carries(
        self,
        monkeypatch: pytest.MonkeyPatch,
        flag: str | None,
        atlan_env: str | None,
    ) -> None:
        """``service_name`` is the OTel resource's ``service.name``, whatever
        ``--service-name``, ``ATLAN_SERVICE_NAME`` or the ``--app`` class say.
        Those never reached telemetry, so the startup log line printed a name
        no trace, metric or log carried (FND-6142)."""
        from application_sdk.observability.utils import build_otel_resource

        monkeypatch.setenv("ATLAN_APP_MODE", "worker")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:MyApp")
        if atlan_env is None:
            monkeypatch.delenv("ATLAN_SERVICE_NAME", raising=False)
        else:
            monkeypatch.setenv("ATLAN_SERVICE_NAME", atlan_env)
        config = AppConfig.from_args_and_env(self._make_args(service_name=flag))

        resource_name = build_otel_resource().attributes["service.name"]
        assert config.service_name == resource_name
        assert config.service_name not in {"flag-name", "env-name", "my-app"}

    def test_service_name_follows_a_resource_attribute_override(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``service.name`` in ``OTEL_RESOURCE_ATTRIBUTES`` wins on the OTel
        resource, so ``service_name`` reports it too, not ``OTEL_SERVICE_NAME``."""
        from application_sdk.observability.utils import build_otel_resource

        monkeypatch.setenv("ATLAN_APP_MODE", "worker")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:MyApp")
        monkeypatch.setattr(
            "application_sdk.observability.utils.OTEL_RESOURCE_ATTRIBUTES",
            "deployment.environment=test,service.name=custom-name",
        )
        config = AppConfig.from_args_and_env(self._make_args())

        assert config.service_name == "custom-name"
        assert build_otel_resource().attributes["service.name"] == "custom-name"

    def test_service_name_flag_warns_that_it_is_ignored(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_APP_MODE", "worker")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:MyApp")
        with patch("application_sdk.main.logger") as mock_logger:
            AppConfig.from_args_and_env(self._make_args(service_name="flag-name"))
        (fmt, *_), _ = mock_logger.warning.call_args
        assert "--service-name is ignored" in fmt
        assert "OTEL_SERVICE_NAME" in fmt

    def test_no_service_name_warning_without_the_flag(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_APP_MODE", "worker")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:MyApp")
        with patch("application_sdk.main.logger") as mock_logger:
            AppConfig.from_args_and_env(self._make_args())
        mock_logger.warning.assert_not_called()

    def test_default_temporal_host(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ATLAN_APP_MODE", "worker")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.delenv("ATLAN_TEMPORAL_HOST", raising=False)
        monkeypatch.delenv("ATLAN_WORKFLOW_HOST", raising=False)
        monkeypatch.delenv("ATLAN_WORKFLOW_PORT", raising=False)
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.temporal_host == "localhost:7233"

    def test_default_handler_port(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ATLAN_APP_MODE", "handler")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.delenv("ATLAN_HANDLER_PORT", raising=False)
        monkeypatch.delenv("ATLAN_APP_HTTP_PORT", raising=False)
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.handler_port == 8000

    # --- v2 environment variable fallback tests ---

    def test_v2_temporal_host_and_port(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.delenv("ATLAN_TEMPORAL_HOST", raising=False)
        monkeypatch.setenv("ATLAN_WORKFLOW_HOST", "temporal-internal.svc")
        monkeypatch.setenv("ATLAN_WORKFLOW_PORT", "7236")
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.temporal_host == "temporal-internal.svc:7236"

    def test_v2_temporal_host_default_port(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.delenv("ATLAN_TEMPORAL_HOST", raising=False)
        monkeypatch.delenv("ATLAN_WORKFLOW_PORT", raising=False)
        monkeypatch.setenv("ATLAN_WORKFLOW_HOST", "temporal-internal.svc")
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.temporal_host == "temporal-internal.svc:7233"

    def test_v3_temporal_host_takes_precedence_over_v2(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.setenv("ATLAN_TEMPORAL_HOST", "v3-host:7233")
        monkeypatch.setenv("ATLAN_WORKFLOW_HOST", "v2-host")
        monkeypatch.setenv("ATLAN_WORKFLOW_PORT", "7236")
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.temporal_host == "v3-host:7233"

    def test_v2_temporal_namespace(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.delenv("ATLAN_TEMPORAL_NAMESPACE", raising=False)
        monkeypatch.setenv("ATLAN_WORKFLOW_NAMESPACE", "production")
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.temporal_namespace == "production"

    def test_v2_handler_host(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.delenv("ATLAN_HANDLER_HOST", raising=False)
        monkeypatch.setenv("ATLAN_APP_HTTP_HOST", "1.2.3.4")
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.handler_host == "1.2.3.4"

    def test_v2_handler_port(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.delenv("ATLAN_HANDLER_PORT", raising=False)
        monkeypatch.setenv("ATLAN_APP_HTTP_PORT", "9000")
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.handler_port == 9000

    def test_v2_log_level(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.delenv("ATLAN_LOG_LEVEL", raising=False)
        monkeypatch.setenv("LOG_LEVEL", "DEBUG")
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.log_level == "DEBUG"

    def test_v3_log_level_takes_precedence_over_v2(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.setenv("ATLAN_LOG_LEVEL", "WARNING")
        monkeypatch.setenv("LOG_LEVEL", "DEBUG")
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.log_level == "WARNING"

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("WARN", "WARNING"),
            ("fatal", "CRITICAL"),
            ("TRACE", "INFO"),
            ("bogus", "INFO"),
        ],
    )
    def test_env_log_level_is_normalised_like_the_sdk_logger(
        self, monkeypatch: pytest.MonkeyPatch, value: str, expected: str
    ) -> None:
        """FND-6143: Uvicorn has no ``warn`` level, so the raw value used to
        fail in Uvicorn; it now resolves as ``constants.LOG_LEVEL`` does."""
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.setenv("ATLAN_LOG_LEVEL", value)
        config = AppConfig.from_args_and_env(self._make_args())
        assert config.log_level == expected

    def test_v2_temporal_tls_enabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Customer chart predating the v3 rename still sets the v2 name —
        # the SDK should pick it up so the deployment doesn't have to be
        # hand-edited on SDK upgrade.
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.delenv("ATLAN_TEMPORAL_TLS_ENABLED", raising=False)
        monkeypatch.setenv("ATLAN_WORKFLOW_TLS_ENABLED", "true")
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.tls_enabled is True

    def test_v3_temporal_tls_enabled_takes_precedence_over_v2(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Explicit v3 setting wins even when a stale v2 value is left in the
        # environment — crucially including the v3=false case, so a customer
        # migrating TLS-on → TLS-off can flip without first scrubbing the v2
        # var from their chart.
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.setenv("ATLAN_TEMPORAL_TLS_ENABLED", "false")
        monkeypatch.setenv("ATLAN_WORKFLOW_TLS_ENABLED", "true")
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.tls_enabled is False

    def test_temporal_tls_defaults_to_false_when_neither_set(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.delenv("ATLAN_TEMPORAL_TLS_ENABLED", raising=False)
        monkeypatch.delenv("ATLAN_WORKFLOW_TLS_ENABLED", raising=False)
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.tls_enabled is False

    def test_task_queue_derived_from_app_module(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:MyConnector")
        monkeypatch.delenv("ATLAN_TASK_QUEUE", raising=False)
        monkeypatch.delenv("ATLAN_APPLICATION_NAME", raising=False)
        monkeypatch.delenv("ATLAN_DEPLOYMENT_NAME", raising=False)
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.task_queue == "my-connector-queue"

    def test_task_queue_from_application_and_deployment_name(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_APP_MODULE", "app.connector:OpenAPIConnector")
        monkeypatch.setenv("ATLAN_APPLICATION_NAME", "openapi")
        monkeypatch.setenv("ATLAN_DEPLOYMENT_NAME", "production")
        monkeypatch.delenv("ATLAN_TASK_QUEUE", raising=False)
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.task_queue == "atlan-openapi-production"

    def test_task_queue_from_application_name_only(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_APP_MODULE", "app.connector:OpenAPIConnector")
        monkeypatch.setenv("ATLAN_APPLICATION_NAME", "openapi")
        monkeypatch.delenv("ATLAN_DEPLOYMENT_NAME", raising=False)
        monkeypatch.delenv("ATLAN_TASK_QUEUE", raising=False)
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.task_queue == "openapi"

    def test_task_queue_explicit_overrides_derived(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:MyConnector")
        monkeypatch.setenv("ATLAN_TASK_QUEUE", "custom-queue")
        args = self._make_args()
        config = AppConfig.from_args_and_env(args)
        assert config.task_queue == "custom-queue"


class TestParseWorkflowMaxTimeoutHours:
    """Tests for _parse_workflow_max_timeout_hours()."""

    def test_positive_value_returned(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A positive env var value is returned as-is."""
        monkeypatch.setenv("ATLAN_WORKFLOW_MAX_TIMEOUT_HOURS", "4")
        assert _parse_workflow_max_timeout_hours() == 4

    def test_zero_returns_none_silently(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Zero is treated as unset — returns None without a warning."""
        monkeypatch.setenv("ATLAN_WORKFLOW_MAX_TIMEOUT_HOURS", "0")
        with patch("application_sdk.main.logger") as mock_log:
            result = _parse_workflow_max_timeout_hours()
        assert result is None
        mock_log.warning.assert_not_called()

    def test_negative_returns_none_and_warns(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A negative value returns None and emits a warning."""
        monkeypatch.setenv("ATLAN_WORKFLOW_MAX_TIMEOUT_HOURS", "-5")
        with patch("application_sdk.main.logger") as mock_log:
            result = _parse_workflow_max_timeout_hours()
        assert result is None
        mock_log.warning.assert_called_once()
        assert "ATLAN_WORKFLOW_MAX_TIMEOUT_HOURS" in mock_log.warning.call_args[0][0]

    def test_unset_returns_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Unset env var returns None."""
        monkeypatch.delenv("ATLAN_WORKFLOW_MAX_TIMEOUT_HOURS", raising=False)
        assert _parse_workflow_max_timeout_hours() is None


class TestRunMain:
    """Tests for run_main()."""

    def test_unknown_mode_raises_value_error(self) -> None:
        config = AppConfig(mode="invalid", app_module="pkg:App")
        with pytest.raises(UnknownModeError) as exc_info:
            run_main(config)
        assert exc_info.value.code == "INVALID_INPUT_MODE"
        assert exc_info.value.received_mode == "invalid"

    def test_worker_mode_calls_asyncio_run(self) -> None:
        config = AppConfig(mode="worker", app_module="pkg:App")
        with (
            private_stdlib("application_sdk.main", "asyncio") as local_asyncio,
            mock.patch.object(local_asyncio, "run") as mock_run,
        ):
            with mock.patch("application_sdk.main.run_worker_mode") as mode:
                mock_run.side_effect = lambda coro: None
                run_main(config)
                mock_run.assert_called_once()
                mode.assert_called_once_with(config, bound_post_drain_exit=True)

    def test_handler_mode_calls_run_handler_mode(self) -> None:
        config = AppConfig(mode="handler", app_module="pkg:App")
        with mock.patch("application_sdk.main.run_handler_mode") as mock_handler:
            run_main(config)
            mock_handler.assert_called_once_with(config)

    def test_bootstraps_tracer_provider_when_traces_enabled(self) -> None:
        """FND-4642: run_main installs the global TracerProvider beside the
        MeterProvider, so ATLAN_ENABLE_OTLP_TRACES=true exports worker spans."""
        config = AppConfig(mode="handler", app_module="pkg:App")
        with (
            mock.patch("application_sdk.constants.ENABLE_OTLP_TRACES", True),
            mock.patch(
                "application_sdk.observability.traces_adaptor.setup_tracer_provider"
            ) as mock_setup,
            mock.patch("application_sdk.main.run_handler_mode"),
        ):
            run_main(config)
        mock_setup.assert_called_once_with()

    def test_skips_tracer_provider_when_traces_disabled(self) -> None:
        config = AppConfig(mode="handler", app_module="pkg:App")
        with (
            mock.patch("application_sdk.constants.ENABLE_OTLP_TRACES", False),
            mock.patch(
                "application_sdk.observability.traces_adaptor.setup_tracer_provider"
            ) as mock_setup,
            mock.patch("application_sdk.main.run_handler_mode"),
        ):
            run_main(config)
        mock_setup.assert_not_called()

    def test_combined_mode_calls_asyncio_run(self) -> None:
        config = AppConfig(mode="combined", app_module="pkg:App")
        with (
            private_stdlib("application_sdk.main", "asyncio") as local_asyncio,
            mock.patch.object(local_asyncio, "run") as mock_run,
        ):
            with mock.patch("application_sdk.main.run_combined_mode") as mode:
                mock_run.side_effect = lambda coro: None
                run_main(config)
                mock_run.assert_called_once()
                mode.assert_called_once_with(config, bound_post_drain_exit=True)


class TestParseArgs:
    """Tests for parse_args()."""

    def test_parse_mode_and_app(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            "sys.argv", ["prog", "--mode", "worker", "--app", "pkg:Cls"]
        )
        args = parse_args()
        assert args.mode == "worker"
        assert args.app == "pkg:Cls"

    def test_parse_short_flags(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("sys.argv", ["prog", "-m", "handler", "-a", "pkg:Cls"])
        args = parse_args()
        assert args.mode == "handler"
        assert args.app == "pkg:Cls"

    def test_parse_temporal_host(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            "sys.argv",
            [
                "prog",
                "--mode",
                "worker",
                "--app",
                "pkg:Cls",
                "--temporal-host",
                "temporal.prod:7233",
            ],
        )
        args = parse_args()
        assert args.temporal_host == "temporal.prod:7233"

    def test_defaults_are_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("sys.argv", ["prog"])
        args = parse_args()
        assert args.mode is None
        assert args.app is None

    def test_deprecated_service_name_still_parses_but_is_hidden(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A command that still passes ``--service-name`` must not fail to
        parse before v4.0.0, but ``--help`` must not advertise it."""
        monkeypatch.setattr("sys.argv", ["prog", "--service-name", "x"])
        assert parse_args().service_name == "x"

        monkeypatch.setattr("sys.argv", ["prog", "--help"])
        with pytest.raises(SystemExit):
            parse_args()
        assert "--service-name" not in capsys.readouterr().out


class TestInstallGracefulSignalHandlers:
    """Tests for _install_graceful_signal_handlers()."""

    def test_registers_sigint_and_sigterm(self) -> None:
        loop = asyncio.new_event_loop()
        try:
            registered: list[signal.Signals] = []

            def _fake_handler(sig: signal.Signals, cb: object) -> None:
                registered.append(sig)

            loop.add_signal_handler = _fake_handler  # type: ignore[method-assign]
            _install_graceful_signal_handlers(loop, lambda: None)
            assert signal.SIGINT in registered
            assert signal.SIGTERM in registered
        finally:
            loop.close()

    def test_windows_fallback_logs_warning_and_does_not_raise(self) -> None:
        loop = asyncio.new_event_loop()
        try:

            def _not_supported(*_: object, **__: object) -> None:
                raise NotImplementedError

            loop.add_signal_handler = _not_supported  # type: ignore[method-assign]
            with patch("application_sdk.main.logger") as mock_log:
                _install_graceful_signal_handlers(loop, lambda: None)

            assert mock_log.warning.call_count == 2
            # sig.name is passed as the %-format arg (index 1 in positional args)
            called_names = {c.args[1] for c in mock_log.warning.call_args_list}
            assert "SIGINT" in called_names
            assert "SIGTERM" in called_names
        finally:
            loop.close()


# --------------------------------------------------------------------------- #
# AppConfig — additional edge cases                                           #
# --------------------------------------------------------------------------- #


class TestAppConfigCommaRejection:
    """AppConfig rejects comma-separated app modules (multi-app v2 pattern)."""

    def test_comma_in_app_module_raises_value_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """ATLAN_APP_MODULE with a comma must be rejected with a clear error."""
        monkeypatch.setenv("ATLAN_APP_MODE", "worker")
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:AppA,pkg:AppB")
        args = argparse.Namespace(
            mode=None,
            app=None,
            handler=None,
            temporal_host=None,
            temporal_namespace=None,
            task_queue=None,
            handler_host=None,
            handler_port=None,
            log_level=None,
            service_name=None,
        )
        with pytest.raises(MultiAppModuleError) as exc_info:
            AppConfig.from_args_and_env(args)
        assert exc_info.value.code == "INVALID_INPUT_APP_MODULE_COMMA"
        assert exc_info.value.app_module == "pkg:AppA,pkg:AppB"

    def test_post_init_derives_task_queue(self) -> None:
        """__post_init__ derives task_queue from app_module when missing."""
        cfg = AppConfig(mode="worker", app_module="pkg:MyApp")
        assert cfg.task_queue == "my-app-queue"


# --------------------------------------------------------------------------- #
# _flush_observability                                                        #
# --------------------------------------------------------------------------- #


class TestFlushObservability:
    """Tests for _flush_observability()."""

    async def test_calls_atlan_observability_flush_all(self) -> None:
        """Happy path: flush_all() is awaited, then the OTLP batch is drained."""
        with (
            patch(
                "application_sdk.observability.observability.AtlanObservability.flush_all",
                new_callable=AsyncMock,
            ) as mock_flush,
            patch(
                "application_sdk.observability.logger_adaptor.flush_otlp_logs",
            ) as mock_otlp,
        ):
            await _flush_observability()
        mock_flush.assert_awaited_once()
        # CNCT-107: the OTLP BatchLogRecordProcessor queue is drained on graceful
        # shutdown, not left to the atexit backstop alone.
        mock_otlp.assert_called_once()

    async def test_swallows_exception_and_logs_warning(self) -> None:
        """If flush_all raises, the exception is swallowed and logged."""
        with (
            patch(
                "application_sdk.observability.observability.AtlanObservability.flush_all",
                new_callable=AsyncMock,
                side_effect=RuntimeError("flush failed"),
            ),
            patch(
                "application_sdk.observability.logger_adaptor.flush_otlp_logs",
            ),
            patch("application_sdk.main.logger") as mock_log,
        ):
            await _flush_observability()  # must not raise
        assert mock_log.warning.called

    async def test_swallows_otlp_drain_failure(self) -> None:
        """A failing OTLP drain is swallowed and logged; flush_all still runs."""
        with (
            patch(
                "application_sdk.observability.observability.AtlanObservability.flush_all",
                new_callable=AsyncMock,
            ) as mock_flush,
            patch(
                "application_sdk.observability.logger_adaptor.flush_otlp_logs",
                side_effect=RuntimeError("otlp drain failed"),
            ),
            patch("application_sdk.main.logger") as mock_log,
        ):
            await _flush_observability()  # must not raise
        mock_flush.assert_awaited_once()
        assert mock_log.warning.called


# --------------------------------------------------------------------------- #
# _loop_exception_handler                                                     #
# --------------------------------------------------------------------------- #


class TestLoopExceptionHandler:
    """Tests for _loop_exception_handler()."""

    @pytest.fixture(autouse=True)
    def _reset_handler_flush_state(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import application_sdk.main as main_mod

        monkeypatch.setattr(main_mod, "_loop_handler_flush_task", None)
        monkeypatch.setattr(main_mod, "_loop_handler_flush_last", None)

    def test_logs_with_exc_info_when_exception_present(self) -> None:
        """Context with 'exception' is logged with exc_info."""
        loop = MagicMock()
        loop.create_task = MagicMock()
        loop.default_exception_handler = MagicMock()
        exc = RuntimeError("boom")
        ctx = {"exception": exc, "message": "task crashed"}
        with patch("application_sdk.main.logger") as mock_log:
            _loop_exception_handler(loop, ctx)
        assert mock_log.error.called
        # Must call default handler so behavior is not silently dropped
        loop.default_exception_handler.assert_called_once_with(ctx)
        loop.create_task.assert_called_once()

    def test_logs_without_exc_info_when_exception_absent(self) -> None:
        """Context without 'exception' still logs and schedules flush."""
        loop = MagicMock()
        ctx = {"message": "Something happened"}
        with patch("application_sdk.main.logger") as mock_log:
            _loop_exception_handler(loop, ctx)
        assert mock_log.error.called
        loop.create_task.assert_called_once()
        loop.default_exception_handler.assert_called_once_with(ctx)

    def test_exception_storm_schedules_one_flush(self) -> None:
        """While a handler flush is running, further exceptions schedule no
        more: each flush takes a ``to_thread`` slot and, against a dead
        collector, an OTLP flush that only returns at its timeout."""
        loop = MagicMock()
        running = MagicMock()
        running.done.return_value = False
        loop.create_task.return_value = running
        with patch("application_sdk.main.logger"):
            for _ in range(100):
                _loop_exception_handler(loop, {"message": "storm"})
        assert loop.create_task.call_count == 1
        assert loop.default_exception_handler.call_count == 100

    def test_finished_flush_respects_min_interval(self) -> None:
        """A finished flush does not let the next exception flush at once; a
        new one starts only after the minimum interval."""
        import application_sdk.main as main_mod

        loop = MagicMock()
        finished = MagicMock()
        finished.done.return_value = True
        loop.create_task.return_value = finished
        with patch("application_sdk.main.logger"):
            _loop_exception_handler(loop, {"message": "a"})
            _loop_exception_handler(loop, {"message": "b"})
            assert loop.create_task.call_count == 1
            # Age the last flush past the interval instead of patching the
            # process-wide clock.
            main_mod._loop_handler_flush_last = (
                main_mod.time.monotonic()
                - main_mod._LOOP_HANDLER_FLUSH_MIN_INTERVAL_SECONDS
                - 1
            )
            _loop_exception_handler(loop, {"message": "c"})
        assert loop.create_task.call_count == 2


# --------------------------------------------------------------------------- #
# _install_excepthook                                                         #
# --------------------------------------------------------------------------- #


class TestInstallExcepthook:
    """Tests for _install_excepthook()."""

    def test_installs_hook_that_logs_and_calls_original(self) -> None:
        """The installed hook logs + calls the original sys.excepthook."""
        original_hook = MagicMock()
        with patch.object(sys, "excepthook", original_hook):
            _install_excepthook()
            installed = sys.excepthook
            assert installed is not original_hook
            with (
                patch("application_sdk.main.logger") as mock_log,
                private_stdlib("application_sdk.main", "asyncio") as local_asyncio,
                patch.object(local_asyncio, "run") as mock_async_run,
            ):
                exc_type = RuntimeError
                exc_value = RuntimeError("bad")
                installed(exc_type, exc_value, None)
            assert mock_log.error.called
            mock_async_run.assert_called_once()
            original_hook.assert_called_once_with(exc_type, exc_value, None)

    def test_hook_swallows_flush_failure(self) -> None:
        """If asyncio.run fails inside the hook, the original hook still fires."""
        original_hook = MagicMock()
        with patch.object(sys, "excepthook", original_hook):
            _install_excepthook()
            installed = sys.excepthook
            with (
                patch("application_sdk.main.logger"),
                private_stdlib("application_sdk.main", "asyncio") as local_asyncio,
                patch.object(
                    local_asyncio,
                    "run",
                    side_effect=RuntimeError("loop already running"),
                ),
            ):
                installed(RuntimeError, RuntimeError("x"), None)
            # The original hook must still execute — we never mask the crash.
            original_hook.assert_called_once()


# --------------------------------------------------------------------------- #
# main() entry point — exit codes                                             #
# --------------------------------------------------------------------------- #


class TestMainEntryPoint:
    """Tests for the main() CLI entry point."""

    @pytest.fixture(autouse=True)
    def _no_process_debug_handlers(self) -> Any:
        """Keep main() from installing SIGUSR1/faulthandler in the test process."""
        with patch("application_sdk.main._install_debug_handlers"):
            yield

    @pytest.fixture(autouse=True)
    def _resolvable_app(self) -> Any:
        """Let main()'s up-front --app check pass for the placeholder pkg:App."""
        with (
            patch("application_sdk.main.load_app_class") as load,
            patch("application_sdk.main.validate_app_class"),
        ):
            yield load

    def _patch_run(self, **kwargs: object) -> mock.MagicMock:
        return mock.MagicMock(**kwargs)

    def test_value_error_in_config_exits_1(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Bad config (e.g. missing app module) -> sys.exit(1)."""
        monkeypatch.delenv("ATLAN_APP_MODULE", raising=False)
        monkeypatch.setattr(sys, "argv", ["prog", "--mode", "worker"])
        with patch("application_sdk.main._install_excepthook"):
            with pytest.raises(SystemExit) as exc:
                main()
        assert exc.value.code == 1

    def test_discovery_error_exits_1(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """DiscoveryError raised by run_main propagates as exit(1)."""
        from application_sdk.discovery import DiscoveryError

        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.setattr(sys, "argv", ["prog", "--mode", "worker"])
        with (
            patch("application_sdk.main._install_excepthook"),
            patch(
                "application_sdk.main.run_main",
                side_effect=DiscoveryError("not found"),
            ),
            pytest.raises(SystemExit) as exc,
        ):
            main()
        assert exc.value.code == 1

    def test_keyboard_interrupt_exits_0(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """KeyboardInterrupt is treated as graceful (exit 0)."""
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.setattr(sys, "argv", ["prog", "--mode", "worker"])
        with (
            patch("application_sdk.main._install_excepthook"),
            patch(
                "application_sdk.main.run_main",
                side_effect=KeyboardInterrupt(),
            ),
            pytest.raises(SystemExit) as exc,
        ):
            main()
        assert exc.value.code == 0

    def test_unhandled_exception_flushes_and_exits_1(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An unexpected Exception triggers flush attempt + exit(1)."""
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.setattr(sys, "argv", ["prog", "--mode", "worker"])
        with (
            patch("application_sdk.main._install_excepthook"),
            patch(
                "application_sdk.main.run_main",
                side_effect=RuntimeError("kaboom"),
            ),
            private_stdlib("application_sdk.main", "asyncio") as local_asyncio,
            patch.object(local_asyncio, "run") as mock_async_run,
        ):
            with pytest.raises(SystemExit) as exc:
                main()
        assert exc.value.code == 1
        # Best-effort flush must be attempted
        mock_async_run.assert_called()

    def test_success_path_exits_0(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Successful run_main returns -> exit(0)."""
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.setattr(sys, "argv", ["prog", "--mode", "worker"])
        with (
            patch("application_sdk.main._install_excepthook"),
            patch("application_sdk.main.run_main"),
            pytest.raises(SystemExit) as exc,
        ):
            main()
        assert exc.value.code == 0

    def test_main_installs_excepthook_first(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """_install_excepthook must run before parse_args/run_main."""
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.setattr(sys, "argv", ["prog", "--mode", "worker"])
        order: list[str] = []
        with (
            patch(
                "application_sdk.main._install_excepthook",
                side_effect=lambda: order.append("hook"),
            ),
            patch(
                "application_sdk.main.run_main",
                side_effect=lambda *_: order.append("run"),
            ),
            pytest.raises(SystemExit),
        ):
            main()
        assert order == ["hook", "run"]

    def test_app_is_resolved_before_run_main(
        self, monkeypatch: pytest.MonkeyPatch, _resolvable_app: MagicMock
    ) -> None:
        """--app is imported before run_main starts any infrastructure."""
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.setattr(sys, "argv", ["prog", "--mode", "worker"])
        order: list[str] = []
        _resolvable_app.side_effect = lambda path: order.append(f"load {path}")
        with (
            patch("application_sdk.main._install_excepthook"),
            patch(
                "application_sdk.main.run_main",
                side_effect=lambda *_: order.append("run"),
            ),
            pytest.raises(SystemExit),
        ):
            main()
        assert order == ["load pkg:App", "run"]

    def test_unresolvable_app_exits_1_without_run_main(
        self, monkeypatch: pytest.MonkeyPatch, _resolvable_app: MagicMock
    ) -> None:
        """A bad --app stops main() before run_main, so no infrastructure starts."""
        from application_sdk.discovery import (  # noqa: PLC0415 — test-local import of the raised leaf
            DiscoveryClassNotFoundError,
        )

        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.setattr(sys, "argv", ["prog", "--mode", "worker"])
        _resolvable_app.side_effect = DiscoveryClassNotFoundError(
            message="Class 'App' not found in module 'pkg'"
        )
        with (
            patch("application_sdk.main._install_excepthook"),
            patch("application_sdk.main.run_main") as run,
            pytest.raises(SystemExit) as exc,
        ):
            main()
        assert exc.value.code == 1
        run.assert_not_called()


class TestCliStartupErrors:
    """The installed CLI reports expected startup errors as one line, no traceback.

    Each case runs the real entry point in a child process with no Dapr
    sidecar configured, so what is asserted is what an author sees.
    """

    _APP_SOURCE = (
        "from application_sdk.app import App\n"
        "from application_sdk.contracts.base import Input, Output\n"
        "class CliIn(Input):\n"
        "    pass\n"
        "class CliOut(Output):\n"
        "    pass\n"
        "class CliApp(App):\n"
        "    name = 'cli-startup-errors-app'\n"
        "    async def run(self, input: CliIn) -> CliOut:\n"
        "        return CliOut()\n"
    )

    @staticmethod
    def _run_cli(cwd: Any, *args: str, env_extra: dict[str, str] | None = None) -> Any:
        import subprocess  # noqa: PLC0415 — only these tests spawn a process

        env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in {
                "DAPR_HTTP_PORT",
                "DAPR_GRPC_PORT",
                "ATLAN_APP_MODULE",
                "ATLAN_LOG_LEVEL",
                "LOG_LEVEL",
            }
        }
        env["PYTHONPATH"] = str(cwd)
        env.update(env_extra or {})
        # The same main() that the application-sdk console script calls.
        return subprocess.run(  # noqa: S603 — fixed argv: this interpreter + a literal probe
            [
                sys.executable,
                "-c",
                "from application_sdk.main import main; main()",
                *args,
            ],
            capture_output=True,
            text=True,
            env=env,
            cwd=cwd,
            timeout=120,
            check=False,
        )

    def test_missing_module_reported_before_dapr(self, tmp_path: Any) -> None:
        """A mistyped --app names the module, not the missing Dapr sidecar."""
        result = self._run_cli(tmp_path, "--app", "nomodule:X")
        assert result.returncode == 1
        assert "Cannot import module 'nomodule'" in result.stderr
        assert "Dapr" not in result.stderr
        assert "Traceback" not in result.stderr

    def test_missing_class_lists_available_classes(self, tmp_path: Any) -> None:
        (tmp_path / "cli_app_mod.py").write_text(self._APP_SOURCE)
        result = self._run_cli(tmp_path, "--app", "cli_app_mod:Nope")
        assert result.returncode == 1
        assert "Class 'Nope' not found in module 'cli_app_mod'" in result.stderr
        assert "CliApp" in result.stderr
        assert "Traceback" not in result.stderr

    def test_no_app_module_is_one_line(self, tmp_path: Any) -> None:
        result = self._run_cli(tmp_path)
        assert result.returncode == 1
        assert "App module is required" in result.stderr
        assert "Traceback" not in result.stderr

    def test_missing_dapr_is_one_line(self, tmp_path: Any) -> None:
        """A resolvable app with no sidecar fails on Dapr, without a traceback."""
        (tmp_path / "cli_app_mod.py").write_text(self._APP_SOURCE)
        result = self._run_cli(tmp_path, "--app", "cli_app_mod:CliApp")
        assert result.returncode == 1
        assert "Dapr sidecar not detected" in result.stderr
        assert "Traceback" not in result.stderr

    def test_debug_level_shows_the_hidden_traceback(self, tmp_path: Any) -> None:
        """ATLAN_LOG_LEVEL=DEBUG is the documented way to see the traceback."""
        result = self._run_cli(
            tmp_path, "--app", "nomodule:X", env_extra={"ATLAN_LOG_LEVEL": "DEBUG"}
        )
        assert result.returncode == 1
        assert "Discovery error traceback" in result.stdout
        assert "Traceback" in result.stdout

    def test_app_module_crash_keeps_its_traceback(self, tmp_path: Any) -> None:
        """An app module that raises on import shows the frames in the app's code."""
        (tmp_path / "cli_broken_mod.py").write_text(
            "def _boom():\n    raise RuntimeError('broken at import')\n_boom()\n"
        )
        result = self._run_cli(tmp_path, "--app", "cli_broken_mod:X")
        assert result.returncode == 1
        assert "Error importing module 'cli_broken_mod'" in result.stderr
        assert "Traceback" in result.stderr
        assert "cli_broken_mod.py" in result.stderr


class TestDebugHandlers:
    """faulthandler and the SIGUSR1 dump are installed by main(), not by import."""

    def test_import_installs_neither_faulthandler_nor_sigusr1(self) -> None:
        """Importing the module (dev scripts, tests) must not touch process handlers."""
        import subprocess  # noqa: PLC0415 — only this test spawns a process

        probe = (
            "import faulthandler, signal\n"
            "import application_sdk.main as m\n"
            "usr1 = getattr(signal, 'SIGUSR1', None)\n"
            "installed = usr1 is not None and "
            "signal.getsignal(usr1) is m._debug_dump_handler\n"
            "print(faulthandler.is_enabled(), installed)\n"
        )
        env = {k: v for k, v in os.environ.items() if k != "PYTHONFAULTHANDLER"}
        result = subprocess.run(  # noqa: S603 — fixed argv: this interpreter + a literal probe
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
            check=True,
        )
        assert result.stdout.split() == ["False", "False"]

    def test_install_debug_handlers_enables_both(self) -> None:
        """main()'s installer enables faulthandler and binds SIGUSR1 to the dump."""
        import application_sdk.main as main_mod  # noqa: PLC0415 — module handle for private_stdlib

        with (
            private_stdlib(main_mod, "faulthandler") as local_fh,
            private_stdlib(main_mod, "signal") as local_signal,
            patch.object(local_fh, "enable") as enable,
            patch.object(local_signal, "signal") as bind,
        ):
            main_mod._install_debug_handlers()
        enable.assert_called_once_with()
        if hasattr(signal, "SIGUSR1"):
            bind.assert_called_once_with(signal.SIGUSR1, main_mod._debug_dump_handler)
        else:
            bind.assert_not_called()

    def test_main_installs_debug_handlers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The CLI entry point is where the handlers get installed."""
        monkeypatch.setenv("ATLAN_APP_MODULE", "pkg:App")
        monkeypatch.setattr(sys, "argv", ["prog", "--mode", "worker"])
        with (
            patch("application_sdk.main._install_debug_handlers") as install,
            patch("application_sdk.main._install_excepthook"),
            patch("application_sdk.main.load_app_class"),
            patch("application_sdk.main.validate_app_class"),
            patch("application_sdk.main.run_main"),
            pytest.raises(SystemExit),
        ):
            main()
        install.assert_called_once_with()


# --------------------------------------------------------------------------- #
# Inline-import safety net                                                    #
# --------------------------------------------------------------------------- #


class TestInlineImportSymbols:
    """Verify that symbols imported lazily inside main.py still exist."""

    @pytest.mark.parametrize(
        "module_path,symbol_name",
        [
            ("application_sdk.execution._temporal.backend", "create_temporal_client"),
            (
                "application_sdk.execution._temporal.converter",
                "create_data_converter_for_app",
            ),
            ("application_sdk.execution._temporal.worker", "create_worker"),
            ("application_sdk.execution._temporal.auth", "TemporalAuthConfig"),
            ("application_sdk.execution._temporal.auth", "TemporalAuthManager"),
            ("application_sdk.handler", "DefaultHandler"),
            ("application_sdk.handler", "create_app_handler_service"),
            ("application_sdk.infrastructure.context", "InfrastructureContext"),
            ("application_sdk.infrastructure.context", "set_infrastructure"),
            ("application_sdk.infrastructure.context", "get_infrastructure"),
            ("application_sdk.infrastructure.context", "close_infrastructure"),
            ("application_sdk.infrastructure._dapr.client", "DaprBinding"),
            ("application_sdk.infrastructure._dapr.client", "DaprSecretStore"),
            ("application_sdk.infrastructure._dapr.client", "DaprStateStore"),
            ("application_sdk.infrastructure._dapr.http", "AsyncDaprClient"),
            ("application_sdk.infrastructure._dapr.http", "wait_for_dapr_sidecar"),
            ("application_sdk.observability.observability", "AtlanObservability"),
            ("application_sdk.server.health", "WorkerHealthServer"),
            ("application_sdk.storage", "create_store_from_binding_with_put_attrs"),
            ("application_sdk.storage.binding", "_parse_dapr_metadata"),
            ("application_sdk.constants", "DEPLOYMENT_OBJECT_STORE_NAME"),
            ("application_sdk.constants", "EVENT_STORE_NAME"),
            ("application_sdk.constants", "SECRET_STORE_NAME"),
            ("application_sdk.constants", "STATE_STORE_NAME"),
        ],
    )
    def test_inline_import_target_exists(
        self, module_path: str, symbol_name: str
    ) -> None:
        """Every lazy-imported symbol in main.py must exist at its source module."""
        import importlib

        mod = importlib.import_module(module_path)
        assert hasattr(mod, symbol_name), (
            f"main.py imports {symbol_name!r} from {module_path!r} at runtime, "
            "but the symbol no longer exists. Likely renamed/removed upstream."
        )

    def test_atlan_observability_has_flush_all(self) -> None:
        """AtlanObservability.flush_all is awaited from _flush_observability."""
        from application_sdk.observability.observability import AtlanObservability

        assert hasattr(AtlanObservability, "flush_all")


# ---------------------------------------------------------------------------
# _log_process_memory_baseline
# ---------------------------------------------------------------------------


class TestLogProcessMemoryBaseline:
    def test_emits_info_with_percentage(self, monkeypatch) -> None:
        """INFO log is emitted with RSS/limit ratio when both are available."""
        import application_sdk.main as main_mod
        from application_sdk.observability.resource_sampler import ResourceSample

        limit = 8 * 1024**3  # 8 GiB
        rss = 2 * 1024**3  # 2 GiB → 25%
        monkeypatch.setenv("K8S_POD_MEMORY_LIMIT", str(limit))

        with (
            patch(
                "application_sdk.observability.resource_sampler.sample",
                return_value=ResourceSample(cpu_time_s=0.5, rss_bytes=rss),
            ),
            patch.object(main_mod, "logger") as mock_logger,
        ):
            _log_process_memory_baseline()

        info_calls = [
            c
            for c in mock_logger.info.call_args_list
            if "memory at start" in str(c).lower()
        ]
        assert info_calls, "Expected INFO memory baseline log"
        # args: (fmt, rss_gib, limit_gib, pct_float)
        _fmt, _rss, _lim, pct = info_calls[0].args
        assert abs(pct - 25.0) < 0.5

    def test_silent_when_limit_unset(self, monkeypatch) -> None:
        """No INFO log when K8S_POD_MEMORY_LIMIT is absent (local dev / non-K8s)."""
        import application_sdk.main as main_mod

        monkeypatch.delenv("K8S_POD_MEMORY_LIMIT", raising=False)

        with patch.object(main_mod, "logger") as mock_logger:
            _log_process_memory_baseline()

        mock_logger.info.assert_not_called()

    def test_silent_when_sample_returns_none(self, monkeypatch) -> None:
        """No INFO log when resource sampling fails (e.g. on Windows)."""
        import application_sdk.main as main_mod

        monkeypatch.setenv("K8S_POD_MEMORY_LIMIT", str(4 * 1024**3))

        with (
            patch(
                "application_sdk.observability.resource_sampler.sample",
                return_value=None,
            ),
            patch.object(main_mod, "logger") as mock_logger,
        ):
            _log_process_memory_baseline()

        mock_logger.info.assert_not_called()
