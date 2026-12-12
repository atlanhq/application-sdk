# Example Integration Test

> **Deprecated — removed in v4.0.0.** This example uses the `BaseIntegrationTest` HTTP scenario framework. It and every name it is built from (`Scenario`, the assertion predicates, `lazy`, ...) emit a `DeprecationWarning` (FND-4659, FND-4911). Do not copy it for a new suite: use the in-process fixture kit described in `docs/guides/integration-fixtures.md`.

This is a complete, working example of the deprecated HTTP scenario framework.
It stays as a reference for maintaining a suite that still uses
`BaseIntegrationTest` until that suite migrates. It is not a starting point
for a new one.

## Quick Start

### 1. Set Environment Variables

```bash
# Server configuration
export APP_SERVER_URL=http://localhost:8000

# Database credentials (customize for your connector)
export EXAMPLE_DB_HOST=localhost
export EXAMPLE_DB_PORT=5432
export EXAMPLE_DB_USER=test_user
export EXAMPLE_DB_PASSWORD=test_password
export EXAMPLE_DB_NAME=test_db
```

### 2. Start Your Application Server

Make sure your connector application is running:

```bash
# Example: Start your connector
python your_connector_app.py
```

### 3. Run Tests

```bash
# Run all example tests
pytest tests/integration/_example/ -v

# Run with logging
pytest tests/integration/_example/ -v --log-cli-level=INFO

# Run specific scenario type
pytest tests/integration/_example/ -v -k "auth"

# Run single scenario
pytest tests/integration/_example/ -v -k "auth_valid_credentials"
```

## Files in This Directory

```
_example/
├── README.md              # This file
├── __init__.py            # Package marker
├── conftest.py            # Example-specific fixtures
├── scenarios.py           # Scenario definitions
└── test_integration.py    # Test class
```

### scenarios.py

Defines all test scenarios using the declarative format:

<!-- legacy-example: documents the deprecated BaseIntegrationTest scenario framework, removed in v4.0.0 -->
```python
from application_sdk.testing.integration import Scenario, lazy, equals

scenarios = [
    Scenario(
        name="auth_valid_credentials",
        api="auth",
        args=lazy(lambda: {"credentials": load_credentials()}),
        assert_that={"success": equals(True)}
    ),
    # ... more scenarios
]
```

### test_integration.py

The test class that runs scenarios:

<!-- legacy-example: documents the deprecated BaseIntegrationTest scenario framework, removed in v4.0.0 -->
```python
from application_sdk.testing.integration import BaseIntegrationTest
from .scenarios import scenarios

class TestExampleIntegration(BaseIntegrationTest):
    scenarios = scenarios
    server_host = "http://localhost:8000"
```

### conftest.py

Pytest fixtures specific to this example:

- `example_credentials` - Load credentials from env
- `skip_if_no_server` - Skip if server unavailable
- `skip_if_no_database` - Skip if database unavailable

## Maintaining an Existing Suite

These steps describe how a `BaseIntegrationTest` suite is laid out, for editing
one that already exists. Do not copy this directory to start a new suite; use
the in-process fixture kit in `docs/guides/integration-fixtures.md`.

### Step 1: Update Credential Loading

Edit `scenarios.py` to load your connector's credentials:

```python
def load_credentials():
    return {
        # Your credential fields
        "account": os.getenv("SNOWFLAKE_ACCOUNT"),
        "username": os.getenv("SNOWFLAKE_USER"),
        "password": os.getenv("SNOWFLAKE_PASSWORD"),
        "warehouse": os.getenv("SNOWFLAKE_WAREHOUSE"),
    }
```

### Step 2: Define Your Scenarios

Add scenarios for your connector's specific behavior:

```python
scenarios = [
    # Auth with OAuth
    Scenario(
        name="auth_oauth",
        api="auth",
        args=lazy(lambda: {
            "credentials": {
                "client_id": os.getenv("CLIENT_ID"),
                "client_secret": os.getenv("CLIENT_SECRET"),
            }
        }),
        assert_that={"success": equals(True)}
    ),

    # Preflight with specific config
    Scenario(
        name="preflight_with_warehouse",
        api="preflight",
        args=lazy(lambda: {
            "credentials": load_credentials(),
            "metadata": {
                "warehouse": "COMPUTE_WH",
                "databases": ["TEST_DB"],
            }
        }),
        assert_that={"success": equals(True)}
    ),
]
```

### Step 3: Update Test Class

Edit `test_integration.py`:

<!-- legacy-example: documents the deprecated BaseIntegrationTest scenario framework, removed in v4.0.0 -->
```python
class MyConnectorIntegrationTest(BaseIntegrationTest):
    scenarios = scenarios
    server_host = os.getenv("APP_SERVER_URL", "http://localhost:8000")
    workflow_endpoint = "/extract"  # If different from /start

    @classmethod
    def setup_test_environment(cls):
        # Create test data
        pass

    @classmethod
    def cleanup_test_environment(cls):
        # Clean up test data
        pass
```

### Step 4: Update Fixtures

Edit `conftest.py` with your connector-specific fixtures.

## Scenario Categories

### Authentication Scenarios

Test different authentication methods and edge cases:

- Valid credentials
- Invalid credentials
- Missing fields
- Expired tokens (if applicable)
- Different auth methods (OAuth, API key, etc.)

### Preflight Scenarios

Test configuration validation:

- Valid configuration
- Invalid credentials
- Missing permissions
- Non-existent resources
- Edge case configurations

### Workflow Scenarios

Test workflow execution:

- Successful extraction
- Partial failures
- Invalid configurations
- Timeout handling

## Asset Validation (on by default)

Every **workflow** scenario also validates the transformed assets it produced
against the `pyatlan_v9` `.validate()` backbone, plus a referential-integrity
(orphan) pass that flags child assets whose parent `(typeName, qualifiedName)`
is missing from the batch. This runs automatically once an extracted-output path
is resolvable — set `extracted_output_base_path` on the scenario or the test
class (the same path used for baseline comparison / pandera schemas).

It is **warn-first**: failures are logged, not raised, so a connector with
pre-existing invalid output does not immediately go red. Once a connector is
clean, opt into hard-fail:

<!-- legacy-example: documents the deprecated BaseIntegrationTest scenario framework, removed in v4.0.0 -->
```python
class MyConnectorTest(BaseIntegrationTest):
    extracted_output_base_path = "./local/tmp/artifacts/apps/myapp/workflows"
    asset_validation_strict = True   # fail the scenario on any invalid/orphaned asset
    scenarios = scenarios
```

A run that produced no transformed assets at all — the
`<base>/<workflow_id>/<run_id>/<output_subdirectory>` path is missing, empty,
or holds no `*.json` NDJSON files — is not a pass: it fails in strict mode and
logs a warning naming the path otherwise.

Turn the check off for a class or a single scenario with `validate_assets = False`.

## Assertion Examples

<!-- legacy-example: documents the deprecated BaseIntegrationTest scenario framework, removed in v4.0.0 -->
```python
from application_sdk.testing.integration import (
    equals, exists, one_of, contains, is_not_empty,
    greater_than, matches, all_of, any_of
)

assert_that = {
    # Basic equality
    "success": equals(True),

    # Check existence
    "data.workflow_id": exists(),

    # Check in list
    "data.status": one_of(["RUNNING", "COMPLETED"]),

    # String contains
    "message": contains("successful"),

    # Numeric comparison
    "data.count": greater_than(0),

    # Regex match
    "data.id": matches(r"^[a-f0-9-]+$"),

    # Combined assertions
    "data.name": all_of(exists(), is_not_empty()),
}
```

## Troubleshooting

### "Server not available"

Ensure your application server is running:

```bash
curl http://localhost:8000/server/health
```

### "Credentials not loading"

Check environment variables are set:

```bash
env | grep EXAMPLE_
```

### "Assertion failed"

Run with debug logging:

```bash
pytest tests/integration/_example/ -v --log-cli-level=DEBUG
```

### "Timeout"

Increase the timeout in test class:

<!-- legacy-example: documents the deprecated BaseIntegrationTest scenario framework, removed in v4.0.0 -->
```python
class MyTest(BaseIntegrationTest):
    timeout = 60  # Increase from default 30
```

## Best Practices

1. **Use lazy() for credentials** - Prevents failures at import time
2. **Test negative cases** - Invalid inputs, missing permissions
3. **Clean up test data** - Use setup/cleanup hooks
4. **Use descriptive names** - `auth_expired_token` not `test_3`
5. **Document scenarios** - Use the description field
6. **Skip unavailable tests** - Use skip/skip_reason fields
