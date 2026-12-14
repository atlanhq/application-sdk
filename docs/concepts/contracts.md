# Contracts

Every boundary in the SDK — `run()`, `@task`, and `Handler` methods — uses exactly one `Input` model and one `Output` model. The framework validates this contract at class-definition time, before any code runs.

---

## Input and Output

`Input` and `Output` are Pydantic `BaseModel` subclasses with extra restrictions:

```python
from application_sdk.contracts import Input, Output

class ExtractInput(Input):
    connection_id: str
    max_records: int = 1000   # default = backwards compatible

class ExtractOutput(Output):
    record_count: int
    checkpoint: str
```

**Rules:**

- Add new fields with defaults — backwards compatible across workflow versions.
- Never remove fields or change their types — Temporal serialises task inputs/outputs; a type mismatch on replay crashes the worker.
- `NaN`, `Infinity` and `-Infinity` in a `float` field travel as JSON `NaN` / `Infinity` tokens and come back as the same float. `Input`, `Output`, `HeartbeatDetails` and `Record` set `ser_json_inf_nan="constants"`. Do not override it, because pydantic's default writes `null`: a `float` field then fails to decode and a `float | None` field silently becomes `None`.
- Build a task's `Output` with its final values. Pydantic does not validate assignment, so a value assigned after construction can be one the field's type rejects. Before returning a model result, the activity decodes it into its declared return type, the type the workflow decodes into. A result that would not decode in the workflow fails the activity with a non-retryable `InternalError` that names the activity and the field. A result of another class than the declared one is checked the same way. Either case would otherwise be a workflow-task failure that Temporal retries forever.
- `Any`, `bytes`, and unbounded collections (`list`, `dict`, `set`, `tuple[T, ...]`, `Sequence`, ...) are rejected at class-definition time (see [Payload Safety](#payload-safety) below).
- `Input.config_hash()` returns the same 16-character hash in every process for the same configuration, so it is safe as a checkpoint or cache key across workers and retries. It hashes only fields that differ from their defaults, minus `workflow_id`, `correlation_id`, `app_name`, `workflow_slug` and any names in `_config_hash_exclude`. Set and frozenset members are hashed in sorted order, so the per-process hash seed does not change the result. A field holding a value with no canonical form, such as an arbitrary class under `arbitrary_types_allowed`, makes `config_hash()` raise `TypeError`. Add that field to `_config_hash_exclude`, or declare it with a JSON-native type, an `Enum`, a model, a set, or a frozenset.
- `Input`, `Output`, `HeartbeatDetails` and `Record` are not frozen: their fields can be assigned after construction, and the framework itself sets `workflow_id` and `correlation_id` on an `Input` before dispatch. `config_hash()` reads the fields when it is called, so a later assignment to a hashed field changes the hash. `FileReference`, `GitReference`, `ConnectionRef`, `ConnectionAttributes`, `CredentialRef` and the credential types are frozen.

### Importing

```python
from application_sdk.contracts import Input, Output, HeartbeatDetails
```

---

## HeartbeatDetails

`HeartbeatDetails` models the checkpoint state sent by `self.task_context.heartbeat()` and read back by `self.task_context.get_heartbeat_details()`. Define one per long-running task to enable resume-after-failure.

```python
from application_sdk.contracts import HeartbeatDetails

class PageProgress(HeartbeatDetails):
    last_page: int = 0
    records_done: int = 0

class MyConnector(App):
    @task(timeout_seconds=3600, auto_heartbeat_seconds=10)
    async def paginate(self, input: PaginateInput) -> PaginateOutput:
        prev = self.task_context.get_heartbeat_details(PageProgress)
        start_page = prev.last_page if prev else 0
        records_done = prev.records_done if prev else 0

        async for page in fetch_pages(start=start_page):
            records_done += page.count
            self.task_context.heartbeat(
                PageProgress(last_page=page.number, records_done=records_done)
            )

        return PaginateOutput(total=records_done)
```

Note: `heartbeat()` and `get_heartbeat_details()` are **synchronous** — do not `await` them.

---

## Payload Safety

The framework rejects unsafe field types at class-definition time:

| Type | Status | Safe alternative |
|------|--------|-----------------|
| `Any` | Rejected | Use a concrete type; for a field that holds one string, number, boolean or null, use `JsonScalar` |
| `bytes` | Rejected | Use `FileReference` |
| `bytearray` | Rejected | Use `FileReference` |
| `list[T]` (unbounded) | Rejected | Use `Annotated[list[T], MaxItems(N)]` |
| `dict[str, Any]` (unbounded) | Rejected | Use a typed Pydantic model, or `Annotated[dict[str, JsonScalar], MaxItems(N)]` for a flat map of scalars |
| `set[T]`, `frozenset[T]`, `tuple[T, ...]`, `Sequence[T]`, `Mapping[K, V]`, `deque[T]` (unbounded) | Rejected | Use `Annotated[set[T], MaxItems(N)]` and likewise; every variable-size collection needs a bound, so retyping a `list` as a `set` does not get past the check |
| `tuple[A, B]` (fixed arity) | Allowed | Bounded by its shape; its members are still checked |
| bare `set`, `tuple`, `deque`, `Sequence`, `typing.Set`, `typing.List`, ... | Rejected | A bare collection holds anything; parameterise and bound it. Bare builtin `dict` and `list` are still accepted, but bound nothing |
| `Annotated[dict[str, Any], MaxItems(N)]` | Rejected | `Any` is refused even inside a bound; for a nested tree-widget selection use `TreeSelection` |
| A `BaseModel` or dataclass field type with an unsafe field of its own | Rejected | The check walks a nested model's fields, at any depth and inside `Optional`, unions and bounded collections; bound the inner field the same way. A nested model that sets `_allow_unbounded_fields: ClassVar[bool] = True` opts its own fields out |

This prevents Temporal's 2 MB payload limit from being hit silently in production.

The check reads declared types, so it bounds the shape of a payload, not the size of a value. A 3 MB string, the extra keys of an `extra="allow"` model (such as `ConnectionRef`'s connector-specific attributes) and the contents of a model that opted out are not seen. Those are bounded at runtime: a task whose result encodes larger than Temporal's limit fails with `PayloadsTooLarge`, once, without retries.

Type aliases are checked through, not around: a `TypeAliasType` (or a Python 3.12 `type X = ...` alias) is unwrapped and its value checked like any other annotation, so an alias over `Any` or an unbounded dict is rejected too.

### MaxItems

```python
from typing import Annotated
from application_sdk.contracts import Input, MaxItems

class BatchInput(Input):
    ids: Annotated[list[str], MaxItems(500)]
```

`MaxItems` is a design-time declaration: the payload-safety check reads it at class-definition time to confirm the collection is bounded, but a payload is not rejected at runtime for exceeding it. What is enforced at runtime is the encoded size: a task result over Temporal's limit fails the task with `PayloadsTooLarge`, without retries. Choose the bound to fit Temporal's 2 MB limit.

`BoundedList[T]` and `BoundedDict[K, V]` are shorthand for the same declaration with a bound of 1000 (`Annotated[list[T], MaxItems(1000)]`); write `MaxItems(N)` yourself for any other bound.

### JsonScalar

`JsonScalar` (`str | int | float | bool | None`) types a field that holds a single JSON value, such as a sample cell or one piece of diagnostic context, where `Any` would be refused:

```python
from typing import Annotated
from pydantic import Field
from application_sdk.contracts import JsonScalar, MaxItems, Output

class ScanOutput(Output):
    sample_value: JsonScalar = None
    evidence: Annotated[dict[str, JsonScalar], MaxItems(50)] = Field(default_factory=dict)
```

A nested list or dict is a validation error, so use a model when the value has structure.

### TreeSelection

For a selection from a tree widget, such as an APITree, in the nested shape the widget emits:

```python
from application_sdk.contracts import Input, TreeSelection
from pydantic import Field

class ExtractInput(Input):
    component_include_filter: TreeSelection = Field(default_factory=dict)

ExtractInput(component_include_filter={"SAP": {"MM": {"MM-SRV": {}}, "FI": {}}})
```

Each key is a selected node and its value is the selection beneath it; `{}` is a node with nothing chosen beneath it. The value is a plain nested `dict`, identical in the app and on the wire to what an untyped `dict[str, Any]` field received, so stored configs validate unchanged. It is payload-safe because every level is bounded (`MaxItems(1000)` children per node) and every leaf must be a dict. For flat database/schema filters use `FilterMap` instead. In contract-toolkit, set `treeSelection = true` on an `APITree` or apitree `ConditionalInput` to generate this type. For an extraction app's include/exclude filters, extend `TreeSelectionExtractionInput` (`application_sdk.templates.contracts`) instead of `ExtractionInput`: its filters are `TreeSelection | str`, and the toolkit selects it when the filter widgets set `treeSelection = true`.

### FilterTree

For a field that receives legacy filter trees, whose values can be a nested object, a list of strings, a string (`"*"`, `""`), a boolean (`true` / `false`, strict) or `null` at any level:

```python
from application_sdk.templates.contracts import ExtractionInput, FilterTree
from pydantic import Field

class CrawlerInput(ExtractionInput):
    include_filter: FilterTree = Field(default_factory=dict)

CrawlerInput(include_filter={"^cat$": "*", "^db$": ["^s1$"], "^lake$": {"^s2$": {"^t$": ""}, "^s3$": None}})
```

The value is kept exactly as posted, as a plain nested `dict`. `None` and a blank string become `{}`, and a JSON-object string is decoded. Any other string, such as `"[object Object]"`, is rejected rather than widening the filter. Keys and strings must pass the same SQL-injection deny-list as `ExtractionInput`'s filters. Keys must be strings, and a leaf of any other type (a number, or a list holding a non-string) is refused. Every refusal is a single validation error located at the field, and its message names the rule, never a key or value.

It is payload-safe with no `allow_unbounded_fields` opt-out. Unlike `MaxItems`, its bounds are **enforced at validation time** (constants in `application_sdk.templates.contracts.sql_metadata`). They are set so that no tree a workflow could ever have been started with is refused: a workflow's input travels in one Temporal payload (default error limit 2 MiB), and a tree breaking any size bound serializes above twice that.

| Bound | Limit | Why |
|---|---|---|
| Characters in the whole tree (`FILTER_TREE_MAX_TOTAL_CHARS`) | 4,194,304 | A character is at least one byte of JSON |
| Characters per key or string (`FILTER_TREE_MAX_STRING_LENGTH`) | 4,194,304 | The whole tree's bound |
| Keys and list items in the whole tree (`FILTER_TREE_MAX_NODES`) | 1,400,000 | Each is at least three bytes of JSON (`"",`) |
| Keys per object (`FILTER_TREE_MAX_CHILDREN`) | 1,400,000 | The whole tree's bound |
| Items per list (`FILTER_TREE_MAX_LIST_ITEMS`) | 1,400,000 | The whole tree's bound |
| Object levels, the root included (`FILTER_TREE_MAX_DEPTH`) | 16 | Four times the deepest legacy shape |

Real selections are far smaller (Unity Catalog, for example, allows 1,000 catalogs per metastore and 10,000 schemas per catalog), so the bounds only limit what a hostile payload can cost.

Overriding `ExtractionInput`'s `include_filter` / `exclude_filter` with `FilterTree` keeps every level of the tree: the base class's coercion, which collapses an APITree selection to two levels, applies only to its own declaration. On such a field the inherited four-level SQL-injection walk is skipped, because `FilterTree`'s own walk runs the deny-list at every level up to its depth bound; the regex-syntax check still applies. The SQL extraction templates read the two-level `FilterMap` shape, so `SqlApp` and `SqlMetadataExtractor` refuse an input whose filters are retyped as `FilterTree`, with `SqlFilterTreeInputUnsupportedError`. Use `FilterTree` only in an app that reads the filters itself, and normalise them to a `FilterMap` before handing an input to those templates. In contract-toolkit, set `filterTree = true` on the widget to generate this type.

### OpaqueJson

For a field whose value the app interprets itself and the SDK never reads, such as a tree widget's selection whose leaves can be numbers or booleans, a list of ids that mixes strings and numbers, or a nested config object:

```python
from application_sdk.contracts import Input
from application_sdk.templates.contracts import OpaqueJson
from pydantic import Field

class ExtractInput(Input):
    include_workspaces: OpaqueJson = Field(default_factory=dict)

ExtractInput(include_workspaces={"ws-1": {"retries": 3, "enabled": True}})
ExtractInput(include_workspaces=["3", 4])
```

`OpaqueJson` accepts any JSON value (object, list, string, number, boolean or `null`) and passes it through as posted. Two forms are normalised: `None` and a blank string become `{}`, and a string holding a JSON object or array is decoded. Any other string is kept exactly as posted, including the setup form's `"[object Object]"` and an unsubstituted `"{{key}}"` placeholder, because apps read those differently: one treats `"[object Object]"` as "no selection", another refuses it. An app that must refuse a sentinel does so in its own validator.

It is payload-safe with no `allow_unbounded_fields` opt-out, and its bounds are enforced at validation time, before pydantic walks the value. They reuse `FilterTree`'s 4 MiB budget and depth bound (constants in `application_sdk.templates.contracts.sql_metadata`):

| Bound | Limit | Why |
|---|---|---|
| Characters in the whole value (`OPAQUE_JSON_MAX_TOTAL_CHARS`) | 4,194,304 | A character is at least one byte of JSON |
| Characters per key or string (`OPAQUE_JSON_MAX_STRING_LENGTH`) | 4,194,304 | The whole value's bound; a longer string is refused before it is decoded |
| Keys and list items in the whole value (`OPAQUE_JSON_MAX_NODES`) | 2,097,152 | Each is at least two bytes of JSON (`0,`) |
| Keys per object (`OPAQUE_JSON_MAX_CHILDREN`) | 2,097,152 | The whole value's bound |
| Items per list (`OPAQUE_JSON_MAX_LIST_ITEMS`) | 2,097,152 | The whole value's bound |
| Object or list levels, the root included (`OPAQUE_JSON_MAX_DEPTH`) | 16 | `FilterTree`'s depth bound |
| Integers (`OPAQUE_JSON_MIN_INT` to `OPAQUE_JSON_MAX_INT`) | signed 64-bit | A Python `int` has no size limit |
| Floats | finite | JSON has no NaN or infinity |

Keys must be strings, and a value of any other type (a tuple, a set, bytes, a `Decimal`, a date) is refused. A boolean stays a boolean and a numeric string stays a string. Every refusal is a single validation error located at the field, and its message names the rule, never a key or value. The served JSON schema accepts any JSON value, with the per-string, per-object, per-list and integer bounds; its number branch takes any number, so the 64-bit integer range is enforced by the model (`/validate`), not the schema.

`OpaqueJson` applies no SQL deny-list, so it is not a filter type. If a subclass of `ExtractionInput` or `ExtractionTaskInput` retypes `include_filter` / `exclude_filter` as `OpaqueJson` anyway, the inherited SQL-injection and regex-syntax checks still run on it (they are skipped only for `FilterTree`), and `SqlApp` and `SqlMetadataExtractor` refuse an input whose `include_filter` / `exclude_filter` is retyped as `OpaqueJson`, with `SqlOpaqueJsonFilterInputUnsupportedError`; type SQL filters as `FilterTree` or `FilterMap`. In contract-toolkit, set `opaqueJson = true` on an `APITree` or apitree `ConditionalInput` to generate this type.

---

## FileReference

Use `FileReference` to pass large data between tasks through object storage rather than the Temporal payload:

```python
from application_sdk.contracts import Input, Output, FileReference, UploadInput

class FetchOutput(Output):
    data_file: FileReference

class TransformInput(Input):
    data_file: FileReference

class TransformOutput(Output):
    output_path: str
    record_count: int

class ExtractionOutput(Output):
    output_file: FileReference
    record_count: int

class MyConnector(App):
    @task
    async def fetch_data(self, input: FetchInput) -> FetchOutput:
        path = "/tmp/data.parquet"
        write_parquet(path, records)
        return FetchOutput(data_file=FileReference.from_local(path))

    @task
    async def transform(self, input: TransformInput) -> TransformOutput:
        df = read_parquet(input.data_file.local_path)
        ...
        return TransformOutput(output_path="/tmp/output.parquet", record_count=len(df))

    async def run(self, input: ExtractionInput) -> ExtractionOutput:
        fetch = await self.fetch_data(FetchInput(...))
        # FileReference passes through the contract automatically — no manual upload between tasks.
        transformed = await self.transform(TransformInput(data_file=fetch.data_file))
        # This explicit App.upload() call is required for any data Atlan system apps
        # (publish, lineage, QI) must consume; the activity interceptor's auto-upload
        # only writes to the customer-owned objectstore. See ADR-0014.
        up = await self.upload(UploadInput(local_path=transformed.output_path))
        return ExtractionOutput(output_file=up.ref, record_count=transformed.record_count)
```

See [Storage](storage.md) for full `FileReference` and `StorageTier` documentation.
`FileReference` handles task-to-task data passing; for hand-off to Atlan system apps,
call `App.upload()` from `run()`. See [file-reference.md](file-reference.md) and
[ADR-0014](../adr/0014-two-store-storage-architecture.md).

---

## GitReference

`GitReference` passes a git repository reference in a task contract:

```python
from application_sdk.contracts import GitReference

class DeployInput(Input):
    repo: GitReference
```

`GitReference` fields: `repo_url` (required), `branch` (default `"main"`), `path` (default `""`), `tag` (default `""`), `commit` (default `""`), optional `credential` (`CredentialRef | None`). Checkout precedence: commit > tag > branch.

---

## SerializableEnum

Use `SerializableEnum` for enum fields in contracts. It serialises as a string in Temporal payloads (unlike standard `Enum`, which can fail to round-trip):

```python
from application_sdk.contracts import SerializableEnum

class ExtractionMode(SerializableEnum):
    FULL = "full"
    INCREMENTAL = "incremental"

class ExtractInput(Input):
    mode: ExtractionMode = ExtractionMode.FULL
```

---

## Evolution Rules

| Change | Safe? | Notes |
|--------|-------|-------|
| Add a field with a default | Yes | Old workers ignore it; new workers use the default |
| Add a required field | No | Breaks existing in-flight workflows on replay |
| Remove a field | No | Old payloads still have the field; deserialization fails |
| Change a field type | No | Payload deserialization may fail silently |
| Rename a field | No | Equivalent to remove + add; breaks in-flight workflows |

For breaking changes, version your contract models (`ExtractInputV2`) and migrate using a new task queue deployment.

---

## Handler Contracts

Handler endpoint contracts (`AuthInput`, `PreflightInput`, `MetadataInput`, etc.) follow the same rules. See [Handlers](handlers.md) for the full list.
