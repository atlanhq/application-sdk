---
name: scaffold-app
description: >
  Bootstrap a new Atlan app repo from scratch. Generates pyproject.toml,
  Dockerfile, atlan.yaml, app/ package skeleton (contracts, handler, connector,
  clients), .env.example, and an initial run_dev.py. Branches on connector
  type (SQL vs REST) and auth type (basic, api_key, bearer, oauth).
mandatory_triggers:
  - "/scaffold-app"
  - "scaffold a new app"
  - "create a new connector"
optional_triggers:
  - "bootstrap app"
  - "new connector"
  - "create app skeleton"
owner: connector-platform-team
inputs:
  - app_name: string (kebab-case, e.g. "my-connector")
  - connector_type: enum[sql, rest] (default: sql)
  - auth_type: enum[basic, api_key, bearer, oauth_client] (default: basic)
outputs:
  - pyproject.toml
  - atlan.yaml
  - Dockerfile
  - .env.example
  - app/__init__.py
  - app/contracts.py
  - app/handler.py
  - app/connector.py
  - app/clients.py (sql only)
  - run_dev.py
gates: []
---

# scaffold-app

Bootstrap a new Atlan Application SDK connector repo from scratch. Run this first
when creating a brand-new connector — before running the `make-contract` skill.

Every Python block below is marked with the file it becomes and the connector
types that get it (`<!-- scaffold-file: ... -->`). `tests/unit/test_scaffold_app_skill.py`
assembles those blocks into an app for each connector type and runs pyright on it,
so a block that stops type-checking against the SDK fails CI. Keep the markers when
editing a block.

## What Gets Generated

```
{app_name}/
├── pyproject.toml             # uv project with atlan-application-sdk dep
├── atlan.yaml                 # App manifest (app_id, execution_mode, dapr config)
├── Dockerfile                 # SDK base image + uv sync + ENV ATLAN_APP_MODULE
├── .env.example               # All required env vars with example values
├── run_dev.py                 # Local dev script using run_dev_combined()
└── app/
    ├── __init__.py
    ├── contracts.py           # Input/Output models + credential model
    ├── handler.py             # Handler subclass (test_auth, preflight, metadata)
    ├── connector.py           # App subclass with @task methods
    └── clients.py             # BaseSQLClient subclass (SQL connectors only)
```

## Steps

### 1. Gather inputs

Ask the user for:
- `app_name` (kebab-case): e.g. `my-postgres-connector`
- `connector_type`: `sql` or `rest`
- `auth_type`: `basic`, `api_key`, `bearer`, or `oauth_client`

Infer class names: `MyPostgresConnector`, `MyPostgresHandler`, `MyPostgresClient` from kebab-case.

### 2. Generate `pyproject.toml`

```toml
[project]
name = "{app_name}"
version = "1.0.0"
requires-python = ">=3.11"
dependencies = [
    # Bounded at both ends (conformance D001): the floor is the SDK release
    # you scaffold against, the ceiling the next major. {sdk_extra} is `[sql]`
    # for a SQL connector and empty for REST.
    "atlan-application-sdk{sdk_extra}>={sdk_version},<4.0.0",
    "poethepoet>=0.34.0",
]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

# The package is `app/`, not a directory named after the project, so hatchling
# must be told; without this `uv sync` fails to build the project.
[tool.hatch.build.targets.wheel]
packages = ["app"]

[dependency-groups]
dev = [
    "pytest>=8.0",
    "pytest-asyncio>=0.23",
    # The conformance suite, capped at its 1.0.0 boundary (conformance D011).
    "atlan-application-sdk-conformance<=1.0.0",
]

[tool.poe.tasks]
download-components.shell = """
python -c "
import application_sdk, pathlib, shutil
src = pathlib.Path(application_sdk.__file__).parent / 'components'
shutil.copytree(src, 'components', dirs_exist_ok=True)
"
"""
```

Set `{sdk_version}` to the latest `atlan-application-sdk` release on PyPI.

For `connector_type: sql`, set `{sdk_extra}` to `[sql]`. The `[sql]` extra installs
SQLAlchemy, which `BaseSQLClient` imports when it connects; without it the first
extract fails with `SqlClientDependencyMissingError`. Also add the database
driver that `DB_CONFIG.template` names (step 8), e.g. `"psycopg[binary]"` for
`postgresql+psycopg`. For `connector_type: rest`, leave `{sdk_extra}` empty.

`download-components` copies the Dapr component YAMLs out of the installed `atlan-application-sdk` wheel — never curl them from `raw.githubusercontent.com` or the GitHub API; that pattern is blocked by conformance rule D009 (see `docs/standards/build-security.md`). Run it after `uv sync` and before starting `daprd` locally or in the Docker build. `poethepoet` (which provides the `poe` CLI) must be a main dependency, not a `dev`-only one — the Dockerfile's `uv sync --no-dev` would otherwise leave `poe` unavailable during the build.

### 3. Generate `atlan.yaml`

```yaml
app_id: {app_name}
execution_mode: native
splitDeploymentEnabled: true
dapr:
  objectstore:
    enabled: true
  secretstore:
    enabled: true
```

### 4. Generate `Dockerfile`

```dockerfile
FROM registry.atlan.com/public/app-runtime-base:3

WORKDIR /app

COPY pyproject.toml uv.lock* ./
RUN uv sync --no-dev --frozen
RUN uv run poe download-components

COPY app/ app/

ENV ATLAN_APP_MODULE=app.connector:{ClassName}App
ENV ATLAN_CONTRACT_GENERATED_DIR=app/generated
```

### 5. Generate `app/contracts.py`

REST connectors only get this block: their `run()` input and output. A SQL
connector's `SqlApp` brings its own (`ExtractionInput` / `ExtractionOutput`), so
for SQL generate this file with only the credential model below. Every field has
a default: `run_dev_combined` builds the input from `example_input` plus the
`credential_guid` it provisions.

<!-- scaffold-file: app/contracts.py variants=rest -->
```python
from pydantic import Field

from application_sdk.contracts import ConnectionRef, Input, Output


class {Name}Input(Input):
    connection: ConnectionRef = Field(default_factory=ConnectionRef)
    credential_guid: str = ""
    # Local directory the extract tasks write under.
    output_path: str = ""


class {Name}Output(Output):
    output_path: str = ""
    record_count: int = 0
```

For both connector types, add a credential model matching the selected `auth_type`.

### 6. Generate `app/handler.py`

Subclass `Handler` with `test_auth`, `preflight_check`, `fetch_metadata`. Use the appropriate
credential type from `contracts.py`. Return typed `AuthOutput`, `PreflightOutput`, `MetadataOutput`.

For SQL connectors, `fetch_metadata` should use the SQL client to list databases/schemas.

### 7. Generate `app/connector.py` (SQL variant)

<!-- scaffold-file: app/connector.py variants=sql -->
```python
from typing import Any

from application_sdk.templates import SqlApp

from app.clients import {Name}Client


class {Name}App(SqlApp):
    sql_client_class = {Name}Client

    fetch_database_sql = "SELECT ..."
    fetch_schema_sql = "SELECT ..."
    fetch_table_sql = "SELECT ..."
    fetch_column_sql = "SELECT ..."

    def map_database(self, record: dict[str, Any], connection_qn: str):
        from pyatlan_v9.model.assets import Database
        return Database.creator(name=record["database_name"], connection_qualified_name=connection_qn)

    # map_schema / map_table / map_column likewise. All four are required for
    # the default run(): the base ones raise Map*UnimplementedError.
```

Reference app: atlan-mysql-app. The `SqlApp` base `run()` extracts, transforms with the `map_*` methods, and uploads. If a query needs another query's result, override `run()` with the public helpers the `SqlApp` docstring lists (`resolve_credential_ref`, `build_task_input`, `build_transform_input`, `finalize_extraction`); do not reach for underscore-prefixed members.

For REST connectors, subclass `App` directly with custom `@task` methods and an explicit `App.upload()` call in `run()`:

<!-- scaffold-file: app/connector.py variants=rest -->
```python
from application_sdk.app import App, task
from application_sdk.contracts import UploadInput

from app.contracts import {Name}Input, {Name}Output


class {Name}App(App):
    @task(timeout_seconds=3600)
    async def fetch_entities(self, input: {Name}Input) -> {Name}Output:
        record_count = 0
        # ... fetch and write results under input.output_path, counting them ...
        return {Name}Output(output_path=input.output_path, record_count=record_count)

    # The ignore is needed while App.run is typed as run(self, input: Input):
    # pyright reports narrowing it to {Name}Input as an incompatible override.
    async def run(self, input: {Name}Input) -> {Name}Output:  # pyright: ignore[reportIncompatibleMethodOverride]
        fetch_out = await self.fetch_entities(input)

        # Required: push output to Atlan's upstream store (atlan-objectstore in SDR)
        # so the publish app can index it. The activity interceptor only writes
        # FileReferences to the customer-owned objectstore. Omitting this call
        # produces a silent failure in SDR — the DAG succeeds but nothing is published.
        # See docs/concepts/file-reference.md and ADR-0014.
        await self.upload(UploadInput(local_path=fetch_out.output_path))
        return fetch_out
```

### 8. Generate `app/clients.py` (SQL only)

`BaseSQLClient` builds the SQLAlchemy URL from the `DB_CONFIG` class attribute:
each name in `required` is read from the credential (or its `extra`), made
URL-safe, and substituted into `template`. A client without `DB_CONFIG` fails
every query with `SqlClientConfigError`. Swap the dialect and driver in
`template` for your source's (and add the driver to `dependencies`).

<!-- scaffold-file: app/clients.py variants=sql -->
```python
from application_sdk.clients.models import DatabaseConfig
from application_sdk.clients.sql import BaseSQLClient


class {Name}Client(BaseSQLClient):
    DB_CONFIG = DatabaseConfig(
        template="postgresql+psycopg://{username}:{password}@{host}:{port}/{database}",
        required=["username", "password", "host", "port", "database"],
    )
```

`parameters`, `defaults` and `connect_args` cover optional URL parameters and
driver arguments; see `docs/concepts/clients.md`.

### 9. Generate `.env.example`

Include all required env vars with placeholder values:
```bash
ATLAN_APP_MODULE=app.connector:{Name}App
ATLAN_TEMPORAL_HOST=localhost:7233
DAPR_HTTP_PORT=3500
DAPR_GRPC_PORT=50001
ATLAN_LOG_LEVEL=DEBUG
```

### 10. Generate `run_dev.py`

<!-- scaffold-file: run_dev.py variants=sql,rest -->
```python
import asyncio
from application_sdk.main import run_dev_combined
from app.connector import {Name}App

asyncio.run(
    run_dev_combined(
        {Name}App,
        credentials={
            "host": "localhost",
            "port": "5432",
            "authType": "basic",
            "username": "admin",
            "password": "secret",
            "extra": {"database": "mydb"},
        },
        example_input={
            "connection": {
                # ConnectionRef's wire shape: identity lives under "attributes",
                # in camelCase. Flat keys here validate but are ignored.
                "attributes": {
                    "name": "test-connection",
                    "qualifiedName": "default/{app_name}/1234567890",
                },
            },
        },
    )
)
```

## After Scaffolding

Tell the user:
1. Run `uv sync` to install dependencies.
2. Run `uv run poe download-components` to copy the Dapr component YAMLs out of the
   installed SDK wheel into `./components` (needed to run against an external
   `daprd`; `run_dev.py` in step 4 doesn't require this).
3. Copy and configure `.env.example → .env`.
4. Run `uv run python run_dev.py` to test the scaffold. `run_dev_combined()` boots
   an in-process workflow runtime and an embedded `daprd`, both downloaded and
   managed by the SDK; no Temporal or Dapr CLI needed. To instead mirror
   production against external services, see the optional external-infrastructure
   section of [Getting Started](../../docs/guides/getting-started.md).
5. Run the `make-contract` skill to generate the Pkl contract and `app/generated/`
   artifacts.
6. Run `uvx atlan-application-sdk-conformance==<version> gen-contract-ledger` to
   write `contract_schema.lock.json`, the ledger of the entrypoint contract's
   fields. Without it conformance reports every field as B006. `<version>` is the
   conformance version that runs `detect` in CI (the B006 finding prints this exact
   command); pin it rather than `uv run`, which uses the app's locked version and
   can write a ledger the newer checker still rejects. Re-run it whenever
   `contract/app.pkl` changes.
