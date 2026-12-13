"""Determinism / async-correctness rule definitions (P020–P024, P031, P036, P054, P069).

App and SDK code must respect the SDK's async and determinism expectations in the
execution path.  Temporal **workflow** code (an ``App`` subclass's ``run`` /
``@entrypoint`` / ``@signal`` / ``@query`` / ``@update`` methods) is replayed
deterministically and must not read wall-clock time, generate randomness, sleep on
the wall clock, or perform I/O; those belong in a ``@task`` **activity**.  Async
SDK methods must be awaited, not called like sync functions or bridged through a
nested event loop.  These bugs are invisible in normal runs and only surface as
non-deterministic replay failures or event-loop errors under production
orchestration.

These are P-series (prescription) rules backed by a **separate**
``suite.checks.determinism`` check registration.  Multiple check modules under one
series letter is the established pattern (the orchestration P004–P007 rules and the
prescriptions P001–P003 rules already coexist under ``P``), so this rides the
existing ``P`` CI matrix leg with no new plumbing.

Scope
-----
All five rules are ``both``-scoped: workflow-context code and async SDK usage exist
in the SDK itself and in every consumer app.
"""

from __future__ import annotations

from conformance.suite.schema.catalog import (
    RemediationKind,
    RemediationReference,
    RuleDefinition,
)
from conformance.suite.schema.disposition import (
    EnforcementTier,
    RuleScope,
)

RULES: tuple[RuleDefinition, ...] = (
    RuleDefinition(
        id="P020",
        canonical_reference=(
            "atlan-metabase-app app/connector.py — `transform_data` stamps "
            "`last_sync_run_at_ms=int(time.time() * 1000)` inside the @task; neither "
            "`extract_metadata` nor `extract_lineage` reads the clock, uuid or the "
            "RNG. Workflow code is replayed, so a non-deterministic call there "
            "produces a different history on every replay."
        ),
        scope=RuleScope.BOTH,
        name="NonDeterministicPrimitiveInWorkflow",
        tier=EnforcementTier.WARN,
        category="determinism",
        autofixable=True,
        orthogonal_gate="tests",
        since="0.8.0",
        rationale=(
            "Temporal workflow code is re-executed on replay, so it must be "
            "deterministic: the same inputs must always produce the same sequence "
            "of commands. Reading the wall clock (datetime.now/time.time), "
            "generating a UUID (uuid.uuid4), sleeping on the wall clock "
            "(time.sleep/asyncio.sleep), or drawing randomness produces a different "
            "value on replay and corrupts the workflow history. The SDK exposes "
            "deterministic equivalents through its seam — self.now()/now, "
            "self.uuid()/uuid4, sleep — that record their result in history so "
            "replay is faithful."
        ),
        short_description=(
            "Non-deterministic time/uuid/sleep/random call in workflow-context code"
        ),
        full_description=(
            "Inside an ``App`` subclass's workflow-context method (``run``, an\n"
            "``@entrypoint`` method, or a ``@signal`` / ``@query`` / ``@update``\n"
            "handler) a call reads wall-clock time, generates a UUID, sleeps, or\n"
            "draws randomness.  Workflow code is replayed deterministically, so use\n"
            "the SDK seam instead: ``self.now()`` or ``from application_sdk.app\n"
            "import now``; ``self.uuid()`` or ``from application_sdk.app import\n"
            "uuid4``; ``from application_sdk.app import sleep``.  ``@task`` activity\n"
            "bodies are exempt — they run once and may do any of this.\n"
            "\n"
            "Randomness (``random`` / ``secrets`` / ``os.urandom``) is also flagged:\n"
            "it is a real determinism bug, but the SDK exposes no deterministic-random\n"
            "primitive, so the fix is to move it into a ``@task`` or raise a seam\n"
            "request with the SDK team rather than a mechanical swap.\n"
            "\n"
            "Matching is receiver-anchored: only a ``.now()`` whose receiver is\n"
            "``datetime`` is flagged, so the sanctioned ``self.now()`` is untouched.\n"
            "Land as ``WARN``; record an unavoidable exception with\n"
            "``# conformance: ignore[P020] <reason>``.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/prescriptions.prose.md",
        ),
    ),
    RuleDefinition(
        id="P021",
        canonical_reference=(
            "atlan-openapi-app app/connector.py — `run()` validates the input, resolves "
            "the credential ref, builds task inputs and awaits `download_cloud_spec`, "
            "`extract_spec`, `transform` and the framework's `self.upload(...)`; the "
            "tempfile, the HTTP fetch and the object-store download "
            "live inside those tasks. The comment above the download call states the "
            "rule in the app's own words: cloud I/O must run in an activity, not "
            "workflow code."
        ),
        scope=RuleScope.BOTH,
        name="SideEffectIoInWorkflow",
        tier=EnforcementTier.WARN,
        category="determinism",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.8.0",
        rationale=(
            "Workflow code is replayed, so any interaction with the outside world — "
            "opening a file, making a network call, reading the environment, "
            "spawning a thread or process — runs again on every replay and produces "
            "non-deterministic, un-recorded results that break replay correctness. "
            "Side effects belong in a @task activity, which runs exactly once and "
            "whose result is durably recorded in workflow history."
        ),
        short_description="File / network / env / process I/O in workflow-context code",
        full_description=(
            "Inside an ``App`` subclass's workflow-context method a call performs\n"
            "side-effecting I/O — ``open`` (and ``io``/``codecs``/``gzip``/\n"
            "``bz2``/``lzma`` ``open``), ``requests``/``httpx``/``urllib``,\n"
            "``socket``, ``subprocess``, ``threading``/``multiprocessing``, the\n"
            "factories of the clients P023 tracks — ``boto3.client``/``resource``/\n"
            "``Session``, ``duckdb.connect``, ``sqlalchemy.create_engine``,\n"
            "``zipfile.ZipFile``, ``tarfile.open`` (P023 tracks their sends outside\n"
            "workflow context; here the construction is already the defect, while\n"
            "in-memory builders such as ``sqlalchemy.text`` are not I/O),\n"
            "``os.getenv`` / ``os.environ[...]``, ``application_sdk.storage``\n"
            "object-store calls (``download_file``, ``upload_file``, …), and the\n"
            "data-scale inventory P023 defers to this rule in workflow context:\n"
            "whole-file ``Path.read_bytes``/``read_text``/``write_*``, pandas and\n"
            "pyarrow readers/writers, ``json.load``/``pickle.load``-style file\n"
            "serialization, ``shutil`` tree ops and ``glob``/``os.walk`` traversal.\n"
            "Move it into a ``@task`` method:\n"
            "workflow code must be deterministic, and activities are where I/O and\n"
            "external state belong.\n"
            "\n"
            "The detected surface is a curated high-signal subset, not an exhaustive\n"
            "list of every I/O API.  Remediation is structural (extract a ``@task``),\n"
            "so findings route to residue rather than an autofix.  Land as ``WARN``;\n"
            "suppress a reviewed exception with ``# conformance: ignore[P021]\n"
            "<reason>``.\n"
        ),
        rule_interactions=(
            "P008 bounds the obvious fix. If the flagged I/O shares a block with "
            "self.download() / self.upload() / self.upload_refs(), moving the "
            "block wholesale into a @task trades this finding for P008 findings: "
            "those helpers are framework tasks and must be called from run() "
            "(observed going 0 -> 2 in FND-2542). Split by responsibility "
            "instead — the @task takes the raw I/O and RETURNS ITS DECISION as "
            "typed output, and the transfers stay in run(). Returning the "
            "decision is the part that actually fixes replay: a branch taken on "
            "os.path.isfile re-probes the disk on every replay and can diverge, "
            "whereas a branch taken on a recorded task result cannot. Note the "
            "checker flags only the curated call list, so os.path.isfile / "
            "os.path.getsize / os.makedirs beside a flagged shutil.copyfile are "
            "part of the same defect and are not separately reported — clearing "
            "only the flagged line leaves the non-determinism in place."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="migrate-orchestration",
        ),
    ),
    RuleDefinition(
        id="P022",
        canonical_reference=(
            "atlan-openapi-app app/connector.py — every same-class async call in "
            "`OpenAPIConnector.run` is awaited: `self.download_cloud_spec`, "
            "`self.extract_spec` and `self.transform`. A dropped coroutine does not run and "
            "does not raise; the workflow simply proceeds as if the step had succeeded."
        ),
        scope=RuleScope.BOTH,
        name="UnawaitedCoroutine",
        tier=EnforcementTier.BLOCK,
        category="async-correctness",
        autofixable=True,
        orthogonal_gate="tests",
        since="0.8.0",
        rationale=(
            "SDK app methods (run, @task, @entrypoint, interaction handlers) are "
            "async and return a coroutine. Calling one like a sync function — "
            "'self.fetch(x)' as a bare statement instead of 'await self.fetch(x)' — "
            "constructs the coroutine and immediately discards it, so the work never "
            "runs and the bug is silent (no error, no result). This is the most "
            "common way apps misuse the SDK's async surface. "
            "Customer impact: whatever the dropped call did — a fetch, an upload, a "
            "state write — simply does not happen, so the customer gets a green run "
            "with results silently missing from their catalog and no error anywhere "
            "that explains the gap."
        ),
        short_description="A same-class async method is called without await (dropped coroutine)",
        full_description=(
            "A bare expression statement calls a same-class ``async def`` method via\n"
            "``self.<name>(...)`` without ``await`` and without wrapping it in\n"
            "``asyncio.create_task`` / ``asyncio.gather``.  The call returns a\n"
            "coroutine that is never scheduled, so the work silently does nothing.\n"
            "Add ``await`` (or schedule it explicitly if concurrency is intended).\n"
            "\n"
            "Scope is intentionally narrow — a bare ``self.<async-method>()``\n"
            "statement inside an ``async def`` — so the target is provably a\n"
            "coroutine and the finding is false-positive-free.  That precision is\n"
            "why this is a ``BLOCK``: there is no reading of a discarded coroutine\n"
            "under which the work was meant to be skipped, so the only resolutions\n"
            "are the real ones — ``await`` it, or schedule it explicitly if\n"
            "concurrency is intended.  Suppress with\n"
            "``# conformance: ignore[P022] <reason>`` only where the constructed\n"
            "coroutine is deliberately discarded and that is provably harmless.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/prescriptions.prose.md",
        ),
    ),
    RuleDefinition(
        id="P023",
        canonical_reference=(
            "atlan-metabase-app app/connector.py — the `extract_collections` @task hands "
            "its blocking JSONL write to `await self.run_in_thread(write_jsonl, out, "
            "records)`, passing the callable rather than writing the file inline in the "
            "async def, as its sibling extract tasks do. Where the blocking work is a sync "
            "generator, `build_lineage_records` offloads `_build_process_records` in one "
            "call, and that helper's docstring records why the loop has to be materialised "
            "first."
        ),
        scope=RuleScope.BOTH,
        name="BlockingCallInAsyncDef",
        tier=EnforcementTier.WARN,
        category="async-correctness",
        autofixable=True,
        orthogonal_gate="tests",
        since="0.8.0",
        rationale=(
            "Inside an async function the event loop must never be blocked or "
            "re-entered. Calling asyncio.run()/loop.run_until_complete() from within "
            "a running loop raises or deadlocks; calling a synchronous blocking "
            "library (requests, time.sleep) stalls the loop and every other "
            "coroutine on it. Tree-scale filesystem work (shutil.rmtree / copytree / "
            "move, and the SafeFileOps rmtree / move wrappers) blocks for as long as the "
            "tree takes to walk, which starves a @task's auto-heartbeat and makes "
            "Temporal retry an activity that is still making progress — App."
            "cleanup_files shipped with exactly that bug while this rule's inventory "
            "was network/sleep-only. The same property — duration scales with the "
            "data, not with a fixed syscall cost — covers tree traversal (os.walk / "
            "glob / Path.rglob), pandas and pyarrow readers and writers, whole-file "
            "pathlib accessors, file-handle (de)serialization, and subprocess calls; "
            "an AST sweep of the connector fleet found every one of those blocking a "
            "loop in production code. A name-only inventory still missed most of the "
            "SDK's own activity-path blocking sites — boto3 and httpx clients, file "
            "handles, fsync, thread waits, sqlalchemy and DuckDB queries, and blocking "
            "work one call away inside a sync helper — so the rule tracks those clients "
            "and follows one hop into a helper the scanned repo defines. The correct "
            "pattern is to await an async "
            "equivalent, or offload blocking work via App.run_in_thread() inside a "
            "@task — not to bridge async with a sync workaround."
        ),
        short_description="Event-loop re-entry bridge or blocking sync call inside an async def",
        full_description=(
            "Inside an ``async def``, code either re-enters the event loop\n"
            "(``asyncio.run(...)`` or ``*.run_until_complete(...)``, including\n"
            "``loop.run_until_complete`` / ``asyncio.get_event_loop()....``), makes\n"
            "a blocking synchronous call (``requests.get`` / ``post`` / … /\n"
            "``request``, ``urllib.request.urlopen`` / ``urlretrieve``,\n"
            "``time.sleep``), or does tree-scale filesystem work\n"
            "(``shutil.rmtree`` / ``shutil.copytree`` / ``shutil.move``, plus the\n"
            "SDK's ``SafeFileOps.rmtree`` / ``SafeFileOps.move`` wrappers).  Await the coroutine\n"
            "directly, or offload genuinely blocking work with\n"
            "``App.run_in_thread()`` inside a ``@task``.\n"
            "\n"
            "The same data-scale property extends the inventory to tree traversal\n"
            "(``os.walk`` / ``os.scandir`` / ``glob.glob`` / ``Path.glob`` /\n"
            "``Path.rglob``), pandas and pyarrow readers and writers\n"
            "(``pandas.read_sql`` / ``read_parquet`` / ``DataFrame.to_parquet`` /\n"
            "``pq.read_table`` / …), whole-file ``pathlib`` accessors\n"
            "(``Path.read_text`` / ``write_bytes`` / …), file-handle\n"
            "(de)serialization (``json.load`` / ``json.dump`` / ``pickle`` /\n"
            "``tomllib``), and ``subprocess.*`` / ``os.system``.  It also covers\n"
            "``os.listdir`` / ``Path.iterdir``, whole-file copies and archives\n"
            "(``shutil.copyfile`` / ``copy`` / ``copy2`` / ``make_archive``,\n"
            "``gzip`` / ``bz2`` / ``lzma`` ``compress`` / ``decompress``,\n"
            "``SafeFileOps.copy`` / ``listdir``), ``os.fsync``,\n"
            "``concurrent.futures.wait``, the ``httpx.get`` / … helpers, and\n"
            "DuckDB's module-level ``duckdb.sql`` / ``execute`` / ``read_*``.\n"
            "\n"
            "Only the calls that send a request are network findings.\n"
            "Constructors do no I/O — ``requests.Session()``,\n"
            "``requests.adapters.HTTPAdapter()``, ``requests.Request()``,\n"
            "``urllib.request.Request()``, ``urllib.request.build_opener()`` — so\n"
            "building a client in an ``async def`` is silent, and so is a lookup\n"
            "such as ``requests.codes.get``.  A send on the client is flagged:\n"
            "``get`` / ``post`` / … / ``request`` / ``send`` on a\n"
            "``requests.Session()``, or ``open`` on a ``build_opener()`` /\n"
            "``OpenerDirector()``.  The send is found inline\n"
            "(``requests.Session().send(...)``), through a name bound in the same\n"
            "or an enclosing function (``s = ...``, ``s: ... = ...``, ``with ... as\n"
            "s``, ``s := ...``; the nearest binding wins, and a parameter, loop,\n"
            "comprehension or ``except ... as`` name shadows it), or through a\n"
            "``self.<attr>`` bound to one client in the methods of the same class\n"
            "(``__init__`` included, an initial ``None`` allowed, nested classes\n"
            "excluded on both sides).  A class body is its own scope, which its\n"
            "methods do not see.  A module-level client is not tracked.\n"
            "\n"
            "The same tracking covers the other clients connector code holds:\n"
            "a sync ``httpx.Client()`` (``get`` / … / ``send`` / ``stream``); a\n"
            "``boto3`` client or resource, including one from\n"
            "``boto3.Session().client(...)`` (every operation, except the no-I/O\n"
            "``generate_presigned_url`` / ``get_paginator`` / ``get_waiter`` /\n"
            "``can_paginate`` / ``close`` and capitalised sub-resource constructors\n"
            "such as ``s3.Bucket(...)``); a handle from ``open()`` / ``io.open`` /\n"
            "``gzip.open`` / ``bz2.open`` / ``lzma.open`` / ``SafeFileOps.open``\n"
            "(``read`` / ``readlines`` / ``write`` / ``writelines``).  When an\n"
            "async producer streams chunks into a synchronous sink, keep awaiting\n"
            "the producer and offload each sink call sequentially at the boundary\n"
            "(``await run_in_thread(handle.write, chunk)``), and offload the\n"
            "sink's open and close the same way rather than holding a\n"
            "``with open(...)`` on the loop; do not move the producer into sync\n"
            "code or buffer the whole stream.  A\n"
            "``zipfile.ZipFile`` / ``tarfile.open`` archive (``extractall`` /\n"
            "``write`` / ``read`` / …); ``threading.Event`` / ``Condition`` /\n"
            "``Barrier`` ``wait``; ``threading.Thread`` ``join``; the\n"
            "``Future`` from ``executor.submit(...)`` or\n"
            "``asyncio.run_coroutine_threadsafe(...)`` (``result`` /\n"
            "``exception``); a sqlalchemy engine's or connection's ``execute``\n"
            "(a connection from ``engine.connect()`` / ``begin()`` is tracked, and\n"
            "the connect itself is not reported separately); and a\n"
            "``duckdb.connect()`` connection (``execute`` / ``sql`` / ``fetch*`` /\n"
            "…).  ``Path(p).iterdir()`` and the other pathlib suffixes match on an\n"
            "inline ``Path(...)`` too.\n"
            "\n"
            "One hop into a sync helper: a call from an ``async def`` to a sync\n"
            "function the repo defines — a top-level function of the same module, a\n"
            "sync method of the same class called through ``self``, or a function\n"
            "imported with ``from … import`` from a module under the scanned root —\n"
            "is flagged when the helper's own body makes a call this rule reports.\n"
            "The finding sits on the call and names what the helper reaches and\n"
            "where.  Only one hop is followed; a suppression inside the helper\n"
            "counts; passing the helper to ``run_in_thread`` is not a call; a\n"
            "parameter or local of the same name shadows the helper.\n"
            "\n"
            "Single-syscall filesystem operations (``os.remove``, ``os.unlink``,\n"
            "``os.rmdir``) are **not** flagged: one inode operation does not earn a\n"
            "thread hop, and flagging them would bury the tree-scale findings.  The\n"
            "in-memory string forms ``json.loads`` / ``json.dumps`` are likewise out\n"
            "of scope — CPU, not I/O, and used for small payloads everywhere.  Only\n"
            "(de)serializers with a ``load``/``loads`` split are matched, so PyYAML\n"
            "and ``csv`` are absent: ``yaml.safe_load`` and ``csv.reader`` take a\n"
            "string as readily as a handle, and matching them by name would flag the\n"
            "very in-memory parsing ``json.loads`` is allowed to do.\n"
            "\n"
            "Across the data-scale inventory, a call the source already marks as\n"
            "async is never flagged — the operand of ``await``, and the iterable of\n"
            "an ``async for``.  An awaited ``path.read_text()`` is ``anyio.Path``;\n"
            "``async for p in path.glob(...)`` is an async iterator.  The name alone\n"
            "cannot separate those from their blocking namesakes; the async syntax\n"
            "can.  A send on a tracked client is the exception: the client is\n"
            "already known to be sync, so an awaited send still blocks and is\n"
            "still flagged.  A ``lambda``\n"
            "body counts as a sync scope, like a nested ``def``, so the prescribed\n"
            "offload — ``await run_in_thread(lambda: list(path.rglob('*')))`` — is\n"
            "silent rather than a finding in its own right.\n"
            "\n"
            "Blocking sync I/O and filesystem work are reported only **outside**\n"
            "workflow context — inside workflow methods the same calls are owned by\n"
            "P020 (sleep) and P021 (file/network I/O), so they are not\n"
            "double-counted.  Remediation is a restructure, so a fix is written per\n"
            "site rather than applied mechanically.  A wholesale-deprecated module\n"
            "(a top-level ``DeprecationWarning`` in the file or an enclosing\n"
            "package's ``__init__.py``) and a class whose ``__init__`` warns\n"
            "``DeprecationWarning`` are skipped: that code is being removed, not\n"
            "fixed.  Land as ``WARN``; suppress with\n"
            "``# conformance: ignore[P023] <reason>``.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/prescriptions.prose.md",
        ),
    ),
    RuleDefinition(
        id="P024",
        canonical_reference=(
            "atlan-openapi-app app/connector.py — constructs no pyatlan client at all: "
            "`OpenAPIConnector.run` reaches Atlan through the SDK's `self.upload(...)` and "
            "the publish DAG node, so no sync AtlanClient sits on the event loop. No app/ "
            "module in any of the three reference apps constructs AtlanClient or "
            "AsyncAtlanClient; the only AtlanClient among them is a sync test helper in "
            "atlan-openapi-app tests/e2e/test_connection_reuse.py, outside P-series "
            "discovery. Where app code does need a client, the shape is the SDK seam in "
            "application_sdk/credentials/atlan_client.py — `create_async_atlan_client` / "
            "`AtlanClientMixin.get_or_create_async_atlan_client`."
        ),
        scope=RuleScope.BOTH,
        name="SyncAtlanClientInApp",
        tier=EnforcementTier.WARN,
        category="async-correctness",
        autofixable=True,
        orthogonal_gate="tests",
        since="0.8.0",
        rationale=(
            "pyatlan (atlan-python) ships both a synchronous AtlanClient and an "
            "asynchronous AsyncAtlanClient. App code runs in an async execution path "
            "(Temporal activities, the FastAPI server), so the sync client blocks the "
            "event loop on every Atlan call and stalls every other coroutine on it. "
            "The async client must be used instead — ideally through the SDK seam "
            "(create_async_atlan_client / AtlanClientMixin.get_or_create_async_atlan_client), "
            "which returns a configured, observability-stamped AsyncAtlanClient. This "
            "complements P019 (use pyatlan, not raw HTTP) by requiring the async "
            "variant of that client."
        ),
        short_description="Synchronous pyatlan AtlanClient used instead of the async client",
        full_description=(
            "App code constructs or invokes pyatlan's synchronous ``AtlanClient`` (or\n"
            "the vendored ``pyatlan_v9`` equivalent) — its constructor or a factory\n"
            "like ``AtlanClient.from_token(...)``.  Because the app's execution path is\n"
            "async, the sync client blocks the event loop.  Use\n"
            "``AsyncAtlanClient`` (``pyatlan.client.aio``) — preferably via the SDK\n"
            "seam: ``await self.get_or_create_async_atlan_client(cred)`` on an\n"
            "``App`` that mixes in ``AtlanClientMixin``, or\n"
            "``create_async_atlan_client(cred)`` from ``application_sdk.credentials``.\n"
            "\n"
            "Matching is receiver-anchored: ``AsyncAtlanClient`` and the SDK seam\n"
            "helpers are not flagged, only the sync ``AtlanClient`` under a pyatlan\n"
            "root.  Closing it makes downstream calls ``await``-ed, so remediation is a\n"
            "restructure routed to residue.  Land as ``WARN``; suppress with\n"
            "``# conformance: ignore[P024] <reason>``.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/prescriptions.prose.md",
        ),
    ),
    RuleDefinition(
        id="P031",
        canonical_reference=(
            "atlan-openapi-app app/connector.py — blocking work is offloaded with "
            "`self.run_in_thread`, the SDK's dedicated sdk-blocking pool. "
            "asyncio.to_thread and run_in_executor(None, ...) land on the shared default "
            "executor, which Temporal's Python SDK also uses internally, so long "
            "blocking calls there can exhaust it and deadlock the worker."
        ),
        scope=RuleScope.BOTH,
        name="SharedDefaultExecutorOffload",
        tier=EnforcementTier.WARN,
        category="async-correctness",
        autofixable=True,
        orthogonal_gate="tests",
        since="0.13.0",
        rationale=(
            "asyncio.to_thread(...) and run_in_executor(None, ...) both dispatch "
            "onto asyncio's shared default executor. Temporal's Python SDK uses "
            "that same default executor internally for its own scheduling, so "
            "routing long-running blocking work through it can exhaust the pool "
            "and deadlock the worker. The SDK exposes a dedicated escape hatch, "
            "run_in_thread(), which dispatches onto its own thread pool "
            "specifically to avoid this contention — a prior fix shipped a raw "
            "asyncio.to_thread(...) call that nothing caught in review."
        ),
        short_description=(
            "Thread offload onto asyncio's shared default executor instead of "
            "run_in_thread()"
        ),
        full_description=(
            "A call offloads blocking work onto asyncio's **shared default**\n"
            "executor instead of the SDK's dedicated ``run_in_thread()`` pool:\n"
            "``asyncio.to_thread(...)``, or ``run_in_executor(None, ...)``\n"
            "(including ``loop.run_in_executor(None, ...)`` /\n"
            "``asyncio.get_event_loop().run_in_executor(None, ...)``).  Temporal's\n"
            "Python SDK uses that same default executor for its own internal\n"
            "scheduling, so sharing it with long-running blocking calls can exhaust\n"
            "the pool and deadlock the worker.  Use ``run_in_thread()`` —\n"
            "``App.run_in_thread()`` or ``self.task_context.run_in_thread()`` — which\n"
            "dispatches onto the SDK's own dedicated ``sdk-blocking-*`` thread pool.\n"
            "\n"
            "``run_in_executor`` on an executor other than ``None`` is not this rule; a\n"
            "``with``-scoped executor is P054.\n"
            "``application_sdk/_runtime/offload.py`` is exempt: that is where\n"
            "``run_in_thread()``'s own dedicated-executor dispatch lives.\n"
            "\n"
            "Remediation is a restructure (swap in ``run_in_thread()``), so findings\n"
            "are fixed per site, not mechanically.  Land as ``WARN``; suppress a\n"
            "reviewed exception with\n"
            "``# conformance: ignore[P031] <reason>``.\n"
        ),
        rule_interactions=(
            "Applied together with F011 on preflight paths. run_in_thread moves "
            "the work to the SDK's pool but waits as long as the call runs unless "
            "given a deadline, so F011 treats a bare swapped call exactly as it "
            "treated asyncio.to_thread. When the flagged offload is on a "
            "preflight path, add the deadline in the same edit, using the "
            "module-level application_sdk.execution.heartbeat.run_in_thread "
            "(preflight runs on Handler, and App.run_in_thread raises outside a "
            "@task): run_in_thread(fn, arg, offload_timeout=...) sized from the "
            "remaining preflight budget, or, on an SDK without offload_timeout, "
            "asyncio.wait_for(run_in_thread(fn, arg), timeout=...). The deadline "
            "frees the caller, not the thread, so fn keeps its driver-level "
            "timeout. A swap that keeps an existing deadline must keep it around "
            "the new call."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/prescriptions.prose.md",
        ),
    ),
    RuleDefinition(
        id="P036",
        canonical_reference=(
            "No reference app builds a ProcessPoolExecutor or a multiprocessing child. The "
            "seam is application_sdk/execution/heartbeat.py — `run_fault_isolated` and "
            "`run_best_effort`, re-exported there as the documented app-facing path, which "
            "own the pool lifecycle, the timeout and what a crashed child means for the "
            "activity."
        ),
        scope=RuleScope.BOTH,
        name="HandRolledProcessIsolation",
        tier=EnforcementTier.WARN,
        category="async-correctness",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.15.0",
        rationale=(
            "A native fault — a SIGSEGV in a C extension — is not a Python "
            "exception: it bypasses every try/except and, in a worker thread, "
            "kills the whole Temporal worker mid-poll. The SDK exposes a "
            "sanctioned child-process seam for this: run_fault_isolated() runs "
            "the work in an isolated process so the fault is contained as a "
            "catchable BrokenProcessPool, and run_best_effort() layers "
            "warn-and-continue on top for non-essential work. Hand-rolling a "
            "ProcessPoolExecutor or multiprocessing child re-implements that seam "
            "without its crash containment, timeout, spawn-not-fork safety, and "
            "width management, and fragments the worker's process model — the "
            "class of bug behind the CNCT-85 worker crash."
        ),
        short_description=(
            "Bare ProcessPoolExecutor / multiprocessing child instead of the "
            "run_fault_isolated() / run_best_effort() seam"
        ),
        full_description=(
            "Code constructs a process-based execution primitive directly —\n"
            "``ProcessPoolExecutor(...)`` or ``multiprocessing.Process(...)`` /\n"
            "``Pool(...)`` — instead of routing crash-prone or best-effort native\n"
            "work through the SDK's sanctioned child-process seam. Use\n"
            "``run_fault_isolated()`` (raises a catchable ``BrokenProcessPool`` on a\n"
            "native crash) or ``run_best_effort()`` (logs and continues) from\n"
            "``application_sdk.execution.heartbeat``.\n"
            "\n"
            "Matching is construction-anchored and import-resolved (so an aliased\n"
            "``from concurrent.futures import ProcessPoolExecutor as PPE; PPE(...)``\n"
            "is caught). ``multiprocessing.get_context(...).Process()`` on a runtime\n"
            "receiver is not statically resolvable and is not flagged;\n"
            "``ThreadPoolExecutor`` is a thread pool, out of scope here (thread\n"
            "offload onto the shared default executor is governed by P031).\n"
            "``application_sdk/_runtime/offload.py`` is exempt — that is where the\n"
            "seam's own pool lives.\n"
            "\n"
            "Remediation is a restructure (route through the seam), so findings route\n"
            "to residue.  Land as ``WARN``; suppress a reviewed exception (e.g. a\n"
            "deliberate CPU-bound pool that never touches the worker) with\n"
            "``# conformance: ignore[P036] <reason>``.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/prescriptions.prose.md",
        ),
    ),
    RuleDefinition(
        id="P054",
        canonical_reference=(
            "application_sdk/clients/sql.py — `BaseSQLClient.run_query` and "
            "`_execute_async_read_operation` offload every driver call with "
            "`run_in_thread` instead of a `with`-scoped executor, so cancelling the "
            "awaiting task never joins a blocked driver call on the event loop. "
            "atlan-openapi-app app/connector.py offloads blocking work with "
            "`self.run_in_thread` the same way."
        ),
        scope=RuleScope.BOTH,
        name="ScopedExecutorJoinedOnCancel",
        tier=EnforcementTier.WARN,
        category="async-correctness",
        autofixable=True,
        orthogonal_gate="tests",
        since="0.43.0",
        rationale=(
            "`with ThreadPoolExecutor() as pool:` exits by calling "
            "`pool.shutdown(wait=True)` on the event loop thread. When the awaiting "
            "task is cancelled while the executor runs a blocking driver call, that "
            "`wait=True` blocks the loop until the call returns and freezes the whole "
            "worker — every other task on the loop stops with it (FND-2873). The fix "
            "is a dedicated executor created without `with` and shut down with "
            "`shutdown(wait=False)` in `finally`, or `run_in_thread(fn, ...)` when the "
            "call has no thread affinity."
        ),
        short_description=(
            "A `with`-scoped ThreadPoolExecutor joined on cancel blocks the event loop"
        ),
        full_description=(
            "Inside an ``async def``, a ``with`` statement constructs a\n"
            "``ThreadPoolExecutor`` bound to a name and the body offloads work to it\n"
            "with ``.run_in_executor(<that name>, ...)``, e.g.\n"
            "``with ThreadPoolExecutor() as pool: await loop.run_in_executor(pool, fn)``.\n"
            "\n"
            "A task cancelled inside that ``with`` block leaves through\n"
            "``pool.shutdown(wait=True)``, which runs on the event loop thread and\n"
            "blocks until the driver call returns — freezing the whole worker, not just\n"
            "the cancelled task.\n"
            "\n"
            "Fix (a): keep a dedicated executor created **without** ``with`` (same\n"
            "constructor arguments) and call ``executor.shutdown(wait=False)`` in\n"
            "``finally``, after any cleanup that still offloads to the pool.  It keeps\n"
            "today's thread behaviour: the calls stay on one thread only when\n"
            "``max_workers=1`` (some DB-API cursors break when ``execute`` and\n"
            "``fetchmany`` run on different threads).\n"
            "Fix (b): for a single offload call with no thread affinity, use\n"
            "``run_in_thread(fn, ...)``, which dispatches onto the SDK's dedicated pool\n"
            "and does not join on cancel — the shape ``application_sdk/clients/sql.py``\n"
            "``BaseSQLClient.run_query`` uses.\n"
            "\n"
            "``run_in_executor(None, ...)`` is P031, not this rule; a ``with``-scoped\n"
            "executor that only calls ``pool.submit(...)`` is out of scope.\n"
            "\n"
            "Remediation is a restructure, so each site gets a drafted fix that a\n"
            "human reviews, not a mechanical rewrite.  Land as\n"
            "``WARN``; suppress a reviewed exception on the ``with`` line (the finding\n"
            "anchors there, not on the ``run_in_executor`` call) with\n"
            "``# conformance: ignore[P054] <reason>``.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/prescriptions.prose.md",
        ),
    ),
    RuleDefinition(
        id="P069",
        canonical_reference=(
            "atlan-metabase-app app/connector.py — every `app.*` module the "
            "`extract_metadata` and `extract_lineage` entrypoints use is imported at "
            "the top of the file, so neither entrypoint, nor any helper they call, "
            "imports anything while the workflow runs."
        ),
        scope=RuleScope.BOTH,
        name="ImportInWorkflow",
        tier=EnforcementTier.WARN,
        category="determinism",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.63.0",
        rationale=(
            "Temporal creates a workflow instance on the worker's event-loop thread, "
            "with no deadlock timer, so module-level imports are free at run time. "
            "Every later activation runs on a workflow thread that Temporal "
            "interrupts after 2 seconds (TMPRL1101). An import inside workflow code "
            "runs there, and the sandbox re-executes any module it has not loaded "
            "yet; the app's own package is never passed through. On a cold, busy "
            "worker the import overruns the timer, and the interrupt can land while "
            "the thread waits on that module's import lock. It leaves the lock held: "
            "every later import of that module, and of the module that was importing "
            "it, hangs. Every workflow run imports the same modules, so the whole "
            "worker stops making progress while its pod stays up: every activity "
            "on it then fails by heartbeat timeout. The global import lock is not "
            "involved, so imports of unrelated modules still work."
        ),
        short_description="Import that runs in workflow-context code",
        full_description=(
            "Inside an ``App`` subclass's workflow-context method (``run``, an\n"
            "``@entrypoint`` method, or a ``@signal`` / ``@query`` / ``@update``\n"
            "handler, including functions nested in one) an ``import`` or\n"
            "``from ... import`` statement runs while the workflow executes.  Move it\n"
            "to module level.  If the import was local to break a cycle, break the\n"
            "cycle instead: import under ``if TYPE_CHECKING:`` for annotations, or\n"
            "move the shared name to a module both sides can import.\n"
            "\n"
            "The rule also follows calls from workflow code into functions this\n"
            "repo defines, transitively, sync and async alike: a top-level function\n"
            "of the same module, a function imported from a module under the\n"
            "scanned root (by name, or through a module alias such as\n"
            "``flows.run_flow()``), and a method of the same class called through\n"
            "``self``.  An import such a helper runs is reported at the call site in\n"
            "the workflow method, naming the chain and the import's ``path:line``.\n"
            "Calls into third-party code, inherited methods and local variables are\n"
            "not resolved, and a name bound in the calling function (a parameter,\n"
            "an assignment, a local import or ``def``) shadows the module-level\n"
            "function or import of the same name, so a call through it is not\n"
            "followed.\n"
            "\n"
            "Imports under ``if TYPE_CHECKING:`` never run and are not flagged; the\n"
            "guard's ``else`` branch runs and is scanned.\n"
            "``@task`` activity bodies are exempt, and a call to a ``@task`` method\n"
            "is not followed: it schedules an activity, which runs outside the\n"
            "sandbox and the deadlock timer.\n"
            "\n"
            "Land as ``WARN``.  Suppress a reviewed exception with\n"
            "``# conformance: ignore[P069] <reason>`` on the import (which waives it\n"
            "for every caller) or on the call site.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/prescriptions.prose.md",
        ),
    ),
)
