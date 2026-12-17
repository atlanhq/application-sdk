# Connector CI: SDR + Full-DAG E2E

> **Audience:** Connector teams onboarding (or maintaining) one of the two end-to-end test pipelines this SDK ships.
> **Canonical reference adopter:** [`atlanhq/atlan-mysql-app`](https://github.com/atlanhq/atlan-mysql-app) — see its [`docs/CI-E2E.md`](https://github.com/atlanhq/atlan-mysql-app/blob/main/docs/CI-E2E.md) for the full connector-side walkthrough.
> **All three canonical apps:** `docs/agents/canonical-apps.md` — openapi, mysql, metabase. These are the only connector repos worth copying from; an arbitrary `atlan-*-app` may be mid-migration or carry patterns the SDK has since deprecated.

This doc covers what the SDK ships — the composite action, the reusable workflow, conventions, and inputs. Connector-side wiring lives in each connector repo; see the mysql-app walkthrough for a copy-pasteable example.

> **Do not invest in "SDR" or "full_dag" as test tiers.** Both names describe *where* a connector runs, or *which* pipeline once ran a suite — never a category of thing under test. `application_sdk.testing.full_dag` is frozen and removed in v4.0; `BaseSDRIntegrationTest` is deprecated and removed in v4.0. Neither needs a replacement harness, a compatibility layer, or new SDK surface. New work is placed per concern — see [The SDR base class](#the-sdr-base-class) for the table. If a proposal starts "to preserve SDR coverage we should…", the premise is wrong: read that section first.

## What the SDK ships

| Component | Location | Purpose |
|---|---|---|
| `sdr-e2e` composite action | `.github/actions/sdr-e2e/action.yaml` | Build PR image, configurator + Dapr + Temporal stack-up, pytest, PR sticky comment, teardown. Called from the `e2e` job of `e2e-tests-reusable.yaml`, the e2e tier `tests-reusable.yaml` calls. |
| `build-app-image` composite action | `.github/actions/build-app-image/action.yaml` | SDK-ref repin → manifest regeneration → buildx build/push → platform assert → interpreter assert. Extracted from `sdr-e2e` so the image can be built **once per run** ahead of the e2e matrix, and optionally multi-arch (see [Building the image once](#building-the-image-once)). |
| `e2e-apps` cross-repo dispatcher | `.github/actions/e2e-apps/action.yaml` | Fires `workflow_dispatch` on the connector repo with the apps-sdk PR's head SHA. Polls for completion, surfaces a sticky status comment on the SDK PR. |
| ~~`BaseSDRIntegrationTest`~~ | `application_sdk/testing/sdr/` | pytest base for the SDR pipeline. Connector test class declares `Scenario(...)` instances. **Deprecated since 3.23.0, removed in v4.0** — it emits a `DeprecationWarning` on subclass and conformance B001 flags consumers fleet-wide. There is no single replacement because SDR is a deployment mode, not a test tier: see [The SDR base class](#the-sdr-base-class). |
| `RouteE2ETest` | `application_sdk/testing/e2e/route.py` | pytest base for an app whose work is an HTTP route on the tenant. Calls the routes through the tenant ingress with the e2e API key, or a scoped OAuth token (`oauth_scopes`); see [Route suites](#route-suites). |
| `BaseE2ETest` / `SQLAppE2ETest` | `application_sdk/testing/e2e/` | pytest base for the full-DAG pipeline. `BaseE2ETest` is connector-agnostic and is what the codegen'd `app/generated/_e2e_base.py` subclasses; SQL connectors use `SQLAppE2ETest` on top of it, subclassing with `include_filter`, `expected_min_asset_counts`, `database_spec()`, etc. |
| ~~`SQLAppE2EFullTest` / `BaseFullDAGE2ETest`~~ | `application_sdk/testing/full_dag/` | **Deprecated, removed in v4.0.** The predecessor of the row above; it emits a `DeprecationWarning` on import and its client / error types are already re-exports of the `testing/e2e` ones. Do not start a new suite here — see [Which harness](#which-harness). |

## Which harness

New suites use `application_sdk.testing.e2e`. Nothing new should be written against `application_sdk.testing.full_dag`.

| Your connector | Subclass |
|---|---|
| SQL | `application_sdk.testing.e2e.SQLAppE2ETest` |
| Anything else (BI, API, object-store, agent apps) | the generated `app/generated/_e2e_base.py`, which subclasses `application_sdk.testing.e2e.BaseE2ETest` |
| A system app (connection-delete, popularity, publish, …) | `application_sdk.testing.e2e.SystemAppE2ETest` — see [System apps](#system-apps) |
| An entrypoint an event starts (contract `events {}`) | `application_sdk.testing.e2e.EventStartedE2ETest` — see [Event-started runs](#event-started-runs) |
| An app whose work is an HTTP route on the tenant (a request goes in, the answer comes back, no run) | `application_sdk.testing.e2e.RouteE2ETest` — see [Route suites](#route-suites) |

`BaseE2ETest` is connector-agnostic and is already the base for every scaffolded app. The SQL-shaped parameter rows (`include-filter` / `exclude-filter`) come from `SQLAppE2ETest`, not from the base — so "my connector is not SQL, so I need the old harness" does not follow. If a non-SQL connector genuinely cannot express its manifest tokens through `BaseE2ETest`, that is an SDK gap worth filing, not a reason to start a `full_dag` suite.

`application_sdk.testing.full_dag` is deprecated and removed in v4.0. It emits a `DeprecationWarning` on import and on subclassing `BaseFullDAGE2ETest` / `SQLAppE2EFullTest`, and its `client` / `_errors` modules are already thin re-exports of the `testing/e2e` ones. Since FND-4659 every public name in it carries a marker the symbol-removal gate reads (`@deprecated`, or a PEP 562 alias), so it can be deleted in any release after 3.56 without a declared break. Suites still on it (saperp at time of writing) are pinned to released SDKs where it still works; they need migrating before a v4 repin, not preserving as a second supported path.

The `full_dag` package is **frozen** (FND-245): it gets no backports from `application_sdk/testing/harness/` and no drift repair. Its duplicate mustache substitution and its unconditional sleep stay as they are and die with the package at v4.0. Effort that would have gone into collapsing it into re-export shims goes into migrating those suites instead.

### Event-started runs

An entrypoint with an `events {}` block is never submitted in production:
Automation Engine starts a run of it when a matching event arrives. A submitted
suite runs the entrypoint's code but not the trigger, so a wrong topic or filter
rule passes. `EventStartedE2ETest` does the upstream action instead and adopts
the run it causes. It reuses the base lifecycle, with the event-specific grading
and teardown described below.

- Declare `connector_short_name`, `trigger_entrypoint` and `required_dag_nodes`,
  and override `async def send_event()` with the real action: `post_event(path,
  body)` for the tenant's events gateway, a change in Atlas, or a run on a source
  that emits the event.
- Nothing is seeded or published. The run executes the trigger workflow Local
  Marketplace reconciled when it installed the app, so the app must be installed
  on the tenant from this PR's build (`install-app-to-tenant`, the default). The
  suite fails before sending when that workflow does not exist, naming any
  workflow Local Marketplace manages under a near-matching slug.
- Only a run created after the send, and not listed just before it, is
  adopted. A run the trigger started earlier is never taken for the event's.
  "After the send" is measured on the server's clock (the `Date` header of
  AE's pre-send run listing), never the CI runner's, so a runner whose clock
  is off cannot hide the event's run. A listing that cannot be read, or has
  no `Date`, fails before the send with `EventSendFloorUnknownError`.
- The trigger workflow belongs to the tenant, not the run. On a dedicated topic
  the adopted run is the suite's own and is graded like a submitted one. On a
  shared topic such as `ATLAS_ENTITIES` or a CDC topic, other writes fire the
  same trigger, so the adopted run may be someone else's. Set
  `adopted_run_is_own = False` and override `async def assert_event_effect()`
  to read the effect on a run-scoped object through an API, waiting with
  `application_sdk.testing.harness.poll_until`. The adopted run's DAG verdict
  (a failure or a stall) is then logged, not asserted, and the effect is the
  verdict. The suite fails before sending when it sets the flag without the
  override.
- Review an `adopted_run_is_own = False` override as you would a ladder
  assertion. It turns off the DAG gate, the stall check and the
  no-run-listed error at once, so `assert_event_effect()` is the only thing
  that can fail the suite.
- AE does not list the runs a streaming trigger starts directly, so the harness
  cannot find them. With `adopted_run_is_own = False` that is logged and the
  effect decides; with `True` it fails as `EventRunNotStartedError`.
- Nothing is submitted, so teardown reclaims no connection under the run's own
  `connection_qualified_name`. Seed the connection an event lands on with
  `seed_connection` / `seed_assets`, and teardown follows it.
- `store_expectations()` is not available: the harness cannot append a node to a
  DAG it does not publish. A suite that returns any fails before sending with
  `EventStoreExpectationsUnsupportedError`.
- The class does not pick a tenant pool. A system app lists `SystemAppE2ETest`
  after it: `class TestX(EventStartedE2ETest, SystemAppE2ETest)`.
- A batch trigger (one with `ackPaths`) starts a run at most once every ten
  minutes, which `event_run_timeout_seconds` (default 900) covers. A streaming
  trigger answers in seconds.

### System apps

A system app runs only inside a tenant, never in SDR mode, and its production
DAG is usually declared by the connector that calls it rather than served by the
app. `BaseE2ETest` submits through Heracles, which rebuilds the graph from the
named app's served manifest, so it cannot run such a suite. `SystemAppE2ETest`
submits the harness's own published DAG straight to AE instead; seeding, node
routing, polling, grading and teardown are unchanged.

- Declare `connector_short_name`, `manifest_path` (the app's generated manifest,
  or a fixture whose top-level `dag` is the graph to run) and
  `required_dag_nodes`. `argo_package_name` / `argo_template_name` are optional.
  `required_dag_nodes` must name at least one node of the app's own DAG. A
  system app has no Atlas check after the DAG gate, so setup rejects an empty
  tuple (`EmptyRequiredDAGNodesError`): with nothing required, a DAG whose nodes
  never started would grade green. A generated base for an entrypoint with no
  `extract` or publish step carries `()`; the suite overrides it.
- Nothing substitutes placeholders on this path except the harness, so give the
  substitutions model an aliased field for every `{{...}}` the DAG carries and
  return it from `_mustache_substitutions()`, as connector suites already do.
- System apps test on their own tenants. A `SystemAppE2ETest` suite runs only
  when `E2E_TENANT_POOL=system`, and every other suite refuses that pool. CI sets
  the variable when it places a leg; for a local run against a system-app
  tenant, export it yourself.
- To prove what the app left in the tenant's object store, override
  `store_expectations()` to return `StoreAbsent(prefix)`,
  `StorePresent(prefix)` or `StoreCount(prefix, count)` claims, all from
  `application_sdk.testing.e2e`. The runner can't see the store,
  so the harness appends an `sdk-store-assert` node after every other node. It
  runs on the app's own task queue, which means the same pod and store binding
  the app used. The harness then reads that node's verdict back from AE and
  grades it. If the verdict can't be read, the test fails as unreadable, never
  as a pass.
  - Prefixes must sit strictly below `artifacts/apps/`, `persistent-artifacts/`
    or `connection-cache/`.
  - A suite can declare at most 20 claims.
  - `ABSENT` is strict: it also counts zero-byte folder markers, including one
    at the prefix itself.
  - `PRESENT` and `COUNT` use the `list_keys` view the app sees.
  - `StoreRecords(prefix, format, where, count | at_least)` counts rows in the
    parquet or JSONL files under the prefix. `where` is up to 10
    `FieldCondition`s, all of which must hold: `EQ`, `IN`, `PRESENT` (not
    missing, null or empty) or `MISSING`. A field is a dotted path such as
    `entity.attributes.qualifiedName`. The first segment is a column or JSONL
    key, or a Hive partition directory (`type_name=Table/`) when the file has
    no such column. Later segments walk structs, JSON objects and string
    columns holding JSON. Comparisons are type-aware: `true` never equals `1`.
    To check that every row has field X, use `where=[X MISSING]` with
    `count=0`.
  - Every SDK worker serves the `sdk:store-assert` workflow behind the node. It
    only LISTs, plus one HEAD for `ABSENT`, and returns counts, never keys or
    contents.
  - The node reads nothing unless the app's pod has
    `ATLAN_STORE_ASSERT_ENABLED=true`. `e2e_tenant_app.py install` sets it for
    the leased tenant through `deploy.env_overrides`, so it applies only when
    the run installs the app itself (`install-app-to-tenant`, the default).
    Otherwise the test fails with
    `StoreAssertDisabledError`, never as a pass.
  - If the DAG spans several task queues, override `store_assert_task_queue()`.

Which base an app's suites use follows from the top-level `type` it declares in
`atlan.yaml` (generated from `contract/app.pkl`). Conformance rule
[T026](https://github.com/atlanhq/application-sdk/blob/main/packages/conformance/conformance/docs/rules/tests.md#t026) checks
every e2e test class against it, case-insensitively:

| Declared `type` | e2e test classes | Why |
|---|---|---|
| `system` | must inherit `SystemAppE2ETest` | A system app runs only in a tenant. On any other base the suite never opts into the system pool and runs on the connector tenants instead. |
| `utility` | either base | Some system apps (connection-delete, model-caster) keep `utility` because they have a marketplace tile and can be run directly, but only ever in a tenant. For them, inheriting `SystemAppE2ETest` *is* the declaration, and the runtime pool gate keeps the suite on the system pool from then on. |
| `connector` | must not inherit `SystemAppE2ETest` | The system pool is for system apps only. |
| anything else | not checked | |

To move a system app onto the system pool, do these in order:

1. Make `SystemAppE2ETest` the first base. For a contract typed `system`, the
   generated `_e2e_base.py` already extends it, so regenerating the contract is
   usually all this takes.
2. Get the repo added to the selected repositories of the
   `E2E_SYSTEM_TENANT_MATRIX_JSON` secret. Until that happens, CI can't place the
   suite on the system pool, and the harness refuses to run it anywhere else.

A `utility` app that ought to be on the system pool but has never adopted
`SystemAppE2ETest` looks the same as every other utility, so T026 can't flag it.
Onboarding one is a human decision.

### Route suites

Some apps do their work in an HTTP route on the tenant: the UI or an agent sends
a request and the answer comes back, with no workflow run to start or wait for.
`RouteE2ETest` is the base for those suites. It calls the app's routes through
the tenant's ingress, the same way the UI does.

- Declare `ingress_path`, the app's ingress prefix on the tenant (for example
  `"/launchpad-app/api"`). `self.api` is an `httpx.Client` on
  `<ATLAN_BASE_URL><ingress_path>` that sends the e2e API key as a bearer token
  by default, or a scoped OAuth token when the suite sets `oauth_scopes` (see
  below). Either credential is bound to the tenant's origin: a request on
  `self.api` to any other scheme, host or port raises `OffTenantRequestError`
  before it is sent.
  `self.anonymous` is a client on the tenant base URL with no credentials, for
  pages and for checking that a route refuses anonymous calls.
- Optionally declare `readiness_path`, a route below `ingress_path` that answers
  2xx once the app serves. The first test of the class waits for it (up to
  `readiness_timeout_seconds`, default 300), so a pod still reconciling or
  waking from zero is not read as a failure. The wait ends at the deadline:
  each probe's timeout is cut to the time left (never more than
  `request_timeout_seconds`), and a 2xx that lands after the deadline does not
  count. If it never answers 2xx in time, the test fails with
  `RouteNotReadyError`, which carries the last answer seen.
- Optionally declare `oauth_scopes`, for a route the gateway guards with a
  scoped Keycloak token instead of an API key. `self.api` then signs with a
  `client_credentials` token for those scopes, minted from `SDR_CLIENT_ID` /
  `SDR_CLIENT_SECRET` (the tenant OAuth client CI already resolves for each leg)
  against the tenant's `default` realm, instead of the e2e API key. The token
  is minted in `setup_method` and renewed before it expires, under the same
  tenant-origin binding. It works from `async def` tests too: the token is
  fetched on a thread of its own. Setup fails with `MissingHarnessEnvError`
  when the pair is unset and with `OAuthTokenError` when Keycloak refuses the exchange.
  Keycloak drops a scope the client is not allowed rather than refusing, so a
  client without the scope still gets a token and the route answers 403: grant
  the scope to the tenant's CI client.

  ```python
  class TestEventsRoute(RouteE2ETest):
      ingress_path = "/api/demo-events"
      oauth_scopes = ("demo-events-scope",)
  ```
- The suite checks which build answers it (FND-6348). CI installs this PR's
  build before every leg, but the pre-leg `verify` asks through Heracles, not
  through the app's ingress, and settles for the install record when the pod
  does not answer it. A rollout still in flight, or a concurrent run on the same
  pool tenant, can leave another pod answering the suite. So an e2e image sends
  its `ATLAN_BUILD_ID` on every response as `X-Atlan-Build-Id` (released images
  send nothing), and CI passes the installed build to the suite as
  `E2E_EXPECTED_BUILD_ID`. With it set:
  - before the first test of the class, the readiness wait also requires a
    response carrying that build, and runs even without a `readiness_path`
    (it then probes the ingress root, where any status counts);
  - every later response below `ingress_path` that carries a build must carry
    that one. A response with no header, such as a gateway's auth refusal, is
    not checked.

  Either failure raises `RouteBuildMismatchError` (a `RouteNotReadyError`),
  naming the expected build and the one seen, or saying no response carried the
  header. CI leaves the variable empty for a hosted api app, whose routes the
  common app server answers, and for a run that installed nothing; a local run
  without it checks nothing.
- Register undo steps with `self.add_cleanup(fn, *args)`. They run after each
  test, last added first, even when the test failed.
- `self.assert_status(response, status)` asserts the status with the method,
  path and body in the failure message, and returns the response.
- `RouteE2ETest` is not a `BaseE2ETest` subclass: it submits no DAG, creates no
  Connection and declares no `mode`. Subclassing would break a route suite:
  pytest would collect the inherited `test_full_dag_runs_end_to_end`,
  `setup_method` would raise for the unset `argo_package_name` and
  `argo_template_name`, and teardown would track connections and AE runs that
  never exist. The shared tenant auth comes from `application_sdk.testing.harness`
  instead. Put the suite in its own file under
  `tests/e2e/`; CI runs each file as its own leg, after installing this PR's
  build on the tenant.

### The SDR base class

`BaseSDRIntegrationTest` is deprecated on the same v4.0 clock. Removing it needs **no new SDK surface**, because there is no SDR-shaped hole to fill.

**SDR is a deployment mode, not a test tier.** `RunMode` in `application_sdk/testing/e2e/payload.py` is documented as "whether the connector runs in tenant or in caller-controlled CI" — `DIRECT` dispatches to the tenant's production-deployed pod, `AGENT` puts an `agent-name` on the *same* Temporal queue so a caller-deployed worker picks it up. That is placement. Auth, preflight, credential resolution and metadata extraction are handler functionality that behaves identically either way; none of them is unique to SDR, and none of them should be pinned to an "SDR" tier.

`testing/e2e` already models this correctly: one harness, one `mode` ClassVar, tiers 4 and 5 from the same class. `testing/sdr` is the vestige of an older framing in which a deployment mode got its own test base — which is why its three documented additions over `BaseIntegrationTest` turn out not to be about SDR at all:

1. **Workflow completion polling** — a generic convenience, mode-independent.
2. **"Agent credential routing"** — injects `extraction_method="agent"` plus an `agent_json`. That *is* the mode flag; it is not a distinct capability.
3. **Multi-entrypoint `workflow_type` injection** — mode-independent.

The deprecation notice on `sdr/base.py` ("use `BaseE2ETest` with `RunMode.AGENT`") repeats the original error: it answers "what replaces the SDR *tier*" by naming a *mode*. Ignore that framing. The honest guidance is per-concern, and none of it mentions SDR:

| Concern | Where it belongs | Canonical example |
|---|---|---|
| Handler functionality — auth, preflight | call the handler directly | mysql `tests/integration/test_mysql_handler.py` against a real MySQL, including wrong-password and unreachable-host; metabase `tests/unit/test_handler.py` against a mocked client |
| Credential resolution | this repo, once | `tests/unit/credentials/` (337 tests, `resolve_agent_json` / `secret-manager` / `secret_path` included); per-app, mysql `tests/integration/test_credential_resolution.py` against fake secret stores |
| A full DAG, in **either** mode | `tests/e2e/` | the generated `_e2e_base.py`; pick tier 4 or 5 with the `mode` ClassVar, not with a different base class |

The canonical apps (`atlan-openapi-app`, `atlan-mysql-app`, `atlan-metabase-app`) each have exactly `unit/`, `integration/`, `e2e/`. None has a `tests/sdr/`; none uses `Scenario` or `BaseIntegrationTest`.

Two corollaries worth stating, because the intuition tends to run the other way:

- **Credentials are already first-class in `tests/e2e/`.** `application_sdk/testing/e2e/credential.py` generates a typed per-connector `CredentialBody` from `contract/app.pkl` — a stronger contract than a hand-written `agent_spec_template` dict, and the reason connectors needing real credentials (mysql, metabase) run e2e at all.
- **The compose stack is not SDR-specific.** Every e2e leg goes through the same `.github/actions/sdr-e2e` composite action, so every pipeline brings up the same atlan-configurator + Dapr + Temporal stack. Running "in the SDR stack" distinguishes nothing.

So: write no new SDR suites, and do not look for an SDR replacement. Place each concern per the table above.

## The two pipelines

The two pipeline **names** below are the report titles the composite action emits, derived from the test path. They are labels on CI legs, not test tiers — do not read a category of coverage off them.

| Pipeline (report title) | How much of the DAG runs | Source system | Wall time | Triggers |
|---|---|---|---|---|
| **SDR Integration Tests (testcontainer)** | The connector's own handlers and workflow only — no system apps. | Local testcontainer. | ~3 min | Auto on every connector PR push |
| **E2E Full Tests (system apps)** | Full DAG: connector extract → publish → query-intelligence → lineage-app → lineage-publish, with asset-count and lineage assertions in Atlas. | Whatever the suite points at. | ~20–40 min | Label-gated (`e2e`) — see below |

The distinguishing axis is **how much of the DAG runs**, and therefore wall time and trigger policy. It is not SDR-vs-not, and it is not hermetic-vs-live: both legs call the same composite action, and both reach the CI tenant's Temporal (`<tenant>-temporal.atlan.com`, requiring `ATLAN_BASE_URL` + the OAuth pair). The difference is test target, Dapr components, compose overlay, and secret-bundle shape.

Neither leg is the place credential resolution is proven. That is `tests/unit/credentials/` in this repo — see the table in [The SDR base class](#the-sdr-base-class).

### Requesting e2e: the `/e2e` comment

Comment `/e2e` on the PR to run the suite on its head commit (FND-3839). The
request is **one-shot and bound to that commit**: the verdict lands as the `e2e`
commit status on it, and a push makes a new commit with no verdict, so comment
`/e2e` again on the new head. `/e2e force` re-runs a commit that already passed.
Only people with the Write, Maintain or Admin role on the repo can trigger it; bot and fork PRs are
refused.

What happens, in the connector repo:

1. `test-commands.yaml` (scaffolded; logic in application-sdk's
   `test-commands-reusable.yaml` and `pr_test_command.py`) checks the request.
   It refuses when a run for the commit is already in flight, when the commit's
   `e2e` already passed, or when the branch's `tests.yaml` predates `/e2e`
   (rebase onto the default branch). It never checks out PR code.
2. It dispatches `tests.yaml` on the PR branch with `run_e2e: only` and the
   commit's `head_sha`. That run skips unit and integration — the PR's own run
   measured them — and reports as `e2e / …`, never under the required
   `tests / …` checks, so it cannot override them (GitHub reads a required check
   from the newest run, and a skipped job counts as a pass).
3. The run stands down if the branch moved past `head_sha` before it started, or
   before it reached the tenant lease (`e2e_branch_recheck.py`), so the tenant
   goes to the newest commit's run instead.
4. Otherwise `Discover e2e suites` posts `e2e = pending` on the commit, and the
   gate replaces it with `success`, `failure` or `error` (no verdict: cancelled,
   tenant busy, install failed).
5. The PR run's `tests / Tests Gate` holds to that status
   (`e2e_commit_verdict.py`): `success` passes, `failure` and `error` fail,
   `pending` is waited on for up to 10 minutes, and no status passes — e2e is
   not required on a normal PR. When the verdict lands, the dispatched run
   re-runs that gate job if it disagrees (`rerun_deferred_gate.py --verdict`,
   needs `ORG_PAT_GITHUB`; without the PAT, re-run it by hand).

A failed e2e is cleared by pushing a fix, or by `/e2e` on the same commit once
the cause is fixed elsewhere (a tenant outage). On a release PR, `/gate-check`
runs the full release gate including e2e — see [release-flow.md](release-flow.md).

**No labels.** `tests.yaml` does not subscribe to `labeled`: a label add used to
start a second `Tests` run on the same commit, whose unit job cancelled the
first run's and left a failed required check on the PR (FND-48, FND-2167,
FND-3832). A repo not yet resynced still runs e2e from the `e2e` label as
before; `tests-reusable.yaml` keeps that path behind `e2e-label-trigger` until
the fleet has resynced. See [ci.md](ci.md#test-legs-are-requested-by-pr-comment-never-by-label).

A genuine re-request still **queues** behind an in-flight leg rather than
cancelling it (`cancel-in-progress: false`): cancelling mid-run abandons a live
Automation Engine run and leaves tenant state behind (FND-252).

### One dispatch per commit, however many events GitHub sends

GitHub can emit several `pull_request` events for one head SHA. Observed on
PR #3306: `opened`, then `labeled e2e` **twice**, one second apart — three
events, one commit, three full `PR Checks` runs, and three independent
dispatches into the same connector. Those three connector runs then fought over
the same three cloud tenants: one ran the suite in ten minutes, the other two
split the freed leases between them and blocked on each other for the whole
90-minute wait budget (FND-646).

No workflow `if:` can tell two identical `labeled` events apart, so `e2e-apps`
(`wait-mode: callback`) claims a dispatch slot before it dispatches:

* One ref per commit and app — `refs/e2e-dispatch/<app>/<sha>`, created by an
  atomic CAS. `POST /git/refs` returns 422 when the ref exists, and exactly one
  of N simultaneous callers sees 201. Same primitive as the `(app, cloud)`
  tenant lease.
* A run that loses creates **no check run** and dispatches nothing. It stays
  green: the verdict for that commit is the single `Connector E2E run / <app>`
  check the winner created, and every duplicate run's own Connector Tests Gate
  polls that same check and reports the same answer.
* **Re-running the dispatch job still re-dispatches.** The claim is owned by a
  *run*, not a run attempt, so a re-run of the run that claimed it proceeds.
* A claim whose run died before dispatching is reclaimed by the next contender,
  so a crashed dispatcher cannot leave a commit with no e2e.
* Every failure of the guard itself — no permission, a rate limit, an
  unreadable answer — **dispatches anyway** with a warning. A commit whose e2e
  silently never ran is far worse than a duplicate, which is only the
  pre-existing behaviour.

Duplicate `PR Checks` runs still appear, and each still pays for its base-image
build. That is accepted: it is cheap and it never reaches a tenant.

Explicitly rejected: `concurrency: cancel-in-progress` on the dispatching
workflow. Once the dispatch has fired it achieves nothing — the dispatch is
fire-and-forget, so cancelling the SDK-side run orphans the connector run it
already started rather than stopping it, and a cancelled connector run is not
even safe, because `prepare-tenant` carries `if: always()` and finishes
installing onto the tenants it had already leased on its way out.

That is not an argument that cancellation *never* helps, and the section below
is the counter-example: for the ~8 minutes a run spends building the base image
before it dispatches, cancelling it would have stopped the fan-out outright. It
is still not the lever to reach for there — a run cancelled between creating its
check run and dispatching leaves a check nothing will ever complete, and a
queueing group holds exactly ONE pending run, so a third arrival is evicted with
no log at all (FND-218). The head check below buys the same tenant time without
either hazard.

### No dispatch for a commit the PR has moved past

The claim above keys on the SHA, which makes it blind by construction to the
*sequential* duplicate: commit A's `PR Checks` run is still working its way
towards the dispatch when commit B lands. Two SHAs, two uncontested claims, two
full fan-outs — nothing duplicated in the CAS's terms, everything duplicated in
the tenants'. The lease then behaves exactly as advertised and **queues**, so the
head commit waits out the obsolete commit's entire install-plus-legs cycle. On
PR #3322 that was 3m38s, 10m12s and 12m of pure lease wait across three
connectors, all of it behind a commit already superseded by a bot push 59
seconds later (FND-696).

So the guard also asks whether `check-sha` is still the head of the PR it came
from, and skips if it is not:

* **One API call, on the `pull_request` path only.** A merge-queue entry's SHA is
  not any PR's head and cannot fall behind, so `--pr-number` is empty there and
  the check does not run.
* **Skip, not cancel.** At that point the stale run has not dispatched yet, so
  there is nothing to cancel — and cancelling a connector run that *has* started
  is unsafe for the `prepare-tenant` reason above.
* **Unreadable means "not superseded".** A stale run costs tenant time; a
  wrongly-skipped head commit costs the PR its e2e outright.
* The stale run's own `Connector Tests Gate` would otherwise wait 130 minutes for
  a check nobody is going to create, so `poll_check_runs_gate.py` takes the same
  `--pr-number` and stops as soon as it can see that its SHA is no longer the
  head. It exits **0**: no verdict is required from a commit that is no longer
  under review, and a red there is a false alarm on an abandoned run that
  automation reads as a real failure. Only the head commit's gate can satisfy a
  required check.

This closes the window up to the dispatch, and nothing after it. A push landing
later leaves a connector run already in flight, and that run splits into two
cases that want opposite answers:

* It has **acquired a lease**. Nothing to be done: cancelling is unsafe for the
  `prepare-tenant` reason above, so the queue is the right answer and the head
  commit waits.
* It has **dispatched but not leased yet** — it is still building, unit-testing
  and integration-testing, which was 2m30s on the openapi leg of PR #3322
  (dispatched 21:07:38, leased 21:10:10). It holds nothing, so it can stand down
  for free, and the head commit takes the tenant instead.

The second case is the connector-side recheck below.

### Standing down before the lease

`sdk-head-recheck` runs in the e2e tier (`e2e-tests-reusable.yaml`) immediately before
`lease-tenant` and asks the same question the dispatch guard asked, at the last
moment the answer can still save a tenant. When it says the SHA has been
superseded, `lease-tenant` skips — and `prepare-tenant`, the `e2e` legs and
`release-tenant` skip with it (FND-701).

**Finding the pull request.** The connector run is handed `application_sdk_ref`
and nothing else, and a SHA alone is not enough:
`GET /commits/{sha}/pulls` answers with an **empty list** for a commit a
force-push has moved past, which is precisely the case worth detecting. Verified
against the incident itself — `be82fade` is associated with no pull request,
while `d47789e0`, the head that replaced it, resolves normally.

So the PR number comes from the record that authorised the dispatch. The guard
already writes `refs/e2e-dispatch/<app>/<sha>` pointing at a blob describing the
claim; that blob now carries `pr_number`, and the recheck reads it back. It is a
positive identification rather than an inference, and the claim is guaranteed to
outlive the run that needs it: the guard's prune only deletes a claim once that
SHA's `Connector E2E run / <app>` check has settled, which cannot happen while
this run is the thing that has yet to complete it.

A run with **no** claim ref is therefore not an SDK pull-request dispatch —
someone pinning `application_sdk_ref` by hand to test a connector against a
particular SDK commit — and is left alone. Without that, a deliberate manual run
would be skipped as a silent no-op.

**Where the gates read from, and why it matters.** Both `lease-tenant` and the
`e2e` legs gate on the job's `outputs.superseded`, never on its `result`:

* A `needs.<job>.result` check would make an infrastructure failure of the
  recheck **skip** the lease, and a skipped lease skips the install and greens
  the run vacuously. Reading the output means an absent answer — job failed, job
  skipped, output never written — leases exactly as before. The script exits 0
  on every path for the same reason.
* `lease-tenant` needs `always()` for that gate to be consulted at all: without
  a status-check function GitHub applies an implicit `success()` over every
  need and skips the job before the `if:` is read. That is also why
  `discover-e2e` and `merge-e2e-image` are now named explicitly there.
* The `e2e` legs need their **own** clause. A *skipped* `lease-tenant` is the
  benign value in their existing gate — it is the `install-app-to-tenant: false`
  path — so gating the lease alone would leave the legs running against a tenant
  nobody installed onto with `expected-app-version` empty: a silently passing
  wrong-version run, the exact FND-31 failure the lease exists to prevent.

**The Tests Gate has to be told.** A stand-down produces the exact tuple the gate
driver's "matrix skipped despite discovered suites" anomaly exists to catch — a
successful discovery, a skipped matrix, and no install-path failure to explain
it. Left untold, `tests-passed` reds the required check *and* `report-to-sdk`
mirrors `conclusion=failure` onto the dispatching SDK commit: "your change broke
the connector" for a run that deliberately stood down, which is exactly the
misattribution the cancelled/failure split exists to prevent (FND-218).

So `verify-test-gate` takes a `superseded` input, and both call sites pass it —
they are one decision evaluated twice, and a gate told while the callback is not
would put them back in disagreement. Only the literal `"true"` explains the skip:
an absent, empty or unparseable value means the recheck job never answered, and
an unanswered skip is still unexplained. The input is optional and defaults to
`"false"`, so a connector pinned at `@main` that has not wired the job keeps the
previous behaviour, and a future re-wiring of the e2e `if` still cannot green the
gate by skipping the matrix. The e2e row then reads
`⊘ Stood down — superseded SDK commit` rather than pointing a reader at a
workflow misconfiguration that is not there.

A stood-down run therefore reports green to the dispatching SDK commit — the same
vacuous green the SDK-side gate gives that commit, for the same reason: it is no
longer the commit under review, and only the head commit's run can satisfy a
required check.

## SDR composite action inputs

```yaml
- uses: atlanhq/application-sdk/.github/actions/sdr-e2e@main
  with:
    app-name:           # REQUIRED. Connector short name (e.g. "mysql"). Used as the
                        # ATLAN_APPLICATION_NAME and label for log lines + artifacts.
    app-image-name:     # DEPRECATED, ignored. The image is always named after the
                        # calling repo: ghcr.io/<github.repository>:sdr-test-<short-sha>.
    test-path:          # OPTIONAL. pytest target dir. Defaults: tests/sdr/.
    report-title:       # OPTIONAL. Override the auto-derived PR-comment title.
                        # Auto: tests/sdr/ → "SDR Integration Tests (testcontainer)",
                        #       tests/full_dag/ → "E2E Full Tests (system apps)".
                        # tests/e2e/ has no special-case title and derives
                        # "E2E Tests"; set this if you want the fuller label.
    secrets-script:     # OPTIONAL. Path to the script that writes
                        # <sdr-config-dir>/secrets/credentials.json from env vars.
                        # Default: .github/sdr-e2e/make-secrets.sh.
    container-health-timeout-seconds:  # OPTIONAL. Default 120s. Bump for heavy native deps.
    pytest-extra-args:  # OPTIONAL. Appended to the pytest invocation.
    application-sdk-ref:               # OPTIONAL. Cross-repo dispatch: re-pin
                        # atlan-application-sdk in pyproject.toml to this ref
                        # before the docker build AND for the host harness (so both
                        # the image and the host pytest runtime use the dispatched
                        # SDK).
    prebuilt-image:     # OPTIONAL. Full image reference to use INSTEAD of
                        # building one. Skips the build + interpreter assert and
                        # uses this everywhere the built image would have been.
                        # See "Building the image once" below.
    components-dir:     # OPTIONAL. App-level Dapr components dir. Defaults to
                        # $SDR_CONFIG_DIR/components. Override when SDR and
                        # full-DAG share one config dir but need different
                        # components (e.g. mysql's e2e-full-components/).
    compose-overlay:    # OPTIONAL. App-level docker-compose overlay. Defaults to
                        # $SDR_CONFIG_DIR/docker-compose.ci.yml. Override per-
                        # pipeline same as components-dir.
```

## `$SDR_CONFIG_DIR` resolution

The composite resolves a single connector config directory by checking, in order:

1. `.github/sdr-e2e/` — new convention introduced in [#1746](https://github.com/atlanhq/application-sdk/pull/1746).
2. `.github/e2e/` — legacy, still supported indefinitely.

Then it locates `app.yaml`:

1. `$SDR_CONFIG_DIR/app.yaml`
2. Repo root `app.yaml`

`app.yaml` shape (3 lines):

```yaml
app_name: <connector>
app_image: ${APP_IMAGE}    # envsubst'd at run time with the just-pushed image tag
app_port: 8000
```

The action runs `envsubst < app.yaml > app-resolved.yaml` and feeds it to `atlan-configurator --app`.

## E2E secrets

Full-DAG e2e runs through `tests-reusable.yaml`'s `e2e` job, which calls
`e2e-tests-reusable.yaml` (FND-4676): the image build, tenant lease and
install, the suite × cloud legs and the lease release live there, while
discovery, the dataforge wake/pause and Tests Gate stay in
`tests-reusable.yaml`. Connectors still call only `tests-reusable.yaml`; see
[ci.md](ci.md#tests-reusableyaml-calls-its-tiers-fnd-4676). The standalone
`e2e-full-reusable.yaml` wrapper had no callers left and was deleted (FND-4249).

Threaded secrets `tests-reusable.yaml` expects on the caller side (`secrets: inherit`):

| Secret | Required | Used by |
|---|---|---|
| `E2E_TENANT_MATRIX_JSON` | for the cross-CSP matrix | Per-leg tenant + credentials. See [Cross-CSP matrix](#cross-csp-matrix). Org-level; shared with `application-sdk` and every `atlan-*-app`. |
| `E2E_SYSTEM_TENANT_MATRIX_JSON` | system apps | Same shape, for the system-app tenants. Org-level; shared only with system-app repos. Where present it replaces `E2E_TENANT_MATRIX_JSON` and the fallback below, and legs get `E2E_TENANT_POOL=system`. See [System apps](#system-apps). |
| `SDR_TEST_TENANT` | fallback only | configurator |
| `SDR_CLIENT_ID` / `SDR_CLIENT_SECRET` | fallback only | configurator OAuth |
| `ATLAN_API_KEY` | fallback only | full-DAG AE-management (`/automation/api/v1/*`). Service account must carry `realm-admin` which the OAuth client does not. |
| `SDR_OAUTH_CLIENT_ID` / `SDR_OAUTH_CLIENT_SECRET` | no | Dapr S3 binding + pyatlan asset queries. Falls back to API-key when absent. |

`ATLAN_BASE_URL` is **not** a secret you set: it is always derived as
`https://<resolved tenant>` so it can never name a different tenant than the rest
of the leg's credentials do.

The four `SDR_*` / `ATLAN_API_KEY` entries were the only way to name a tenant
before the cross-CSP matrix. They are now the fallback used when
`E2E_TENANT_MATRIX_JSON` is not available to the repo, which is what keeps a
repo that has not been onboarded running exactly as it did before.

## Cross-CSP matrix

Every e2e suite runs once per cloud provider, against that cloud's tenant, so
CSP-specific behaviour — the objectstore binding `atlan-configurator` emits, the
tenant's blobstorage proxy, Temporal host resolution — is exercised before
release rather than after. This is FND-6.

**The secret.** One org secret, `E2E_TENANT_MATRIX_JSON`, keyed by cloud:

```json
{
  "aws":   {"tenant": "…", "client_id": "…", "client_secret": "…", "api_key": "…", "tenant_id": "…"},
  "azure": {"tenant": "…", "client_id": "…", "client_secret": "…", "api_key": "…", "tenant_id": "…"},
  "gcp":   {"tenant": "…", "client_id": "…", "client_secret": "…", "api_key": "…", "tenant_id": "…"}
}
```

One secret rather than four per cloud because a `strategy.matrix` value cannot
index the `secrets` context, and the reusable workflows declare their
`workflow_call` secrets explicitly — so per-cloud names would have to be
re-declared for every cloud ever added. Adding a fourth CSP is a secret edit and
a one-line change to `DEFAULT_CLOUDS`; no app repo changes at all. Both halves
are needed to *add* one — the narrowing below is an intersection, never a union,
so a key appearing in the secret does not widen the fleet's fan-out behind
`DEFAULT_CLOUDS`'s back. Removing a cloud needs only the secret edit.

`"tenant_id"` is the tenant's **vcluster instance name** (`markeznp37`, `home-mt`)
— *not* its hostname, which is what `"tenant"` holds. It is required only by the
tenant-install path (`install-app-to-tenant`, FND-31): GM matches a release's
`allowed_tenants` against this id exactly, so scoping with a hostname publishes
successfully and produces a release visible to **no** tenant, whose symptom
appears one call later as `version not found` on install. It reaches the drivers
as `E2E_TENANT_ID`.

There is no way to derive it client-side — Heracles reads it from the
`atlan-defaults` ConfigMap key `instance`, and deliberately not from the JWT,
whose Keycloak realm is `default` for every tenant. So an entry without it cannot
use the install path, and neither can the single-tenant fallback (which has no
entry to add the field to).

### A failed install restores the previous version

The e2e tenants are a shared pool, so `prepare-tenant` must not leave a broken
build behind. Before it publishes anything, `e2e_tenant_app.py install` records
the version the tenant runs (`previous_version`, `previous_version_id`). If any
later step fails, *Restore the previous version* runs
`e2e_tenant_app.py restore`. That force-installs the recorded version_id and
fails unless the tenant's install record names it again and the app pod no
longer reports the build under test. The install record alone is not proof,
because the install writes it and nothing revisits it. The prior version is
recorded by UUID even when its version string cannot be read. The step is skipped
when the app was not installed before, because uninstall is not reliable
(DISTR-921). It has its own 15-minute timeout on top of the install budget,
which is why the job allows 65 minutes. A hosted api app's common-app-server
install as the e2e host (below) adds a second install with its own 30-minute
timeout, so for a hosted api app only, the job allows 105 minutes (room for the 8-minute Twingate connect too), `lease-tenant`
allows 190 instead of 100 (the app's lease wait, then up to 40 minutes for the
shared one, below the one-hour life of its app tokens), and the lease TTL is
24000s instead of 16800s (`--hosted true`). The install
step has its own 45-minute timeout so that a hung install fails the step rather
than timing out the job: `failure()` is false on a timed-out (cancelled) job, so
the restore would otherwise be skipped.

This was added after an ai-memory test build failed `prepare-tenant` and was
left installed on two pool tenants. Its own `ClusterIP` Service clashed with the
host-side `ExternalName` left by the API server consolidation, and the vcluster
syncer recreated the Service many times a second until it was rolled back by
hand (CONAT-7994).

A hosted api app (`deploy.routeToCommonAPIServer: true` in `atlan.yaml`) is
refused before anything is published unless the install routes it to the
e2e-only host (`--route-to-common-host`, below) (FND-5588). A tenant-scoped
release would otherwise run it on its own pods, and the Service change from the
host's `ExternalName` to `ClusterIP` starts the same loop. The restore cannot
undo that, because Helm is stuck too.

### Hosted api apps run on an e2e-only common-app-server (FND-5377)

An app with `deploy.routeToCommonAPIServer: true` in `atlan.yaml` serves its
routes from common-app-server, one shared host per tenant. Its e2e runs those
routes on a host carrying the PR's code, without touching the shared host,
which other apps' tests on the same tenant also call:

1. `prepare-host-image` checks out common-app-server at `main` and runs its
   `scripts/e2e_host_build.py` for this app at this commit. That writes
   `hosted-api-apps.overrides.toml` for this app only and re-stages, re-locks
   and re-syncs the host's `atlan.yaml`. `build-host-image` builds the host's
   Dockerfile with `ATLAN_API_APPS_ALLOW_OVERRIDES=1` per arch, and
   `merge-host-image` joins them, tagged `e2e-<pin>-<app sha7>-<host sha7>`.
   For any other app the first job only reads `atlan.yaml`, and the rest are
   skipped.
2. `lease-tenant` takes the app's own lease, then a second lease that every
   hosted app's runs share (`refs/e2e-tenant-lease/common-app-server/<cloud>/holder`
   in common-app-server's repo): one e2e host per tenant, so one hosted app's
   e2e per tenant at a time. The holder record names its run's repo, and a
   waiter checks that run with a read-only token for the hosted apps' repos
   (`GH_RUNS_TOKEN`).
3. `prepare-tenant` installs the build as the e2e-only host
   `common-api-server-e2e` (its own marketplace app, whose id is in common-app-server's
   `e2e-host.toml`), then installs the app with `--route-to-common-host`.
   That sets `routeToCommonAPIServerOnTargetedRelease: common-api-server-e2e`,
   which local-marketplace reads on a tenant-targeted release, and only when
   that host is installed, to alias the app to the e2e host.
4. Every leg checks the e2e host's version as well as the app's, on LM's
   records only (`--records-only`): the build-identity route answers for an
   app pod, never for a host. Known gap: LM's record does not prove the host
   pod serves this build, so a host still rolling out passes the check.
   FND-5587 adds a build-identity route to common-app-server.
5. `release-tenant` releases the shared lease, however the legs ended.

### What the e2e registration sends

`prepare-tenant` registers the version under test through the same body builder
the release path uses (`.github/scripts/marketplace_publish_body.py`; the
release's `build_and_publish/publish.py` maps its env onto the same
`PublishRequest`), so the e2e validates the registration shape that ships. Its
inputs come from the same producers as a release's: `parse_atlan_yaml.py` for
`deploy_config`, `self_deployed_runtime` (`enable_sdr`), `sdk_version`,
`entrypoints` and `release_model`, and `build_and_publish/prepare.py app-configs`
for the connector forms under `app/generated/`.

Three fields differ from a release, each on purpose:

| Field | Release | e2e | Why |
|---|---|---|---|
| `allowed_tenants` / `target_channel` | channel, or the dispatch's tenants | always `allowed_tenants: [<this tenant>]` | A per-PR version must never reach a real tenant. |
| `commit_sha` | sent | never sent | An application-sdk PR dispatches e2e runs that build a connector at its unchanged HEAD — the commit its release came from. Sending it would register e2e versions GM cannot tell apart from that release when it resolves a worker's `commit_sha`. The e2e image does not bake `app/atlan_build.json` either, so nothing on that path would read it. |
| `config` | `deploy:` block | `deploy:` block plus the tenant's store-assertion override | FND-3571; scoped to the e2e tenant's own key. |

`test_prepare_tenant_wiring.py::test_install_step_passes_every_release_field`
fails when a `PublishRequest` field is neither passed by the install step nor
listed there with its reason, so a new release field cannot silently go missing
from the e2e registration.

### When the FAILED verdict is about somebody else's pod

LM's deployment health check is **namespace-scoped**: it reports `Pods failed in
namespace <ns>: <pod>` for any unhealthy pod in the app's namespace, not just the
ones belonging to the deployment it is reconciling. So a pod orphaned by an earlier
install — stuck in `ImagePullBackOff` on a tag that no longer resolves, say — fails
*every* later install to that tenant, however healthy the new version is.

That is not hypothetical: it is how the first successful multi-arch install
presented. Our pods pulled the image in 12.4s and were scaled to zero by KEDA as
designed, while a pod from an earlier attempt sat on a different tag
(`x1048 over 3h59m`) and took the verdict down with it.

`e2e_tenant_app.py install` therefore reads the pod events before accepting the
verdict:

- If **our** image is among the ones failing to pull, the failure stands. Kubelet
  can name an image by digest (`…@sha256:…`, with or without the tag) while
  `--image` arrives as a tag, so "ours" is decided by repository identity, not
  string equality: a failing reference in our repository counts as ours unless it
  carries a resolvably *different* tag, and only a different repository or a
  different tag of ours is foreign.
- If every failing image is provably some *other* version, the verdict is not
  evidence about this install — so it falls through to the installed-version
  read-back, which decides. A `::warning::` names the foreign images either way,
  and a `::notice::` says they still need deleting, because they will fail this
  check on every future install until someone does.
- If the read-back **disagrees**, it still fails. The override moves the decision
  to direct evidence; it never skips it.

A timeout is never downgraded this way — an accepted-but-unreconciled deploy is
nobody else's fault, and it is the silent wrong-version failure this whole
mechanism exists to remove.

### When the FAILED verdict is about pod churn the platform caused

The verdict is also an **instant**, not just a namespace: any pod unhealthy at
the moment LM looks reds the install, including a pod the platform itself just
deleted on purpose. The first install onto a new tenant failed in 45s that way —
KEDA scaled the server deployment to zero while the platform-injected
`atlan-env-seeder` init container was still blocked on a Vault secret whose name
encodes the namespace and had not synced yet, so the pod was SIGKILLed mid-init
and left phase `Failed`. The workers recovered, the app was fine, and the two
warm namespaces on the other clouds passed the same run.

The pull-failure reading above cannot catch that — there was no pull failure
(`Normal Pulled`) — so a second, narrower tolerance sits behind it. It needs
**both** halves, and the failing container has to be named:

- **Whose container broke.** The container under test is the one running the
  image we published; every other container in the pod came from the platform's
  pod template, so it can be neither broken nor fixed by the app. Decided by the
  same repository-identity compare as above (an unreadable `Image:` counts as
  ours), so there is no list of platform container names to keep current.
- **Why, for our own container.** `CreateContainerConfigError` (the kubelet could
  not *generate* the container's config — a missing Secret or ConfigMap — so the
  image was never instantiated), a node eviction or
  shutdown, or exit 137 where the events *name this pod's* deletion
  (`KEDAScaleTargetDeactivated` **and** `Deleted pod: <name>`). `OOMKilled` exits
  137 too and stays fatal. Anything unrecognised stays fatal — including plain
  `CreateContainerError`, which the kubelet sets *after* config generation when
  the CRI `CreateContainer` call fails (a bad security context, a volume the
  chart asked for, an image that cannot be instantiated). Those are app faults
  and are what this tolerance exists to keep fatal, so the reason list is not to
  be widened without a fixture from a real `describe`.
- **Then it must not happen again.** `--settle-seconds` (90 by default) later the
  live events are re-read, and any unhealthy event still inside that window keeps
  the verdict. A platform container that never recovers keeps warning, so it
  still fails us. The re-read is of the **live events** and nothing else: LM's
  `deployment_status` is a terminal record, and its failure snapshot is
  *failure-triggered*, so it can only ever depict a failure — never a recovery.
  The snapshot's `pod_events` must never reach the age comparison either: its
  ages are relative to its own capture moment (8s behind the live read on the run
  above, unbounded in general), so the same lines would read as young forever.
  `--settle-seconds 0` disables the tolerance entirely.

None of this proves the app is healthy, and nothing downstream should read it
that way — a one-shot warning on a still-wedged pod ages out of the window and
takes the window quiet with it. What the two conditions establish is that LM's
verdict is not evidence **either way**, which hands the decision to the
installed-version read-back: unconditional, direct, and the only positive
evidence in the flow. Its failure message says when a verdict was downgraded, so
a version mismatch is never read in isolation.

Two platform-side fixes would remove the churn rather than tolerate it — KEDA
`initialCooldownPeriod` on the server ScaledObject, and LM not counting a pod it
deleted itself — but both live outside this repo.

`pod_describe` is printed **per pod, unhealthy first**, for the same reason: under
one shared budget it printed as "tail 200 of 542 lines" and the only pod that
failed the install was in the dropped head, leaving two healthy workers as the
entire visible evidence.

Each entry may also carry `"deployment_name"` when that tenant's system apps
(publish / quality / lineage) are not registered under `production`. It reaches
the harness as `E2E_TENANT_DEPLOYMENT_NAME`, which
`BaseE2ETest.resolved_tenant_deployment_name()` prefers over the class default.

**Per-leg resolution.** `.github/scripts/resolve_e2e_tenant.py` extracts only the
leg's own cloud and writes `SDR_TEST_TENANT`, `SDR_CLIENT_ID`,
`SDR_CLIENT_SECRET`, `ATLAN_API_KEY` and the derived `ATLAN_BASE_URL` to
`$GITHUB_ENV`. A leg therefore never holds the other tenants' credentials. It
runs in two passes (`--mask-only`, then the env write) for the same reason
`export_extra_env.py` does: registering the blob as a secret does not redact the
values inside it.

**Leg naming and isolation.** The cloud rides in the matrix leg `name`
(`<suite>-<cloud>`), which is already the job name, the concurrency-group key and
the `artifact-suffix` — and `artifact-suffix` is what `derive_deployment_name.py`
folds into `ATLAN_DEPLOYMENT_NAME`. So queues, artifacts, concurrency and job
names all pick up the cloud with no new machinery.

**Selecting clouds.** `e2e-clouds` on `tests-reusable.yaml`, surfaced as the `e2e_clouds` `workflow_dispatch` input
on each app's `tests.yaml`:

| Value | Meaning |
|---|---|
| `""` (default) | The SDK's current list — `DEFAULT_CLOUDS` in `discover_e2e_suites.py` — **intersected with the clouds `E2E_TENANT_MATRIX_JSON` actually carries**. Deliberately not "no clouds": an untouched GitHub input arrives as `""`, and that must not silently opt a repo out. |
| `aws` (or any subset) | Just those clouds, for re-running one cloud on one repo. Exact, and never narrowed: a named cloud the secret does not carry fails its leg. |
| `none` | No cloud dimension — one leg against the single fallback tenant. |

Every cloud is a **required** leg: the matrix is `fail-fast: false` and the Tests
Gate reads `needs.e2e.result`, the matrix aggregate, so any cloud failing reds the
gate.

### Taking a cloud out of the rotation

**Remove its entry from `E2E_TENANT_MATRIX_JSON`.** That is the whole hatch: one
secret edit, fleet-wide, effective on the next run, no connector PR and no SDK
PR. The `Discover e2e suites` job reads the secret's *keys* (never its values —
`e2e_tenant_matrix_clouds.py` emits a key list and nothing else), hands them to
discovery, and the defaulted fan-out narrows to the intersection with a
`::warning::` naming every cloud it dropped. A run that got two clouds when the
SDK ships three says so in its own log.

Defaulted narrows; **named does not**. `e2e-clouds: aws,azure` naming a cloud the
secret does not carry still reaches `resolve_e2e_tenant.py` and still exits
non-zero — somebody asserted that cloud should run, and skipping it silently
would be a coverage hole rather than a narrowing. The asymmetry is deliberate and
is pinned by `test_a_defaulted_absent_cloud_is_dropped_with_a_warning` /
`test_a_named_absent_cloud_still_reaches_the_resolver`; it is the kind of
distinction a later reader flattens on the grounds that both paths "just check
the cloud list" (FND-354).

Narrowing to *nothing* is an error, not an empty matrix: a secret carrying none
of `DEFAULT_CLOUDS` fails discovery rather than emitting zero legs, which would
green the gate having run no e2e at all.

When the secret is not available to a repo, `clouds` is forced to `none` and the
`Discover e2e suites` job emits a `::warning::` saying so — a run that asked for
three clouds and got one must not look identical to one that got three. The same
applies when the payload cannot be parsed: the key read degrades to "not known",
narrowing is skipped, and the per-leg resolver still reports the real defect.

### Reporting coverage to the test-readiness scorecard

The `::warning::` above is per-run, ephemeral and buried in one app repo's
Actions log, and nothing fails either way — so at any point of *central*
visibility a repo running degraded looks identical to a fully covered one. The
`scorecard` job closes that (FND-33, FND-34): it feeds the e2e tier's evidence
and records cross-CSP coverage into `results/test-readiness.json`, which
`update-fleet-dashboards.yaml` publishes and connector-pulse ingests as the
`test_readiness` metric.

**Two facts, kept apart.** `raw.crossCloud.configured` is what this repo is
*wired* for — the requested fan-out narrowed exactly as discovery would narrow
it, resolved from the tenant matrix's key list with no e2e run required.
`raw.crossCloud.observed` is what a run actually *exercised*, from the
`clouds` output of the same discovery call that built the matrix. Collapsing
them would make "not rolled out" indistinguishable from "rolled out and
broken", which is a state apps really are in.

**Absent is not zero.** Three states have to stay distinguishable, and the wire
format carries all three because `exclude_none=True` drops an unset field:

| Wire | Meaning |
|---|---|
| `crossCloud` absent, or `observed` absent | e2e did not run — nothing is known |
| `observed: []` | e2e ran with no cloud dimension: the degraded single-tenant fallback |
| `observed: ["aws","azure"]` | e2e ran on those clouds |

The same rule governs the tier itself: when e2e did not run the `e2e` tier stays
`applicable: false` and the `e2e-present` gate stays `na` — excluded from the
aggregate, no grade cap. Scoring absent evidence as zero would drag every app's
grade on every routine push.

**Neither field is scored.** No `Check` reads them and no `Gate` caps on them.
Promoting cross-CSP to a scored dimension before the fleet is onboarded would
move every app's aggregate down at once, so a rollout would read as a fleet-wide
regression. Record first; score once a low value is actionable.

**`observed` is sparse, and that is structural.** The `scorecard` job runs on
push/merge_group; e2e runs on `workflow_dispatch + run_e2e=true` or an
`e2e`-labelled PR. Only a dispatched run on the default branch carries both, so
`observed` appears on those runs and not the rest. It cannot be fixed by also
running the scorecard on the PR path: `update-fleet-dashboards.yaml` only ingests
default-branch runs, and on a PR the integration job is skipped, so such a
scorecard would publish a zeroed integration tier — a fabricated regression.
This is precisely why `configured`, which needs no e2e run, is the field that
carries rollout visibility.

**Per-leg junits are merged worst-case per test.** Each leg uploads a junit at
the same inner path, so the scorecard downloads them unmerged (`pattern:`
without `merge-multiple`) and folds them on `(classname, name)`, taking the
worst outcome across legs. Summing would make the denominator a function of how
many clouds a repo has onboarded — a failure on one of three clouds would score
better than the same failure on the only cloud, so onboarding a cloud would
*raise* the score by diluting an existing failure.

### Requiring a tenant ID on the install path

That degradation is honest for a repo that only *runs legs against* a tenant, and
insufficient for one that *installs onto* one. The single-tenant fallback supplies
`SDR_TEST_TENANT` plus credentials and an API key, and no `tenant_id` — there is no
matrix entry to carry one. So on the install path the missing secret is fatal, not
a warning.

Failing rather than skipping the install, deliberately. Skipping would leave
`prepare-tenant` green having done nothing, the tenant on whatever version it was
already running, and every leg reding on its own version check instead: one
confusing failure per leg in place of one clear failure. Heracles re-fetches the
manifest from the tenant-deployed pod at AE submit, so running the legs against an
install that did not happen tests the version already on the tenant while
reporting on the PR's — the exact bug `install-app-to-tenant` exists to remove.
A caller on the install path without a resolvable `tenant_id` is misconfigured
rather than on a supported path, and since FND-128 made the install path the
default, the supported way to decline it is `install-app-to-tenant: false` — not a
tenant the install cannot be scoped to.

**The same precondition, checked twice.** "A `tenant_id` can be resolved" is
knowable in two halves at two different times, so it is checked at both (FND-203):

| Where | Sees | Catches | Costs |
| --- | --- | --- | --- |
| `discover-e2e` → *Require the tenant matrix on the install path* | whether `E2E_TENANT_MATRIX_JSON` exists at all | the install path — the default since FND-128 — on a repo the secret was never shared with | seconds |
| `prepare-tenant` → *Require a tenant ID before publishing anything* | the resolved `E2E_TENANT_ID` for **this** cloud | matrix present, this cloud's entry missing `tenant_id` | after two per-arch image builds and the manifest merge |

The early check exists because the late one is expensive to reach: the install
path builds `linux/amd64` and `linux/arm64` on separate native runners and merges
the manifest before `prepare-tenant` runs, so a repo that could never install
burned ~4 minutes of GitHub-hosted runner time per attempt to discover that.

Neither check subsumes the other. The secret's *presence* says nothing about
whether the entry inside it carries a `tenant_id`, so the early check cannot cover
the late one's case; and the late check is the one that runs too late to be cheap.
Both are pinned by `test_prepare_tenant_wiring.py`
(`test_both_install_preconditions_are_checked`), because side by side each looks
redundant — which is how one of them gets deleted.

## Cross-repo dispatch

A single always-on job (`connector-tests`) on apps-sdk PRs fans out to the connector matrix:

| Check on apps-sdk PR | What it is | Gating |
|---|---|---|
| `Connector E2E dispatch (<repo>)` (matrix over all registered connectors) | SDK-side job that fires `tests.yaml` in each connector and exits — success means "dispatch succeeded", not "tests passed" | _none — auto on every code-changing PR_ |
| `Connector E2E run / <repo>` | Check run tracking the actual connector run. Created (pending) by the dispatch job under the **atlan-app-fleet App** token; the connector's own run **completes it via callback** (`tests-reusable.yaml` `report-to-sdk`, same App — a check run can only be updated by its creating App). No busy-wait poll. | rolled up by `Connector Tests Gate` |

> The two are deliberately split: the dispatch job can't stay pending for the whole (8+ min) connector run without polling, so a separate `run` check holds the "is it done?" state and is closed by a push callback. Both are owned by the fleet App so the cross-repo callback can complete them and they're attributed to the fleet App's check suite (not an arbitrary `github-actions` one). The `E2E Callback Watchdog` sweeps any `run` check left pending if a connector runner dies before its callback fires.

**The `run` check reports the connector's Tests Gate verdict, and nothing else.**
`report-to-sdk` runs the same [`verify-test-gate`](https://github.com/atlanhq/application-sdk/blob/main/.github/actions/verify-test-gate/action.yaml)
action as the connector's own `Tests Gate` job, over the same job results, and
completes the check run with its `conclusion` output. This is a contract, not an
implementation detail: a red connector run must be red on the SDK PR that
triggered it. It was not always so — the callback used to derive its own verdict
in `build_callback_summary.py` from a subset of the gate's inputs (no
`discover-e2e`, none of the install-path jobs, no "discovery found suites but the
matrix skipped" anomaly rule), so a connector run whose `Tests Gate` failed
because its arm64 e2e image build failed still completed the SDK-side check as
**success**. That second verdict is gone — `build_callback_summary.py` builds the
check-run body and emits no `conclusion` at all. Every half is pinned by
`test_build_callback_summary.py`: the script must expose no verdict, the two jobs
must feed one action with identical inputs, and each must `need` every job it
judges. If you add a job to the gate, add it to both.

The `tests.yaml` job in each connector runs unit + integration tests unconditionally. The full-DAG `e2e` job inside `tests.yaml` runs only when e2e was requested on the SDK PR (a `/e2e` comment, or the merge queue) — controlled via the `run_e2e` workflow input (`"true"` / `"false"`) passed by the dispatcher.

Mechanism: `codex-/return-dispatch@v4` in `e2e-apps/action.yaml` fires `workflow_dispatch` on the target repo, passing `application_sdk_ref` (the SDK PR's head SHA, used by the connector to re-pin the SDK before running tests), `run_e2e` (true when e2e was requested on the SDK PR with `/e2e`, or on a merge-queue entry), and `distinct_id` (the dispatching SHA — see below).

Since v4 the action reads the dispatched run's id straight out of the `workflow_dispatch` API response, so the run is identified in seconds. v3 had to trawl the dispatched run's step *names* for a `distinct-id <sha>` marker, which is why the dispatcher used to pass `workflow_timeout_seconds` / `workflow_job_steps_retry_seconds` — both are gone. Receivers still carry the `distinct-id <sha>` echo step, but it is now a human breadcrumb only: nothing reads the step name.

> **`distinct_id` is still required from the caller.** v3 injected it into the dispatch payload automatically; v4 dropped the input and injects nothing, so every `e2e-apps` caller must include a `"distinct_id"` key in `workflow-inputs`. It is not just a breadcrumb: `atlan-local-marketplace-app`'s `sdr-k8s-e2e.yaml` keys its concurrency group on `sdr-k8s-e2e-${{ inputs.distinct_id || inputs.application_sdk_ref || github.ref }}` with `cancel-in-progress: true`. Cross-repo dispatches all land on `refs/heads/main`, so an omitted `distinct_id` coarsens that group and overlapping dispatches cancel each other — the dispatched run returns `cancelled` and poll mode reds the SDK job. This is what broke `SDR K8s E2E (LM)` when the v4 bump first landed (#2923, reverted in #2939) and is the reason both call sites in `pull_request.yaml` now pass it explicitly.
>
> **This paragraph is the single source of truth for the receiver's grouping expression.** It is the one place the expression is written down: `e2e-apps/action.yaml` and the `pull_request.yaml` call site state the invariant and point here instead of restating it. The receiver lives in another repo and moves independently, so every in-repo copy of the expression goes stale silently — which is exactly what happened when the middle `inputs.application_sdk_ref` term landed there after #2939. When updating this, check the receiver rather than trusting a copy.
>
> The middle term is the receiver's own second line of defence, added after #2939: because both SDK call sites always pass `application_sdk_ref`, a dispatcher that drops `distinct_id` today degrades to per-SDK-SHA grouping rather than one global group. That narrows the blast radius; it does not remove the caller's obligation, and it only helps receivers that have adopted the fallback. On the SDK side the obligation is enforced, not just documented — `e2e-apps`'s `Require a distinct_id in workflow-inputs` step ([`validate_dispatch_inputs.py`](https://github.com/atlanhq/application-sdk/blob/main/.github/scripts/validate_dispatch_inputs.py)) fails the job before dispatching if the key is missing or empty.

### The SDK-side pollers and their tokens

Two SDK-side scripts poll GitHub for a long time: `poll_check_runs_gate.py` (the `Connector Tests Gate`, on the job token, default budget 7,800 s = 130 min) and `poll_dispatched_run.py` (poll mode in `e2e-apps`, on the fleet App installation token, default budget 7,200 s = 120 min). Every request they make with curl goes through `_gh_refs.gh_request`, which feeds the token to curl on stdin (`-K -`), never argv — an argv token is readable from the process table by anything else on the runner for the life of each request. The same transport retries a transient curl failure or 5xx, so one network blip no longer ends the gate's conditional poll. One path does not use it: once a SHA carries more than one page (100) of check runs, the gate switches to `gh api --paginate` (`list_all_check_runs`). `gh` reads the token from `GH_TOKEN` in its environment, so it stays off argv there too, but that fallback has no shared retry: a failed listing still fails the gate. `gh_request` takes extra request headers (the gate's `If-None-Match`, so an unchanged poll is a free 304) but refuses an `Authorization` header there, because those go on argv. `test_gh_refs.py` fails if any script in `.github/scripts/` builds an `Authorization: Bearer …` string for a curl `-H` argument (FND-4899).

### Sticky-comment behaviour

The SDR composite renders one PR-comment body, writes it to `results/pr-comment-body.md`, and uploads it as part of the test artifact. Both posting sides (connector PR + cross-repo SDK PR) read this same file and post it as a sticky-update comment, swapping the marker line so updates don't collide.

## Building the image once

The test image reference is deterministic — `ghcr.io/<github.repository>:sdr-test-<short-sha>`
— so every cloud leg of a run used to rebuild the identical tag. The build
sequence (SDK-ref repin → manifest regeneration → buildx → push → interpreter
assert) therefore lives in its own [`build-app-image`](https://github.com/atlanhq/application-sdk/blob/main/.github/actions/build-app-image/action.yaml)
composite, and `sdr-e2e` takes a `prebuilt-image` input that skips its own build
and uses the supplied reference everywhere the built one would have gone (the
configurator's `app_image`, and the action's `image` output).

This exists for FND-31, not just to save build minutes: the full-DAG pipeline has
to install the app under test **onto the target tenant before any leg starts**, so
the image must exist before the matrix fans out. Saving N−1 duplicate builds is the
side benefit.

> **Why it matters that the tenant runs the app under test.** At AE submit,
> Heracles re-fetches the manifest from the **tenant-deployed pod** and *that* DAG
> is what executes (`processAutomationEngineWorkflow`); the harness's local
> `manifest_path` seed DAG establishes the workflow record, not the graph. So the
> DAG contract a full-DAG e2e exercises is whatever version is installed on that
> tenant. With `install-app-to-tenant: false`, that is whatever was last
> hand-deployed there.

### Where the version check gets its answer from (FND-1684)

`Verify the tenant runs the version under test` used to read exactly one thing:
LM's marketplace install record, via `/apps/{id}/info`. That is the same record
`install` writes — and the same record it *skips* on:

```python
if current and current == args.version:
    return InstallOutcome(..., skipped=True)      # install
...
installed = _installed_version(read_client, app_id)  # verify: the same record
```

So the check was reading its own input. The expected version is stable per
connector SHA (`sdr-test-<commit8>[-<digest8>]`, `derive_e2e_image_tag.py`), so
once that record existed, every later run on that SHA skipped the install *and*
passed the verify — permanently, whatever the cluster was running. One connector
SHA can also resolve to more than one image, since the tag carries an optional
digest suffix, so the record can go on naming a build the tenant no longer runs.

**Three layers, strongest first.** `verify` now reads them in order and the step
log names which one decided:

| Layer | Read | What it establishes |
|---|---|---|
| `pod` | `GET /api/service/configmaps/atlan-build-identity` | The build the **running pod** reports. Decides on its own, both ways. |
| `deployment` | `GET .../marketplace/apps/deployments/{id}` → `deployment_status` | LM reconciled *something*. Consulted only when the pod cannot answer, and never on its own: LM reporting SUCCEEDED while nothing moves is a known shape (DISTR-921). |
| `install-record` | `GET .../marketplace/apps/{id}/info` | The weakest, and the one that was being printed as `verified:`. Still checked, but a pass here now says so. |

The install reports the same field: `verified_layer` in `$GITHUB_OUTPUT` and in
prepare-tenant's step summary, so a skipped install that rested on the record
alone is visible without reading the log.

**The pod is asked repeatedly, not once (FND-2057).** One read samples an
instant, and the instant this step runs at sits inside the window the two lower
layers are wrong about: LM's install record flips when the install lands, while
the rollout that replaces the pod is still in flight. A read taken there reports
silence, `verify` falls through to the records, and the leg proceeds having
established nothing about the pod — then fails moments later in the
[workflow-setup route check](#workflow-setup-routes-fnd-1667), whose reads go to
that same pod. So `--pod-wait-seconds` (default 300) keeps asking, and the
distinction that makes it safe is **silence versus rejection**:

| The route | Meaning | Response |
|---|---|---|
| times out, refuses, or 5xxs | nothing answered — no pod to route to yet | re-ask until the budget is spent |
| returns 404 | the route answered: this image's SDK predates it | decide immediately, fall through to the records |

Without that split the wait would land on most of the fleet, since every image
built from an SDK older than the route 404s here. The waited-out case gets its
own warning naming the elapsed time, because "an SDK predating the route" and "a
pod that never came up" need opposite next steps and used to print the same
sentence.

The wait is spent in `verify`, inside the e2e leg (120-minute job budget), not in
`install`: `test_job_timeout_stays_above_the_scripts_own_waits` sums that
script's waits against prepare-tenant's `timeout-minutes`, and at 240 + 600 + 600
+ 90 they already land exactly on its 50-minute ceiling.

**Where the pod's answer comes from.** Nothing an app already exposes could
answer this. `App._app_version` / `AppContext.app_version` is a semver declared
in the app's own source, identical across every build of it; the served manifest
is `{dag, execution_mode}`; `/api/service/configmaps/{name}` serves committed
files verbatim — and the identity CI compares against is the **image tag**,
minted after every committed artifact exists. So it enters at image build time:

1. `.github/actions/build-app-image` passes `--build-arg ATLAN_BUILD_ID=<tag>`,
   the un-suffixed tag (`tag-suffix` is per-architecture and the tenant pulls the
   merged manifest, so a suffixed value would make each arch report a different
   identity).
2. `.github/scripts/stamp_build_identity.py` appends `ARG` + `ENV` to the
   connector's Dockerfile **in the runner's checkout only** — a build-arg is not
   an ENV, and an ARG is not inherited across `FROM`, so the two lines have to be
   in the connector's own file. Nothing is written back to any repo, and a
   connector that adopts the lines itself is left alone.
3. `application_sdk.common.build_identity` reads the ENV at app registration, so
   every app inherits it with no per-app change (`App._app_build_id`,
   `AppContext.build_id`).
4. The handler answers the reserved id `atlan-build-identity` on the
   already-proxied configmap route, *ahead* of the generated-file scan, so a
   committed file cannot answer in the pod's place.

The stamp above covers the **e2e** image, which is the only one this action
builds. A released image comes from `build-and-publish-app.yaml`, which never
calls this action; it carries the same identity in the `build_id` key of the
`app/atlan_build.json` it bakes into the build context, and
`application_sdk.common.build_identity` falls back to it when the ENV is absent.
Same reader, same value shape — see
[`release-flow.md`](release-flow.md#build_id-and-its-relationship-to-atlan_build_id).
The ENV keeps precedence, so nothing on this path changes: an e2e build derives
that exact string and compares against it.

**During the transition.** The stamp arrives fleet-wide with the action
(`@main`), but the route is served by the **connector's own pinned SDK**. Until
an app bumps, its pod 404s and `verify` falls back to the record layers with a
warning naming what was and was not checked. That is deliberate: hard-failing on
a 404 would red every connector still on an older pin, for a skew with nothing
wrong in any app. The warning distinguishes the two causes as far as it honestly
can — it says whether the SDK on the runner carries the route, while noting that
`harness-sdk-ref` can pin the harness ahead of the runtime, so that is a lean,
not proof.

### Asserting the executed DAG, not just the installed version (FND-129)

The install path verifies the **version** on the tenant (`expected-app-version`,
self-skipping when empty). That is a proxy. What actually executes is the DAG
Heracles fetches from the tenant-deployed pod at submit — `CreateVersion(slug,
dag)` + `PublishVersion` on the same slug the harness seeded, superseding the
seed version. So the version check says *the right image is installed*; the
harness also asserts *the graph that ran is the graph we built*.

Right after submit and before the poll loop, `BaseE2ETest` reads back the
published version:

```
GET /automation/api/v1/workflows/{slug}/versions?is_published=true&page=0&page_size=1
```

and compares its DAG's **node identity** — node set, plus each node's `app_name`
and `inputs.workflow_type` — against the identities of the manifest-derived seed
DAG. A divergence raises `DeployedManifestMismatchError` with the node-level
diff. Post-submit is the one thing lost versus a preflight: the originally
planned `?submit=false` does not exist (`processCreateWorkflow` routes native
execution to `processAutomationEngineWorkflow` without forwarding query params,
and that function ends in an unconditional submit), and there is no
`GET /package-workflows/{name}`. It still fails within seconds of submit and
long before any assertion, with a precise diff instead of a confusing
downstream failure.

**Identity, not the DAG blob.** Template variables are substituted at submit
(`substituteTemplateVars`), so a byte comparison would fail on every run. Node
name, owning app and workflow type survive substitution; the `{app_name}`
placeholder is resolved on both sides before comparing.

**It only ever reds a leg on a positive finding.** Three outcomes are
*unanswerable*, and each logs and continues rather than failing:

| Outcome | Why nothing is asserted |
|---|---|
| The read did not get through (transport error, non-2xx, unparseable envelope) | No answer is not a mismatch |
| AE still serves the harness's own seed version after `deployed_manifest_timeout_seconds` (60s) | Comparing the seed DAG to itself would pass whatever the tenant runs |
| The suite has no `manifest_path` (a hand-crafted legacy seed DAG) | The seed is an approximation of the app's graph, not a copy of it |

So an unonboarded caller is untouched without opting out — the same self-skip
posture as the CI version check. `assert_deployed_manifest = False` on the test
class turns it off outright, but the default position is that a divergence is
the bug this check exists to find.

### Adoption: on by default (FND-128)

`install-app-to-tenant` defaults to **true**. No app repo has to opt in, and none
should need a PR to get the behaviour.

It shipped opt-in under FND-31 for one reason: the install cannot resolve a tenant
without `E2E_TENANT_MATRIX_JSON`, and that secret was shared with a handful of
repos. Once it went org-wide, the opt-in stopped protecting anything and started
costing something — an un-adopted repo still fanned out across every cloud in the
matrix (the fan-out is gated on the secret, not on this input) and each leg tested
whatever version that cloud's tenant already served. Three legs of wrong-version
green in place of one.

**Opting out.** Set `install-app-to-tenant: false` in the app's `tests.yaml` when
the app genuinely cannot be installed onto the e2e tenants — not published to GM,
or a tenant carrying an orphan that fails every install (FND-131). Every job on
the install path is gated on the input, so opting out restores the previous
behaviour exactly: per-leg builds, no lease, no install, legs against whatever the
tenant runs. It reinstates the wrong-version risk along with it, so fixing the
tenant is the better move where there is a choice.

**What a first run tells you.** The install path is a hygiene report for that app's
footprint on each tenant. `prepare-tenant` names offending images in its log, so a
dirty tenant produces a precise cleanup list rather than a blanket "install
failed". Expect the FND-131 shapes: an unpullable orphan, an `Evicted` straggler,
a TWD version skew.

### Multi-arch on the install path

Two machines pull that image, and they are not the same architecture:

| Puller | What it runs | Architecture |
|---|---|---|
| The GitHub runner | The per-leg worker, under docker compose | amd64 |
| The tenant's cluster node | The app pod Heracles fetches the DAG from at submit | may be arm64 |

A single-arch image satisfies whichever of the two matches the build and fails the
other. Nothing in between catches it: GM accepts the version, LM accepts the
install, `deployment_status` even goes green for a while, and the tenant's kubelet
fails the pull ~2 minutes later with `no matching manifest for linux/arm64`.
FND-31's first live install ended exactly there.

It must be *both*, not retargeted to the tenant's architecture: dropping amd64
would break the local worker instead.

**One architecture per job, each on a runner native to it.** `build-e2e-image` is a
matrix — `ubuntu-latest` builds `linux/amd64`, `ubuntu-24.04-arm` builds
`linux/arm64` — and `merge-e2e-image` combines the two with `docker buildx
imagetools create`, a registry-side operation on digests that takes seconds.

The obvious alternative, one job with `--platform linux/amd64,linux/arm64`,
emulates the non-native half under QEMU. That is 5-10x native — a figure this org
has already measured and [documented](https://github.com/atlanhq/mothership), and
`mothership`'s own `build.yml` and `lh-compute-duckdb` both use `ubuntu-24.04-arm`
for exactly this reason. Two native jobs in parallel cost about one build; one job
emulating costs several. On a path that runs on every install-path e2e, that is the
whole design. arm64 runners are also ~20% cheaper per minute, so it is not a
speed-for-money trade.

Four things this shape makes load-bearing:

- **The base image's architectures.** Every leg does `FROM` the runtime base, so
  the base must serve every architecture the matrix builds. On an e2e-labelled
  SDK PR that base is not the released `app-runtime-base:3` but a PR-scoped one
  built by `build-sdk-base-image` in `pull_request.yaml` — a different workflow,
  which stayed `linux/amd64` after this matrix went two-arch. The arm64 leg then
  died on `no match for platform in manifest` before a line of the connector
  Dockerfile ran, and the error names the base image rather than the workflow
  that published it. This is the one item in this list that fails *loudly* —
  it just fails somewhere that reads like it has nothing to do with the SDK PR.
  `test_build_app_image_action.py` derives the required set from the matrix
  itself, so a third architecture cannot leave the base behind.

  **That base uses the same native-split shape**, for the same reasons: a
  per-arch `build-sdk-base-image` matrix on native runners, combined by
  `merge-sdk-base-image` with `imagetools create`. Adopting it required fixing
  `secure-build-push-apps` first — its scan step hardcoded
  `platforms: linux/amd64` beneath a comment claiming it used the runner's
  native platform. On an x64 runner the two agreed, so the lie was invisible;
  on `ubuntu-24.04-arm` it builds an emulated amd64 image for Trivy and then
  pushes a different one, so the scan stops describing the artefact it gates.
  It now follows `runner.arch`.

  **Both base-image jobs are named in every downstream gate**, and that is the
  same trap the e2e matrix documents: a failed arch leg leaves the merge
  *skipped* rather than failed, and skipped is the benign value. Gating on the
  merge alone would dispatch the connectors with `base_image_ref` pointing at a
  manifest tag that was never created — every connector build then failing on a
  missing image, one repo from the cause. `connector-tests` gates on both, and
  `verify_connector_gate_upstream.py` additionally rejects the
  build-succeeded-but-merge-skipped pair outright.

The other three fail *silently*:

- **The runner/platform pairing.** `platform: linux/arm64` on an x64 runner still
  succeeds — just emulated. Nothing goes red; the build is simply several times
  slower forever. `test_build_app_image_action.py` pins each leg's platform to a
  runner native to it.
- **The cache scope.** `tag-suffix` suffixes the buildx cache scope as well as the
  tag, because two concurrent builds sharing one `type=gha` scope overwrite each
  other's cache manifest — after which every run finds the other architecture's and
  misses. One input drives both so the wrong combination can't be expressed. It
  defaults to empty, so the 17 repos calling `sdr-e2e` directly resolve to the
  byte-identical scope they always had.
- **`pkl`'s architecture.** `regenerate-contract` runs inside this build and used to
  fetch the x86 `pkl` asset unconditionally; on an ARM runner that is `cannot
  execute binary file`, several steps before anything mentions architecture. It now
  selects from `runner.arch`.

**Reading back a just-pushed tag is a race, so the build legs don't.** buildx's
container driver exports only to the registry, so `docker run` used to fetch back
the image the same step had just uploaded — 22.7s on a measured amd64 leg, and a
read the registry doesn't always serve yet (a live arm64 leg got `manifest
unknown` 0.7s after its own push reported success). The build now also `--load`s
into the local daemon, so the interpreter assert is a local container start: 0.17s,
and no registry read to race. Measured end to end, the amd64 leg went 89s → 76s.

`--load` is skipped for a multi-platform build, because the docker exporter can't
express a manifest list; such a caller falls back to pulling, which still works.

The one read that can't be avoided is `merge-e2e-image`'s: `imagetools create` is
purely registry-side, so the manifest list exists *only* there and inspecting it a
step later is inherently a fresh read. That one is wrapped in
[`with-retry.sh`](https://github.com/atlanhq/application-sdk/blob/main/.github/scripts/with-retry.sh) — around the *inspect*, and
captured into a variable before parsing, because piping a retried command
concatenates every attempt's output into the reader's stdin and would fail the
parse on healthy data.

`merge-e2e-image` then asserts the combined manifest serves both architectures
(`assert_image_platforms.py`). That is the reference `prepare-tenant` publishes and
the tenant pulls, so it is the one worth asserting: a leg that quietly built the
wrong architecture produces an index with two of the same, and nothing downstream
notices — GM accepts the version, LM accepts the install. Failing here, where the
fix is obvious, replaces the diagnostic distance that cost FND-31 four runs.

Two seams worth knowing about when editing either action:

- **Skipped-step outputs are empty.** With `prebuilt-image` set, the build step is
  skipped and `steps.build.outputs.image` is `""`. One resolver step
  (`${PREBUILT:-$BUILT}`) is the single writer of the effective reference, and it
  hard-fails when both are empty rather than letting an empty `app_image` reach the
  configurator and surface as an opaque compose pull error. `test_build_app_image_action.py`
  regression-guards this.
- **Nested actions resolve at `@main`.** `sdr-e2e` invokes `build-app-image` as
  `@main`, so on the local-action dispatch path
  (`./.application-sdk/.github/actions/sdr-e2e`) the build steps come from main
  rather than from the application-sdk PR under test. `regenerate-contract` and
  `setup-deps` — both already inside this sequence — have the same property. A PR
  editing the build steps is covered by the remote `@main` path and the merge
  queue, not by a local-action dispatch.

## When a tenant-side node stalls (FND-708)

A full-DAG run dispatches most of its nodes to **tenant-side system apps** — `publish`, `lineage-publish` and `qi` run on the tenant's own queues (`atlan-publish-<deployment>`, …), not on the connector under test. So a node can sit for the whole poll for two quite different reasons: nothing is polling that queue (those apps are KEDA scale-to-zero on the Temporal queue, so a mid-redeploy app picks nothing up), **or** a worker took the activity promptly and then stopped making progress. Either way the connector is not at fault; the tell is the other clouds' legs passing on the same commit and the same manifest.

AE's node status cannot tell you which. It holds a node at `Pending` while that node's child workflow is running: on the run this section was written from, `lineage-publish` read `Pending` from t=489s to the ceiling while its child workflow had started 331ms into that window and spent 4,810 of its 4,882 seconds retrying one activity through repeated heartbeat timeouts (~72s was real work). It then completed successfully. So the harness reports the status, names the queue, and points at the child workflow instead of asserting a cause.

**Reading the failure.** A poll that ends on `ae_poll_timeout_seconds` is not a verdict on the nodes — it means the harness stopped watching. `poll_native_status` stamps that on the result it returns (`timed_out_after_seconds`, `seconds_since_last_progress`), and the assertion says so, per node:

```
DAG did not complete within 1800s (AE status=Running); no DAG node changed state for the last 1311s
DAG nodes:
  - publish: succeeded in 152s
  - lineage-publish: AE reports Pending at the 1800s poll ceiling — task queue
    'atlan-publish-production', app_name=publish, per the seed DAG; no DAG state change
    for the last 1311s. AE holds a node at Pending whether nothing picked it up OR its
    child workflow is running, so read the child workflow
    '<ae_run_id>-lineage-publish' on the tenant's Temporal: no such execution means
    nothing polled that queue (check the owning app's workers); an execution means it is
    running or retrying (check its history for heartbeat timeouts).
```

The child workflow ID is `{ae_run_id}-{node_id}`, and both halves are already in the failure, so that next click needs nothing the message does not carry.

Three states used to render identically as `status=<X> error=None`, which read as a node failure and named no queue: AE-reports-not-started (`Pending` / `Scheduled`), dispatched and still `Running` where the poll stopped, and ran-and-failed. Only the third is a node failure. The queue name comes from the harness's seed DAG, which is the only place it is knowable locally — `native-status` reports statuses, not routing — so the line says "per the seed DAG" rather than claiming to know what the tenant dispatched.

**The watchdog must stay reachable.** `dag_progress_stall_seconds` fires when `elapsed - last_progress_elapsed` reaches the window, and the poll returns as soon as `elapsed` reaches `ae_poll_timeout_seconds`. A window that is not *strictly* below the ceiling can therefore only ever close on a run that stalls at t=0 — for every real stall the poll exits first. It used to default to an absolute 1800s, which silently disabled it on every suite with a ceiling of 1800s or lower; those suites burned the full 30 minutes on a wedge and then reported the ceiling. It now defaults to `None` = derived from the ceiling (a third of it, floored at 300s and capped at 1800s), so raising the ceiling widens the watchdog instead of putting it out of reach, and `setup_method` rejects a pinned value that is not below the ceiling. Set `0` to opt out deliberately.

**Waiting for a worker is not a stall (FND-6513).** AE reports a node as `Running` from the moment it dispatches it, so node status alone cannot tell a node whose work is queued on a pool that is still starting from that of a node a worker took and then stopped on. Judged on status, a shared pool starting from zero reads as a wedge: in one measured run every node succeeded, but `publish` sat `Running` for about seven minutes because its worker took about a minute to start and the on-demand `publish-metastore` pool another 3.5 minutes, so the leg failed with `DAGProgressStalledError` on a healthy run. Wherever the harness has a route to Temporal (see below), `poll_native_status` reads each open node's child workflow tree on every poll (`{run_id}-{node_id}`, recursing into pending children) and decides from that:

* a recorded Temporal event anywhere in the tree (a task completing, a child starting) counts as progress. Heartbeats and retry attempts do not, because an activity can heartbeat or retry while it is stuck;
* while every open node's pending work is a first attempt that no worker has ever claimed, the watchdog is held, and that waiting time is added back to `ae_poll_timeout_seconds` (at most doubling it). A retry waiting out its backoff is not waiting for a worker: a worker already took and failed it;
* an unbroken wait longer than `ae_capacity_wait_seconds` (default 900s) ends the poll with `NoWorkerOnTaskQueueError` naming the queue nothing claimed, so a pool that never starts is reported as missing capacity, not as a failure in the app's code;
* a claimed task that stops producing events is still a stall, and the watchdog fires exactly as before.

A liveness read that fails three times in a row stops being tried for that run, and the poll then judges progress from node status alone, as it did before. Set `ae_capacity_wait_seconds = 0` to turn the read off.

**A still-`Running` node does not say a worker ever claimed it (FND-1880).** The line for that node used to end by asserting one of the two causes as fact — "A worker took it and stopped making progress (or died holding it)" — on the strength of AE reporting `Running`. AE reports `Running` for a task that was dispatched and never claimed by any poller just as it does for one a worker picked up and stalled on: Temporal accepts a start on a queue nothing is polling, and that execution then sits `Running` indefinitely. The two need opposite investigations — "the worker/queue wiring is wrong" against "the activity is hanging" — and on the run this was written from the real cause was the first (the worker polled `atlan-<app>-<deployment>` while the harness dispatched to `atlan-<app_with_underscores>-<deployment>`), with the assertion read as evidence against it.

So the line now reports the cause only where it was measured:

* with no route to a Temporal frontend, it hedges and names the check that settled the real incident: the dispatched queue against the queue the owning app's worker prints in its own startup line, with the child workflow's history as the second step;
* with a route (a configured `temporal_address` / `E2E_TEMPORAL_ADDRESS`, or the tenant's public frontend, see below), the harness reads `DescribeTaskQueue` for each still-`Running` node's own queue at the stop point. Only the *negative* is decidable that way, and it is the strong one: `NO poller has claimed it: Temporal reports 0 pollers on '<queue>'… The activity's own code is not implicated.` A non-empty read rules the mismatch out and stops there — `Something IS holding '<queue>'… That rules out a queue-name mismatch, but a poller on the queue is not proof THIS task was claimed` — because `DescribeTaskQueue` answers who is holding the queue *name* now, and a queue name addresses two queues (workflow tasks and activity tasks). It names which halves are held for that reason: a worker whose workflow poll loop has died while its activity loop lives holds one half, and a union count reports that as "1 poller" exactly as a healthy worker does. Asserting the stall from a non-empty union would put this section's own bug back on the measured path.

The reads are scoped to the distinct queues of the nodes AE still reports `Running`, so a healthy run pays nothing, and a read that fails is never recorded — an unreachable frontend leaves the hedge standing rather than manufacturing the zero-poller finding.

Because a reachable watchdog closes *before* the ceiling, it — not the ceiling — is now the exit a stall actually takes on any suite whose ceiling is 1800s or lower. It raises `DAGProgressStalledError` rather than returning, so the same per-node breakdown is rendered onto that exception: the error carries the last observation (`DAGRunResult.progress_stalled_after_seconds`, alongside the ceiling's `timed_out_after_seconds`) and `run_full_dag` re-raises it through the one renderer above. The only difference in the output is the clause naming which exit closed — `AE reports Pending when the 600s progress watchdog closed` instead of `at the 1800s poll ceiling`. A node wedged `Running` reads the same way rather than falling back to `status=Running error=None`.

**Why the harness cannot shorten the timeouts that actually bind.** The node-level budget is generous by design: `publish` and `lineage-publish` default to a 3-day `startToCloseTimeoutSeconds` (right for a large tenant doing real work, see [contract-toolkit reference](https://github.com/atlanhq/application-sdk/blob/main/contract-toolkit/docs/reference.md)). But the timeout that produced the stall above was one layer down — a `heartbeat_timeout_seconds` of 3600 on the `publish` activity, which turns each lost heartbeat into an hour of dead time before the retry, well past any e2e budget. Neither is reachable from the harness: at AE submit Heracles re-fetches the manifest from the **tenant-deployed pod** and that DAG is what executes (see [Building the image once](#building-the-image-once)); the seed DAG establishes the workflow record, not the graph. The only effective place is the app's own committed contract — which is the manifest that also ships to production, so shortening it for CI would mean e2e no longer exercises the contract we ship. Precise reporting plus a reachable watchdog is what the harness can do; a heartbeat watchdog in the owning system app ([ADR-0018](../adr/0018-progress-aware-heartbeat.md)) is where that class of stall actually gets fixed.

## What a red leg means when Atlas could not be read (FND-225)

`BaseE2ETest` and `SQLAppE2ETest` are unchanged names with unchanged class attributes and unchanged hooks — a connector suite, and the codegen'd `app/generated/_e2e_base.py` it subclasses, need no edit. What changed underneath is that the harness plumbing now lives in `application_sdk.testing.harness`, and one consequence is visible from a connector repo.

**An Atlas search that could not be read is no longer graded as a low count.** It used to arrive at the assertion ladder as zeros, so an expired token or a 503 from the asset server was reported as:

```
Atlas inventory under default/mysql/… did not meet expectations:
  - Table: got 0, expected >= 2
```

— a confident claim about the connector, made by a run that never read it. The harness readers report "could not read" as its own answer, and the ladder now raises `AtlasReadIndeterminateError` (`DEPENDENCY_UNAVAILABLE_ATLAS_READ_INDETERMINATE`) instead. It is deliberately **not** an `AssertionError`, so pytest reports the leg as an **error** rather than a failure:

```
Atlas could not be read under default/mysql/…, so 2 expectation(s) went ungraded.
This is not a verdict on the connector — the run never saw what it landed:
  - Table: could not be read, so the floor expectation was not graded: …
```

Read that as "re-run it", not as "the connector regressed". The same distinction closes the mirror bug on the location check (`expected_asset_qn_depth`), which used to fail **open**: a failed sample read returned `[]`, an empty sample is skipped, and so an auth fault was graded as a pass.

**`self.client` is deprecated.** Nothing in the base class routes through `AEWorkflowClient` any more; it is built on first access, warns, and goes away in v4.0. A suite that calls it directly — waiting on a connection it seeded itself, say — should call the harness functions instead:

```python
from application_sdk.testing.harness import atlas, run_sync

async def _wait() -> bool:
    async with atlas.atlas_client(base_url, api_key) as client:
        outcome = await atlas.poll_for_connection(
            client, qn, budget=self._atlas_connection_budget()
        )
        return isinstance(outcome, Settled) and outcome.value
```

**One behaviour changed on the seeded-connection path.** `seed_connection()` creates the Connection at the qualified name *this run minted*, rather than letting `Connection.creator` derive `default/<type>/<epoch>` and adopting whatever came back. That derivation had one second of resolution, so two legs of one e2e matrix starting in the same second shared a connection — and the first to finish purged the other's assets while both reported a clean teardown.

**Optionally, Temporal can be asked who is polling the extract queue.** `NoWorkerOnTaskQueueError` fires on an inference: nothing started inside `ae_stall_grace_seconds`, so probably nothing is polling. The harness reads the queue's pollers and attaches what it saw to the same error. It reaches Temporal through a configured address (`temporal_address` on the suite, or `E2E_TEMPORAL_ADDRESS`, plus `E2E_TEMPORAL_NAMESPACE`) for a cluster it can reach without authentication; otherwise through the tenant's public frontend, `<tenant>-temporal.atlan.com:443`, over TLS with the tenant OAuth client (`SDR_CLIENT_ID` / `SDR_CLIENT_SECRET`). That is the route the CI worker itself uses to poll its queue, so a connector CI leg normally has it; whether the tenant OAuth client may also describe the platform's workflows is decided by the tenant's Temporal, and a refused read falls back as below. With neither, there is no route. A read that fails changes nothing: the inference still stands.

## Asserting what an asset *contains*, not just that it landed (FND-2094)

Three of the harness's four asset knobs are about **shape**:

| knob | asserts |
| -- | -- |
| `expected_min_asset_counts` | per-type floors |
| `expected_exact_counts` | per-type exact counts |
| `expected_asset_qn_depth` | qualifiedName nesting depth below the connection |

The depth is the number of `/`-separated segments below the connection. A `/`
inside a name (a table named `a/b`, or one under a schema named `a/b`) makes
that read too deep, so the depth samples also carry each asset's ancestor
qualified names, and when the count reads too deep those boundaries decide
instead. They are named by `asset_qn_ancestor_attributes`, the SQL hierarchy by
default (`databaseQualifiedName`, `schemaQualifiedName`, then
`tableQualifiedName` or `viewQualifiedName`). A BI or object-store connector
whose qualified names embed `/` can set its own parent attributes there.

None of them reads a computed asset attribute, so a connector can publish a
structurally perfect asset tree in which every computed attribute is `0` and
the suite stays green. Two knobs close that — one about a whole type, one about a named asset.

### `expected_asset_attributes` — the claim every asset of a type shares

```python
from application_sdk.testing.harness.expectations import AtLeast, Present

class TestTrinoFullDAG(SQLAppE2ETest):
    # Pair every attribute type with a floor — see "what it will not catch".
    expected_min_asset_counts = {"Database": 1, "Schema": 1, "Table": 5}
    expected_asset_attributes = {
        "Schema":   {"tableCount": AtLeast(1), "viewsCount": Present()},
        "Database": {"schemaCount": AtLeast(1)},
    }
```

Every *sampled* asset of the type must satisfy every matcher, so a value
declared here has to be one the whole type carries.

A bare scalar means `Exactly(scalar)`. The full vocabulary, all from
`application_sdk.testing.harness.expectations`:

| matcher | matches |
| -- | -- |
| `Exactly(v)` (or a bare `v`) | present and equal to `v` |
| `Present()` | present and not null — any value |
| `Absent()` | not set at all |
| `AtLeast(n)` / `AtMost(n)` | present, numeric, and within the bound |

### `expected_asset_attributes_at` — the value one named asset carries

The per-type knob runs out the moment a value differs *within* a type, which is
the ordinary case for anything computed per asset. Crawl five schemas, one with
no views and one with ten, and there is no per-type claim about `viewsCount`
left to make beyond `Present()` — the numbers are unassertable. Address the
asset instead:

```python
expected_asset_attributes_at = {
    "Schema": {
        "sch_empty": {"viewsCount": 0,  "tableCount": 3},
        "sch_busy":  {"viewsCount": 10, "tableCount": 8},
    },
}
```

Type, then qualifiedName suffix, then attribute. The two knobs compose: keep the
type-wide claim that does hold (`viewsCount` is *set*) on
`expected_asset_attributes`, and pin the numbers here.

**Why a suffix and not a qualifiedName.** The connection carries a freshly
minted epoch, so no class attribute can name an asset under it. The stable part
is the tail — and a suffix of it rather than the whole path below the
connection, so a Column is `"col"` rather than `"db/sch/tbl/col"`.

The suffix matches on a **path-segment boundary**: `"sch"` matches `…/db/sch`
and never `…/db/other_sch`. The Atlas query expresses that rule directly — the
suffix is the whole tail below the connection, or it follows a separator — which
matters because the search is capped: a looser `*sch` wildcard filtered
afterwards could fill its page with near-misses and report an asset that exists
as one that never landed.

Two outcomes are findings rather than skips, and both differ from how the
per-type check treats an empty sample:

* **a suffix that matches nothing** — the suite named this asset, so its absence
  is the claim under test, not the count floors' job;
* **a suffix that matches two or more assets** — grading the first would make
  the verdict depend on Atlas's result ordering. Lengthen the suffix.

It costs one Atlas search per addressed asset, so it is for the handful of
assets whose values a fixture pins, not for walking a type asset by asset.

### Two failure modes the counts cannot see

1. **A degraded value published as fact.** A connector that wraps a source call
   in a bare `except Exception`, logs a warning and substitutes `0` publishes a
   permissions error as a genuine count. `0` is a present value, so an
   absent-means-unset rule does not catch it either.
2. **An attribute that silently stops being set.** `0` and *absent* are the same
   number to a count assertion and different states in Atlas, so a regression
   that drops the attribute entirely reads as green.

The harness therefore keeps **present-but-zero, present-but-null and absent**
apart end to end. `sample_asset_attributes` records which attributes the search
payload actually carried rather than reading the client model's `None` defaults,
so:

* `Exactly(0)` passes on a published zero and **fails** on an unset attribute
  (`… viewsCount on '…/db/sch' is absent (attribute not set), expected exactly 0`);
* `Present()` is the matcher for the silent-drop case when the value itself
  depends on a live source;
* `Absent()` pins the inverse rule — "leave it unset rather than claim `0`".

### Choosing exact values vs a predicate

`Exactly` is right against a **pinned hermetic fixture** where the number is
knowable: a `trinodb/trino` sibling exposing a tpch-backed catalog whose `tiny`
schema is a fixed 8-table / 0-view / 1-schema dataset supports `tableCount == 8`
and `viewsCount == 0` exactly, and those are strictly stronger than that suite's
floors on the same tenant lease with no extra crawl. A suite crawling a **live
source** cannot pin a number and should use `AtLeast(1)` or `Present()` — both
still separate "computed something" from "published the degraded zero".

Which knob carries it is a separate question from which matcher: an exact value
every asset of a type shares goes on `expected_asset_attributes`; an exact value
that differs between assets has to go on `expected_asset_attributes_at`, because
the per-type check would apply it to all of them.

### What it will not catch

The **per-type** knob has the same contract as `expected_asset_qn_depth`, for
the same reasons:

* It samples a few assets per type (`asset_attribute_sample_size`, default 3, no
  sort) and requires **every** sampled asset to satisfy every matcher. So it
  catches "the whole type carries the wrong value" and will rarely catch one bad
  asset among thousands. Declare a fixed value only where every asset of that
  type genuinely shares it; address the asset otherwise.
* A **fully-dropped type** is invisible (no samples → the type is skipped).
  "Too few / none" is the count check's job, so pair every type here with an
  `expected_min_asset_counts` floor for the same type — that is also what keeps
  the count poll alive until ES has indexed the type the sample reads.

Both knobs see only what Atlas **indexed**. A misspelled attribute name, or one
the type does not carry, reads as absent — a finding rather than a silent pass,
but check the spelling before believing a connector dropped it.

An unreadable attribute search is graded exactly like an unreadable count or
sample: `AtlasReadIndeterminateError`, reported as a pytest **error** and never
as a claim about the connector. That applies to the addressed reader too, which
is why a failed search there cannot arrive as "zero matches" — that spelling
means "the asset did not land", a claim about the connector. See
[What a red leg means when Atlas could not be read](#what-a-red-leg-means-when-atlas-could-not-be-read-fnd-225).

## Asserting which types lineage connects

`expect_lineage` passes as soon as any asset under the connection has lineage,
and the count knobs cannot see lineage processes at all. A connector that keeps
publishing its coarse lineage but stops producing one finer kind — every
field-level link, say — lands asset counts identical to a good run and stays
green. `expected_lineage_edges` names the link:

```python
class TestSigmaFullDAG(BaseE2ETest):
    expected_lineage_edges = {
        "SigmaDataElementField -> SigmaDataModelColumn": 1,
    }
```

Each key is `"SourceType -> TargetType"`; each value is the minimum number of
lineage processes (`Process`, `ColumnProcess`, `BIProcess`, or any other
`Process` subtype) under the connection with at least one input of `SourceType`
**and** at least one output of `TargetType`. A process carrying `TargetType`
only among its inputs does not count — direction is part of the claim.

* **Endpoints are matched by type name only.** A process's inputs or outputs may
  belong to another connection — a warehouse column feeding a BI field — so only
  the process has to sit under this connection.
* **Rejected at resolution:** a key that is not two type names joined by `->`,
  the same edge declared twice, or a floor below 1.
  `DAGSpec(expected_lineage_edges=...)` overrides the class attribute per run,
  like every other knob.
* **Independent of `expect_lineage`.** That knob relaxes the DAG gate and the
  presence check only; a BI connector's transform publishes its processes with
  the lineage nodes skipped, and those edges are graded all the same.
* **Fixture suites** that crawl once and assert piecemeal never reach the full
  assertion ladder; they call
  `h._evaluate_lineage_edges(outcome.lineage_edge_reads)`, which returns one
  failure line per unmet edge, like `_evaluate_asset_expectations`.
* **An edge observed 0 times is a failure**, naming the edge, its floor and the
  observed count.
* **Unreadable is not zero.** A failed search is an `AtlasReadIndeterminateError`,
  as for counts. The reader also stops after a fixed number of processes; when
  it stops with processes unread, an edge that already met its floor passes and
  one that had not is ungraded rather than failed, because the unread processes
  could still carry it.

Empty (the default) makes no extra Atlas call.

## Contract regeneration before tests

The e2e/integration tests consume `app/generated/manifest.json` (the Automation Engine DAG): the host-side harness reads the committed file, and the connector Docker image `COPY`s `app/generated/` at build time and serves `manifest.json` at runtime. Nothing used to regenerate that file from `contract/app.pkl`, so a Contract Toolkit change — at the app level (`contract/app.pkl`) or the SDK level (`contract-toolkit/src`) — ran against a possibly-stale committed manifest and was never actually exercised (BLDX-1493).

The shared [`regenerate-contract`](https://github.com/atlanhq/application-sdk/blob/main/.github/actions/regenerate-contract/action.yaml) composite regenerates `app/generated/**` from `contract/app.pkl` **before** the manifest is consumed (driver: [`.github/scripts/regenerate_contract.py`](https://github.com/atlanhq/application-sdk/blob/main/.github/scripts/regenerate_contract.py)). It self-skips when there is no `contract/app.pkl`.

| Where it runs | Placement | Drift gate |
|---|---|---|
| `connector-integration-tests` (always-on host harness) | after the SDK-ref repin, before the app server boots | **Warn-only** — annotates a stale committed `app/generated/`, never fails |
| `build-app-image` (image-based; reached from `sdr-e2e`) | **before the image build** (bakes the fresh manifest into the connector image) | Off (`check-drift: "false"` — uv/ruff aren't installed yet; the integration job owns the gate) |

- **App-level** (default): regenerate from the app's pinned `@app-contract-toolkit` version, so a `contract/app.pkl` change is exercised even when the committed manifest was not regenerated.
- **SDK-level** (cross-repo dispatch, `application-sdk-ref` set): the `@app-contract-toolkit` dependency is overridden to the SDK PR's `contract-toolkit/src`, so a toolkit change in the SDK PR is generated against the *real* connector contract end-to-end. Drift is expected, so the gate is skipped and a `pkl eval` failure is fatal.

Regeneration is bound to the build, so it runs wherever the build runs: once per leg while each leg builds its own image, and once per run for a caller that builds ahead of the matrix and passes `prebuilt-image` (see [Building the image once](#building-the-image-once)). The binding is the invariant — the fresh `app/generated/` must exist in the workspace at the moment the image is built — not the per-leg cardinality.

## Workflow-setup routes (FND-1667)

A contract change can 404 a connector's setup page while **every** local and CI check stays green. That is what shipped in FND-1593: the generated artifacts were self-consistent, conformance was clean, the generated-artifact freshness gate passed, and both `/workflows/setup/*` pages returned 404 in the UI. Nothing was stale or hand-edited — the break lived only in the join between what the contract generates and what the tenant serves, and no gate looked there.

`sdr-e2e`'s **Verify workflow-setup routes resolve** step closes that. It runs on the install path only (gated on `expected-app-version`, the same gate as the version verify), after the version check and before the suite.

What it asserts, in the direction the UI walks it:

1. locate this app's marketplace cards by app `name` **and** `entrypoint` — facts that are *not* the thing under test. `entrypoint` alone is not app-scoped: every connector's crawler card carries `entrypoint: "crawler"`.
2. `card.id` equals the `id` in the committed `app/generated/<ep>/<config>.json`. This is the assertion that bites — a check asserting `GET configmaps/<known-good-name> == 200` would have passed straight through FND-1593, because that name never stopped working. What moved was the card pointing at it.
3. `GET /api/service/configmaps/<card.id>` returns 200 and echoes back the name asked for.
4. the served form declares every input the committed contract does — a **subset** check, so platform-added fields are not brittle while a stale image still fails.
5. a negative control runs **first**: an unknown config name must really be rejected, or every 200 above is vacuous.

### Skips, and what they mean

| Situation | Outcome |
|---|---|
| No `manifest.json` anywhere under `app/generated/` (nothing generated) | **Skipped**, with a `::notice::` — no setup form exists to serve. Costs zero tenant calls. |
| Caller did not install to the tenant (`expected-app-version` empty) | Step does not run — the tenant serves some other version, and the subset check would report a stale image as a contract break |
| A declared entrypoint has no generated config, or a config has no `id` | **Fails** — the committed artifacts are incoherent, which is not "nothing to check" |

Skip-not-fail on the first two is deliberate: without it this would be a fleet-wide false positive on its first run.

### Timing

The catalog read is a **bounded poll** (`--wait-seconds`, default 120s), not a single read. `install()` polling the *deployment* to `SUCCEEDED` is not evidence that LM's catalog snapshot and the pod's configmap endpoint have caught up — nothing sequences those against the deployment verdict — so a single read would be flaky-by-construction on exactly the path CI takes. Progress lines are flushed, so a patient step does not read as a hung one.

#### Two waits, because there are two things to wait for (FND-2057)

A route that *answers* with something stale and a route that does not answer **at all** are different failures with different ceilings, and giving them one number cost a leg per occurrence.

| Wait | Bounds | Default | Spent on |
|---|---|---|---|
| `wait_seconds` | a route answering with the previous image's contract | 120s | the rollout lagging LM's catalog record |
| `pod_wait_seconds` | a pod-served route answering nothing at all | 300s | the deployment reconciling onto the pod, or a KEDA cold start |

Before this, three read timeouts raised straight past the poll loop and failed the leg in ~97s. `atlan-teradata-app` run `34957093020` is the record: one commit, three clouds, aws and gcp cut off at ~97s and red, azure patient for 61.5s and green — then green all the way through the DAG. Re-running the two failures passed with no code change.

Two properties keep the wait from becoming a hang:

- **It only ever covers the pod.** The catalog poll and the negative control are both answered by Local Marketplace *without* consulting the pod, and both run first. A genuinely unreachable tenant still fails at the first exhaustion, before any budget exists to spend.
- **One budget for the whole app**, not one per entry point. "Has the deployment reconciled?" has a single answer; charging it per entry point would multiply the wait by however many an app declares.

The same race is waited for one step earlier, on the build-identity route — see [Where the version check gets its answer from](#where-the-version-check-gets-its-answer-from-fnd-1684). There, a **404 is not waited out**: it is the route answering, which is what every image on an SDK older than the route returns, and re-asking it would add minutes to every leg of most of the fleet.

### Where the logic lives, and why

The check is `application_sdk/testing/_setup_routes.py`; the CI shell around it is [`verify_setup_routes.py`](https://github.com/atlanhq/application-sdk/blob/main/.github/actions/sdr-e2e/verify_setup_routes.py) in the composite. It is private because it is SDK CI tooling, not app API (FND-4660): the public `application_sdk.testing.setup_routes` is a deprecated alias of it until v4.0.0, when the implementation moves under `.github/` and leaves the wheel. The shell probes the private module first and falls back to the public one, so an app pinned to an SDK from before the move still runs the check. The split is not arbitrary:

- The SDK is on **both** sides of the join being asserted. `/api/service/configmaps/<name>` is Heracles proxying to the app pod's own `GET /workflows/v1/configmap/{id}`, so the response envelope, the form-file selection rule and the generated-tree layout are read from `application_sdk/common/_generated_tree.py` — the same authority the server reads. A second copy would let the server serve one file while the check compared against another, and that mismatch would read as a contract regression.
- It therefore needs the SDK importable, which rules out `prepare-tenant`: that job runs a bare `python3` with no `uv sync`. By this point in `sdr-e2e` the app's environment is synced.
- The `e2e` job that invokes this composite has `prepare-tenant` in its `needs:`, so every step here is strictly after the install.

One insertion covers the e2e caller (the `e2e` legs in `e2e-tests-reusable.yaml`), and no app repo carries any of it. `.github/scripts/tests/test_setup_routes_wiring.py` pins the placement, gate and injection discipline; `tests/unit/testing/test_setup_routes*.py` prove the check bites, and `test_setup_routes_artifacts.py` holds a round-trip against the live configmap endpoint.

### Known limitation

The endpoint paths are `atlan-frontend`'s, not ours — `BASE_PATH = 'service'` plus `getAPIPath`, confirmed live. If the frontend changes how it derives the setup route, this check goes stale. The mitigation is that it is in one place rather than in every connector repo.

## The workspace is never re-checked out (FND-4900)

`sdr-e2e` needs the caller's checkout (the image build reads the tree), so it calls `setup-deps` with `checkout: "false"`. Until FND-4900, `setup-deps`' own `actions/checkout` ran here anyway. It persisted the job token in `.git/config` for the host tests, and its `git clean` wiped the workspace, `${{ github.action_path }}` included in local-action mode. The composite carried a `/tmp/sdr-e2e` stash, an action-root fallback and a post-hook restore to survive that.

That wipe was also what undid the build's edits to tracked files before the host harness ran: the runtime repin of `pyproject.toml` and `uv.lock`, the regenerated `app/generated/**` and the stamped `Dockerfile`. A `Restore the checked-out tree` step between the build and `setup-deps` now does that job with `git restore --source=HEAD --worktree -- .`. It touches tracked files only, so untracked paths stay, a local action's own directory among them. The harness repin then applies `harness-sdk-ref`, and the venv cache key hashes the connector's committed `uv.lock`, as before. `.github/scripts/tests/test_setup_deps_checkout_wiring.py` runs the restore in a scratch repo and pins its place in the step order.

## Multi-entrypoint (bundle) apps: one suite per entrypoint

An app whose contract declares `entrypoints` generates one manifest per
entrypoint — `app/generated/<ep>/manifest.json` — and each entrypoint is its own
Automation Engine submit, against its own DAG, its own task queue, and its own
served manifest. **A green crawler leg is no evidence about the miner.** So the
"one representative run" rule (see `T012`) means one run *per entrypoint* here,
and `T025 EntrypointWithoutE2ECoverage` reports any entrypoint without one.

This is only about **bundle mode**. An app that keeps a single marketplace card
and invokes secondary entrypoints as DAG nodes (`workflow_type: "<app>:<wire>"`
— the route/card split) has those executed inside the parent's own full-DAG run,
so they are covered transitively and `T025` never fires for them.

### Add a file per entrypoint

The e2e matrix fans out **one leg per `tests/e2e/test_*.py` file**, so a second
entrypoint needs a second file and no workflow change at all:

```
tests/e2e/test_myconn_crawler_e2e.py    → leg "myconn-crawler-e2e" × each cloud
tests/e2e/test_myconn_miner_e2e.py      → leg "myconn-miner-e2e"   × each cloud
```

Each subclasses that entrypoint's generated base:

```python
# tests/e2e/test_myconn_miner_e2e.py
from app.generated.miner._e2e_base import MinerGeneratedE2EBase
from application_sdk.testing.e2e import RunMode


@pytest.mark.e2e
class TestMyConnMinerE2E(MinerGeneratedE2EBase):
    mode = RunMode.AGENT
```

The generated base already carries this entrypoint's `manifest_path` and
`entrypoint` (without which AE fetches the bare manifest and 404s "No manifest
available"), the bundle's own identity fields, and expectations derived from that
entrypoint's `pipeline` — `expect_connection`, `require_nonempty_assets`,
`expect_lineage`, `required_dag_nodes`. A miner therefore is not graded against
crawler-shaped assertions: with no `publish` step its pass criterion is its DAG.

### When the entrypoints are not equally testable (FND-1865)

One leg per suite, but for a long time two of the values a leg ran with were
resolved **once for the whole repo**: `source-available`, and the compose
overlay the worker's stack is layered from. A connector whose entrypoints differ
in source provisioning could not say so, and had no app-side workaround.

`atlan-db2-app` is the case that surfaced it. `luw` (Db2 LUW) is containerisable
today — `icr.io/db2_community/db2`, port 50000, seeded sibling container, full
DAG. `zos` (Db2 for z/OS) **cannot be**: container images are architecture *and*
OS specific, and IBM's own `IBM-Z-zOS` guidance is explicit that multi-arch
emulation is not available for the `zos/s390x` platform (the community image's
`s390x` tag is Linux on IBM Z, not z/OS). It needs a real subsystem — Wazi as a
Service, or zD&T. AS/400 is already anticipated as a third flavour.

Both values are now resolved **per suite**, in the discovery job, and carried in
the matrix — the same way `artifact-suffix` and the derived
`ATLAN_DEPLOYMENT_NAME` already are:

```yaml
# .github/workflows/tests.yaml
with:
  source-available: true                       # the repo-wide default
  source-available-overrides: "db2zos-e2e=false"
```

```
.github/e2e/db2luw-e2e-docker-compose.yaml   → layered on the db2luw-e2e legs only
.github/e2e/e2e-full-docker-compose.yaml     → the fallback for every other suite
```

* **`source-available-overrides`** is `<suite>=true|false`, comma-separated,
  keyed off the discovered suite name (`tests/e2e/test_db2zos_e2e.py` →
  `db2zos-e2e`). It overrides in **both** directions, so "most flavours
  unsourced, one containerisable" is expressible too. It keys on the *suite*,
  not the leg: source availability is a property of the entrypoint, not of the
  CSP tenant, so an override applies on every cloud. An override naming a suite
  discovery did not find **fails the discovery job** — an inert override would
  leave that leg on the repo-wide default and green a run that tried to extract
  from a source which cannot exist.
* **The overlay is a convention**, not an input:
  `.github/e2e/<suite>-docker-compose.yaml` wins when the file exists, and the
  repo-wide `.github/e2e/e2e-full-docker-compose.yaml` is the fallback for every
  suite that ships none — so a single-flavour connector is untouched. To keep a
  container off the legs that cannot use it, move the shared overlay's contents
  into the per-suite files that want them and stop shipping the shared path;
  absence of a per-suite file means "nothing suite-specific here", never "layer
  nothing".

This matters beyond tidiness, in both directions. With one pinned overlay the
LUW container also started on the three `db2zos-e2e` legs, and the worker's
`depends_on: service_healthy` made those legs *wait* for it. With one repo-wide
boolean, setting it `true` for `luw` also told the `zos` suite a source existed.

**None of the app-side workarounds work**, which is why this had to move into the
matrix:

| Workaround | What happens |
| -- | -- |
| `source_available = False` class attribute | Overridden by `E2E_SOURCE_AVAILABLE` on every CI run — `BaseE2ETest` resolves it per run, and the env value wins whenever it is set. |
| Module-level `pytest.skip` in the sourceless suite | pytest exits **5** ("no tests collected"), which the composite propagates verbatim (`exit "${TEST_EXIT_CODE}"`), so the leg goes **red**, not skipped. |
| In-test skip from `seed_prerequisites()` | Works (exit 0, reports skipped) but costs the worker-up assertion, and the suite still burns the read-only tenant-resolution phase before reaching the hook. |

With the per-leg value, the sourceless leg keeps the tier it should have: the
worker-up-only check (assert the worker deploys and serves `/server/health`,
skip extraction/publish/Atlas), and `setup_method` returns before the AE/tenant
wiring it does not need.

### Seeding state a dependent entrypoint consumes

A miner enriches a connection it does **not** create. The harness mints an
ephemeral qualified name but no Connection entity, so a miner run bare has
nothing to enrich. Create it in `seed_prerequisites()`, which runs immediately
before the DAG:

```python
class TestMyConnMinerE2E(MinerGeneratedE2EBase):
    mode = RunMode.AGENT

    def seed_prerequisites(self) -> None:
        # Creates the Connection under this test's own ephemeral QN, waits until
        # it is searchable, and retries the probe write until the connection's
        # access policies go live (a fresh connection 403s child writes).
        self.seed_connection(probe=self._write_a_table)
```

Seed under the harness's **own** `self.connection_qualified_name` — which
`seed_connection` handles — so `teardown_method` purges it with everything
beneath it. Never point a suite at a long-lived shared connection to skip the
seeding work: a left-over, half-set-up connection is exactly what greens a later
run that should have failed.

### When the state is an artifact only another DAG produces

`seed_prerequisites()` writes to Atlas through pyatlan, so it can seed only what
pyatlan can write. Some entrypoints consume something else entirely: a query-history
miner resolves lineage against an **entity-cache artifact in object storage** that
nothing but a crawl of the same connection writes. Seeding the Connection in Atlas
does not produce it, and the miner then runs to four green DAG nodes and zero
lineage — a pass that asserts nothing.

For that shape, declare the crawl as a run of its own. `dag_runs` is an ordered
tuple of `DAGSpec`s, each submitted, polled and graded on its own, all against the
one connection the suite mints:

```python
from application_sdk.testing.e2e import DAGSpec


class TestMyConnMinerE2E(MinerGeneratedE2EBase):
    mode = RunMode.AGENT

    dag_runs = (
        # Produce what the miner consumes: a real crawl of this connection.
        DAGSpec(
            manifest_path="app/generated/crawler/manifest.json",
            expect_connection=True,
            require_nonempty_assets=True,
            required_dag_nodes=("extract", "publish"),
        ),
        # Then this suite's own entrypoint, from the class attributes.
        DAGSpec(),
    )
```

Four things to know:

- **A spec overrides only what it sets.** Every field defaults to `None`, meaning
  "inherit the class attribute of the same name", so a suite that declares nothing
  runs exactly the one DAG it always did. `dag_runs = ()` is the default and the
  single-run path is unchanged — no signature break, no new required ClassVar.
- **Expectations are per run, not just identity.** They decide which Atlas probes
  *run at all*: `expect_connection` gates the connection poll and every count under
  it. A crawl declared inside a miner suite (`expect_connection = False`) would
  otherwise never observe the connection it just landed.
- **One connection, one teardown.** All runs share the suite's minted
  `connection_qualified_name`, and cleanup stays a single `connection-delete`
  run in `teardown_method` — which pytest runs on pass, fail **and** error. That
  guarantee is the reason this lives inside one pytest process instead of two
  ordered CI legs sharing a connection, where teardown would have to move to an
  `if: always()` job a cancelled workflow can still skip, on a leased shared tenant.
- **Grade each run on its own** by overriding `assert_dag_outcome(dag, outcome)`
  and branching on `dag.label` (the entrypoint name unless you set `DAGSpec.label`).
  The default is the standard ladder, resolved against that run. Outcomes
  accumulate on `self.dag_outcomes` in run order; they are never merged into a
  composite verdict, because a crawl outcome and a mine outcome assert different
  things.

**Cost.** The runs are serial by nature — each adds its own wall clock to that leg
(a postgres crawl is ≈5m40s; its miner is ≈3m plus a 5m lineage poll). Chain a run
only when a later one genuinely cannot work without it.

**This is not extra T025 coverage.** A prerequisite crawl inside a miner suite does
not count as the crawler's e2e suite, deliberately: it exists to seed, and it is
graded against the consuming suite's intent. The rule stays *one collectable class
per entrypoint, which may run prerequisite DAGs for others*.

### Seeding lineage parents another *source* owns

A lineage-only connector — Coalesce, ADF, Mode — publishes Process /
ColumnProcess entities whose `inputs`/`outputs` reference **another source's**
assets by qualified name: Snowflake tables under a Coalesce run, warehouse
tables under an ADF pipeline. On a connector-scoped e2e tenant that source has
never been crawled, so the publish fails wholesale (`ATLAS-404-00-00A`) — 72
entities on adf, 9 on mode, 19,210 on coalesce. Neither `seed_connection` (the
run's *own* connection) nor a prerequisite `dag_runs` crawl covers this shape.

#### Choose the approach first: crawl if you can reach it, seed if you cannot

There are now two ways to put a referenced source in place, and picking wrongly
is the expensive mistake. The rule:

> **Run a real crawl when the referenced source is reachable inside the leg. Use
> synthetic-publish seeding only when it is not.**

| Case | Reachable? | Approach |
| --- | --- | --- |
| postgres miner | Same app, two entrypoints; the hermetic container is already in the job | Real crawl via `dag_runs` |
| coalesce → Snowflake | Different app, external warehouse, no tenant credentials | `seed_assets` |
| adf → ADLS / Cosmos / Salesforce | Three external sources, none reachable | `seed_assets` |

A real crawl seeds from the producer that owns the data, so its QN parity holds
by construction and its assertions are calibrated against real crawl behaviour.
Seeding does neither — which is why every segment of a `SeedSpec` is validated
and the whole batch is checked offline before it is submitted. Reach for it only
when there is nothing to crawl.

#### What `seed_assets` does

**Two failure modes stack here, and only one of them is an Atlas entity.**

1. *Ref emission* is connector-side and needs the **connection cache**: with no
   cache loaded, coalesce sets `cache_unavailable` and emits every ref
   unvalidated, and mode falls back to PartialObjects. All three connectors
   above declare `connection_cache_enabled` + `connection_cache_via_app_enabled`.
2. *Ref resolution* is Atlas-side and needs the **entity**: the emitted ref must
   bind to something, by exact-match qualified name and exact type — no fuzzy
   matching, no case folding, and a `Table` never resolves a ref that said
   `View`.

Writing skeleton entities straight into Atlas with pyatlan addresses (2) and
nothing else. `build_connection_cache` in `atlan-publish-app` builds the cache
from a connection's *own transformed JSONL*; it does not snapshot arbitrary
connections out of Atlas, so a direct write produces no cache — and a
harness-authored cache blob would mean reimplementing a producer we do not own.
(This is [FND-1147](https://linear.app/atlan-epd/issue/FND-1147) one connection
over: *"it read 'prior crawl' as 'prior ASSETS' and seeded them with pyatlan,
which the lineage app cannot see."*)

So `seed_assets` seeds **through publish**: it serialises the transformed NDJSON
a crawler of that source would have emitted, uploads it, and submits one
`PublishWorkflow` node. Publish then owns the entities *and* the cache, from the
producer that owns them. No new app is needed — `publish` is a platform service
already on every tenant.

Declare the tree and call it from `seed_prerequisites()`:

```python
from application_sdk.testing.harness import seed as harness_seed


class TestCoalesceE2E(CrawlerGeneratedE2EBase):
    def seed_prerequisites(self) -> None:
        seeded = self.seed_assets(
            harness_seed.SeedSpec(
                connector_type="snowflake",   # the REFERENCED source's type
                # qualified_name / display_name omitted → minted per run
                databases=(
                    harness_seed.DatabaseSpec(
                        name="ANALYTICS",
                        schemas=(
                            harness_seed.SchemaSpec(
                                name="PUBLIC",
                                tables=(
                                    harness_seed.TableSpec(
                                        name="ORDERS", columns=("ID", "AMOUNT")
                                    ),
                                ),
                            ),
                        ),
                    ),
                ),
            )
        )
        # Rebase the refs the connector will emit onto seeded.qualified_name
        # (e.g. via a mustache substitution or the connector's config), and point
        # its own publish node's `ars_lookup_connection_qns` at the same QN.
```

The seeded tree hangs under a **second** ephemeral connection, minted per run
exactly like the suite's own. Its QN *and* its object-store prefix are registered
before the seed runs, so `teardown_method` reclaims both (connections first, the
run's own before the seeded ones) even when the seed half-fails — see
[Teardown](#teardown-goes-through-the-app-that-owns-the-artifacts) for what
"reclaims" covers. Nothing here touches a long-lived shared connection.

#### Three things to get right

- **QN parity is the whole contract.** Every segment must match what the
  connector under test emits **byte for byte, case included** — Snowflake refs
  are `.upper()`-d, so seed them upper-cased. Derive the spec from the
  connector's own committed transform goldens where you can; that is parity by
  construction rather than by hope. A connector whose warehouse QNs are not
  config-pinnable must precompute them from its source fixture, never invent
  them. Segments that cannot compose cleanly (empty, padded, or carrying a `/`)
  are rejected at declaration.
- **The pre-submit check is always on.** `seed_assets` runs
  `validate_transformed_dir(..., check_referential_integrity=True)` offline
  before it uploads anything, which is what turns "every parent is present" from
  hoped-for into asserted. The referential pass is backed by `rocksdict`, a core
  SDK dependency, so no extra is needed.
- **Cross-batch parity is still on you.** The check validates integrity *within*
  the seed. It cannot tell you the seed covers every ref the connector will
  emit — the coalesce pilot published 82 ColumnProcesses against a golden of
  110, silently dropping 28. Diff the seed's QN set against the connector's
  golden refs if the count matters.

#### CI wiring

**Anything two apps both touch goes through the tenant store.** It is the only
one they share: the deployment store (`objectstore`) is a local, ephemeral
container filesystem, so an artifact written there is invisible to every other
app and gone when the pod is. That applies to the seed's NDJSON, and equally to
any artifact a connector expects a platform app to have produced — a connection
cache included. A connector that reads such an artifact from its *deployment*
store is reading a bucket the producer could never have written to.

`BaseE2ETest.seed_object_store()` therefore resolves the configurator-emitted
`atlan-objectstore` Dapr component out of `ci-deploy/components` — the tenant
blobstorage binding the `sdr-e2e` action already selects and mounts into the
worker. A leg whose layout differs sets `E2E_SEED_COMPONENTS_DIR` /
`E2E_SEED_STORE_BINDING`; a suite that needs something else entirely overrides
`seed_object_store()`.

Each seed gets its own prefix under `artifacts/apps/<app>/e2e-seed/`, keyed on
the **whole** connection qualified name percent-encoded into one path segment.
Whole, because `SeedSpec.qualified_name` is caller-supplied and two connections
can share a trailing segment (`default/snowflake/123`, `default/postgres/123`);
encoded rather than nested, so no seed's prefix can ever sit inside another's
and be swept by its teardown.

Getting that wiring wrong does **not** fail the publish node. Publish is handed a
*prefix*, and a prefix it cannot read is an empty batch rather than an error — so
it reports success having published nothing, which then resurfaces minutes later
as the connector's own `ATLAS-404` cascade, in a different repo. `seed_assets`
therefore reads back the asset count under the seeded connection and raises
`SeedPublishEmptyError` on zero, naming the prefix it uploaded to. A count it
cannot read is reported as *unverified* (a warning), never as zero: an Atlas
outage must not be reported as a seed defect.

#### Sequencing a run against a connection the suite did not mint

`DAGSpec.connection_qualified_name` names the connection one run is submitted and
graded against. Left unset — the default, and what every run did before — it is
the suite's own minted connection, which is still right whenever the runs are
sequenced *because they share state on one connection* (the miner-after-crawl
case above). Set it for the opposite case: a run that prepares a **different**
connection for a later one to reference. The QN joins the same teardown registry
`seed_assets` writes to, so it is deleted even if the run that was to consume it
never got that far.


### Teardown goes through the app that owns the artifacts

`seed_assets` seeds **through publish**, because publish owns the entities and
the cache. Teardown follows the same rule for the same reason: `teardown_method`
submits one `connection-delete` DAG node per connection the run touched, through
the same `AEClient`, in the same one-node shape, with `delete_type: PURGE`.

**Which connections it targets.** The run's own QN first, then every seeded
one, each **once**: a suite that seeds under its own QN gets one delete, not
two. The run's own QN is skipped when nothing could have created it: no
`seed_connection` create was attempted, and no DAG was submitted against it.
A submit counts as "against some other connection" only when the run declares
`expect_connection = False` **and** its `{{connection-qualified-name}}`
substitution (the `ConnectionSelector` input) names other QNs, the
connection-delete suite's shape. A crawler, or a miner with no selector,
keeps its teardown. Skipped slots keep their ordinal, so `-teardown-<n>`
workflow names stay stable. FND-1873, FND-3405.

**Why the harness cannot do this itself.** A connection leaves four kinds of
artifact behind, and only one of them is reachable from a CI runner:

| Artifact | Owner | Reachable from the runner? |
| -- | -- | -- |
| Connection + entities in Atlas | harness | yes — `pyatlan` |
| `persistent-artifacts/apps/atlan-publish-app/state/<cqn>/` — publish-cache-v2, WAL, drift, statistics | publish | no |
| `connection-cache/<cqn>.sqlite` | publish | no — not on the s3proxy allowlist at all |
| Seed NDJSON under `artifacts/apps/<app>/e2e-seed/<encoded qn>/` | harness | by **key** only |

`delete_prefix` is a LIST plus a bulk `POST ?delete`, and both are *bucket-level*
URLs. The tenant's Kong s3proxy path-matches every request against an allowlist
(`/persistent-artifacts/`, `/artifacts/apps/`, `/workflow_file_upload/`) that it
cannot apply to a URL whose keys live in the request body, so the call comes back
`403 code 1009 "Invalid Path"` **even when the prefix being deleted is itself
allowlisted**. The shape of the call is what fails, not the permission. A
single-object `DELETE` puts the key in the path, where the allowlist can read it
— which is why the seed NDJSON is deleted by key and nothing else can be.

`connection-delete` has no such problem: it runs on the tenant, where its object
store is the tenant bucket accessed directly with no proxy in front of it.

**The teardown submits its own published version straight to AE.**
`POST /automation/api/v1/workflows/<slug>/submit` starts the version the harness
published moments earlier and fetches no manifest, so the graph that runs is the
graph the harness wrote. There is no envelope, no app identity and no submit
body — a submit that names nothing has no body to get wrong. FND-1775.

**What this replaced, because believing the old mechanism is live leads back to
a disproved fix.** Until FND-1775 teardown went through Heracles'
`/api/service/package-workflows`, whose native path *always* re-derives the
graph from an app's served manifest and publishes it **over** the workflow's
published version — the same mechanism `assert_deployed_manifest` asserts on for
the run itself. Which app it fetched came off the submit envelope's *identity*
(`package.argoproj.io/name`, `atlanName`, `templateRef`), not off
`app_service_url`; omitting that field changed nothing. FND-1724 first shipped
that submit carrying the app under test's identity, and one SDK commit produced
both outcomes on the same app *and* the same tenant:

| Leg (one SDK commit) | What ran as "teardown" |
| -- | -- |
| openapi `connection-create-gcp` / `-azure` | `delete` — the connection purged |
| openapi `connection-reuse-gcp` / `-azure` | openapi's `extract` → `publish` |
| metabase azure | `delete` |
| metabase aws / gcp, mysql ×3 | the suite's own 5-node crawl |

FND-1724 could not stop the republish, so it made it harmless: the envelope
named the delete app and the harness's node was a verbatim copy of that app's
manifest node, so **both** possible winners were a delete. FND-1766 then
established that the deciding variable was metastore replication lag rather than
a race between two writers, and that submitting to AE removes the class outright
instead of defusing one instance of it — so the envelope builder, the delete
app's package and template names, and `ConnectionDeleteSubstitutions` all went.

What survives is the harness node id `delete` — still the app manifest's own,
now only because renaming a released constant buys nothing — and the read-back
guard. That guard is not left over: it is the assertion that the AE-native
submit's determinism holds on a live tenant, on the same rule as the seed's
`SeedDagSupersededError`. `delete_connection` reads back the version AE serves
before polling and re-checks the run's own node names after, and reports
`dag_superseded` (with the fallback) rather than polling, or grading, a run that
is some other app's DAG. It should now be unreachable, and being unreachable is
what it is for.

**Publish never cleans up its own cache**, which is easy to get backwards. It
only writes `persistent-artifacts/apps/atlan-publish-app/state/<cqn>/`; nothing
in publish reacts to the assets being deleted. That matters beyond tidiness:
publish's Step-0 resolve auto-discovers caches by **connectorType**, not by QN,
so with `ars_lookup_connection_qns` unset it globs every connection of the
referenced type — meaning run N+1 materialises every orphan every prior run left,
inside the resolver's memory ladder. Pin `ars_lookup_connection_qns` on the
consuming connector's publish node to the seeded QN and the leak is scoped
regardless.

**An unpolled queue still gets its connections back.** `connection-delete` is a
marketplace utility (Global Marketplace `app_id
019ef7f4-de9a-77c3-bad1-7f201fc97052`, `type: utility`) rather than a platform
service like publish, and it runs at `keda.minReplicaCount: 0`, so it costs
nothing between runs and its queue is *legitimately* unpolled while nothing is
using it. It is installed on all three e2e tenants (FND-1724, 2026-09-07). When
nothing picks the node up off `atlan-connection-delete-<deployment>` within
`connection_delete_stall_grace_seconds` — a worker that did not wake, or a tenant
that does not have the app — teardown says so by name, naming the queue and the
byte-stores being left behind, and falls back to the runner-side `pyatlan`
purge, which reclaims the Atlas half and nothing else.

That fallback is transitional. Two silences keep it alive: the worker-up-only
tier (`source_available=false`) wires no AE client to submit a delete through at
all, and a scale-to-zero worker that fails to wake is indistinguishable from a
missing install. Drop it once neither is true.

**A run that created nothing submits nothing.** `setup_method` mints
`connection_qualified_name` before the test body runs, so it is non-empty by
teardown whatever happened in between — non-emptiness is no evidence that a
connection exists under it. Teardown therefore gates the run's own delete on the
two calls that actually create one: the Atlas create `seed_connection` issues,
and a DAG submit. Both are recorded on the way **in** to the call rather than on
its way out — a submit that times out is a run executing orphaned, and a create
whose reply is lost may still have committed, so recording success instead would
leave exactly those connections unreclaimed. (For the same reason the gate does
*not* read `_connection_seeded`: that flag lands only after the searchability
poll, so a seed that created its connection and then raised
`SeededConnectionNotSearchableError` would read as having created nothing.) A
suite that skipped — no source provisioned, no subsystem wired, a
`seed_prerequisites` that bailed — logs `no cleanup needed` at `INFO` and
submits nothing. Before FND-1873 it published an AE workflow,
submitted it and waited ~60s to `PURGE` a name under which, by construction,
nothing could exist, on every leg of every push. Connections `seed_assets` or a
`DAGSpec` registered are unaffected: those exist because something published
them.

**None of this can red a leg.** Teardown runs after the assertions have decided
the verdict, so every step reports rather than raises — a missing app, an
unreachable tenant and a store with no binding are all `WARNING` lines. Tenant
cleanliness is not what the test is asserting, and a cleanup failure that
replaced a real verdict would cost more than the bytes it saved.

Three `ClassVar`s tune it, and the defaults suit every connector:

| ClassVar | Default | What it bounds |
| -- | -- | -- |
| `connection_delete_poll_timeout_seconds` | `900` | One connection's whole delete. The DAG-progress watchdog is *not* armed — a single node draining a connection legitimately sits `Running` — so this is the only bound. |
| `connection_delete_stall_grace_seconds` | `120` | How long to wait for the node to be picked up before concluding nothing is polling the queue. Short on purpose — otherwise every connection burns the full ceiling first — but wide enough to clear a `minReplicaCount: 0` cold start. `0` disables the latch. |
| `connection_delete_type` | `DeleteType.PURGE` | How thoroughly. The app's own default is `SOFT`, which would leave every run's assets recoverable and still indexed on a shared tenant. |


## Onboarding checklist for a new connector

1. **Action manifest**: `app.yaml` at repo root (3 lines).
2. **Unified workflow**: copy `.github/workflows/tests.yaml` from mysql-app; swap connector references. This single file covers unit + integration tests (always) and full-DAG e2e (on a `/e2e` PR comment or a `run_e2e=true` dispatch input). Re-run `bootstrap --resync` rather than copying by hand: it also writes `test-commands.yaml`, which `/e2e` needs, and `connector-reviewer.yaml`, which `/review` (the connector reviewer) needs.
3. **Config dir**: create `.github/sdr-e2e/` (new) or `.github/e2e/` (legacy). Files: `docker-compose.ci.yml`, `e2e-full-docker-compose.yaml`, `e2e-full-components/`, `seed.sql`, `make-secrets.py`, `make-secrets-e2e-full.py`. On a bundle app whose entrypoints need different source containers, name the overlay per suite instead — `.github/e2e/<suite>-docker-compose.yaml`, see [When the entrypoints are not equally testable](#when-the-entrypoints-are-not-equally-testable-fnd-1865).
4. **Tests**: unit + integration tests under `tests/unit/` and `tests/integration/`; full-DAG e2e under `tests/e2e/` (`SQLAppE2ETest` subclass for SQL connectors, otherwise the generated `BaseE2ETest` subclass — see [Which harness](#which-harness)). On a bundle app, one `tests/e2e/test_*.py` **per entrypoint** — see [Multi-entrypoint (bundle) apps](#multi-entrypoint-bundle-apps-one-suite-per-entrypoint).
5. **Repo secrets**: set the 7 entries from the table above.
6. **SDK matrix**: add `<connector>-app` to the `DEFAULT_MATRIX` in apps-sdk's `matrix-builder` job (`pull_request.yaml`) so `connector-tests` fans out to your connector automatically.
7. **Required check**: make `tests / Tests Gate` a required, unbypassable status check on the default branch, and remove any stale required checks left over from older workflows (`unit-tests`, `tests-passed`, …). Do this as soon as step 2 is merged — see below.

### The tests gate does not wait on the coverage bar

The exact `required_status_checks` context is **`tests / Tests Gate`** — the
caller's job **id** (`tests:` in the scaffolded `tests.yaml`), then the gate
job's name. The workflow name is not part of it, even though the UI's checks
list displays it as a leading segment; verified against the live `main` rulesets
on `atlanhq/atlan-mysql-app` (`tests / Tests Gate`, `suite / Conformance Gate`)
and `atlanhq/application-sdk` (inline jobs are a single segment, e.g. `SDK
Gate`). A context that matches no check protects nothing, so get this string
right before rolling it out.

Making it required is its **own** lever, with no prerequisite
beyond the check running something real. It is **not** gated on the four-tier
test bar, the 85% coverage target, or every tier being wired up — pytest already
exits non-zero when it collects nothing, so a vacuous pass is not possible, and
the gate's verdict comes from a tested driver
([`verify-test-gate`](https://github.com/atlanhq/application-sdk/blob/main/.github/actions/verify-test-gate/action.yaml)) rather
than from a job's own exit status. Turn it on with a thin suite and grow the
suite behind it; a suite nothing enforces has no authority and degrades under
pressure.

The bar belongs to the *other* lever — **0-touch**, meaning conformance findings
block CI and Renovate merges its own PRs without a human. That is what
`atlan-application-sdk-conformance bootstrap --enforce true` sets, and it is the
one an app graduates to once its tests are meaningful. The two halves of 0-touch
are separately expressible too, for a repo that wants one without the other:

| Lever | Flag | Prerequisite |
|---|---|---|
| `tests / Tests Gate` is a required check | none — a GitHub branch-protection setting; no bootstrap flag governs it | none |
| Conformance findings block CI | `--conformance-blocking true\|false` | meaningful automated tests (four-tier bar) |
| Renovate merges without a human | `--renovate-automerge true\|false` | meaningful automated tests (four-tier bar) |
| Both of the above at once | `--enforce true\|false` (shorthand) | as above |

Coverage stays warn-only at the publish-time certification gate as well — see
[`app-certification.md`](app-certification.md#enforcement), where unit-test
pass/fail already blocks publish while the 85% threshold only annotates.

## Reference

- [Reference adopter walkthrough (mysql-app)](https://github.com/atlanhq/atlan-mysql-app/blob/main/docs/CI-E2E.md)
- SDR composite action: [`.github/actions/sdr-e2e/action.yaml`](https://github.com/atlanhq/application-sdk/blob/main/.github/actions/sdr-e2e/action.yaml)
- Cross-repo dispatcher action: [`.github/actions/e2e-apps/action.yaml`](https://github.com/atlanhq/application-sdk/blob/main/.github/actions/e2e-apps/action.yaml)
- Test harness: [`application_sdk/testing/e2e/`](https://github.com/atlanhq/application-sdk/tree/main/application_sdk/testing/e2e) (the deprecated predecessor, [`application_sdk/testing/full_dag/`](https://github.com/atlanhq/application-sdk/tree/main/application_sdk/testing/full_dag), is removed in v4.0)
- Series of merged PRs that built this:
  - [#1669](https://github.com/atlanhq/application-sdk/pull/1669) — SDR composite + pytest base
  - [#1710](https://github.com/atlanhq/application-sdk/pull/1710) — Cross-repo dispatch + full-DAG harness + sticky comments
  - [#1746](https://github.com/atlanhq/application-sdk/pull/1746) — `.github/sdr-e2e/` convention + `app.yaml` requirement
  - [#1752](https://github.com/atlanhq/application-sdk/pull/1752) — Path-override inputs for multi-pipeline apps
