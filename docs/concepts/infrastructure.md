# Infrastructure

The Application SDK accesses all external infrastructure — state, secrets, pub/sub, bindings, and capacity — through Protocol-based interfaces. Production code uses Dapr-backed implementations; tests inject in-memory mocks. App code never imports from `application_sdk.infrastructure._dapr` directly.

---

## InfrastructureContext

`InfrastructureContext` is a frozen dataclass that holds all infrastructure handles. It is stored in a process-level singleton and read by `get_infrastructure()` wherever infrastructure access is needed.

```python
from application_sdk.infrastructure import (
    InfrastructureContext,
    set_infrastructure,
    get_infrastructure,
    clear_infrastructure,
)
```

### Fields

| Field | Protocol | Default impl | Test impl |
|-------|----------|--------------|-----------|
| `secret_store` | `SecretStore` | `DaprSecretStore` | `MockSecretStore` |
| `state_store` | `StateStore` | `DaprStateStore` | `MockStateStore` |
| `storage` | `ObjectStore` | obstore S3/GCS/Azure | local filesystem |
| `upstream_storage` | `ObjectStore \| None` | `atlan-objectstore` (SDR only) | `None` |
| `event_binding` | `Binding` | `DaprBinding` | `MockBinding` |

All fields are optional (`None` by default). Accessing a `None` field raises a configuration error at runtime.

**Two-store architecture:** `storage` and `upstream_storage` serve distinct purposes. `storage` is the customer-owned deployment store used by the activity interceptor for task-to-task `FileReference` durability — intermediate data stays inside the customer's perimeter. `upstream_storage` is an Atlan-owned store provisioned by the atlan-configurator in SDR deployments; `App.upload()` routes through it so Atlan system apps (publish, QI, lineage) can read connector artifacts. When `upstream_storage` is `None` (local dev, Atlan-hosted), `App.upload()` falls back to `storage`. See [ADR-0014](../adr/0014-two-store-storage-architecture.md) and [Storage](storage.md) for full details.

`PubSub` and the deprecated `CapacityPool` are separate infrastructure capabilities managed by their own module-level singletons — see [State, Secrets, Pub/Sub & Bindings](state-secrets-pubsub.md) for usage.

---

## Setting Up Infrastructure

### Production

In production, `application_sdk.main` constructs `InfrastructureContext` from environment variables and calls `set_infrastructure()` once at startup. App code never constructs `InfrastructureContext` directly.

### Tests

Inject mock infrastructure in a pytest fixture:

```python
import pytest
from application_sdk.infrastructure import (
    InfrastructureContext,
    set_infrastructure,
    clear_infrastructure,
)
from application_sdk.testing import MockSecretStore, MockStateStore

@pytest.fixture
def infra():
    ctx = InfrastructureContext(
        secret_store=MockSecretStore({
            "my-db": '{"type": "basic", "username": "admin", "password": "secret"}',
        }),
        state_store=MockStateStore(),
    )
    set_infrastructure(ctx)
    yield ctx
    clear_infrastructure()
```

Call `clear_infrastructure()` in teardown so other tests start with a clean slate.

---

## Protocols

### StateStore

```python
class StateStore(Protocol):
    async def save(self, key: str, value: dict[str, Any]) -> None: ...
    async def load(self, key: str) -> dict[str, Any] | None: ...
    async def delete(self, key: str) -> bool: ...
    async def list_keys(self, prefix: str = "") -> list[str]: ...
```

### SecretStore

```python
class SecretStore(Protocol):
    async def get(self, name: str) -> str: ...
    async def get_optional(self, name: str) -> str | None: ...
    async def get_bulk(self, names: list[str]) -> dict[str, str]: ...
    async def list_names(self) -> list[str]: ...
```

Returns raw string values (often JSON-encoded). Used by `CredentialResolver` to fetch raw credential payloads. See [Credentials](credentials.md).

### Binding

```python
class Binding(Protocol):
    @property
    def name(self) -> str: ...

    async def invoke(
        self,
        operation: str,
        data: bytes | None = None,
        metadata: dict[str, str] | None = None,
    ) -> BindingResponse: ...
```

Wraps Dapr output bindings (queues, storage, SMTP, etc.). Accessed via `get_infrastructure().event_binding`. The event store is opt-in. Startup builds it when the sidecar lists the `EVENT_STORE_NAME` component, when `ATLAN_ENABLE_EVENTSTORE` is `true`, or, with that flag unset, when a component YAML for it is in the components directory; otherwise it is `None` and lifecycle events are skipped, with one `WARNING` per process on the first skip.

### CapacityPool

**Deprecated — removal in v4.0.0.** The framework never configured a pool and nothing in the SDK reads one; the `REDIS_*` env vars do not create one. See [State, Secrets, Pub/Sub & Bindings](state-secrets-pubsub.md#capacitypool-deprecated) for what to use instead.

---

## Accessing Infrastructure in App Code

Inside `@task` methods, access the context via `self.context`:

```python
class MyConnector(App):
    @task
    async def read_checkpoint(self, input: ReadInput) -> ReadOutput:
        infra = get_infrastructure()
        value = await infra.state_store.load(f"checkpoint:{input.connection_id}")
        ...
```

---

## Module Location

Public imports live in `application_sdk.infrastructure` — never import from the `_dapr` or `_redis` sub-packages directly:

```python
# Good
from application_sdk.infrastructure import InfrastructureContext, set_infrastructure
from application_sdk.infrastructure import StateStore, SecretStore  # Protocols

# Bad — private implementation detail
from application_sdk.infrastructure._dapr.client import DaprStateStore
```
