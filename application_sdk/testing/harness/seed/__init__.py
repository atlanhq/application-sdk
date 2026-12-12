"""Declarative lineage-parent seeding: the assets a run's cross-source refs resolve to.

Why this exists (FND-402 / FND-1648): a lineage-only connector publishes Process
/ ColumnProcess entities whose ``inputs``/``outputs`` reference *another
source's* assets by qualified name — Snowflake tables under a Coalesce run,
warehouse tables under an ADF or Mode run. On a connector-scoped e2e tenant that
other source has never been crawled, so publish rejects every reference
(``ATLAS-404-00-00A``) and the leg fails wholesale: 72 entities on adf, 9 on
mode, 19,210 on coalesce. It is the largest single failure class in the fleet's
e2e rollout.

**Two failure modes stack, and only one of them is an Atlas entity.**

1. *Ref emission* is connector-side and needs the **connection cache**: with no
   cache loaded, coalesce sets ``cache_unavailable`` and emits every ref
   unvalidated, and mode falls back to PartialObjects. All three motivating
   connectors declare ``connection_cache_enabled`` and
   ``connection_cache_via_app_enabled``.
2. *Ref resolution* is Atlas-side and needs the **entity**: the emitted ref has
   to bind to something, by exact-match qualified name and exact type — no fuzzy
   matching, no case folding, and a ``Table`` never resolves a ref that said
   ``View``.

Writing skeleton entities with ``pyatlan``'s ``asset.save`` addresses (2) and
nothing else. ``build_connection_cache`` in ``atlan-publish-app`` builds the
cache from a connection's *own transformed JSONL* — it does not snapshot
arbitrary connections out of Atlas — so a direct write produces no cache, and a
harness-authored cache blob would mean reimplementing a producer we do not own,
with silent drift. This is FND-1147 one connection over: *"it read 'prior crawl'
as 'prior ASSETS' and seeded them with pyatlan, which the lineage app cannot
see."*

**So the seed goes through publish.** :func:`seed_assets` writes transformed
NDJSON to the object store and submits one ``PublishWorkflow`` node, and publish
owns both entities and cache — from the producer that owns them, with no
artifact the harness authors or keeps in sync. ``publish`` needs no new
deployment: it is a platform service already on every tenant, addressed exactly
as the connector's own DAG addresses it.

**When to use this rather than a real crawl.** Run a real crawl when the
referenced source is reachable *inside the leg* — the postgres miner's warehouse
is the same app's other entrypoint, with a hermetic container already in the job,
so it stays a :class:`~application_sdk.testing.e2e.base.DAGSpec` crawl. Use
synthetic-publish seeding only when it is not: coalesce → Snowflake, adf → ADLS /
Cosmos / Salesforce. A crawl seeds from the real producer and its QN parity holds
by construction; this does not, which is why every segment is validated and the
batch is checked offline before it is submitted.

**Exactness is the whole contract.** Every QN segment must match what the
connector under test emits **byte for byte, case included**. A connector that
upper-cases segments (Snowflake refs are ``.upper()``-d) must be seeded
upper-cased; a connector whose warehouse QNs are not config-pinnable must
precompute them from its own source fixture rather than invent them. Derive the
spec from the connector's committed transform goldens where you can — that is QN
parity by construction rather than by hope.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.storage.batch import upload_file
from application_sdk.testing.harness.automation_engine import AEClient
from application_sdk.testing.harness.identity import Minter
from application_sdk.testing.harness.seed._errors import (
    SeedDagSupersededError,
    SeedPublishEmptyError,
    SeedPublishFailedError,
    SeedSegmentInvalidError,
    SeedStoreUnavailableError,
    SeedTreeInvalidError,
)
from application_sdk.testing.harness.seed._ndjson import (
    TRANSFORMED_FILE_NAME,
    connection_entity,
    ndjson_bytes,
    skeleton_assets,
    write_transformed_dir,
)
from application_sdk.testing.harness.seed._publish import (
    SEED_PUBLISH_NODE_ID,
    SeedPrefixes,
    build_seed_publish_dag,
    seed_object_keys,
    seed_prefix_root,
)
from application_sdk.testing.harness.seed._spec import (
    DatabaseSpec,
    ResolvedSeedSpec,
    SchemaSpec,
    SeededConnection,
    SeedSpec,
    TableSpec,
    validate_resolved_spec,
)
from application_sdk.testing.harness.starters import (
    AEWorkflowSpec,
    SubmitRetry,
    publish_seed_version,
)
from application_sdk.validation.assets import validate_transformed_dir

if TYPE_CHECKING:  # pragma: no cover - typing only
    from obstore.store import ObjectStore

logger = get_logger(__name__)

__all__ = [
    "SEED_PUBLISH_NODE_ID",
    "TRANSFORMED_FILE_NAME",
    "DatabaseSpec",
    "ResolvedSeedSpec",
    "SchemaSpec",
    "SeedDagSupersededError",
    "SeedPrefixes",
    "SeedPublishEmptyError",
    "SeedPublishFailedError",
    "SeedPublishPlan",
    "SeedSegmentInvalidError",
    "SeedSpec",
    "SeedStoreUnavailableError",
    "SeedTreeInvalidError",
    "SeedVerifier",
    "SeededConnection",
    "TableSpec",
    "build_seed_publish_dag",
    "connection_entity",
    "ndjson_bytes",
    "seed_assets",
    "seed_object_keys",
    "seed_prefix_root",
    "skeleton_assets",
    "validate_resolved_spec",
    "write_transformed_dir",
]


class SeedVerifier(Protocol):
    """Reads back how many assets a seed actually landed under its connection.

    Injected rather than performed here for the reason the rest of this package
    takes its collaborators as arguments: an Atlas read needs a pyatlan client,
    and a module that reaches for one cannot be exercised without a tenant.
    ``BaseE2ETest`` supplies the real implementation; a unit test supplies a
    scripted one.

    **The implementation owns the waiting.** It is handed *expected* and must
    poll until the count reaches it or its budget runs out, so the number it
    returns is a settled reading rather than a first glance. That placement is
    what lets the caller read ``0`` as "still nothing after the full budget"
    instead of "not indexed yet" — the seed trees this exists for run to
    thousands of entities, and Elasticsearch does not index them instantly.
    """

    async def __call__(self, qualified_name: str, expected: int) -> int | None:
        """Count every asset under *qualified_name*, waiting for *expected*.

        Args:
            qualified_name: The seeded connection's QN.
            expected: How many assets the seed published. The implementation
                stops waiting once the count reaches this.

        Returns:
            The final count, or ``None`` when the search could not be read at
            all — a distinct answer from ``0``, and graded differently.
        """
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class SeedPublishPlan:
    """How one seed's publish run is addressed, dispatched and waited on.

    The run-scoped half of a seed, kept apart from :class:`SeedSpec` because the
    spec is the connector's contract (and a unit test's fixture) while this is
    the leg's wiring. A suite declares the first; ``BaseE2ETest`` resolves the
    second from the same class attributes its own run uses.

    Attributes:
        app_name: Short name of the connector under test — names the
            object-store prefix, so a stray seed is attributable to a leg.
        publish_task_queue: The tenant's publish queue, e.g.
            ``atlan-publish-production``.
        ae_workflow_name: Name for the AE workflow this seed runs under. Must not
            collide with the suite's own, or AE would carry two graphs on one
            workflow and the run list would not say which ran.
        run_id: Ignored.

            .. deprecated:: 3.34.0
               It was the submit envelope's run label; the AE workflow's name
               comes from :attr:`ae_workflow_name`. Since FND-1766 the seed
               builds no envelope, so nothing reads this. Removed in v4.0.
        submit_retry: How long to let AE keep answering 404 while the seed's
            freshly published version replicates, or ``None`` for
            :meth:`~application_sdk.testing.harness.automation_engine.AEClient.submit_published_version`'s
            own budget. **Not** a cold-start budget: since FND-1766 the seed's
            submit goes straight to AE and calls no app pod, so there is no
            pod to wait for — a cold-start-sized value here only delays the
            report of a slug that has nothing published under it.
        poll_interval_seconds: Gap between ``native-status`` reads.
        poll_timeout_seconds: Ceiling on the whole publish wait.
        progress_stall_seconds: Progress-watchdog window, or ``None`` to disable.
        minter: Supplies the AE seed version. ``None`` mints from the real clock.
        app_service_url: Ignored.

            .. deprecated:: 3.34.0
               The seed no longer submits through Heracles, so no address is
               named and nothing reads this. Removed in v4.0. See FND-1766 and
               :mod:`application_sdk.testing.harness.seed._publish`.
    """

    app_name: str
    publish_task_queue: str
    ae_workflow_name: str
    run_id: int
    app_service_url: str = ""
    submit_retry: SubmitRetry | None = None
    poll_interval_seconds: int = 10
    poll_timeout_seconds: int = 1800
    progress_stall_seconds: int | None = None
    minter: Minter | None = None


async def seed_assets(
    spec: ResolvedSeedSpec,
    *,
    store: ObjectStore,
    ae: AEClient,
    plan: SeedPublishPlan,
    verify: SeedVerifier,
) -> SeededConnection:
    """Serialise *spec*, validate it offline, and publish it as a real run.

    Six steps, in this order for one reason each:

    1. **Serialise locally.** ``write_transformed_dir`` emits the NDJSON a
       crawler of the referenced source would have emitted.
    2. **Validate offline** with
       :func:`~application_sdk.validation.assets.validate_transformed_dir` and
       referential integrity on — before the upload, so a batch that would
       publish partially never reaches the tenant. Tenant-free and cheap; it is
       what turns "the parents are all there" from hoped-for into asserted.
    3. **Upload** to ``plan``'s prefix.
    4. **Publish**: create and seed an AE workflow carrying the one-node DAG,
       then submit it. Publish creates the Connection (and waits out its own
       policy sync), writes the entities, and builds the connection cache.
    5. **Wait for a verdict**, and refuse anything short of every node
       succeeding — a partially-published seed is exactly the shape that greens a
       leg while dropping lineage.
    6. **Read back what landed.** A succeeded node is not evidence the seed
       worked: publish is handed a *prefix*, and a prefix it cannot read is an
       empty batch rather than an error, so it reports success having published
       nothing. That is the one failure this whole sequence would otherwise pass
       through silently, to resurface minutes later as the connector's own
       ``ATLAS-404`` cascade in a different repo.

    Args:
        spec: What to seed, already resolved and validated
            (:meth:`SeedSpec.resolve`).
        store: An object store the tenant's publish app reads. In CI that is the
            configurator-emitted ``atlan-objectstore`` binding.
        ae: An open AE client on *this* event loop. Not closed here — the
            transport's lifetime stays with whoever opened it.
        plan: How this seed is addressed, dispatched and waited on.
        verify: Reads back the asset count under the seeded connection. Required
            rather than defaulted: a guard a caller can forget to pass is a
            guard that goes missing on exactly the suite that needed it.

    Returns:
        The :class:`SeededConnection`, whose ``qualified_name`` is the prefix to
        rebase the connector's refs onto and whose ``prefix`` is what teardown
        deletes.

    Raises:
        SeedTreeInvalidError: The serialised batch failed per-asset validation or
            referential integrity. Nothing was uploaded and nothing submitted.
        SeedPublishFailedError: The publish run did not succeed on every node.
        SeedPublishEmptyError: The run succeeded and Atlas holds nothing under
            the seeded connection.
        AtlanApiHttpError: AE rejected one of the create/seed/publish/submit
            writes.
        AppNotReadyError: The tenant's publish app never accepted the submit
            across the cold-start budget.
    """
    prefixes = SeedPrefixes(
        root=seed_prefix_root(
            app_name=plan.app_name, qualified_name=spec.qualified_name
        )
    )

    with tempfile.TemporaryDirectory(prefix="harness-seed-") as scratch:
        written = write_transformed_dir(spec, Path(scratch))
        report = validate_transformed_dir(
            written.directory, check_referential_integrity=True
        )
        if not report.ok:
            raise SeedTreeInvalidError(
                message=(
                    f"the skeleton tree for {spec.qualified_name} would not "
                    "survive publish, so it was not uploaded or submitted:\n"
                    f"{report.format_report()}"
                ),
                resource=spec.qualified_name,
                actual_state=(
                    f"{report.failed} invalid, {report.orphan_count} orphaned of "
                    f"{report.total} record(s)"
                ),
            )
        # Unpacked rather than indexed: ``seed_object_keys`` is the statement of
        # what a seed writes, and a seed that started writing a second file
        # would break here rather than silently drift from it.
        (key,) = seed_object_keys(root=prefixes.root)
        await upload_file(key, local_path=str(written.path), store=store)

    logger.info(
        "harness seed: uploaded %d record(s) for %s to %s",
        report.total,
        spec.qualified_name,
        prefixes.transformed,
    )

    seeded = await publish_seed_version(
        AEWorkflowSpec(
            name=plan.ae_workflow_name,
            # The QN goes here rather than into the workflow *name*: the name has
            # to be unique and escaping-free (see BaseE2ETest._seed_publish_plan),
            # while the description is free text — so this is where a reader of
            # an AE run list finds which connection a seed was for.
            description=(
                f"Full-DAG e2e harness — lineage-parent seed for {plan.app_name}: "
                f"{spec.qualified_name}"
            ),
            seed_dag=build_seed_publish_dag(
                spec=spec,
                prefixes=prefixes,
                publish_task_queue=plan.publish_task_queue,
            ),
        ),
        client=ae,
        minter=plan.minter,
    )
    # Straight to AE, not through Heracles' package-workflows. The graph AE has
    # to run is the one published two lines up, and Heracles' native path
    # re-derives the graph from the app under test's manifest and publishes it
    # over exactly that — see FND-1766 and ``_publish``'s module docstring.
    retry = plan.submit_retry
    if retry is None:
        ae_run_id = await ae.submit_published_version(seeded.slug)
    else:
        ae_run_id = await ae.submit_published_version(
            seeded.slug,
            retries=retry.retries,
            retry_sleep_seconds=retry.sleep_seconds,
        )

    if foreign := await ae.foreign_published_dag(
        seeded.slug, expected=(SEED_PUBLISH_NODE_ID,)
    ):
        # Before the poll, because the poll is the expensive half: a graph that
        # is not the seed's is some app's crawl, which spends minutes failing
        # (or, worse, succeeding against the connection under test) while
        # nothing seeds.
        raise SeedDagSupersededError(
            message=(
                f"the DAG AE will run for the {spec.qualified_name} seed is "
                f"not the {SEED_PUBLISH_NODE_ID!r} node this seed published, "
                "so nothing would be seeded and the graph that ran would be "
                "some other app's. Not polling it. This should be impossible "
                "on the AE-native submit — if it fired, something republished "
                f"over the seed's version. {foreign}. Seed run: "
                f"slug={seeded.slug} run_id={ae_run_id}"
            ),
            resource=spec.qualified_name,
            actual_state=foreign,
        )

    result = await ae.poll_native_status(
        ae_run_id,
        interval_seconds=plan.poll_interval_seconds,
        timeout_seconds=plan.poll_timeout_seconds,
        progress_stall_seconds=plan.progress_stall_seconds,
    )
    ran = {node.name for node in result.nodes}
    if ran and ran != {SEED_PUBLISH_NODE_ID}:
        # The pre-poll read can be too early — a substitution lands around the
        # submit, and an unreadable or not-yet-updated version answers
        # "unanswered" by design. The names on the run itself cannot be early,
        # and they are checked *before* success: a superseded run that happens
        # to go green is the shape that greens a leg while seeding nothing.
        raise SeedDagSupersededError(
            message=(
                f"the run AE executed for the {spec.qualified_name} seed ran "
                f"node(s) {', '.join(sorted(ran))} rather than this seed's "
                f"{SEED_PUBLISH_NODE_ID!r} node (AE status="
                f"{result.status.value}), so that run is some other app's DAG "
                "and nothing was seeded. Nothing under test has run yet. Seed "
                f"run: slug={seeded.slug} run_id={ae_run_id}"
            ),
            resource=spec.qualified_name,
            actual_state=f"nodes={', '.join(sorted(ran))}",
        )
    if not result.all_nodes_succeeded:
        raise SeedPublishFailedError(
            message=(
                f"the lineage-parent seed for {spec.qualified_name} did not "
                f"publish: AE status={result.status.value}. Nothing under test "
                "has run yet — the connector's own run would proceed against a "
                "connection whose entities and connection cache are absent or "
                f"partial. Seed run: slug={seeded.slug} run_id={ae_run_id}"
            ),
            resource=spec.qualified_name,
            actual_state=f"AE status={result.status.value}",
        )

    landed = await verify(spec.qualified_name, report.total)
    if landed == 0:
        # Zero AFTER the verifier's own budget, not at first glance — the
        # protocol puts the waiting on the implementation precisely so this
        # branch cannot fire on a large tree that is merely still indexing.
        raise SeedPublishEmptyError(
            message=(
                f"the lineage-parent seed for {spec.qualified_name} published "
                f"successfully and Atlas holds nothing under it. {report.total} "
                f"record(s) were uploaded to {prefixes.transformed}, so the "
                "likely cause is that the tenant's publish app could not read "
                "that prefix — check that seed_object_store() resolves the "
                "tenant blobstorage binding (not the connector's deployment "
                "store) and that publish's service account can read under it. "
                f"Seed run: slug={seeded.slug} run_id={ae_run_id}"
            ),
            resource=spec.qualified_name,
            actual_state="0 assets under the seeded connection",
        )
    if landed is None:
        # Ungraded is not unmet. A search that could not be read is a harness
        # read failure, not evidence the seed is empty, and failing the seed on
        # one would report an Atlas outage as a seed defect. The consuming run's
        # own ladder still fails loudly a few minutes later if the seed really is
        # absent — this line is what tells you which of the two happened.
        logger.warning(
            "harness seed: could not read back the asset count under %s, so "
            "whether the seed landed is unverified — a publish that read an "
            "unreachable prefix would look identical to this",
            spec.qualified_name,
        )
    elif landed < report.total:
        # Short, but not nothing: the prefix was readable and publish wrote from
        # it, so this is indexing lag or a partial publish rather than the
        # wiring failure the zero case names. Not fatal here — the consuming
        # run's own expectations are what decide whether a short seed is
        # survivable, and failing on a count that is still climbing would red a
        # leg for being slow.
        logger.warning(
            "harness seed: Atlas reports %d of %d seeded asset(s) under %s — the "
            "prefix was readable, so this is indexing lag or a partial publish, "
            "not the unreadable-prefix failure. Refs naming the missing assets "
            "will not resolve",
            landed,
            report.total,
            spec.qualified_name,
        )

    logger.info(
        "harness seed: published %d skeleton asset(s) under %s (%s) via slug=%s "
        "run_id=%s; Atlas reports %s",
        report.total,
        spec.qualified_name,
        ", ".join(f"{name}={count}" for name, count in written.created.items()),
        seeded.slug,
        ae_run_id,
        "an unreadable count" if landed is None else landed,
    )
    return SeededConnection(
        qualified_name=spec.qualified_name,
        created=written.created,
        prefix=prefixes.root,
        transformed_data_prefix=prefixes.transformed,
        ae_workflow_slug=seeded.slug,
        ae_run_id=ae_run_id,
    )
