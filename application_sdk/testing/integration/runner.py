"""Test runner for integration testing framework.

This module provides the BaseIntegrationTest class that executes scenarios
and validates assertions. It integrates with pytest for test discovery
and execution.

Key Features:
- Auto-discovers credentials from E2E_* environment variables
- Auto-generates individual pytest test methods per scenario
- Server health check before tests run
- Rich assertion error messages showing actual vs expected
- Declarative scenario execution with no boilerplate

Example (simplified - no helper functions needed):
    >>> from application_sdk.testing.integration import (
    ...     BaseIntegrationTest, Scenario, equals
    ... )
    >>>
    >>> scenarios = [
    ...     Scenario(
    ...         name="auth_valid",
    ...         api="auth",
    ...         assert_that={"success": equals(True)}
    ...     )
    ... ]
    >>>
    >>> class MyConnectorTest(BaseIntegrationTest):
    ...     scenarios = scenarios
    ...     # Credentials auto-loaded from E2E_{APP_NAME}_* env vars
"""

import os
import time
from datetime import UTC, datetime
from typing import Any, ClassVar
from urllib.parse import quote

import httpx
import msgspec
import pytest
from typing_extensions import deprecated

from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.testing.harness._poll import until_deadline
from application_sdk.validation import AssetCreationRules, validate_transformed_dir

from .client import IntegrationTestClient
from .comparison import compare_metadata, load_actual_output, load_expected_data
from .lazy import evaluate_if_lazy
from .models import APIType, Scenario, ScenarioResult
from .validation import format_validation_report, validate_with_pandera

logger = get_logger(__name__)


def auto_discover_credentials(scenario_name: str = "") -> dict[str, Any]:
    """Auto-discover credentials from E2E_* environment variables.

    Checks for scenario-specific env vars first, then falls back to
    app-level defaults.

    Resolution order:
      1. E2E_{SCENARIO_NAME}_* (scenario-specific)
      2. E2E_{APP_NAME}_*      (app-level default)

    For example, with ATLAN_APPLICATION_NAME=postgres and
    scenario_name="preflight_missing_permissions":

      Scenario-specific (checked first):
        E2E_PREFLIGHT_MISSING_PERMISSIONS_USERNAME=restricted_user

      App-level fallback:
        E2E_POSTGRES_USERNAME=admin
        E2E_POSTGRES_PASSWORD=secret
        E2E_POSTGRES_PORT=5432

      Result: {"username": "restricted_user", "password": "secret", "port": 5432}

    Args:
        scenario_name: The scenario name used to look up scenario-specific
            env vars. If empty, only app-level defaults are returned.

    Returns:
        Dict[str, Any]: Auto-discovered credentials from env vars.
    """
    app_name = os.getenv("ATLAN_APPLICATION_NAME", "").upper()
    if not app_name:
        logger.warning(
            "ATLAN_APPLICATION_NAME not set. Cannot auto-discover credentials. "
            "Set it in your .env file or environment."
        )
        return {}

    # Collect app-level defaults: E2E_{APP_NAME}_*
    app_prefix = f"E2E_{app_name}_"
    app_credentials = _collect_env_credentials(app_prefix)

    if app_credentials:
        logger.info(
            "Auto-discovered %d credential fields from %s* env vars: %s",
            len(app_credentials),
            app_prefix,
            list(app_credentials.keys()),
        )
    else:
        logger.warning(
            "No %s* environment variables found. Set them in your .env file or environment.",
            app_prefix,
        )

    # Check for scenario-specific overrides: E2E_{SCENARIO_NAME}_*
    if scenario_name:
        scenario_prefix = f"E2E_{scenario_name.upper()}_"
        scenario_credentials = _collect_env_credentials(scenario_prefix)

        if scenario_credentials:
            logger.info(
                "Found %d scenario-specific credential fields from %s* env vars: %s",
                len(scenario_credentials),
                scenario_prefix,
                list(scenario_credentials.keys()),
            )
            # Scenario-specific vars override app-level defaults
            return {**app_credentials, **scenario_credentials}

    return app_credentials


@deprecated(
    "_auto_discover_credentials is deprecated; use auto_discover_credentials "
    "from application_sdk.testing.integration.runner, the same function under "
    "a public name (FND-4661) — will be removed in v4.0.0."
)
def _auto_discover_credentials(scenario_name: str = "") -> dict[str, Any]:
    """Deprecated private alias of :func:`auto_discover_credentials`.

    .. deprecated:: 3.56
        Use :func:`auto_discover_credentials`. Will be removed in v4.0.0.
    """
    return auto_discover_credentials(scenario_name)


def _collect_env_credentials(prefix: str) -> dict[str, Any]:
    """Collect credentials from environment variables matching a prefix.

    Args:
        prefix: The env var prefix to match (e.g. "E2E_POSTGRES_").

    Returns:
        Dict[str, Any]: Credentials extracted from matching env vars.
    """
    credentials: dict[str, Any] = {}

    for key, value in os.environ.items():
        if key.startswith(prefix):
            field_name = key[len(prefix) :].lower()
            # Auto-convert numeric values (e.g., port)
            if value.isdigit():
                value = int(value)
            credentials[field_name] = value

    return credentials


def _auto_discover_server() -> str:
    """Auto-discover the app server URL from environment variables.

    Reads ATLAN_APP_HTTP_HOST and ATLAN_APP_HTTP_PORT to build the server URL.

    Returns:
        str: The server URL (e.g., "http://localhost:8000").
    """
    host = os.getenv("ATLAN_APP_HTTP_HOST", "localhost")
    port = os.getenv("ATLAN_APP_HTTP_PORT", "8000")
    # 0.0.0.0 isn't reachable from the test client, use localhost instead
    if host == "0.0.0.0":
        host = "localhost"
    return f"http://{host}:{port}"


def _check_server_health(server_url: str, timeout: int = 5) -> bool:
    """Check if the application server is running and reachable.

    Args:
        server_url: The server URL to check.
        timeout: Timeout in seconds.

    Returns:
        bool: True if server is reachable, False otherwise.
    """
    try:
        response = httpx.get(
            f"{server_url}/server/health", timeout=timeout, follow_redirects=True
        )
        return response.status_code == 200
    except httpx.ConnectError:
        logger.warning(
            "Server health check failed with connection error; returning False",
            exc_info=True,
        )
        return False
    except (httpx.HTTPError, httpx.InvalidURL):
        # Network error (timeout, too many redirects, etc.) — not healthy
        logger.warning(
            "Server health check failed with request error; returning False",
            exc_info=True,
        )
        return False


def _needs_asset_validation(
    *, validate_assets: bool, api_type: APIType, asset_base_path: str | None
) -> bool:
    """Gate for Step 7 asset validation.

    Asset validation runs only for enabled workflow scenarios that have a
    resolvable extracted-output path; a missing path skips silently (there is
    nothing to read) rather than failing.
    """
    return bool(
        validate_assets and api_type == APIType.WORKFLOW and bool(asset_base_path)
    )


class BaseIntegrationTest:
    """Base class for integration tests.

    Subclasses just define scenarios and the framework handles everything else:
    credentials from env vars, server discovery, test method generation,
    and assertion validation.

    Minimal Example:
        >>> class TestMyConnector(BaseIntegrationTest):
        ...     scenarios = [
        ...         Scenario(name="auth_works", api="auth",
        ...                  assert_that={"success": equals(True)})
        ...     ]

    Class Attributes:
        scenarios: List of Scenario objects to execute.
        server_host: Base URL of the app server (auto-discovered from env if not set).
        server_version: API version prefix (default: "v1").
        workflow_endpoint: Default endpoint for workflow API (default: "/start").
        timeout: Request timeout in seconds (default: 30).
        default_credentials: Extra credential fields merged with auto-discovered ones.
        default_metadata: Default metadata for preflight/workflow tests.
        default_connection: Default connection info for workflow tests.
        skip_server_check: Set True to skip the server health check.
        extracted_output_base_path: Base directory where connector writes extracted
            output. Used for metadata output validation when scenarios set expected_data.

    Hooks:
        setup_test_environment: Called before any tests run.
        cleanup_test_environment: Called after all tests complete.
        build_credentials: Transform auto-discovered credentials before use.
        before_scenario: Called before each scenario.
        after_scenario: Called after each scenario.
    """

    # Scenario definitions - subclasses should override
    scenarios: ClassVar[list[Scenario]] = []

    # Server configuration (auto-discovered from env if not set)
    server_host: str = ""
    server_version: str = "v1"
    workflow_endpoint: str = "/start"
    # Suite-wide default entrypoint for workflow scenarios on a multi-entrypoint
    # app. A per-scenario ``Scenario.entrypoint`` overrides it; see
    # :meth:`_resolve_workflow_endpoint` for the full precedence. Empty means
    # "send no selector", which is correct for a single-entrypoint app and is
    # byte-identical to the pre-existing behaviour.
    entrypoint: str = ""
    timeout: int = 30

    # Default values merged with auto-discovered credentials
    default_credentials: ClassVar[dict[str, Any]] = {}
    default_metadata: ClassVar[dict[str, Any]] = {}
    default_connection: ClassVar[dict[str, Any]] = {}

    # Skip server health check (useful for debugging)
    skip_server_check: bool = False

    # Base path for extracted output (used by metadata output validation)
    extracted_output_base_path: str = ""

    # Base path for pandera YAML schemas (used by data validation)
    schema_base_path: str = ""

    # Asset-write validation (BLDX-1555). Default-on: every workflow scenario
    # with a resolvable extracted-output path has its transformed assets checked
    # against pyatlan_v9's .validate() backbone plus a referential-integrity
    # (orphan) pass. Warn-first by default — failures are logged, not raised —
    # so the fleet gets the signal without red builds; flip
    # ``asset_validation_strict`` to True (per class or scenario) to hard-fail
    # once a connector is clean. ``asset_validation_rules`` opts in to extra
    # create-time checks pyatlan no longer runs (e.g. SQL parents since pyatlan
    # 11.5.0); declare the same set as the app's ``App.asset_validation_rules``.
    validate_assets: bool = True
    asset_validation_strict: bool = False
    asset_validation_rules: frozenset[AssetCreationRules] = frozenset()

    # Internal state
    client: IntegrationTestClient
    _results: list[ScenarioResult]

    def __init_subclass__(cls, **kwargs):
        """Auto-generate individual test methods for each scenario.

        This runs when a subclass is defined, creating test_<scenario_name>
        methods so pytest shows each scenario as a separate test.
        """
        super().__init_subclass__(**kwargs)

        # Only generate if the subclass defines its own scenarios
        if "scenarios" in cls.__dict__ and cls.scenarios:
            _generate_individual_tests(cls)

    @classmethod
    def setup_class(cls) -> None:
        """Set up the test class before any tests run.

        This method:
        1. Loads .env file (if present) for E2E_* credentials
        2. Auto-discovers server URL and credentials from env vars
        3. Checks if the server is running
        4. Initializes the API client
        5. Calls the setup_test_environment hook
        """
        # Load .env file so E2E_* credentials are available
        from dotenv import load_dotenv  # noqa: PLC0415 — deferred: only the test-class setup reads .env

        load_dotenv(override=False)

        # Auto-discover server URL if not explicitly set
        if not cls.server_host:
            cls.server_host = _auto_discover_server()
            logger.info("Auto-discovered server: %s", cls.server_host)

        # Server health check
        if not cls.skip_server_check:
            if not _check_server_health(cls.server_host):
                pytest.fail(
                    f"\n{'=' * 60}\n"
                    f"SERVER NOT RUNNING at {cls.server_host}\n"
                    f"{'=' * 60}\n"
                    f"Start the application server before running integration tests:\n"
                    f"  uv run python main.py\n"
                    f"{'=' * 60}"
                )

        # Validate that app-level credentials are discoverable (early warning)
        auto_discover_credentials()

        # Initialize the client
        cls.client = IntegrationTestClient(
            host=cls.server_host,
            version=cls.server_version,
            workflow_endpoint=cls.workflow_endpoint,
            timeout=cls.timeout,
        )

        # Initialize results tracking
        cls._results = []

        # Call user-defined setup hook
        if hasattr(cls, "setup_test_environment"):
            logger.info("Running setup_test_environment hook")
            cls.setup_test_environment()

    @classmethod
    def teardown_class(cls) -> None:
        """Tear down the test class after all tests complete."""
        logger.info("Tearing down integration test class: %s", cls.__name__)

        # Call user-defined cleanup hook
        if hasattr(cls, "cleanup_test_environment"):
            logger.info("Running cleanup_test_environment hook")
            cls.cleanup_test_environment()

        # Log summary
        if cls._results:
            passed = sum(1 for r in cls._results if r.success)
            failed = sum(1 for r in cls._results if not r.success)
            total = len(cls._results)
            summary_msg = f"Integration test summary: {passed}/{total} passed"
            if failed:
                summary_msg += f", {failed} failed"
            logger.info(summary_msg)

            # Write machine-readable summary for CI
            try:
                cls._write_summary()
            except Exception as e:
                logger.warning("Failed to write test summary: %s", e, exc_info=True)

    @classmethod
    def _write_summary(cls) -> str | None:
        """Write a machine-readable JSON summary of all test results.

        Writes to the path specified by INTEGRATION_TEST_SUMMARY_PATH env var,
        defaulting to ./integration-test-summary.json.

        Returns:
            The path the summary was written to, or None if no results.
        """
        if not cls._results:
            return None

        summary_path = os.getenv(
            "INTEGRATION_TEST_SUMMARY_PATH",
            "./integration-test-summary.json",
        )

        passed = sum(1 for r in cls._results if r.success)
        failed = sum(
            1
            for r in cls._results
            if not r.success
            and r.error
            and not isinstance(r.error, pytest.skip.Exception)
        )
        skipped = sum(
            1
            for r in cls._results
            if r.error and isinstance(r.error, pytest.skip.Exception)
        )
        total = len(cls._results)

        scenarios_data = []
        for result in cls._results:
            scenario_entry: dict[str, Any] = {
                "name": result.scenario.name,
                "api": result.scenario.api,
                "status": "passed"
                if result.success
                else (
                    "skipped"
                    if result.error and isinstance(result.error, pytest.skip.Exception)
                    else "failed"
                ),
                "duration_ms": round(result.duration_ms, 2),
                "description": result.scenario.description or "",
            }

            if result.assertion_results:
                scenario_entry["assertions"] = result.assertion_results

            if not result.success and result.error:
                scenario_entry["error"] = str(result.error)

            if result.scenario.expected_data:
                scenario_entry["metadata_validation"] = {
                    "expected_file": result.scenario.expected_data,
                    "strict": result.scenario.strict_comparison,
                }

            scenarios_data.append(scenario_entry)

        summary = {
            "app_name": os.getenv("ATLAN_APPLICATION_NAME", "unknown"),
            "timestamp": datetime.now(UTC).isoformat(),
            "server_url": cls.server_host,
            "test_class": cls.__name__,
            "total": total,
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
            "scenarios": scenarios_data,
        }

        summary_dir = os.path.dirname(os.path.abspath(summary_path))
        if summary_dir:
            os.makedirs(summary_dir, exist_ok=True)
        with open(summary_path, "wb") as f:
            f.write(
                msgspec.json.format(
                    msgspec.json.encode(
                        summary,
                    ),
                    indent=2,
                )
            )

        logger.info("Integration test summary written to %s", summary_path)
        return summary_path

    def _build_scenario_args(self, scenario: Scenario) -> dict[str, Any]:
        """Build the API args for a scenario.

        Priority order for credentials:
        1. scenario.args (full override, backward compat) - used as-is
        2. scenario.credentials (explicit dict override)
        3. cls.default_credentials (class-level defaults)
        4. E2E_{SCENARIO_NAME}_* env vars (scenario-specific)
        5. E2E_{APP_NAME}_* env vars (app-level defaults)

        Args:
            scenario: The scenario to build args for.

        Returns:
            Dict[str, Any]: The complete args dict for the API call.
        """
        # If scenario has explicit args (backward compat), use those
        if scenario.args is not None:
            return evaluate_if_lazy(scenario.args)

        # Build credentials: env vars -> class defaults -> scenario overrides
        if scenario.credentials is not None:
            # Scenario provides explicit credentials - use as-is
            credentials = scenario.credentials
        else:
            # Discover credentials with scenario-specific overrides
            env_credentials = auto_discover_credentials(scenario.name)
            # Merge env vars + class defaults
            credentials = {**env_credentials, **self.default_credentials}
            # Apply build_credentials hook if defined
            if hasattr(self, "build_credentials") and callable(self.build_credentials):
                credentials = self.build_credentials(credentials)

        args = {"credentials": credentials}

        # Add metadata for preflight and workflow
        if scenario.api.lower() in ("preflight", "workflow"):
            if scenario.metadata is not None:
                metadata = scenario.metadata
            else:
                metadata = {**self.default_metadata}
            args["metadata"] = metadata

        # Add v3 connection_config for preflight and metadata
        if scenario.api.lower() in ("preflight", "metadata"):
            if scenario.connection_config is not None:
                args["connection_config"] = scenario.connection_config
            if scenario.checks_to_run is not None:
                args["checks_to_run"] = scenario.checks_to_run
            if scenario.preflight_timeout != 60:
                args["timeout_seconds"] = scenario.preflight_timeout

        # Add connection for workflow
        if scenario.api.lower() == "workflow":
            if scenario.connection is not None:
                connection = scenario.connection
            else:
                connection = {**self.default_connection}
            args["connection"] = connection

        # Config API — pass action, workflow_id, and optional payload
        if scenario.api.lower() == "config":
            workflow_id = scenario.config_workflow_id
            # Support callable workflow_id (e.g., lambda reading shared state)
            if callable(workflow_id):
                workflow_id = workflow_id()
            args["config_action"] = scenario.config_action
            args["config_workflow_id"] = workflow_id
            if scenario.config_payload is not None:
                args["config_payload"] = scenario.config_payload

        return args

    def _resolve_workflow_endpoint(self, scenario: Scenario) -> str:
        """Resolve the path a workflow scenario POSTs to, including any selector.

        Precedence, most specific first:

        ==========================  ====================================================
        ``scenario.endpoint``       full override, wins outright (may carry its own
                                    query string) — unchanged behaviour
        ``scenario.entrypoint``     appended to ``workflow_endpoint``
        ``cls.entrypoint``          suite-wide default, appended the same way
        neither                     bare ``workflow_endpoint``, exactly as before
        ==========================  ====================================================

        ``scenario.endpoint`` deliberately short-circuits rather than merging: it
        is documented as a full path override, and a suite already writing
        ``endpoint="/start?entrypoint=miner"`` by hand must keep working
        identically rather than acquire a second, possibly conflicting selector.

        The value is URL-encoded, and joined with ``&`` when ``workflow_endpoint``
        already carries a query string, so a suite that customised its endpoint
        does not end up with two ``?``.
        """
        if scenario.endpoint:
            return scenario.endpoint

        entrypoint = scenario.entrypoint or self.entrypoint
        if not entrypoint:
            return self.workflow_endpoint

        separator = "&" if "?" in self.workflow_endpoint else "?"
        return (
            f"{self.workflow_endpoint}{separator}"
            f"entrypoint={quote(entrypoint, safe='')}"
        )

    def _execute_scenario(self, scenario: Scenario) -> ScenarioResult:
        """Execute a single scenario and return the result.

        Args:
            scenario: The scenario to execute.

        Returns:
            ScenarioResult: The result of the scenario execution.
        """
        logger.info("Executing scenario: %s", scenario.name)

        # Check if scenario should be skipped
        if scenario.skip:
            logger.info(
                "Skipping scenario: %s - %s", scenario.name, scenario.skip_reason
            )
            pytest.skip(scenario.skip_reason or "Scenario marked as skip")

        start_time = time.monotonic()
        result = ScenarioResult(scenario=scenario, success=False)

        try:
            # Call before_scenario hook if defined
            if hasattr(self, "before_scenario"):
                self.before_scenario(scenario)

            # Step 1: Build args (auto-fill from env if needed)
            args = self._build_scenario_args(scenario)
            logger.debug("Built args for %s", scenario.name)

            # Step 2: Call the API
            endpoint = self._resolve_workflow_endpoint(scenario)
            response = self.client.call_api(
                api=scenario.api,
                args=args,
                # .lower() to match every other api dispatch in this class
                # (_build_scenario_args) and in client.call_api, which both
                # normalise. Case-sensitive here meant api="Workflow" built
                # workflow args and then silently dropped the endpoint override —
                # so the entrypoint selector would have gone missing too. No
                # capitalised spelling exists in the fleet today; this keeps the
                # selector from depending on that staying true.
                endpoint_override=(
                    endpoint if scenario.api.lower() == "workflow" else None
                ),
            )
            result.response = response
            logger.debug("API response for %s: %s", scenario.name, response)

            # Step 3: Validate assertions with rich error messages
            assertion_results = self._validate_assertions(
                response, scenario.assert_that
            )
            result.assertion_results = assertion_results

            # Check if all assertions passed
            all_passed = all(r["passed"] for r in assertion_results.values())
            result.success = all_passed

            if not all_passed:
                failed_details = []
                for path, detail in assertion_results.items():
                    if not detail["passed"]:
                        desc_suffix = ""
                        if detail.get("description"):
                            desc_suffix = f"\n    \u2192 {detail['description']}"
                        failed_details.append(
                            f"  - {path}: expected {detail['expected']}, "
                            f"got {detail['actual']!r}{desc_suffix}"
                        )
                error_msg = (
                    f"Assertions failed for scenario '{scenario.name}':\n"
                    + "\n".join(failed_details)
                )
                raise AssertionError(error_msg)

            # Step 4: Poll for workflow completion if any output validation is needed
            needs_metadata = (
                scenario.expected_data and scenario.api_type == APIType.WORKFLOW
            )
            schema_path = scenario.schema_base_path or self.schema_base_path
            needs_pandera = bool(schema_path) and scenario.api_type == APIType.WORKFLOW

            # Asset validation is default-on for workflow scenarios, but only when
            # an extracted-output path is resolvable (otherwise there is nothing to
            # read); missing config skips silently rather than failing.
            validate_assets = (
                scenario.validate_assets
                if scenario.validate_assets is not None
                else self.validate_assets
            )
            asset_base_path = (
                scenario.extracted_output_base_path or self.extracted_output_base_path
            )
            needs_asset_validation = _needs_asset_validation(
                validate_assets=validate_assets,
                api_type=scenario.api_type,
                asset_base_path=asset_base_path,
            )

            if needs_metadata or needs_pandera or needs_asset_validation:
                self._ensure_workflow_completed(scenario, response)

            # Step 5: Validate metadata output if expected_data is set
            if needs_metadata:
                self._validate_workflow_output(scenario, response)

            # Step 6: Validate data with pandera if schema_base_path is set
            if needs_pandera:
                self._validate_pandera_schemas(scenario, response, schema_path)

            # Step 7: Validate transformed assets against the pyatlan_v9 backbone
            if needs_asset_validation:
                self._validate_assets(scenario, response, asset_base_path)

            logger.info("Scenario %s passed", scenario.name)

        except Exception as e:
            result.error = e
            result.success = False
            if not isinstance(e, (AssertionError, pytest.skip.Exception)):
                logger.error(
                    "Scenario %s failed with error", scenario.name, exc_info=True
                )
            raise

        finally:
            result.duration_ms = (time.monotonic() - start_time) * 1000
            self._results.append(result)

            # Call after_scenario hook if defined
            if hasattr(self, "after_scenario"):
                self.after_scenario(scenario, result)

        return result

    def _validate_assertions(
        self,
        response: dict[str, Any],
        assertions: dict[str, Any],
    ) -> dict[str, dict[str, Any]]:
        """Validate all assertions against the response.

        Returns rich results with actual/expected values for error messages.

        Args:
            response: The API response dictionary.
            assertions: Dictionary mapping paths to predicates.

        Returns:
            Dict[str, Dict]: Dict mapping paths to {passed, actual, expected}.
        """
        results = {}

        for path, predicate in assertions.items():
            actual = self._get_nested_value(response, path)
            expected_desc = getattr(predicate, "__doc__", str(predicate))
            custom_desc = getattr(predicate, "description", None)

            try:
                passed = predicate(actual)
                result_entry = {
                    "passed": passed,
                    "actual": actual,
                    "expected": expected_desc,
                }
                if custom_desc:
                    result_entry["description"] = custom_desc
                results[path] = result_entry
                if not passed:
                    logger.debug(
                        "Assertion failed: %s - expected %s, got %r",
                        path,
                        expected_desc,
                        actual,
                    )
            except Exception as e:
                logger.warning("Assertion error for %s", path, exc_info=True)
                result_entry = {
                    "passed": False,
                    "actual": actual,
                    "expected": expected_desc,
                    "error": str(e),
                }
                if custom_desc:
                    result_entry["description"] = custom_desc
                results[path] = result_entry

        return results

    def _ensure_workflow_completed(
        self, scenario: Scenario, response: dict[str, Any]
    ) -> None:
        """Poll for workflow completion. Called before any output validation.

        Args:
            scenario: The scenario being executed.
            response: The workflow start API response containing workflow_id/run_id.

        Raises:
            AssertionError: If workflow doesn't complete successfully.
        """
        data = response.get("data", {})
        workflow_id = data.get("workflow_id")
        run_id = data.get("run_id")

        if not workflow_id or not run_id:
            raise AssertionError(
                f"Cannot validate workflow output for scenario '{scenario.name}': "
                f"response missing workflow_id or run_id"
            )

        logger.info(
            "Waiting for workflow completion: %s/%s (timeout=%ss)",
            workflow_id,
            run_id,
            scenario.workflow_timeout,
        )
        final_status = self._poll_workflow_completion(
            workflow_id=workflow_id,
            run_id=run_id,
            timeout=scenario.workflow_timeout,
            interval=scenario.polling_interval,
        )

        if final_status != "COMPLETED":
            raise AssertionError(
                f"Workflow did not complete successfully for scenario "
                f"'{scenario.name}': status={final_status}"
            )

    def _validate_workflow_output(
        self, scenario: Scenario, response: dict[str, Any]
    ) -> None:
        """Validate workflow output against expected metadata baseline.

        Assumes workflow has already completed (called after _ensure_workflow_completed).

        Args:
            scenario: The scenario with expected_data set.
            response: The workflow start API response containing workflow_id/run_id.

        Raises:
            AssertionError: If metadata validation fails.
        """
        data = response.get("data", {})
        workflow_id = data.get("workflow_id")
        run_id = data.get("run_id")

        # Resolve extracted output base path
        base_path = (
            scenario.extracted_output_base_path or self.extracted_output_base_path
        )
        if not base_path:
            raise AssertionError(
                f"Cannot validate workflow output for scenario '{scenario.name}': "
                f"extracted_output_base_path not set on scenario or test class"
            )

        # Load actual and expected data
        logger.info(
            "Loading actual output from %s/%s/%s", base_path, workflow_id, run_id
        )
        actual = load_actual_output(
            base_path,
            workflow_id,
            run_id,
            subdirectory=scenario.output_subdirectory,
        )

        logger.info("Loading expected data from %s", scenario.expected_data)
        expected = load_expected_data(scenario.expected_data)

        # Compare
        gap_report = compare_metadata(
            expected=expected,
            actual=actual,
            strict=scenario.strict_comparison,
            ignored_fields=scenario.ignored_fields,
            expected_file=scenario.expected_data,
        )

        if gap_report.has_gaps:
            raise AssertionError(
                f"Metadata validation failed for scenario '{scenario.name}' "
                f"(baseline: {scenario.expected_data}):\n\n"
                + gap_report.format_report()
            )

        logger.info(
            "Metadata validation passed for scenario '%s': %d assets match expected baseline",
            scenario.name,
            len(actual),
        )

    def _validate_pandera_schemas(
        self,
        scenario: Scenario,
        response: dict[str, Any],
        schema_base_path: str,
    ) -> None:
        """Validate extracted workflow output against pandera YAML schemas.

        This runs after the workflow completes and validates the actual
        extracted data against pandera schemas for column types, value
        ranges, and record counts.

        Args:
            scenario: The scenario with schema_base_path set.
            response: The workflow start API response containing workflow_id/run_id.
            schema_base_path: Path to directory containing pandera YAML schemas.

        Raises:
            AssertionError: If pandera validation fails.
        """
        data = response.get("data", {})
        workflow_id = data.get("workflow_id")
        run_id = data.get("run_id")

        if not workflow_id or not run_id:
            raise AssertionError(
                f"Cannot validate pandera schemas for scenario '{scenario.name}': "
                f"response missing workflow_id or run_id"
            )

        # Build the extracted output path
        base_path = (
            scenario.extracted_output_base_path or self.extracted_output_base_path
        )
        if not base_path:
            raise AssertionError(
                f"Cannot validate pandera schemas for scenario '{scenario.name}': "
                f"extracted_output_base_path not set on scenario or test class"
            )

        extracted_output_path = f"{base_path}/{workflow_id}/{run_id}"

        logger.info(
            "Running pandera validation for scenario '%s' using schemas from %s",
            scenario.name,
            schema_base_path,
        )

        results = validate_with_pandera(
            schema_base_path=schema_base_path,
            extracted_output_path=extracted_output_path,
            subdirectory=scenario.output_subdirectory,
        )

        # Check if any validations failed
        failures = [r for r in results if not r["success"]]
        if failures:
            report = format_validation_report(results)
            raise AssertionError(
                f"Pandera validation failed for scenario '{scenario.name}':\n\n"
                + report
            )

        total_records = sum(r["record_count"] for r in results)
        logger.info(
            "Pandera validation passed for scenario '%s': %d schemas, %d total records validated",
            scenario.name,
            len(results),
            total_records,
        )

    def _validate_assets(
        self,
        scenario: Scenario,
        response: dict[str, Any],
        base_path: str,
    ) -> None:
        """Validate transformed assets against the pyatlan_v9 ``.validate()`` backbone.

        Cycles through every transformed-output record for the completed workflow,
        runs per-asset validation plus a referential-integrity (orphan) pass, and
        reports the outcome. Warn-first by default: failures are logged, not raised.
        Set ``asset_validation_strict`` (on the scenario or the test class) to
        turn failures into an ``AssertionError``, and ``asset_validation_rules``
        to add the opt-in create-time checks.

        Args:
            scenario: The scenario being validated.
            response: The workflow start API response containing workflow_id/run_id.
            base_path: Resolved extracted-output base directory (non-empty).

        Raises:
            AssertionError: Only when strict mode is enabled and validation fails,
                including when the transformed path yields no assets at all
                (missing, empty, or no ``*.json`` files).
        """
        data = response.get("data", {})
        workflow_id = data.get("workflow_id")
        run_id = data.get("run_id")
        if not workflow_id or not run_id:
            logger.info(
                "Skipping asset validation for scenario '%s': "
                "response missing workflow_id or run_id",
                scenario.name,
            )
            return

        transformed_path = os.path.join(
            base_path, workflow_id, run_id, scenario.output_subdirectory
        )
        logger.info(
            "Validating transformed assets for scenario '%s' at %s",
            scenario.name,
            transformed_path,
        )
        rules = (
            scenario.asset_validation_rules
            if scenario.asset_validation_rules is not None
            else self.asset_validation_rules
        )
        report = validate_transformed_dir(transformed_path, creation_rules=rules)
        strict = (
            scenario.asset_validation_strict
            if scenario.asset_validation_strict is not None
            else self.asset_validation_strict
        )

        if report.total == 0:
            # A missing directory, an empty one, or one holding only non-NDJSON
            # files (e.g. ``.parquet``) yields an empty report whose ``ok`` is
            # True. That is "nothing was validated", not "validation passed":
            # the check the scenario opted into never ran.
            message = (
                f"Asset validation found no transformed assets for scenario "
                f"'{scenario.name}' at {transformed_path}: the path is missing, "
                f"empty, or holds no NDJSON (*.json) files. Check that the "
                f"transform writes to output_subdirectory="
                f"'{scenario.output_subdirectory}'."
            )
            if strict:
                raise AssertionError(message)
            logger.warning("%s", message)
            return

        if report.ok:
            logger.info(
                "Asset validation passed for scenario '%s': %d/%d assets valid",
                scenario.name,
                report.passed,
                report.total,
            )
            return

        message = (
            f"Asset validation failed for scenario '{scenario.name}':\n\n"
            + report.format_report()
        )
        if strict:
            raise AssertionError(message)
        logger.warning("%s", message)

    def _poll_workflow_completion(
        self,
        workflow_id: str,
        run_id: str,
        timeout: int,
        interval: int,
    ) -> str:
        """Poll the workflow status until completion or timeout.

        The loop is
        :func:`~application_sdk.testing.harness._poll.until_deadline` (FND-240),
        which leaves the harness with **one** deadline idiom rather than three.
        This was the last ``time.time()`` one, and moving it to the monotonic
        clock is the point rather than a side effect: a wall-clock budget is
        wrong in both directions — an NTP step forward expires a wait that had
        time left, and a step backward extends one that should have ended.

        The unbounded transient tolerance is deliberately **kept**: an
        unsuccessful status response warns and polls on, for the whole budget,
        exactly as before. FND-240 notes the missing cap; picking a number for it
        needs evidence about how often a *local* Temporal answers unsuccessfully,
        which this change has none of, and a cap guessed here would turn a slow
        local server into a failed test.

        Args:
            workflow_id: The workflow ID.
            run_id: The run ID.
            timeout: Maximum seconds to wait.
            interval: Seconds between polls.

        Returns:
            str: The final workflow status (e.g., "COMPLETED", "FAILED").

        Raises:
            TimeoutError: If the workflow does not complete within the timeout.
        """
        for attempt in until_deadline(
            timeout,
            interval,
            label=f"workflow {workflow_id}/{run_id}",
        ):
            status_response = self.client.get_workflow_status(workflow_id, run_id)

            if not status_response.get("success", False):
                logger.warning("Workflow status check failed: %s", status_response)
                # Continue polling — transient failures are possible
            else:
                current_status = status_response.get("data", {}).get("status", "")
                logger.debug("Workflow status: %s", current_status)

                if current_status != "RUNNING":
                    return current_status

            if attempt.is_last:
                raise TimeoutError(
                    f"Workflow {workflow_id}/{run_id} did not complete "
                    f"within {timeout}s (elapsed: {attempt.elapsed:.0f}s, "
                    f"{attempt.number} attempt(s))"
                )

        raise AssertionError(  # pragma: no cover — the is_last branch fires first
            f"poll loop for workflow {workflow_id}/{run_id} ended without a "
            "final attempt"
        )

    def _get_nested_value(self, data: dict[str, Any], path: str) -> Any:
        """Get a value from a nested dictionary using dot notation.

        Args:
            data: The dictionary to search.
            path: Dot-separated path (e.g., "data.workflow_id").

        Returns:
            Any: The value at the path, or None if not found.
        """
        if not path:
            return data

        parts = path.split(".")
        current = data

        for part in parts:
            if current is None:
                return None

            if isinstance(current, dict):
                current = current.get(part)
            elif isinstance(current, list) and part.isdigit():
                index = int(part)
                current = current[index] if 0 <= index < len(current) else None
            else:
                return None

        return current

    def _run_all_scenarios(self) -> None:
        """Execute all scenarios sequentially (backward compatibility).

        Not prefixed with test_ so pytest does not discover it.
        Only used when __init_subclass__ did not generate individual tests.
        """
        if not self.scenarios:
            pytest.skip("No scenarios defined")

        for scenario in self.scenarios:
            self._execute_scenario(scenario)


def _generate_individual_tests(test_class: type[BaseIntegrationTest]) -> None:
    """Generate individual test methods for each scenario on the class.

    Each scenario becomes test_<scenario_name> so pytest shows them separately.

    Args:
        test_class: The test class to add methods to.
    """
    for scenario in test_class.scenarios:
        method_name = f"test_{scenario.name}"

        def make_test(s: Scenario):
            def test_method(self):
                self._execute_scenario(s)

            test_method.__doc__ = s.description or f"Test scenario: {s.name}"
            return test_method

        setattr(test_class, method_name, make_test(scenario))


# =============================================================================
# Public API (backward compat)
# =============================================================================


def generate_test_methods(test_class: type[BaseIntegrationTest]) -> None:
    """Generate individual test methods for each scenario.

    NOTE: This is now done automatically via __init_subclass__ when you
    define scenarios on your test class. You don't need to call this manually.

    Args:
        test_class: The test class to add methods to.
    """
    _generate_individual_tests(test_class)


def parametrize_scenarios(scenarios: list[Scenario]):
    """Create a pytest parametrize decorator for scenarios.

    Args:
        scenarios: List of scenarios to parametrize.

    Returns:
        A pytest.mark.parametrize decorator.
    """
    return pytest.mark.parametrize(
        "scenario",
        scenarios,
        ids=[s.name for s in scenarios],
    )
