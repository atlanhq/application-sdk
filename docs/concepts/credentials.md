# Credentials

The Application SDK provides a typed credential system that eliminates `dict["password"]`-style access patterns. Credentials are stored in a `SecretStore` and resolved at runtime into strongly-typed objects via `resolve_credential()`.

---

## CredentialRef

A `CredentialRef` is a pointer to a credential stored externally. It carries a name and optional routing metadata (store name, credential GUID, type hint). App code holds refs, not raw secrets.

```python
from application_sdk.credentials import basic_ref, api_key_ref, bearer_token_ref

# Point to a basic credential named "my-db"
ref = basic_ref("my-db")

# Point to an API key credential
ref = api_key_ref("my-service")
```

### Factory functions

| Function | Credential type | Fields resolved |
|----------|----------------|-----------------|
| `basic_ref(name)` | `BasicCredential` | `username`, `password` |
| `api_key_ref(name)` | `ApiKeyCredential` | `api_key`, `header_name`, `prefix` |
| `bearer_token_ref(name)` | `BearerTokenCredential` | `token`, `expires_at` |
| `oauth_client_ref(name)` | `OAuthClientCredential` | `client_id`, `client_secret`, `token_url`, `scopes`, `access_token`, `refresh_token`, `expires_at` |
| `certificate_ref(name)` | `CertificateCredential` | `cert_data`, `key_data`, `ca_data`, `passphrase` |
| `git_ssh_ref(name)` | `GitSshCredential` | `key_data`, `passphrase` |
| `git_token_ref(name)` | `GitTokenCredential` | `token`, `expires_at` |
| `atlan_api_token_ref(name)` | `AtlanApiToken` | `token`, `base_url`, `expires_at` |
| `atlan_oauth_client_ref(name)` | `AtlanOAuthClient` | `client_id`, `client_secret`, `token_url`, `scopes`, `access_token`, `refresh_token`, `expires_at`, `base_url` |
| `legacy_credential_ref(guid, credential_type="unknown")` | `RawCredential`, or the typed credential for `credential_type` | `data` (raw dict) — **deprecated**, removed in v4.0. See [the GUID route](#rawcredential-guid-route) for replacements |

All factory functions accept an optional `store_name` keyword argument (default: `"default"`) to route to a specific `SecretStore`.

!!! note "Exchanging an `AtlanOAuthClient` for a token"

    Pass the credential to `create_async_atlan_client()` (or use `AtlanClientMixin`). It hands `client_id` and `client_secret` to pyatlan's `AsyncAtlanClient`, whose token manager does the exchange and refresh, including the in-cluster Heracles request shape. `AtlanOAuthClient.effective_token_url` and `AtlanOAuthClient.build_token_request_data()` are deprecated (removal in v4.0.0): no SDK exchange used them, so `ATLAN_INTERNAL_HERACLES_URL` never changed a real token request.

---

## Credential Types

All credential types are frozen Pydantic models.

`expires_at` (bearer, OAuth and their subclasses) is a timezone-aware `datetime`, or `None` when no expiry is known. It accepts an ISO 8601 string or a `datetime` (a naive value is read as UTC); an unparsable value raises when the credential is built, rather than reading as "never expires". `scopes` accepts a list or one space-delimited string.

The two entry points raise different exceptions. Resolving a credential (`resolve_credential()`, or the registry's `parse()`) raises `CredentialParseError`; its message names each failing field and the reason, never the stored value, and it chains no cause. Constructing a model directly, such as `BearerTokenCredential(token="t", expires_at="garbage")`, raises pydantic's `ValidationError`, which the built-in models keep free of input values (`hide_input_in_errors`).

```python
from application_sdk.credentials import (
    BasicCredential,
    ApiKeyCredential,
    BearerTokenCredential,
    OAuthClientCredential,
    CertificateCredential,
    RawCredential,
    AtlanApiToken,
    AtlanOAuthClient,
)
```

### BasicCredential

```python
cred: BasicCredential = await self.context.resolve_credential(basic_ref("my-db"))
print(cred.username)   # str
print(cred.password)   # str
```

### ApiKeyCredential

```python
cred: ApiKeyCredential = await self.context.resolve_credential(api_key_ref("my-svc"))
header = f"{cred.header_name}: {cred.prefix}{cred.api_key}"
```

### OAuthClientCredential

```python
cred: OAuthClientCredential = await self.context.resolve_credential(oauth_client_ref("my-oauth"))
# cred.needs_refresh() → bool (True if access_token is absent or expired)
```

### RawCredential (GUID route)

A `credential_guid` resolves to a `RawCredential` unless the ref names a `credential_type`.

```python
ref = CredentialRef.resolve(input)  # direct mode + credential_guid → GUID ref
cred: RawCredential = await self.context.resolve_credential(ref)
value = cred.data.get("some_field")
# or equivalently: cred.get("some_field")
```

!!! note "The `credential_guid` route is supported"

    `credential_guid` is how the platform names the credential for every direct-mode (non-agent) run, so the GUID route is a supported production path, not a legacy one. The resolver reads the credential through `DaprCredentialVault`: its non-secret config from the object store, merged with its secrets from the secret store. Only the public `legacy_credential_ref()` constructor is deprecated (removed in v4.0). Replace it by what the call passes:

| Old call | Replacement | Resolves to |
|---|---|---|
| `legacy_credential_ref(guid)` | `CredentialRef.resolve(input)` | `RawCredential` |
| `legacy_credential_ref(guid, credential_type="api_key")` | `CredentialRef(name=guid, credential_type="api_key", credential_guid=guid)` | `ApiKeyCredential` (the registry parser for that type) |

`CredentialRef.resolve(input)` always builds the GUID ref with `credential_type="unknown"`, so it only replaces the untyped call. A caller that passed a `credential_type` keeps typed resolution by constructing the `CredentialRef` directly, as in the second row.

---

## Resolving Credentials

In `@task` methods, resolve via `self.context.resolve_credential()`:

```python
from application_sdk.credentials import basic_ref, BasicCredential

class MyConnector(App):
    @task
    async def connect(self, input: ConnectInput) -> ConnectOutput:
        ref = basic_ref("my-db")
        cred: BasicCredential = await self.context.resolve_credential(ref)
        conn = await open_connection(cred.username, cred.password)
        ...
```

`AppContext.resolve_credential()` calls the injected `SecretStore` (production: Dapr; tests: `MockSecretStore`) and deserialises the payload into the correct typed model.

---

## Routing a Workflow Input's Credentials

A connector input can name its credential four ways: a pre-built `CredentialRef` (the generic `credential_ref` field, or the `<app>_credential` field the contract toolkit generates), a `credential_guid`, an `agent_json` spec, or inline `credentials`. Do not write your own routing function for these. Call `route_credentials` in the entry point, pass the `(ref, inline)` pair to each `@task` input, and resolve it in the task with `resolve_credential_raw_or_inline`:

```python
from pydantic import Field

from application_sdk.contracts.base import Input
from application_sdk.credentials import (
    CredentialMap,
    CredentialRef,
    InlineCredentials,
    route_credentials,
)


class MyInput(AppInputContract):  # generated: credential_guid, agent_json, my_credential, ...
    credentials: InlineCredentials = Field(default_factory=list)


class MyTaskInput(Input):
    credential_ref: CredentialRef | None = None
    inline_credentials: CredentialMap = Field(default_factory=dict)


class MyApp(App):
    @entrypoint
    async def run(self, input: MyInput) -> MyOutput:
        ref, inline = route_credentials(input)
        await self.extract(MyTaskInput(credential_ref=ref, inline_credentials=inline))
        ...

    @task
    async def extract(self, input: MyTaskInput) -> ExtractOutput:
        raw = await self.context.resolve_credential_raw_or_inline(
            input.credential_ref, input.inline_credentials
        )
        client = MyClient.from_credentials(raw)  # same nested shape on both paths
        ...
```

`route_credentials` tries each source in this order:

1. **A pre-built ref wins.** `credential_ref` is checked first, then the one other populated `CredentialRef` field. If the input has several, name the one the run uses with a class attribute: `run_credential_field: ClassVar[str] = "my_credential"`. The preflight gate reads the same attribute, so the gate and the tasks always check the same credential.
2. **Strict routing.** A `credential_guid`, agent mode, or a populated `agent_json` goes through `CredentialRef.resolve`, the same call the preflight gate uses. `extraction_method="agent"` routes to the agent spec. `direct`, and a miner's `query_history` or `s3`, route by GUID. Any other value raises `CredentialRoutingError`, so a misspelled mode is refused rather than guessed. A misrouted agent run (agent mode with an empty spec) raises straight away too. It never falls back to the GUID or to inline credentials.
3. **Inline, for local dev and tests only.** If the input names no credential, the `credentials` field is used. Production never gets here: `/workflows/v1/start` strips `credentials` from every request, and the platform always sends a GUID or an agent spec. Inline credentials only reach a workflow started in-process, such as an `AppExecutor` integration test or a unit test.

Inline credentials always come out in one shape: a flat dict with dotted keys, like `{"host": "h", "extra.client_id": "c"}`. The same keys result whether the input sent `[{key, value}]` pairs, a nested dict, or `extra` as a JSON string. That shape fits `CredentialMap`, a bounded contract type that holds only scalar values (`CredentialValue = str | int | float | bool | None`), so it can pass through a `@task` input. `CredentialMap` also flattens a nested dict when it is assigned. `flatten_dotted_keys` and `expand_dotted_keys` convert losslessly between the flat and nested shapes. `resolve_credential_raw_or_inline` uses `expand_dotted_keys` to turn inline credentials back into the nested shape that `resolve_raw` returns.

---

## Required Fields at Submission

`application_sdk.credentials.requirements` reads which credential fields an app
requires from its generated forms, and `POST /workflows/v1/validate` uses it to
reject a workflow or credential that leaves one out, before anything runs (see
[Validating a workflow configuration](server.md#validating-a-workflow-configuration)).
The requirement comes from the contract itself: `required = true` on a
`FieldSpec` in `credentials.pkl` is generated into the credential form
`<credential-type>.json` and the workflow form's agent schema. An app doesn't
declare anything extra.

```python
from application_sdk.credentials.requirements import (
    credential_form,
    credential_from_pairs,
    missing_required_fields,
)

form = credential_form(generated_dir, "atlan-connectors-bigquery")
missing_required_fields(form, credential_from_pairs(pairs))
# ["extra.atlan_oauth_id"]  -- field paths only, never values
```

`canonical_credential` nests a flat credential (`extra.*`, `<authType>.*`,
`<authType>.extra.*`) the way `transform_agent_credentials` does at runtime. A
parity test pins the two together.

## Custom Credential Types

Register custom credential types via `register_credential_type`:

```python
from pydantic import BaseModel
from application_sdk.credentials import register_credential_type, CredentialRef

class SlackCredential(BaseModel, frozen=True):
    bot_token: str
    signing_secret: str

def _parse_slack(data: dict) -> SlackCredential:
    return SlackCredential(**data)

register_credential_type("slack", SlackCredential, _parse_slack)
```

Retrieve the registered class with `get_registry().get_class("slack")` (import `get_registry` from `application_sdk.credentials`).

---

## AtlanClientMixin

Mix in `AtlanClientMixin` when your App needs to call the Atlan API. The mixin provides `get_or_create_async_atlan_client()`, which returns the cached `AsyncAtlanClient` for the current execution if one exists, or creates and caches a new one.

```python
from application_sdk.credentials import AtlanClientMixin
from application_sdk.app import App, task

class MyConnector(AtlanClientMixin, App):
    @task
    async def push_lineage(self, input: LineageInput) -> LineageOutput:
        client = await self.get_or_create_async_atlan_client(input.credential)
        await client.asset.upsert(...)
        return LineageOutput(pushed=True)
```

---

## Secret Stores

`SecretStore` is a Protocol — the same interface is implemented by Dapr (production) and in-memory mocks (tests).

```python
from application_sdk.infrastructure import SecretStore

class SecretStore(Protocol):
    async def get(self, name: str) -> str: ...
    async def get_optional(self, name: str) -> str | None: ...
    async def get_bulk(self, names: list[str]) -> dict[str, str]: ...
    async def list_names(self) -> list[str]: ...
```

Methods return raw string values (often JSON-encoded). `CredentialResolver` parses the string into the requested typed model.

### Production

`DaprSecretStore` (the default in production) routes requests through the Dapr sidecar to whatever secret backend the Helm chart configures (Kubernetes Secrets, Vault, AWS Secrets Manager, etc.).

### `EnvironmentSecretStore`

Reads secrets from environment variables — useful for simple local setups or CI environments:

```python
from application_sdk.infrastructure import EnvironmentSecretStore

# Optional prefix — e.g. prefix="MYAPP_" maps secret "DB_PASSWORD" → env var "MYAPP_DB_PASSWORD"
store = EnvironmentSecretStore(prefix="")
```

### `MockSecretStore` (tests)

```python
from application_sdk.testing import MockSecretStore

store = MockSecretStore({
    "my-db": '{"type": "basic", "username": "admin", "password": "secret"}',
})
```

See [Testing Apps](apps.md#testing-apps) and [Integration Testing](../guides/integration-testing.md) for how to inject mock stores.

---

## agent_json ingress

`agent_json` names an agent-shape credential *reference* used by SDR
(customer-infra) runs. It reaches the SDK in an arbitrary combination of three
alias spellings (`agent_json`, `agentJson`, `agent-json`), four container
positions (top level, `metadata`, `connection_config`, `credentials` — the last
in both the v2 dict and the v3 `list[{key, value}]` shape) and three types (JSON
string, dict, `AgentCredentialSpec`). It may also carry a meaningless
placeholder: eleven marketplace packages default the Argo `agent-json` param to
a blob whose values are the key names (`{"port": "port", ...}`), that blob is
persisted on the connection record, and it is replayed verbatim into v3 typed
requests.

`application_sdk.credentials.ingress` is the only place that tolerates any of
that. **Every reader takes the typed field.** Do not add a guard of your own.

```python
from application_sdk.credentials import lift_agent_json, normalize_agent_json

# One value -> a typed spec, or None. None means "no agent reference here":
# absent, empty, unparseable, or a placeholder that fails typed validation.
spec = normalize_agent_json(raw_value)

# A whole request body -> the same body with every agent-json key stripped from
# every container and the typed spec promoted to `body["agent_json"]`.
body = lift_agent_json(await request.json())
```

Two things stay outside the normaliser:

- **`is_populated()` is the consumers' call.** A spec that validates but carries
  no fetch anchor (a name with no `secret-path`) is a real reference as far as
  ingress is concerned; whoever resolves it decides whether that is usable.
- **Connector subclasses.** Pass `spec_type=` (or use
  `declared_agent_spec_type(MyInput)`) when the reader's field narrows
  `agent_json` to an `AgentCredentialSpec` subclass, so validation uses that
  subclass's rules and the reader gets the type it declared.

A malformed body reaching a handler endpoint is answered with **422** naming the
offending field, not a plain-text 500.

### Declared sources (format 2)

A legacy `agent_json` is a flat key → string map: nothing says whether
`basic.username` holds a username or the name of a secret holding it. So
`key-type: single-key` looks every value up as a secret name and guesses from
the store's answer, and multi-key substitutes any value that happens to match a
bundle key. That guessing is deprecated (FND-4361).

In `"format": 2` every field declares its source, modelled on Kubernetes
`value` / `valueFrom` (Dapr components use the same `secretKeyRef` shape):

```json
{
  "format": 2,
  "agent-name": "my-agent",
  "secret-manager": "awssecretmanager",
  "aws-region": "us-east-1",
  "auth-type": "basic",
  "host": {"value": "db.example.com"},
  "port": {"value": 3306},
  "basic.username": {"value": "svc_reader"},
  "basic.password": {"valueFrom": {"secretKeyRef": {"name": "prod/mysql", "key": "password"}}},
  "extra.ca_cert": {"valueFrom": {"fileRef": {"path": "objectstore://certs/ca.pem"}}}
}
```

- **Envelope keys** (`agent-name`, `secret-manager`, `aws-region`,
  `aws-auth-method`, `azure-auth-method`, `auth-type`, `agent-type`,
  `connectBy`) stay plain values. `key-type` and `secret-path` are rejected:
  per-field sources replace both.
- **Every other key** holds exactly one of `{"value": X}` or
  `{"valueFrom": {...}}`, and `valueFrom` holds exactly one of
  `secretKeyRef {name, key}` or `fileRef {path}`. Anything else fails parsing
  with a `CredentialParseError` naming the field (never its value).
- **`value`** is used as entered, in its own type (`port` stays an int). It
  never reaches the secret store. Not for a sensitive field: see
  [Sensitive fields must come from the secret store](#sensitive-fields-must-come-from-the-secret-store).
- **`secretKeyRef`** is looked up strictly. Each `name` is fetched once; `key`
  picks the field from a bundle secret (Kubernetes, Vault, an AWS JSON secret).
  For a single-value secret (Azure Key Vault, GCP, a plain AWS string), set
  `key` equal to `name`. There is no fallback, because the field is known to
  be a secret. Each failure goes to whoever can fix it:

  | Store answer | Error | Audience |
  |---|---|---|
  | Secret, or the key inside it, absent | `CredentialNotFoundError` | USER |
  | Refused: access denied, invalid name, Dapr 403 scoping | `AgentSecretReadError` (PRECONDITION, `suggested_action`, `retryable` from the store) | USER |
  | Throttled or a transient server error | `SecretStoreTransientError` (retryable) | PLATFORM |
  | Outage: unreachable, cold start | `SecretStoreUnreachableError` / `SecretStoreUnavailableError` | PLATFORM |

  On an SDR the store and its identity are the customer's, so a refused
  declared ref is theirs to fix. The preflight row reports it as a config gap,
  not a store outage.
- **`fileRef`** is handed to `resolve_credential_file` like any
  `objectstore://` value.

**Apps don't change.** `AgentCredentialSpec` normalizes a format-2 payload at
ingress into the flat shape apps already read, plus a reserved `value-sources`
map of the declared `secretKeyRef`s. Typed subclasses (`port: int`,
`extra="forbid"`) validate unchanged. `is_populated()` is true. The map survives
`to_raw_dict()` → `model_validate()` and serialized workflow inputs, so a later
activity or child workflow still resolves strictly. It is removed before
credentials reach the handler. A legacy payload's serialized form gains no key.
The wire contract is recorded in
[cross-repo contracts](../standards/cross-repo-contracts.md#the-declared-source-agent_json-format-2).

### Sensitive fields must come from the secret store

A legacy payload keeps a field's own value when the store has no entry for it
(`secret-path` substitution, and the `key-type: single-key` probe), and a
format-2 field may declare `{"value": ...}`. For a password, a key or a token,
that fallback means a real secret was typed into the workflow configuration,
which is stored and shown with it. So for a **sensitive** field of the selected
auth type the value must come from the store, in every format:

- `resolve_agent_credential` raises `CredentialValidationError` (INVALID_INPUT,
  USER) naming the fields, never their values.
- The SDR preflight's secret-store row fails as a config gap (`fatal`, not
  `store_down`).
- The GUID path's agent-sourced configs (`credentialSource: agent`) raise the
  same error.

A field is sensitive when the app's credential template
(`atlan-connectors-*.json` / `csa-connectors-*.json` under
`ATLAN_CONTRACT_GENERATED_DIR`) renders it with the `password` widget or marks
it `sensitive`, or when its name ends in a secret word (`password`, `secret`,
`token`, `private_key` / `privateKey`, `api_key`, `passphrase`, `keytab`,
`service_account_json`, `connection_string`, …; `…_id` never matches). See
`application_sdk.common.sensitive_fields`. Fields under another auth type's
group (`iam_user.password` when `auth-type` is `basic`) are never sent, so they
are not checked. Non-sensitive fields keep the legacy fallback.

SDR apps are held to this by conformance P076 (secret fields render masked) and
P077 (the locked SDK carries the guard).

---

## Utility: resolve_credential_file

`resolve_credential_file(value, filename, dest_dir=..., raise_on_error=True)` turns a credential field that carries a file (a keytab, a CA certificate, a `krb5.conf`) into a local path. It accepts three formats: an Atlan upload reference, an `objectstore://<key>` in the deployment object store, or base64 content from the secret store.

```python
from application_sdk.credentials.utils import resolve_credential_file

keytab_path = await resolve_credential_file(
    credentials.get("keytab"), "keytab.keytab", raise_on_error=True
)
```

Whatever the format, every file lands at `<private directory>/<filename>`: the directory new and owner-only (0700), the file itself 0600. An Atlan upload reference used to land at a fixed path under the temp directory, named after the upload key and shared by every run; it now gets the same private directory, `filename` and cleanup as the other formats.

- **What it protects against:** other OS users on the host reading the file, and two connections that resolve the same `filename` overwriting each other's file.
- **What it doesn't:** code running as the same OS user, such as another connection handled by the same worker process, can still list the directory and open the file. Separating connections from each other at that level needs OS-level isolation (separate users or containers), which this utility doesn't provide.

- **One file:** omit `dest_dir`. Each call gets its own directory, so the returned path is different every time. Use the returned value; don't build the path yourself.
- **Several files in one directory:** create the directory with `credential_dir()` and pass it as `dest_dir`. Files go straight into it. Do this when a library reads several files from one directory, such as SAP CommonCryptoLib's `SECUDIR`:

  ```python
  from application_sdk.credentials.utils import credential_dir, resolve_credential_file

  secudir = credential_dir()
  await resolve_credential_file(pse_ref, "SAPSNCS.pse", secudir, raise_on_error=True)
  await resolve_credential_file(cred_ref, "cred_v2", secudir, raise_on_error=True)
  # Hand `secudir` to the library through per-connection configuration.
  ```

  Avoid passing the directory through a process-wide setting, such as an environment variable, if connections can overlap in one process. One connection can replace the setting after another sets it, but before the library reads its files, so a connection ends up using the other's credentials. If the library only reads a process-wide setting, serialize every connection that depends on it: hold one lock from setting the value until the library has read the files.

  Resolving a second file of the same name into one `credential_dir()` raises `FileExistsError` instead of replacing the first, including when two resolutions of the name run at once: the name is reserved atomically (as an empty 0600 file) before its content arrives.

  Only `credential_dir()` makes a `CredentialDir`. Constructing one directly raises `TypeError`, and `resolve_credential_file` honours one only if `credential_dir()` made that path in this process and it hasn't been removed yet; anything else raises `PermissionError`. A shared path can't pass as private on any platform.
- **A plain-string `dest_dir` is deprecated.** It still works, but the file goes into a new private directory *inside* it, not into `dest_dir` itself, and a `DeprecationWarning` is emitted. Plain strings are rejected in v4.0. Apps that need a fixed, shared directory switch to `credential_dir()`.
- **`filename` is a bare name.** A name that is empty, `.`, `..`, or contains a path separator or a NUL raises `CredentialParseError`. For an Atlan upload reference it raises even with `raise_on_error=False`: failures in that format have always propagated in either mode.
- **Owner-only and never half-written.** Each file is 0600. It is written to a temp file and renamed into place, so a reader never sees a partial keytab.
- **Removed with its scope.** Every private directory is registered with the narrowest scope that will remove it:
  - **A handler call** (`test_auth`, `preflight_check`, `fetch_metadata`, over HTTP, SDR or the preflight gate): deleted when the handler returns, so a long-lived server doesn't accumulate a directory of secrets per request. Don't keep a resolved path past the handler call.
  - **A task:** registered with the run on the worker that wrote it. The run's `cleanup_files` (called by the default `on_complete()`) deletes it when it runs on that worker, whatever `extra_paths` or `ATLAN_CLEANUP_BASE_PATHS` say. Temporal can schedule `cleanup_files` on another worker, so every worker also checks, once a minute, whether the runs it holds directories for have closed, and deletes those directories. It deletes all of them when it shuts down. The same check releases the run's [app state](apps.md#app-state) on that worker, closing a client cached there with `AtlanClientMixin`.
  - **Anywhere else** (a script): nothing tracks it, and the caller deletes it when done.
- **One store.** `objectstore://` downloads use the deployment store the app built at startup. A new store is built from the `DEPLOYMENT_OBJECT_STORE_NAME` binding only when no app context exists.

---

## Utility: parse_credentials_extra

For connectors that receive credentials as a flat dict (e.g. from Heracles), use `parse_credentials_extra` to extract nested fields:

```python
from application_sdk.credentials import parse_credentials_extra

raw = {"host": "db.example.com", "extra": '{"schema": "public"}'}
extra = parse_credentials_extra(raw)
# extra == {"schema": "public"}   ← returns the parsed extra dict only, not the full credentials
schema = extra.get("schema", "public")
```
