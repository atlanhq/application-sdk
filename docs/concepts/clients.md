# Clients

This module provides the necessary abstractions (clients) for interacting with various external systems required by applications, such as databases and HTTP-based services.

## Core Concepts

1.  **`ClientInterface` (`application_sdk.clients`)**:
    *   **Purpose:** An abstract base class defining the minimal contract for all clients. It requires implementing `async def load(self, credentials: dict[str, Any] | None = None)` for connection/setup and provides an optional `async def close()` for cleanup. Pass `credentials` alone; an override takes it as its first parameter and, when it is `None`, falls back to the credentials given to the constructor. `AzureClient` takes exactly this. Until v4.0.0, `BaseSQLClient` and `AsyncBaseSQLClient` still require `credentials`, and `BaseClient.load` is still declared `load(self, **kwargs)`, so a `BaseClient` override reads `kwargs.get("credentials")` (the examples below). The signature also carries `*args` and `**kwargs`, which are deprecated and will be removed in v4.0.0; they only keep existing overrides written as `load(self, **kwargs)` type-compatible.
    *   **Lifecycle:** Every client is an async context manager. `async with MyClient() as client:` calls `close()` when the block exits, including on an exception. `__aenter__` does not call `load()`, so call it inside the block with credentials. A subclass that overrides `close()` must call `super().close()`.
    *   **Extensibility:** Any class interacting with an external service should ideally inherit from this interface.

2.  **Specialized Clients:** The SDK provides concrete client implementations for specific services:
    *   **SQL Databases (`sql.py`):** For connecting to and querying SQL databases.
    *   **Non-SQL Systems (`base.py`):** For connecting to non-SQL data sources like REST APIs, or other services.

## SQL Client (`sql.py`)

Provides classes for interacting with SQL databases using SQLAlchemy.

### Key Classes

*   **`BaseSQLClient(ClientInterface)`**:
    *   **Purpose:** Handles synchronous connections and query execution using SQLAlchemy's standard engine and connection pool. Good for `@task` methods or setup steps that don't require high concurrency within the client itself.
    *   **Query Execution:** Dispatches `run_query` via `loop.run_in_executor` with a private `ThreadPoolExecutor` so the event loop (and the framework's auto-heartbeat task) keeps running during synchronous query execution.
*   **`AsyncBaseSQLClient(BaseSQLClient)`**:
    *   **Purpose:** Handles asynchronous connections and query execution using SQLAlchemy's async features (`create_async_engine`, `AsyncConnection`). Suitable for scenarios requiring non-blocking database I/O.
    *   **Query Execution:** Uses `async/await` directly with the async SQLAlchemy connection for `run_query`.

### Configuration and Usage

Both SQL client classes are typically **subclassed** for specific database types (e.g., PostgreSQL, Snowflake) rather than used directly.

1.  **Connection Configuration (`DB_CONFIG` - Class Attribute):**
    *   Define `DB_CONFIG` using the Pydantic model `DatabaseConfig` (`application_sdk.clients.DatabaseConfig`).
    *   **`template` (str):** SQLAlchemy connection string template using placeholders (e.g., `{username}`, `{host}`).
    *   **`required` (list[str]):** Keys that must be present in `credentials`/`credentials.extra`. `{password}` is resolved via `get_auth_token()` depending on `authType`.
    *   **`parameters` (list[str], optional):** Optional keys appended as URL query parameters when present in `credentials`/`extra`.
    *   **`defaults` (dict[str, Any], optional):** Default URL parameters always appended unless already in the template.
    *   **`connect_args` (dict[str, Any], optional):** Additional connection arguments to be passed directly to SQLAlchemy's `create_engine` or `create_async_engine`. Useful for driver-specific connection parameters that are not part of the connection URL. Defaults to `{}`. For psycopg2, psycopg and MySQLdb, which have no connect timeout of their own, `load()` adds `connect_timeout` (from `ATLAN_SQL_CLIENT_CONNECT_TIMEOUT_SECONDS`) unless `connect_args` or the URL already sets one.
    *   **Connect budget:** `load()` (building the connection string, including any STS `AssumeRole`, plus the first connect) is bounded by `ATLAN_SQL_CLIENT_CONNECT_TIMEOUT_SECONDS` (default 60). Connection-string construction runs off the event loop on both clients, with any STS call's timeouts shrunk to fit the budget. So does `BaseSQLClient`'s first connect, whose driver timeout is capped at the budget left by then. `AsyncBaseSQLClient` awaits its first connect on the loop. On expiry `load()` raises `SqlClientConnectTimeoutError`, a `SourceUnavailableError` (code `SOURCE_UNAVAILABLE_SQL_CLIENT_CONNECT_TIMEOUT`): like the network probe's connect timeout, a hard preflight gate retries it and blocks on it at the final attempt. Credential errors from `load()` (`SqlCredentialsParseError`, `SqlAwsCredentialsError`) are `CredentialError`s, so `except CredentialError` catches them.
    *   **Missing packages:** a missing `atlan-application-sdk[sql]` extra, a missing driver for the URL's dialect (e.g. `psycopg`), or a dialect name SQLAlchemy has no plugin for makes `load()` raise `SqlClientDependencyMissingError`, a `PreconditionError` (code `PRECONDITION_SQL_CLIENT_DEPENDENCY_MISSING`, audience `APP_OWNER`, not retryable) whose message names the missing module or dialect. Nothing reached the source, so it is not reported as a connect failure.
    *   **`pool_pre_ping` (bool, optional):** Whether SQLAlchemy should test pooled connections for liveness before checkout. Defaults to `True` for backward compatibility; connector subclasses can set this to `False` when a dialect or endpoint has an unsafe ping/close path and the connector performs its own explicit validation query.
    *   **Credentials Note:** The `credentials` dictionary can include an `extra` field (JSON or dict). Lookups for `required` and `parameters` first check `credentials`, then `extra`.

2.  **Loading (`load` method):**
    *   Called with a `credentials` dictionary.
    *   Builds the final SQLAlchemy connection string using `DB_CONFIG` and `credentials` (including authentication handling).
    *   Creates the SQLAlchemy engine (`self.engine`) and connection (`self.connection`).
    *   **RDS IAM auth (`authType` `iam_user` or `iam_role`):** the token `load()` puts in the engine URL is accepted by RDS for new connections for only 15 minutes. `load()` therefore registers a `do_connect` listener on the engine (an async client's `sync_engine`): once the token is 10 minutes old, the next new connection calls `get_sqlalchemy_connection_string()` again (for `iam_role`, another STS `AssumeRole`) and connects with the fresh token, which later connections reuse until it ages in turn. The call runs on a worker thread; on `AsyncBaseSQLClient` it is offloaded, so the event loop stays free while STS answers. Connections opened during a refresh wait for it rather than calling STS again. Open pooled connections are unaffected. A connector that overrides `get_sqlalchemy_connection_string()` gets its override called for the refresh too, so for IAM auth the override must be safe to call repeatedly, from any thread, and must return a fresh token each time. A password set in `DB_CONFIG.connect_args` is left as is.

3.  **Executing Queries (`run_query` method):**
    *   Takes a SQL query string, an optional `batch_size` and optional `params`.
    *   Executes the query using the established connection.
    *   Yields results in batches (lists of dictionaries), each row keyed by its column name, lower-cased. Both clients key rows the same way, so a source that reports `DATABASE_NAME` still yields `row["database_name"]`, and swapping `sql_client_class` between them does not change the keys. Two columns with the same key (for example `t.name` and `c.name` selected without aliases, or `Id` and `ID`) raise `SqlDuplicateColumnError`, which names them, instead of yielding rows with one value dropped. Alias the columns so each name is distinct.
    *   **A driver failure raises `SqlPandasResultError` in both clients**, whether it happens on connect, execute or fetch. It is `retryable=True`, with the driver's exception as its `__cause__`: the SDK has not classified it, so the activity's declared retry policy decides. Typed SDK errors (`SqlDuplicateColumnError`, `SqlBindParameterError`, ...) and cancellation pass through unchanged.
    *   **Bind user-supplied values with `params`, don't splice them into the SQL.** Write a `:name` placeholder in the query and pass `params={"name": value}`: the driver receives the value as a bound parameter, so text in it (a quote, a semicolon) cannot change the statement.

        ```python
        sql = "SELECT TABLE_NAME FROM ALL_TABLES WHERE REGEXP_LIKE(TABLE_NAME, :pattern)"
        async for batch in client.run_query(sql, params={"pattern": include_regex}):
            ...
        ```

        Every name in `params` must appear in the query as `:name`. A name the query never references raises `SqlBindParameterError` rather than running the query without that value. Without `params`, every colon in the query is treated as literal text, as before. Values are scalars (`SqlBindValue`: str, int, float, bool, Decimal, date/time, bytes or None). A placeholder may carry a cast, as in `:since::timestamp`; any other colon, such as `x::text` or `'12:30'`, stays literal, as does a `:name` inside quoted text or a comment. Quoting follows standard SQL (`''` doubles a quote, a backslash is literal), plus backtick identifiers and Postgres dollar quotes.

### Example `DB_CONFIG`

```python
# In your subclass definition (e.g., my_connector/clients.py)
from application_sdk.clients import BaseSQLClient, DatabaseConfig

class SnowflakeClient(BaseSQLClient):
    DB_CONFIG = DatabaseConfig(
        template="snowflake://{username}:{password}@{account_id}",
        required=["username", "password", "account_id"],
        parameters=["warehouse", "role"],
        defaults={"client_session_keep_alive": "true"},
        connect_args={},  # Optional: driver-specific connection arguments (e.g. {"connect_timeout": 30} for PostgreSQL)
        pool_pre_ping=True,  # Optional: disable only if the dialect's pre-ping path is unsafe
    )
```

### Interaction with Tasks

`BaseSQLClient` establishes the connection and holds the SQLAlchemy engine, which is used by `@task` methods to execute queries.

*   **Role of `BaseSQLClient`:** Creates and manages the underlying database connection (`self.engine`) based on `DB_CONFIG` and credentials. Provides the configured engine and the `run_query` method to other components.
*   **Role of `@task` methods:**
    *   On a `SqlApp` subclass, the `extract_*` tasks (e.g., `extract_tables`, `extract_columns`) load a `sql_client_class` instance with the run's credentials and stream each `fetch_*_sql` query's rows through `client.run_query(query)`.
    *   The matching `transform_*` tasks pass those rows to the `map_*` asset mappers.
    *   A custom `@task` that needs its own query creates a client instance, calls `load()` with a credentials dict, and calls `client.run_query(query)` the same way.

**Simplified Flow:**
`@task method` → creates `BaseSQLClient` → `client.load(credentials=cred_dict)` → `client.run_query(query=...)` → yields row batches → asset mapper.

`get_results` and `get_batched_results` read through `pd.read_sql_query`, passing the query as a SQLAlchemy `text()` clause (literal colons escaped) on the SQLAlchemy connection. There is no raw DBAPI path. pandas uses SQLAlchemy only when the installed sqlalchemy meets its own minimum, which is why the `[sql]` extra requires `sqlalchemy>=2.0.42`.

### Cancelling a running query

`get_results`, `get_batched_results` and `run_query` run the driver call on a worker thread through `run_in_thread(handle.bind(...), ...)` (see [Tasks](tasks.md#cancelling-a-blocking-call-at-the-driver)). When the awaiting task is cancelled:

1. The read hands control back to the event loop at once.
2. `cancel_cursor(dbapi_cursor)` is called on the `sdk-cancel-` pool with the DBAPI cursor the statement is running on. The cursor is registered by a SQLAlchemy `before_cursor_execute` listener the client attaches to its engine, from inside the worker thread.
3. Once the driver call returns, the connection is **invalidated** instead of being returned to the pool, so a pool with `pool_pre_ping` or a connect listener never re-validates a connection left mid-statement.

**`get_batched_results` (chunked) holds its connection while the chunks are read.** The connection stays checked out until the chunks are exhausted, a read fails, or the result is closed — including a close before the first chunk — so a batched read uses a pool slot for its whole iteration, as `run_query` does. Read each result before starting the next: with the default `QueuePool` (5 + 10 overflow), more than 15 unread results at once wait on `pool_timeout`.

- `for frame in results` behaves as before.
- `async for frame in results` reads each chunk with `run_in_thread`, off the event loop. A cancel stops further reads and drops the connection once the fetch in flight returns; that fetch is not interrupted.
- The SDK's writers take the async path, so `write_batches(await client.get_batched_results(q))` reads off the loop with no app change. A write that fails or is cancelled closes the result, so the connection is not held until garbage collection.
- A result from an `AsyncEngine` is returned unchanged.

DBAPI has no standard cancel, so `cancel_cursor` is a no-op by default and the statement runs to completion on its thread. Override it with your driver's thread-safe cancel:

```python
class MyClient(BaseSQLClient):
    def cancel_cursor(self, dbapi_cursor) -> None:
        dbapi_cursor.cancel()  # must be safe to call from another thread
```

The override runs concurrently with the blocked driver call. A failure is logged at WARNING. Never stop or suspend a warehouse from it.

Clients that override these read paths (or call a driver directly with `run_in_thread`) get none of this automatically: `set()` the driver's cancel on `current_cancel_handle()` from inside the thread (see [Tasks](tasks.md#cancelling-a-blocking-call-at-the-driver)). `AsyncBaseSQLClient` reads run on the event loop, not a worker thread, so they are cancelled by the async driver directly.

## Base Client (`base.py`)

Provides a base implementation for clients that need to connect to non-SQL data sources with methods for HTTP GET and POST requests.

### Key Classes

*   **`BaseClient(ClientInterface)`**:
    *   **Purpose:** Handles HTTP-based connections and request execution for non-SQL data sources. Provides a foundation for building clients that interact with REST APIs, NoSQL databases, or other HTTP-based services.
    *   **HTTP Support:** Built-in support for HTTP GET and POST requests with configurable headers, authentication, and retry logic.
    *   **Extensibility:** Designed to be subclassed for specific non-SQL data sources.

### Configuration and Usage

The `BaseClient` class is typically **subclassed** for specific non-SQL data sources (e.g., REST APIs) rather than used directly.

1.  **HTTP Configuration:**
    *   **`http_headers` (HeaderTypes):** HTTP headers for all requests made by this client. Supports dict, Headers object, or list of tuples. GET and POST requests through the `execute_http_get_request` and `execute_http_post_request` methods will use this header and allow for override through the `headers` parameter.
    *   **`http_retry_transport` (httpx.AsyncBaseTransport):** HTTP transport for requests. The default httpx transport retries connection setup (connect errors and connect timeouts) up to 3 times. That retry happens before any request bytes are sent, so it is safe for POST. It does not retry read errors or status codes. It also verifies TLS with `get_ssl_context()`, so CAs in `SSL_CERT_DIR` are trusted. It sends each request through the proxy for its scheme (`HTTPS_PROXY` or `HTTP_PROXY`, then `ALL_PROXY`), unless the host matches `NO_PROXY`, by the rule every SDK connection follows (see [Outbound proxy](../configuration.md#outbound-proxy)); httpx skips those variables whenever a transport is given, so the default transport applies them itself. Override it for custom retry behavior, for example with `httpx-retries`. A replacement transport owns TLS verification and proxying (httpx ignores a per-client `verify=` and the proxy environment variables when a transport is given), so build its inner transport with `httpx.AsyncHTTPTransport(verify=get_ssl_context())`, and pass `proxy=` to it if the app runs behind an egress proxy.

2.  **Loading (`load` method):**
    *   Called with credentials and other configuration parameters.
    *   Should be implemented by subclasses to set up authentication headers and any required client state.
    *   Can optionally override `http_retry_transport` for advanced retry logic.

3.  **HTTP Request Methods:**
    *   **`execute_http_get_request()`:** Performs HTTP GET requests with configurable headers, parameters, and authentication.
    *   **`execute_http_post_request()`:** Performs HTTP POST requests with support for various data formats (JSON, form data, files, etc.).
    *   Pass `raise_on_error=True`. A request the source did not answer (network failure, timeout, dropped connection) then raises `HttpClientSourceUnavailableError` (a `SourceUnavailableError`, code `SOURCE_UNAVAILABLE_HTTP_CLIENT`) with the httpx error as `cause`; other errors, such as `httpx.PoolTimeout` (the client's own pool running dry) or an unsupported URL scheme, propagate unchanged, and the return type is `httpx.Response` rather than `httpx.Response | None`. Without it, the helpers log the error and return `None`, and emit a `DeprecationWarning`; the default becomes `True` in v4.0. Either way, any HTTP response, 4xx and 5xx included, is returned for you to check.
    *   Redirects: both helpers return a 301, 302 or 303 response as is. A GET follows redirects only with `follow_redirects=True`. A POST follows only a 307 or 308, which resend it with its body; it never follows a 301, 302 or 303, which would resend it as a GET without the body.
    *   Either helper follows a redirect only when it stays on HTTPS at the same origin (scheme, host and port), or upgrades `http://host` to `https://host` on the default ports. A redirect to another host or port, or to `http://`, is returned as is and logged as a warning. httpx would otherwise forward every header except `Authorization`, and a 307 or 308 body, to the new target.
    *   Pass every argument after `url` by keyword. Positional use emits a `DeprecationWarning`, and those parameters become keyword-only in v4.0.

4.  **Closing (`close` method):**
    *   All requests on one client share `http_retry_transport` and its connection pool, so concurrent requests (for example under `asyncio.gather`) do not close each other's connections.
    *   The pool stays open until `close()`. Use the client with `async with`, or call `close()` in a `finally` block, once you are done with it.

```python
async with MyApiClient() as client:
    await client.load(credentials=credentials)
    results = await asyncio.gather(*(client.fetch_data(e) for e in endpoints))
```

### Example `BaseClient` Subclass

```python
# In your subclass definition (e.g., my_connector/clients.py)
from typing import Dict, Any
from application_sdk.clients import BaseClient

class MyApiClient(BaseClient):
    async def load(self, **kwargs: Any) -> None:
        """Initialize the client with credentials and set up HTTP headers."""
        # Called as load(credentials=...); else use the constructor's credentials.
        credentials = kwargs.get("credentials")
        if credentials is None:
            credentials = self.credentials

        # Set up authentication headers
        self.http_headers = {
            "Authorization": f"Bearer {credentials.get('api_token')}",
            "User-Agent": "MyApp/1.0",
            "Content-Type": "application/json"
        }

        # Optionally set up custom retry transport for advanced retry logic
        # import httpx
        # from httpx_retries import Retry, RetryTransport
        # from application_sdk.clients import get_ssl_context
        # retry = Retry(total=5, backoff_factor=10, status_forcelist=[429, 500, 502, 503, 504])
        # self.http_retry_transport = RetryTransport(
        #     retry=retry,
        #     transport=httpx.AsyncHTTPTransport(verify=get_ssl_context()),
        # )

    async def fetch_data(self, endpoint: str, params: Dict[str, Any] = None) -> Dict[str, Any]:
        """Custom method to fetch data from the API."""
        response = await self.execute_http_get_request(
            url=f"https://api.example.com/{endpoint}",
            params=params,
            raise_on_error=True,  # an unreachable API raises SourceUnavailableError
        )
        if response.status_code == 200:
            return response.json()
        return {}

    async def create_resource(self, endpoint: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """Custom method to create a resource via POST."""
        response = await self.execute_http_post_request(
            url=f"https://api.example.com/{endpoint}",
            json_data=data,
            raise_on_error=True,
        )
        if response.status_code == 201:
            return response.json()
        return {}
```

### Advanced Retry Configuration

For applications requiring advanced retry logic (e.g., status code-based retries, rate limiting, custom backoff strategies), you can use the `httpx-retries` library:

```python
class MyApiClient(BaseClient):
    async def load(self, **kwargs: Any) -> None:
        credentials = kwargs.get("credentials")
        if credentials is None:
            credentials = self.credentials
        # Set up headers
        self.http_headers = {"Authorization": f"Bearer {credentials.get('token')}"}

        # Install httpx-retries: pip install httpx-retries
        import httpx
        from httpx_retries import Retry, RetryTransport

        from application_sdk.clients import get_ssl_context

        # Configure retry for status codes and network errors
        retry = Retry(
            total=5,
            backoff_factor=10,
            status_forcelist=[429, 500, 502, 503, 504]
        )
        # The replacement transport owns TLS verification; pass the SDK
        # context so CAs from SSL_CERT_DIR stay trusted.
        self.http_retry_transport = RetryTransport(
            retry=retry,
            transport=httpx.AsyncHTTPTransport(verify=get_ssl_context()),
        )
        # The RetryTransport can be overridden with a custom transport from libraries like `httpx-retries` through methods like `_retry_operation_async`. Check the library for more details.
```

## Redis Client (`redis.py`)

**Deprecated — removal in v4.0.0.** `RedisClient` and `RedisClientAsync` still work and emit a `DeprecationWarning`. Use `redis` / `redis.asyncio` directly instead.

They were built as distributed-lock helpers for the task lock activities (`execution/_temporal/lock_activities.py`). Those activities, and the lock interceptor that schedules them, are not registered by `create_worker` in v3, so `needs_lock` has no effect (see [Distributed locks](../upgrade-guide-v3.md#distributed-locks-deprecated-removed-in-v400)). They are unrelated to the deprecated `CapacityPool` (see [State, Secrets, Pub/Sub & Bindings](state-secrets-pubsub.md#capacitypool-deprecated)).

Requires the deprecated `[distributed_lock]` extra. Configuration env vars: `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD`, and `IS_LOCKING_DISABLED=false` to let the client connect. See `docs/configuration.md` for the full list.

## Azure Client (`azure/`)

`application_sdk.clients.azure` provides an Azure-specific client layer:

- `AzureClient` (`azure/client.py`) — base client for Azure service interactions.
- `AzureAuthProvider` (`azure/auth.py`) — handles Azure Service Principal authentication.

`azure-identity` is a core SDK dependency, so no extra is needed.

```python
from application_sdk.clients import AzureClient, AzureAuthProvider
```

## SSL Utilities (`ssl_utils.py`)

`application_sdk.common.ssl_utils` provides helpers for constructing SSL contexts from PEM certificates stored in a directory, and `application_sdk.clients` re-exports the two below. The old module path, `application_sdk.clients.ssl_utils`, still serves every name, but its names other than these two are deprecated and will be removed in v4.0.0:

```python
from application_sdk.clients import create_ssl_context_with_custom_certs

# cert_dir must contain ca.crt, client.crt, client.key files
ssl_ctx = create_ssl_context_with_custom_certs(cert_dir="/etc/ssl/my-app")
```

Use `get_ssl_context()` to let the SDK discover the certificate directory automatically from the `SSL_CERT_DIR` environment variable:

```python
from application_sdk.clients import get_ssl_context

ssl_ctx = get_ssl_context()   # returns True (default cert verification) if SSL_CERT_DIR is not set
```

Pass the resulting `ssl.SSLContext` via `DB_CONFIG.connect_args={"ssl": ssl_ctx}` for mutual-TLS database connections.

`BaseClient` applies this context to its default `http_retry_transport`, so `execute_http_get_request` and `execute_http_post_request` trust `SSL_CERT_DIR` CAs without extra setup. The context is read when the client is constructed.

## Prometheus Metrics

Every deployed application exposes its FastAPI metrics surface — SDK
custom metrics, HTTP server instrumentation, and `prometheus_client`
defaults — through a single FastAPI `/metrics` endpoint on
`containerPort` (default 8000). Combined pods also proxy Temporal SDK
Rust-core families from the loopback-only `127.0.0.1:9464` endpoint;
operators don't scrape that port directly.
`ATLAN_ENABLE_TEMPORAL_CORE_METRICS` (default `true`) gates only that
loopback binding, not the FastAPI route. See
[`docs/concepts/monitoring.md`](monitoring.md) for the full
architecture, including the Pushgateway path used by worker pods in
split deployments.

## Summary

The `clients` module abstracts interactions with external services.

`BaseSQLClient` subclasses (configured via `DB_CONFIG`) provide the database engine and query execution methods used by `@task` methods to fetch data. See [`docs/concepts/apps.md`](apps.md) for how `App` + `@task` orchestrate extraction and [`docs/concepts/tasks.md`](tasks.md) for the task contract pattern.

Temporal worker lifecycle (startup, shutdown, workflow dispatch) is managed by `application_sdk.execution` — see [`docs/concepts/entry-points.md`](entry-points.md) for how workers are started and how entrypoints map to workflows.

`BaseClient` provides a foundation for non-SQL data sources with HTTP request support through the `execute_http_get_request` and `execute_http_post_request` methods. The class also allows for custom retry logic to be configured through the `http_retry_transport` attribute which can be set to a `httpx.AsyncBaseTransport` instance, either through the `httpx` default transport or a custom transport from libraries like `httpx-retries`.
