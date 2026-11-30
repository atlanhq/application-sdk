#!/usr/bin/env python3
"""Install the app under test onto an e2e tenant, and verify what is installed.

FND-31. The full-DAG e2e suite runs against a live tenant but never deployed the
app under test to it, so two things went wrong: where the app was installed the
tests exercised whatever version was last hand-deployed there, and where it was
not installed every leg died on a DNS lookup for a namespace that did not exist.

This is why version identity matters more than it looks: at AE submit, Heracles
re-fetches the manifest from the **tenant-deployed pod** and *that* DAG is what
runs (``processAutomationEngineWorkflow``). The harness's local seed DAG
establishes the workflow record, not the graph. So the DAG contract a full-DAG
e2e exercises is whatever is installed on that tenant.

Two subcommands:

``install``
    Register a tenant-targeted GM version for the PR image, install it, wait for
    the deployment to reconcile, and read the installed version back. Converges
    by version: when the tenant already runs the target version this is a no-op,
    which is what makes it safe to run once per (run x cloud) and again on a
    re-run.

``verify``
    Read the installed version and compare it to what was expected. Cheap enough
    to run per leg immediately before pytest, which is the point — the
    installation is tenant-scoped, so a concurrent run against the same tenant
    can replace it between the install and the assertions. There is no
    cross-job lease in GitHub Actions that closes that window, so the drift is
    turned into a loud failure instead of a silent wrong-version pass.

Credentials
-----------
Read from the environment, never from argv: argv is visible in process listings
and in ``set -x`` output.

* ``E2E_OAUTH_CLIENT_ID`` / ``E2E_OAUTH_CLIENT_SECRET``, falling back to
  ``SDR_CLIENT_ID`` / ``SDR_CLIENT_SECRET`` — the OAuth client pair. **Publish
  authorises on this**, not on the API key. The fallback names are what
  the e2e tenant resolver already writes, so an e2e leg needs no re-interpolation
  of the secret through a GitHub expression just to rename it.
* ``ATLAN_API_KEY`` — used for the read-only info/deployment routes, which the
  API key's ``realm-admin`` service account can reach. Falls back to the OAuth
  token when unset.

The release-scan gate
---------------------
``atlan app deploy`` waits up to 10 minutes for GM's async Snyk scan and refuses
to install a ``scan_failed`` release. That is wrong for e2e: a base-image CVE
would red every leg of an unrelated PR, and release is gated separately. So the
default here is ``--scan-wait-seconds 0`` — install immediately, report whatever
the scan status happens to be.

Answered empirically (FND-31 spike (b)), and not in the shape expected: GM does
not refuse the install. The constraint is one layer down — **LM cannot see the
release yet**. LM resolves an install against its own tenant-catalog snapshot,
which excludes a release while it is ``scan_pending`` and only picks it up on the
next scheduled sync (~5 min). A run that read ``active`` straight from GM still
had its install miss, so waiting on GM's release status is not sufficient.

Hence ``--install-retry-seconds`` (default 600): the install itself is retried
while LM catches up. ``--scan-wait-seconds`` stays at 0 — waiting on the scan
would not have helped, and a base-image CVE must not red an unrelated PR.

The marketplace service is not always there
-------------------------------------------
Every call this script makes goes through Heracles to the marketplace service,
and that service is a **shared** dependency: the e2e fan-out sends every
connector's run at the same three tenants, and the tenant lease cannot space
them out (it is keyed ``(app, cloud)`` and its ref lives in each app's *own*
repo, so two different apps never contend). When it degrades it degrades for
everyone at once.

On 2026-08-24 it did, for about eight minutes, and took five connector PRs with
it (FND-760). One fault, four different-looking symptoms:

* ``POST /marketplace/publish`` → HTTP 400 ``code 1000`` "Please check your
  request parameters", message ``error getting response from marketplace
  service`` — a *validation* shape for something that is not a validation
  failure. Four apps across all three clouds, two of them in the same second.
* the same publish → a 60s client-side read timeout. Hanging, not rejecting.
* ``POST .../install`` → ``status_code=500`` inside an HTTP 200 envelope.
* ``GET .../deployments/{id}`` → the same HTTP 400, nine times running.

Only the last of those survived, because ``_poll_deployment`` is the one caller
that already retried a bad read. So ``--publish-retry-seconds`` (default 240)
gives ``_publish`` the same tolerance: see :func:`_publish` for which half of
the failure space is retried and why the other half must stay fatal.

``_install`` was left out of that and kept failing on its first 5xx, which is
the third bullet above — an outage in the tenant's own control plane reds an
unrelated PR with a one-line ``install failed after 1 attempt(s)``. It now
retries the same half of the failure space, inside the budget it already had
(FND-2429); see :attr:`_InstallReply.transient`.

A FAILED verdict is not always about the app
--------------------------------------------
LM's deployment health check is namespace-scoped AND its verdict is an instant:
any pod unhealthy at the moment it looks reds the install, including a pod the
platform itself just deleted on purpose. Two tolerances handle that, both
narrow, both falling through to the installed-version read-back rather than
passing on their own:

* :func:`foreign_failure` — every image failing to PULL belongs to a different
  version, so the verdict is about an orphan from an earlier install (FND-31).
* :func:`benign_pod_failure` plus :func:`_settle` — the unhealthy container is
  not the one running the image under test, or its failure is one the app image
  cannot cause, AND the namespace stops failing while we watch (FND-831).

Anything else stays fatal. The default is not to second-guess LM.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from _gha import set_outputs
from e2e_tenant_api import (
    APP_EVENTS_PATH,
    APP_FAILURE_PATH,
    APP_INFO_PATH,
    CONFIGMAP_PATH,
    DEPLOYMENT_PATH,
    INSTALL_PATH,
    PUBLISH_PATH,
    RELEASE_SCAN_PATH,
    Response,
    TenantApiError,
    TenantClient,
    mint_oauth_token,
    path_segment,
    validate_app_id,
    validate_tenant_base_url,
    validate_tenant_id,
    validate_version_id,
)
from marketplace_publish_body import PublishBodyError, PublishRequest, build

#: Terminal deployment states from LM.
_SUCCEEDED = "SUCCEEDED"
_FAILED = "FAILED"

#: Release states GM reports while the Snyk scan is in flight / has failed.
_SCAN_PENDING = "scan_pending"
_SCAN_FAILED = "scan_failed"

_DEPLOY_POLL_SECONDS = 10
_SCAN_POLL_SECONDS = 10
#: Gap between install retries while LM's catalog snapshot catches up.
_INSTALL_RETRY_POLL_SECONDS = 20

#: Base gap between the retries that wait on the *shared* marketplace service —
#: the publish, and the install's transient branch — and the band of jitter added
#: to it.
#:
#: Jittered rather than fixed, unlike the waits that are tenant-local (LM's own
#: catalog sync, one deployment reconciling), whose spacing affects nobody else.
#: These two wait on a dependency that fails for the whole fan-out at once (see
#: the module docstring), and nothing upstream spaces those runs out. A fixed
#: interval would put every connector that just failed onto the same retry beat
#: and re-apply, in lockstep, the load the service was already failing under.
_SHARED_RETRY_POLL_SECONDS = 15
_SHARED_RETRY_JITTER_SECONDS = 10

#: The three waits this script can spend, as module constants rather than
#: argparse literals, because a caller's job `timeout-minutes` has to stay above
#: their sum: if the runner's timeout fires first, a slow LM sync reports as "job
#: cancelled" and the actionable error this script was about to print is never
#: written. The workflows' guards assert their timeouts against these, so raising
#: one here fails the guard rather than silently making a job timeout reachable.
#:
#: 240 for the publish because the outage it exists for is measured in minutes,
#: not seconds: on 2026-08-24 the failures ran 09:00:27 → 09:02:25 and the next
#: success was 09:03:50, so anything under ~3 min would have bought nothing on
#: the one event there is real evidence from.
DEFAULT_PUBLISH_RETRY_SECONDS = 240
DEFAULT_INSTALL_RETRY_SECONDS = 600
DEFAULT_DEPLOYMENT_TIMEOUT_SECONDS = 600

#: How long to let the namespace settle before honouring a FAILED verdict whose
#: diagnostics name only benign pod churn (FND-831). 90s because the observed
#: window was ~14s of secret-sync lag plus a scale-down: everything that recovers
#: on its own has recovered well inside it, and anything still warning after it is
#: not churn.
#:
#: 90 also sits 30s clear of a formatting cliff that is kubectl's, not ours:
#: ``duration.HumanDuration`` branches on ``seconds < 60*2``, so ``LAST SEEN``
#: stays in the seconds form (``91s``) all the way to 120s and only then becomes
#: ``XmYs``. Raising this past 120 makes the minutes form the common case rather
#: than an edge case — :func:`ongoing_failures` parses both and its fixtures
#: cover both, so nothing breaks, but the resolution the window compares at
#: coarsens to whole seconds-within-minutes. Worth knowing before raising it,
#: rather than rediscovering it.
#:
#: Included in the job-budget sum asserted by
#: ``test_job_timeout_stays_above_the_scripts_own_waits``, so raising it forces
#: prepare-tenant's ceiling up rather than silently making a runner timeout
#: reachable. 0 disables the tolerance entirely: without a settle there is no
#: evidence the churn stopped, so every FAILED verdict is honoured.
DEFAULT_SETTLE_SECONDS = 90

#: Keys an install/info response may carry the installed version under. LM has
#: not committed to one name across versions, so check the plausible set rather
#: than hard-coding a guess that silently reads None and compares equal to None.
#: ``version_text`` first: that is the field LM actually populates. Its
#: ``/apps/{id}/info`` returns ``{app_id, catalog, installed}`` where ``installed``
#: is an ``InstalledApp``
#: (``atlan-local-marketplace-app``, ``tenant_apps_manager/models/service.py``)::
#:
#:     app_id, version_id, version_text, installed_at, last_modified_on,
#:     deployment_name
#:
#: The rest are kept as tolerated aliases rather than removed — LM has not
#: committed to this shape across versions, and reading the wrong key returns ""
#: which is indistinguishable from "not installed", so a silent miss here reads as
#: a successful no-op instead of a broken check. Confirmed against the source
#: rather than guessed at: the original guess-list matched none of these fields,
#: so the version read never worked.
_VERSION_KEYS = (
    "version_text",
    "version",
    "installed_version",
    "app_version",
    "current_version",
)

#: Nests to search for the installed-version payload. ``installed`` is LM's real
#: envelope; the others are tolerated aliases.
_VERSION_NESTS = ("installed", "install", "installation", "deployment", "data")

#: Placeholders LM emits in place of a version. NOT versions, and treating them as
#: one is worse than reading nothing: it turns "this tenant cannot tell us what it
#: runs" into "this tenant runs something called 'unknown'", which reads like a
#: mismatch and sends the next person looking for the wrong problem.
#:
#: ``unknown`` is a literal fallback in LM's own code — ``version_text =
#: attributes.get("atlanAppCurrentVersion", "unknown")`` in
#: ``tenant_apps_manager/store/tenant_app_store.py``, commented "Semantic version
#: (if available)". The Atlas attribute is optional, so an install can reconcile
#: perfectly and still report this. A live azure tenant did exactly that after a
#: SUCCEEDED deployment.
_PLACEHOLDER_VERSIONS = frozenset({"unknown", "none", "null", "n/a"})

#: Fields worth seeing when the version is unreadable, and safe to print: app and
#: version identifiers, not credentials or config blobs. ``catalog.app_version``
#: is a ``MarketplaceAppVersion`` (``catalog_service/models/service.py``) carrying
#: ``version_id`` / ``version`` / ``image_url``; ``installed`` is an
#: ``InstalledApp`` carrying ``version_id`` / ``version_text``. Between them they
#: should be enough to say what the tenant is actually running.
_INFO_DIAGNOSTIC_FIELDS = (
    "app_id",
    "app_name",
    "version_id",
    "version",
    "version_text",
    "image_url",
    "release_id",
    "internal_id",
    "installed_at",
    "last_modified_on",
    "deployment_name",
    "target_channel",
    "published_at",
)

#: LM's failure-snapshot fields (``deployment_orchestrator/failure_snapshot.py``),
#: in the order they answer "why did this deployment not become ready", with a
#: per-section line budget and which end to keep when it bites.
#:
#: The order is the whole point. The previous implementation dumped the payload
#: as ``json.dumps(..., sort_keys=True)[:8000]``, which sorts ``pod_describe``
#: ahead of ``pod_events`` — so the cut landed before the events on every failure,
#: and the events are where the registry says `no matching manifest for
#: linux/arm64`. Three FND-31 runs were misdiagnosed behind that truncation.
#:
#: ``pod_logs`` last because a container that never pulled has none, which is the
#: failure this ordering is tuned for; tail rather than head everywhere except
#: where the interesting end is the first (``failure_reason`` is a sentence).
_FAILURE_SECTIONS: tuple[tuple[str, int, str], ...] = (
    ("failure_reason", 20, "head"),
    ("pod_events", 200, "tail"),
    ("helmrelease_conditions", 60, "tail"),
    ("pod_describe", 200, "tail"),
    ("pod_logs", 120, "tail"),
)

_EVENTS_MAX_LINES = 200
_OTHER_FIELDS_MAX_LINES = 80
_INFO_DIAGNOSTIC_MAX_LINES = 40

#: Registry and kubelet phrasings for "this image has no variant for my
#: architecture", matched case-insensitively across everything printed above.
_PLATFORM_MISMATCH_MARKERS = (
    "no matching manifest",
    "no match for platform",
    "does not match the specified platform",
)

#: Kubelet phrasings that mean "this pod could not get its image". Deliberately
#: excludes ``successfully pulled``, which names an image that is FINE — reading
#: it as a failure would invert the conclusion drawn from these.
_PULL_FAILURE_MARKERS = (
    "failed to pull image",
    "back-off pulling image",
    "imagepullbackoff",
    "errimagepull",
)

#: An image reference in kubelet's quoted form, e.g. `pulling image "ghcr.io/x:y"`.
_QUOTED_IMAGE_RE = re.compile(r'"([^"\s]+/[^"\s]+)"')

#: A pinned image reference is the same reference with ``@sha256:…`` in place of
#: the tag: `repo:tag@sha256:…`. Kubelet can report a pull failure in that form.
_PINNED_IMAGE_RE = re.compile(r"@sha256:[0-9a-f]{64}$")

# ── Reading `kubectl describe pod` (FND-831) ─────────────────────────────────
#
# LM's ``pod_describe`` is concatenated `kubectl describe pod` output, one block
# per pod. Its indentation is the schema: the pod's own fields sit at column 0,
# ``Init Containers:`` / ``Containers:`` head a section, each container is a
# 2-space-indented header, its fields sit at 4 and their sub-fields at 6::
#
#     Name:    metabase-server-6b9f7d4c8-x7d2k
#     Status:  Failed
#     Reason:  Evicted
#     Init Containers:
#       atlan-env-seeder:
#         Image:       ghcr.io/atlanhq/atlan-env-seeder:1.2.3
#         State:       Terminated
#           Reason:    Error
#           Exit Code: 137
#         Ready:       False
#
# This is parsed rather than substring-matched because the whole point is WHICH
# container failed: the reason lines alone cannot tell a platform-injected init
# container apart from the app image under test.

#: A pod block opens on a column-0 ``Name:``.
_DESCRIBE_NAME_RE = re.compile(r"^Name:\s+(\S+)")
#: The pod-level ``Reason:`` — ``Evicted`` and friends live here, not on a
#: container. Column 0, so it cannot collide with a container's own reason.
_DESCRIBE_POD_REASON_RE = re.compile(r"^Reason:\s+(\S+)")
#: Section headers. ``Ephemeral Containers`` counts as an init-like section only
#: in that it is never the app: debug containers are attached by a human.
_DESCRIBE_SECTION_RE = re.compile(
    r"^(Init Containers|Containers|Ephemeral Containers):\s*$"
)
#: A container header: exactly two spaces, then a name, then a bare colon.
_DESCRIBE_CONTAINER_RE = re.compile(r"^ {2}(\S[^:]*):\s*$")
#: A container field (4 spaces) and its sub-field (6 spaces). ``Image:`` must not
#: also match ``Image ID:`` — hence the colon immediately after the key.
_DESCRIBE_FIELD_RE = re.compile(r"^ {4}(\S[^:]*):\s*(.*)$")
_DESCRIBE_SUBFIELD_RE = re.compile(r"^ {6}(\S[^:]*):\s*(.*)$")

#: ``State: Waiting`` reasons that mean "not started YET", which is not a
#: failure. Reading these as unhealthy would put the app container of every
#: init-blocked pod into the unhealthy set, and rule (1) below only holds when
#: the unhealthy set is the container that actually broke.
_BENIGN_WAITING_REASONS = frozenset({"", "podinitializing", "containercreating"})

#: A terminated container that exited cleanly.
_CLEAN_TERMINATION_REASONS = frozenset({"completed"})

#: Container-state reasons that are never the app image's fault: the kubelet
#: could not BUILD THE CONFIG for the container, so the image was never
#: instantiated. The observed one is a Vault secret whose name encodes the
#: namespace and had not synced yet.
#:
#: Exactly one member, and ``CreateContainerError`` is deliberately NOT it. The
#: two look interchangeable and are not: the kubelet sets ``…ConfigError`` while
#: *generating* the config (a missing Secret/ConfigMap or key), and plain
#: ``CreateContainerError`` afterwards, when the CRI ``CreateContainer`` call
#: fails — a bad security context, a volume or device the app's chart asked for,
#: an image that cannot be instantiated. Those are app faults, and they are
#: precisely what this hatch exists to keep fatal.
#:
#: The rest of the hatch fails closed; widening this set on a guess is the one
#: way to reopen it, because a one-shot reason ages out of the settle window and
#: the version read-back confirms what was INSTALLED rather than that it runs.
#: So: add a member only with a fixture taken from a real ``describe`` showing
#: that reason on a container the app cannot have broken.
_NON_APP_CONTAINER_REASONS = frozenset({"createcontainerconfigerror"})

#: Pod-level ``Reason:`` values that mean the NODE took the pod away. All are
#: written by the kubelet or the scheduler, never by anything the app controls.
_NODE_PRESSURE_POD_REASONS = frozenset(
    {
        "evicted",
        "shutdown",
        "nodeshutdown",
        "terminationbykubelet",
        "preempting",
        "disruptiontarget",
    }
)

#: SIGKILL. Ambiguous on its own — a scale-down and an OOM kill both land here —
#: which is why the classifier demands positive evidence naming the deletion, and
#: why ``OOMKilled`` in the (last) state keeps it fatal.
_SIGKILL_EXIT_CODE = "137"
_OOM_REASON = "oomkilled"

#: KEDA's own event for "this ScaledObject just scaled its target to zero".
_KEDA_DEACTIVATED_MARKER = "kedascaletargetdeactivated"
#: Events that name a pod's deletion explicitly — the ReplicaSet's
#: ``Deleted pod: <name>`` and the kubelet's ``Killing``. Matched against the
#: pod's own name, so this is causal evidence rather than a timestamp
#: correlation with whatever else the namespace was doing.
_POD_DELETED_MARKERS = ("successfuldelete", "killing")

#: Event-line markers that mean "something in this namespace is still not well".
#: ``warning`` is the TYPE column, so any Warning event counts: the settle errs
#: toward honouring LM's verdict, which is the safe direction — a namespace that
#: is still warning has not settled.
_UNHEALTHY_EVENT_MARKERS = (
    "warning",
    "failed",
    "backoff",
    "unhealthy",
    "evicted",
    "crashloop",
    "oomkill",
)

#: kubectl's relative ``LAST SEEN`` column: ``9s``, ``2m``, ``5m1s``, ``3h59m``,
#: ``2d``. Both regimes have to parse, because kubectl switches units at two
#: minutes — seconds below it (``95s``), minutes and seconds above (``2m13s``) —
#: and the settle window sits near that flip.
#:
#: ``<unknown>`` matches nothing, and so does ``LAST``: the header's first column
#: is the TWO words ``LAST SEEN``, so its leading token is a word, not an age.
#: That is what tells an unaged line apart from a young one.
_EVENT_AGE_RE = re.compile(r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?")

#: Per-pod budget for the ``pod_describe`` render, and how many pods to print.
#: One budget across the whole concatenation is what hid the failing pod in
#: FND-831: it printed as "tail 200 of 542 lines" and the only pod that failed
#: the install was in the dropped head, leaving two healthy workers as the
#: entire visible evidence. ``head`` per pod because a describe block opens with
#: the pod's status and its container states and ends in volumes and tolerations.
_DESCRIBE_POD_MAX_LINES = 120
_DESCRIBE_MAX_PODS = 6


#: The configmap id the app pod answers with its build identity (FND-1684).
#:
#: Must match ``application_sdk.common.build_identity.BUILD_IDENTITY_CONFIGMAP_ID``.
#: Spelled here as a literal rather than imported, because this script must stay
#: stdlib-only: ``install`` runs on the runner's system Python, where the SDK is
#: not importable at all. ``test_build_identity_ids_agree`` asserts the two
#: spellings match, so a rename cannot silently degrade this check to "the pod
#: reports nothing".
BUILD_IDENTITY_CONFIGMAP_ID = "atlan-build-identity"

#: Statuses on the build-identity route that mean "ask again", not "no".
#:
#: Same reasoning as ``_setup_routes._RETRYABLE_STATUSES``, and deliberately the
#: same set: a 5xx or a 429 is the edge not having a pod to route to yet, while
#: every 4xx is the route answering. Kept as a literal here rather than imported
#: for the reason ``BUILD_IDENTITY_CONFIGMAP_ID`` is — this module must import on
#: a bare interpreter with no SDK.
_POD_TRANSIENT_STATUSES = (429, 500, 502, 503, 504)

#: How long ``verify`` keeps asking a pod that is not answering (FND-2057), and
#: the gap between asks.
#:
#: Spent inside the **e2e leg**, which has a 120-minute job budget, and not
#: inside ``prepare-tenant``, which does not have the room: the guard in
#: ``test_job_timeout_stays_above_the_scripts_own_waits`` sums this script's
#: waits against that job's `timeout-minutes`, and at 240 + 600 + 600 + 90 the
#: sum already lands exactly on its 50-minute ceiling. So ``install`` still
#: takes one reading and ``verify`` is where the waiting happens — which is also
#: where the race bites, since ``verify`` runs in the leg immediately before the
#: pod-served routes that FND-2057 watched time out.
#:
#: 300 matches ``_setup_routes.DEFAULT_POD_RECONCILE_WAIT_SECONDS``, which bounds
#: the same wait one step later in the same leg; that constant carries the
#: derivation. Two different numbers for one physical event would only invite
#: the question of which is right.
DEFAULT_POD_WAIT_SECONDS = 300

#: Restore re-installs a version the tenant already ran, so LM's catalog
#: snapshot already holds it and the long post-publish catalog-lag retry
#: (:data:`DEFAULT_INSTALL_RETRY_SECONDS`) has nothing to wait for. Two minutes
#: covers a transient marketplace blip without stretching the job budget.
DEFAULT_RESTORE_INSTALL_RETRY_SECONDS = 120

#: How long restore waits for the pod to stop reporting the build under test.
#: Shorter than :data:`DEFAULT_POD_WAIT_SECONDS` because it starts after LM's
#: deployment poll has already returned, so the rollout is mostly done, and
#: because retry + deployment poll + this must fit inside the restore step's
#: own timeout (test_job_timeout_also_covers_the_restore holds that).
DEFAULT_RESTORE_POD_WAIT_SECONDS = 120

#: ``previous_version`` when LM's install record names a UUID but no version
#: string can be read for it. Only ever a label for messages: the restore
#: installs by UUID, and compares the pod against the build under test.
UNRESOLVED_PREVIOUS_VERSION = "unresolved"
_POD_POLL_SECONDS = 10

#: Where the SDK's build-identity module lives, for the diagnostic probe in
#: :func:`_local_sdk_serves_build_identity`. Dotted paths rather than imports:
#: see that function for why it must not import anything. Both, because the
#: harness SDK can be older than the move to ``common`` (FND-3280), and the
#: ``app`` path is a deprecated alias that goes away in v4.0.0.
_BUILD_IDENTITY_MODULES = (
    "application_sdk.common.build_identity",
    "application_sdk.app.build_identity",
)

#: Keys carrying a deployment id in an ``/apps/{id}/info`` payload. LM does not
#: document the shape, so this reads whichever of them is present rather than
#: asserting one — an absent id degrades to "the deployment layer could not be
#: consulted", which is a stated outcome here, not a failure.
_DEPLOYMENT_ID_KEYS = ("deployment_id", "deploymentId")


class TenantAppError(RuntimeError):
    """The install or verification failed."""


class DeploymentFailed(TenantAppError):
    """LM reported ``deployment_status: FAILED``.

    Separate from the base error because LM's verdict is **namespace-scoped**:
    its health check reports "Pods failed in namespace <ns>: <pod>" for ANY
    unhealthy pod in the app's namespace, including ones left behind by earlier
    installs of other versions. A tenant carrying an orphaned broken pod
    therefore fails every subsequent install regardless of whether the version
    being installed is fine.

    Observed on the first green multi-arch install: our own pods pulled the image
    in 12.4s and were scaled to zero by KEDA as designed, while a pod from an
    earlier attempt sat in ImagePullBackOff on a DIFFERENT tag
    (``x1048 over 3h59m``) and took the verdict down with it.

    So the caller checks whose pod is actually failing before deciding, and the
    installed-version read-back becomes the authority. A timeout stays a plain
    TenantAppError: nothing about it is somebody else's fault.
    """


#: The layers an installed version can be established at, weakest first. Named
#: rather than boolean because "verified" was the word that hid FND-1684: the
#: step said "verified: tenant runs X" while having read only LM's install
#: record — the same record the install had just written and then skipped on.
#:
#: ``install-record``
#:     LM says the tenant's install record names this version. Says nothing
#:     about any pod: the record is written at install time and never revisited.
#: ``deployment``
#:     LM additionally reports ``deployment_status: SUCCEEDED`` for the
#:     deployment. Stronger, but LM reporting SUCCEEDED while nothing moves is a
#:     known shape (uninstall reports success and deletes nothing, DISTR-921),
#:     so this can lie in the same direction as the record.
#: ``pod``
#:     The app pod itself reported the build identity stamped into the image
#:     under test. The only layer a tenant whose pods did not move cannot fake.
LAYER_INSTALL_RECORD = "install-record"
LAYER_DEPLOYMENT = "deployment"
LAYER_POD = "pod"


@dataclass(frozen=True)
class PodIdentity:
    """What the app pod said when asked which build it is.

    Three outcomes, and they must not be collapsed:

    * ``reachable=False`` — the route did not answer (an SDK predating it, or
      Heracles/the pod not serving). Nothing was established either way.
    * ``reachable=True, build_id=""`` — the pod answered, and the image it runs
      carries no build identity. Also establishes nothing about the version, but
      it does establish that the route works, which is a different next step.
    * ``reachable=True, build_id="…"`` — the answer this whole change exists for.
    """

    reachable: bool
    build_id: str = ""
    app_name: str = ""
    detail: str = ""
    #: Is the unreachability worth waiting out? (FND-2057)
    #:
    #: The three outcomes above say what was established. This says what to DO
    #: about the first of them, and the two must not be collapsed either.
    #:
    #: ``True`` — nothing answered: a read timeout, a connection fault, a 5xx.
    #: That is the ordinary shape of a deployment still reconciling onto the
    #: pod, or of a KEDA scale-to-zero cold start, and it is worth re-asking.
    #:
    #: ``False`` — the route ANSWERED, with a rejection (a 404 from an image
    #: whose SDK predates the route, say). Re-asking a 404 buys nothing but
    #: delay: it is a verdict, and waiting for it to change is how a wait meant
    #: to absorb a race turns into a hang on every app with an older pin. The
    #: 404-versus-timeout split is the whole point.
    transient: bool = False


@dataclass(frozen=True)
class InstallOutcome:
    """What an install actually did, for the step log and $GITHUB_OUTPUT."""

    version: str
    version_id: str = ""
    release_id: str = ""
    deployment_id: str = ""
    installed_version: str = ""
    release_status: str = ""
    skipped: bool = False
    #: LM's terminal verdict for the deployment, when one could be read.
    deployment_status: str = ""
    #: What the pod reported, when it reported anything.
    pod_build_id: str = ""
    #: The strongest layer this outcome was established at. See LAYER_*.
    verified_layer: str = LAYER_INSTALL_RECORD

    def as_outputs(self) -> dict[str, str]:
        return {
            "version": self.version,
            "version_id": self.version_id,
            "release_id": self.release_id,
            "deployment_id": self.deployment_id,
            "installed_version": self.installed_version,
            "release_status": self.release_status,
            "skipped": "true" if self.skipped else "false",
            "deployment_status": self.deployment_status,
            "pod_build_id": self.pod_build_id,
            "verified_layer": self.verified_layer,
        }


def _env(*names: str) -> str:
    """Return the first non-empty value among ``names``.

    Several names per credential so a call site does not have to re-interpolate a
    secret through a GitHub expression just to rename it. The e2e tenant
    resolver writes the leg's OAuth pair as ``SDR_CLIENT_ID`` /
    ``SDR_CLIENT_SECRET``, so
    those are accepted directly; the ``E2E_OAUTH_*`` names stay as the script's own
    generic contract for callers outside the e2e legs. Every hop a secret takes is
    a hop it can be mishandled on, so the fewer the better.
    """
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


#: A TOP-LEVEL ``app_id:`` line. Column-anchored deliberately: an indented
#: ``app_id`` belongs to some nested block (a per-entrypoint or per-package
#: stanza), and picking one of those up would install against the wrong app while
#: looking entirely successful. Optional quotes are stripped and a trailing
#: comment ignored.
_APP_ID_LINE_RE = re.compile(r"^app_id[ \t]*:[ \t]*[\"']?([^\"'#\s]+)", re.MULTILINE)


def _scan_app_id(text: str) -> str:
    """Read a top-level ``app_id`` without a YAML parser.

    Not a YAML implementation and not trying to be — it recognises exactly one
    scalar key at column zero, which is the shape ``atlan.yaml`` uses (the same
    field ``parse_atlan_yaml.py`` and the ``atlan`` CLI read). Anything it gets
    wrong is caught immediately: every caller passes the result through
    ``validate_app_id``, which requires a UUID, so a mis-scan is a loud error
    rather than a wrong-app install.
    """
    match = _APP_ID_LINE_RE.search(text)
    return match.group(1) if match else ""


def resolve_app_id(explicit: str) -> str:
    """Return *explicit* if set, else read ``app_id`` from ``atlan.yaml`` in cwd.

    Mirrors what the ``atlan`` CLI does (``resolveAppIDFromYaml``), and exists so a
    workflow step does not have to scrape another script's stdout to pass an id
    this one can read itself.

    PyYAML is used when importable and a one-line scan when it is not, because
    this module must not depend on the environment it happens to run in. It is
    otherwise stdlib-only, and the two call sites do not share an interpreter: the
    prepare-tenant job runs on the runner's system Python (PyYAML present), while
    the per-leg verify runs after ``uv sync`` has put a project venv on PATH
    (PyYAML absent unless the connector happens to depend on it). Requiring the
    package meant the version check — the last gate before pytest — died on an
    import in every e2e leg while working perfectly in the job before it.
    """
    if explicit.strip():
        return explicit.strip()

    path = Path("atlan.yaml")
    if not path.is_file():
        raise TenantAppError(
            "no --app-id given and no atlan.yaml in the working directory "
            f"({Path.cwd()}). Pass --app-id, or run from the app repo root."
        )
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # noqa: PLC0415 — lazy: preferred when the env happens to have it
    except ModuleNotFoundError:
        app_id = _scan_app_id(text)
    else:
        parsed = yaml.safe_load(text)
        app_id = parsed.get("app_id", "") if isinstance(parsed, dict) else ""
    if not str(app_id).strip():
        raise TenantAppError(
            "atlan.yaml has no app_id. The app has not been registered in the "
            "marketplace yet, so there is nothing to install or verify against."
        )
    return str(app_id).strip()


def _clients(base_url: str) -> tuple[TenantClient, TenantClient]:
    """Return ``(publish_client, read_client)``.

    Two clients because two credentials: publish authorises on the OAuth client,
    while the read routes are reachable with the API key. Falling the read client
    back to the OAuth token keeps the script usable when only the pair is wired.
    """
    token = mint_oauth_token(
        base_url,
        _env("E2E_OAUTH_CLIENT_ID", "SDR_CLIENT_ID"),
        _env("E2E_OAUTH_CLIENT_SECRET", "SDR_CLIENT_SECRET"),
    )
    publish_client = TenantClient(base_url=base_url, bearer=token)
    api_key = _env("ATLAN_API_KEY")
    read_client = (
        TenantClient(base_url=base_url, bearer=api_key) if api_key else publish_client
    )
    return publish_client, read_client


def _installed_version(client: TenantClient, app_id: str) -> str:
    """Return the version the tenant currently reports for ``app_id``.

    Empty means "not installed, or LM did not report a version" — the caller must
    treat those the same way: install. Distinguishing them would require LM to
    commit to a shape it has not.
    """
    return _read_install_record(client, app_id)[0]


def _read_install_record(
    client: TenantClient, app_id: str
) -> tuple[str, dict[str, object]]:
    """One ``/info`` read, returning ``(installed version, raw payload)``.

    Both halves come from one request because a caller that needs the payload as
    well as the version — ``verify``, which then looks up the deployment id in it
    — would otherwise fetch the same document twice and could see two different
    snapshots of a tenant another run is mutating.
    """
    response = client.get(APP_INFO_PATH.format(app_id=path_segment(app_id)))
    if not response.ok:
        # Not fatal: a 404 is the "never installed on this tenant" case, which
        # FND-31 requirement 2 says to install rather than fail on.
        print(
            f"::notice::app info returned HTTP {response.status} for {app_id} — "
            "treating as not installed"
        )
        return "", {}
    data = response.data()
    version = _extract_version(data) or resolve_version_via_catalog(data)
    if not version:
        # Readable payload, unreadable version: either nothing is installed, or
        # LM has an install record whose version field is a placeholder. Those
        # need different responses, and only the payload can tell them apart —
        # so print what it actually contains rather than leaving the caller to
        # infer from an empty string.
        _print_block(
            "app info (no version could be read)",
            "\n".join(describe_info(data)) or "<no identifying fields present>",
            _INFO_DIAGNOSTIC_MAX_LINES,
            "head",
        )
    return version, data


def _app_info(client: TenantClient, app_id: str) -> dict[str, object]:
    """Return the app's info payload, or ``{}`` when it cannot be read."""
    response = client.get(APP_INFO_PATH.format(app_id=path_segment(app_id)))
    return response.data() if response.ok else {}


# ---------------------------------------------------------------------------
# What the pod itself says (FND-1684)
# ---------------------------------------------------------------------------


def parse_pod_identity(payload: dict[str, object]) -> PodIdentity:
    """Read a build identity out of a configmap envelope.

    The handler serves the same shape as any other configmap — ``data.config``
    is a JSON string — with the parsed keys repeated beside it. Both are read,
    ``data`` first, so neither a client that only forwards ``config`` nor one
    that flattens it can make a reachable pod look unreachable.
    """
    data = payload.get("data")
    fields: dict[str, object] = dict(data) if isinstance(data, dict) else {}

    raw_config = fields.get("config")
    if isinstance(raw_config, str) and raw_config.strip():
        try:
            decoded = json.loads(raw_config)
        except json.JSONDecodeError:
            decoded = None
        if isinstance(decoded, dict):
            # The flattened keys win when both are present: they are what this
            # handler writes directly, and `config` is a re-encoding of them.
            fields = {**decoded, **fields}

    return PodIdentity(
        reachable=True,
        build_id=str(fields.get("build_id") or "").strip(),
        app_name=str(fields.get("app_name") or "").strip(),
    )


#: What ``--records-only`` answers instead of asking a pod (FND-5377): the
#: build-identity route reaches an app pod, never a host, so for a host there
#: is nothing to ask and the records decide.
RECORDS_ONLY_IDENTITY = PodIdentity(
    reachable=False,
    detail="--records-only: the build-identity route does not reach this app",
)


def read_pod_build_identity(client: TenantClient) -> PodIdentity:
    """Ask the running pod which build it is.

    ``/api/service/configmaps/<name>`` is Heracles proxying to the app pod's own
    ``GET /workflows/v1/configmap/{id}``, so unlike every other read in this file
    a 200 here comes from the POD rather than from a marketplace record. That is
    the whole point: the install record and the deployment record are both
    written by the install and never revisited, so a check that reads them can
    pass on a tenant the deployment never actually reached.

    Never raises. Every failure mode collapses to ``reachable=False`` carrying
    the reason, because the caller's decision is the same for all of them — fall
    back to the record layers and say so — and because a transport error here
    must not turn a leg red for a diagnostic the leg can do without.
    """
    path = CONFIGMAP_PATH.format(name=path_segment(BUILD_IDENTITY_CONFIGMAP_ID))
    try:
        response = client.get(path)
    except TenantApiError as exc:
        # No status line at all — DNS, connection, read timeout. Nothing
        # answered, so this may simply be too early. See PodIdentity.transient.
        return PodIdentity(reachable=False, detail=str(exc), transient=True)
    if not response.ok:
        return PodIdentity(
            reachable=False,
            detail=f"HTTP {response.status} from {path}",
            transient=response.status in _POD_TRANSIENT_STATUSES,
        )
    try:
        payload = response.data()
    except TenantApiError as exc:
        # A 200 whose body will not parse is the route answering, badly. That is
        # not a race and re-reading it is not going to fix it.
        return PodIdentity(reachable=False, detail=str(exc))
    return parse_pod_identity(payload)


def _progress(message: str) -> None:
    """Print one poll-progress line, flushed.

    Flushed explicitly because Python block-buffers stdout when it is not a TTY,
    and a GitHub Actions step's ``run:`` is a pipe. Without it a patient wait and
    a hung step produce the identical log — nothing — until the step ends, and
    the wait this file just gained is up to five minutes long.

    Only the new loop uses it. Making the whole module line-buffered at import
    would be the broader fix and is a bigger change than this one needs.
    """
    print(message, flush=True)


def await_pod_build_identity(
    client: TenantClient,
    wait_seconds: int = DEFAULT_POD_WAIT_SECONDS,
    on_progress: Callable[[str], None] | None = None,
) -> PodIdentity:
    """Ask the pod, and keep asking while the silence is worth waiting out.

    FND-2057. :func:`read_pod_build_identity` asks once, and one read lands in a
    window it cannot see the shape of: the install record flips the moment LM
    writes it, while the HelmRelease rollout that actually replaces the pod is
    still in flight, and the pod that will answer may not be running yet. A
    single read taken inside that window reports "the pod did not answer" and
    the caller falls back to the record layers — which is how a leg comes to
    announce, accurately and uselessly, that it verified at the INSTALL-RECORD
    layer and that *the pod itself was NOT asked*. The pod was asked. It was
    asked once, too early.

    So the read is repeated while, and only while, nothing is answering. A
    rejection — the 404 every image whose SDK predates the route returns — ends
    the loop on the first read, because it is an answer and no amount of waiting
    will change it. That split is what keeps this from adding minutes to every
    leg of every app still on an older pin: those pay one read, exactly as
    before.

    Never raises, for the same reason :func:`read_pod_build_identity` does not.
    """
    deadline = time.monotonic() + max(wait_seconds, 0)
    while True:
        identity = read_pod_build_identity(client)
        if not identity.transient or time.monotonic() >= deadline:
            return identity
        if on_progress is not None:
            on_progress(
                f"the app pod is not answering the build-identity route yet "
                f"({identity.detail}); the deployment is still reconciling onto "
                f"it. Retrying in {_POD_POLL_SECONDS}s"
            )
        time.sleep(_POD_POLL_SECONDS)


def _local_sdk_serves_build_identity() -> bool:
    """True when the SDK synced on THIS runner carries the build-identity route.

    Diagnostic only — it never decides pass or fail. What it buys is the
    difference between two unreadable-pod messages that need opposite next
    steps: an SDK too old to serve the route, versus a pod that is not running
    the build under test at all.

    It is not proof, and the message says so. The e2e action can pin the
    *harness* SDK independently of the connector's runtime pin
    (``harness-sdk-ref``), so a runner carrying the module does not by itself
    establish that the image under test carries it too.

    ``find_spec`` rather than an import: this module must stay importable on the
    runner's bare system Python, where ``install`` runs and no SDK exists.
    ``ModuleNotFoundError`` is what a missing PARENT package raises.
    """
    return any(_module_exists(module) for module in _BUILD_IDENTITY_MODULES)


def _module_exists(module: str) -> bool:
    """``find_spec(module) is not None``, with a missing parent package as False.

    Per module rather than around the whole scan: an SDK that predates
    ``application_sdk.common`` raises for the first path and must still be asked
    about the second.
    """
    try:
        import importlib.util  # noqa: PLC0415 — lazy: diagnostic-only, and this module must import on a bare interpreter

        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _report_unreadable_pod(identity: PodIdentity, waited: int = 0) -> None:
    level = "notice" if identity is RECORDS_ONLY_IDENTITY else "warning"
    print(f"::{level}::{_unreadable_pod_hint(identity, waited)}")


def _unreadable_pod_hint(identity: PodIdentity, waited: int = 0) -> str:
    """Explain an unreadable pod identity, and say what it does NOT establish.

    Args:
        identity: What the last read got back.
        waited: Seconds already spent re-asking, when the caller waited. Named
            in the message because the two silences need different next steps
            and only the elapsed time tells them apart: a 404 that came back on
            the first read is an SDK pin, and a route that stayed silent through
            a five-minute wait is a deployment problem. Without this, both
            printed the same sentence and the reader picked the wrong one — see
            FND-2057, where the run's own notice said the pod was not asked.
    """
    if identity is RECORDS_ONLY_IDENTITY:
        return (
            "The pod was not asked (--records-only): the build-identity route "
            "never reaches this app, so LM's records decide."
        )
    if identity.transient and waited > 0:
        return (
            f"The app pod never answered the build-identity route across {waited}s "
            f"of retries ({identity.detail}). Nothing answered — no status, no "
            "body — which is a pod that is not serving, not an image whose SDK "
            "predates the route: that returns a prompt 404. Look at the "
            "deployment: a rollout that never replaced the pod, a crash loop, or "
            "a cold start longer than the wait."
        )
    if identity.reachable:
        return (
            "The pod answered but reports no build identity, so the image it "
            "runs was built without the ATLAN_BUILD_ID stamp "
            "(.github/actions/build-app-image in application-sdk adds it). That "
            "is consistent with a correctly reconciled tenant AND with a stale "
            "one; it distinguishes neither."
        )
    carried = (
        " The SDK synced on this runner DOES carry the route, which makes "
        "'the pod is not running the build under test' the likelier of the two "
        "— though not proof, since the harness SDK can be pinned ahead of the "
        "connector's runtime pin (harness-sdk-ref)."
        if _local_sdk_serves_build_identity()
        else " The SDK synced on this runner does not carry the route either, "
        "so this is most likely a pin that predates it and closes on its own "
        "when the connector bumps."
    )
    return (
        f"The pod did not answer the build-identity route ({identity.detail}), "
        "so either the deployed image runs an SDK predating it, or the pod is "
        f"not the one this run deployed.{carried}"
    )


# ---------------------------------------------------------------------------
# What LM's deployment record says
# ---------------------------------------------------------------------------


def deployment_id_from_info(payload: dict[str, object], _depth: int = 0) -> str:
    """Find a deployment id in an ``/apps/{id}/info`` payload, or "".

    Same depth-bounded walk as :func:`_extract_version`, and for the same reason:
    LM nests the install state under ``installed`` and wraps payloads in ``data``
    inconsistently, and an unbounded walk over a self-referential payload would
    crash the step rather than degrade.

    "" is a normal outcome, not an error. LM does not commit to exposing a
    deployment id here, so the deployment layer is consulted when it can be and
    reported as unavailable when it cannot.
    """
    if _depth >= _WALK_MAX_DEPTH:
        return ""
    for key in _DEPLOYMENT_ID_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for nest in _VERSION_NESTS:
        inner = payload.get(nest)
        if isinstance(inner, dict):
            found = deployment_id_from_info(inner, _depth + 1)
            if found:
                return found
    return ""


def read_deployment_status(client: TenantClient, deployment_id: str) -> str:
    """Return LM's terminal verdict for one deployment, or "" when unreadable.

    A single read, not a poll: every caller here is asking about a deployment
    that already reached a terminal state, so there is nothing to wait for.
    :func:`_poll_deployment` remains the one that waits.
    """
    if not deployment_id:
        return ""
    try:
        response = client.get(
            DEPLOYMENT_PATH.format(deployment_id=path_segment(deployment_id))
        )
    except TenantApiError as exc:
        print(f"::warning::deployment status read failed for {deployment_id}: {exc}")
        return ""
    if not response.ok:
        print(
            f"::warning::deployment status read returned HTTP {response.status} "
            f"for {deployment_id}"
        )
        return ""
    return str(response.data().get("deployment_status") or "")


def _registered_source_repo(info: dict[str, object], _depth: int = 0) -> str:
    """Return the repo GM has on file for this app, or "" if it has none.

    GM's version-create guard is exactly (``global-marketplace``,
    ``core/app/service.py``)::

        if repo:                          # sets, or UPDATES, app.source_repo
            ...
        elif app.source_repo:             # no repo sent, but app is CI/CD-managed
            raise "This app's versions are managed by CI/CD..."

    So an app that has a ``source_repo`` rejects any version-create that omits
    ``repo``. Echoing GM's own value back would take neither the "set" nor the
    "update" branch — but **LM does not expose it**, so this almost always returns
    "" in practice and the caller has to supply the repo instead.

    Kept anyway, for two reasons: it costs one dict walk on a payload already
    fetched, and if LM ever surfaces the field the mismatch guard in
    :func:`_resolve_repo_url` starts catching a wrong ``--repo-url`` instead of
    merely warning about it. Verified against LM's router: ``/apps/{id}/info``
    returns ``{app_id, catalog, installed}`` and neither sub-object carries
    ``source_repo`` today.
    """
    if _depth >= _WALK_MAX_DEPTH:
        return ""
    for key in ("source_repo", "sourceRepo"):
        value = info.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for nest in ("app", "catalog", "data"):
        inner = info.get(nest)
        if isinstance(inner, dict):
            found = _registered_source_repo(inner, _depth + 1)
            if found:
                return found
    return ""


def _normalize_repo_url(value: str) -> str:
    """Canonicalize a repo URL for *comparison only* — never for sending.

    GitHub repo URLs are case-insensitive and may carry a trailing ``/`` or
    ``.git``. Two spellings of the same repo must not trip the mismatch guard
    (the GM-registered value is always what gets sent, so normalization here
    only decides whether to refuse, never what to publish).
    """
    normalized = value.strip().lower().rstrip("/")
    if normalized.endswith(".git"):
        normalized = normalized[: -len(".git")]
    return normalized.rstrip("/")


def _resolve_repo_url(registered: str, supplied: str) -> str:
    """Decide which ``repo`` to send, refusing to rewrite an app's provenance.

    GM does not merely validate ``repo`` — on a mismatch within the same GitHub
    org it **updates** ``app.source_repo`` to whatever was sent. So passing the
    repo of whichever CI happens to be running (rather than the app's own) would
    silently repoint the app's provenance and break the real CI/CD publish
    gating. That is a destructive side effect of a call that looks read-ish, so a
    disagreement is an error here rather than something to resolve by guessing.
    """
    registered, supplied = registered.strip(), supplied.strip()
    if (
        registered
        and supplied
        and _normalize_repo_url(registered) != _normalize_repo_url(supplied)
    ):
        raise TenantAppError(
            f"refusing to publish: GM has this app's source_repo as {registered!r} "
            f"but --repo-url is {supplied!r}. GM would UPDATE the app's "
            "source_repo to the supplied value (it only blocks cross-org "
            "changes), silently repointing the app's provenance and breaking its "
            "real CI/CD publish gating. Pass the app's own repo, or omit "
            "--repo-url and let the registered value be echoed back."
        )
    if not registered and not supplied:
        raise TenantAppError(
            "cannot publish without a repo: GM refuses a version-create that "
            "omits `repo` for any app that has a source_repo on file, which is "
            "every first-party app. LM's /apps/<id>/info does not expose the "
            "registered value, so it has to be supplied — pass --repo-url with "
            "the APP'S OWN repo (e.g. https://github.com/atlanhq/atlan-<x>-app).\n"
            "It must be the app's repo, NOT the repo whose CI is running: GM "
            "only blocks CROSS-ORG source_repo changes, so a same-org value is "
            "silently applied and would repoint the app's provenance."
        )
    # Send the registered value when present — byte-for-byte what GM has on
    # file — so the publish can neither trip the CI/CD guard nor rewrite
    # provenance. Normalization above only decided *whether* to refuse.
    return registered or supplied


def _repo_from_image(image: str) -> str:
    """Best-effort guess of the app's GitHub repo from its image reference.

    ``ghcr.io/atlanhq/atlan-openapi-app:tag`` -> ``https://github.com/atlanhq/atlan-openapi-app``.

    A cross-check only, never a source. The convention (GHCR image name == repo
    name) holds across the connector fleet but is a convention, not a guarantee,
    so a disagreement fails closed only for ``ghcr.io`` references — the
    confirmed e2e registry, where the convention does hold — and warns otherwise,
    so a legitimate exception off GHCR can still publish. It exists because the
    one destructive mistake available here is passing the wrong repo, and that
    mistake is usually visible in exactly this comparison.
    """
    ref = image.split("@", 1)[0]
    path = ref.rsplit(":", 1)[0] if ":" in ref.rsplit("/", 1)[-1] else ref
    parts = [p for p in path.split("/") if p]
    if len(parts) < 3 or "." not in parts[0]:
        return ""
    return f"https://github.com/{parts[1]}/{parts[-1]}"


def _is_ghcr_image(image: str) -> bool:
    """True when the image reference is on GHCR, the confirmed e2e registry.

    Compared on the host with any explicit port stripped (``ghcr.io:443/...`` is
    still a GHCR reference), and case-insensitively — the fail-closed mismatch
    guard keys on this, so the one spelling variant that would otherwise slip
    into the warn-only path must not.
    """
    ref = image.split("@", 1)[0]
    authority = ref.split("/", 1)[0]
    return authority.rsplit(":", 1)[0].lower() == "ghcr.io"


#: How deep the recursive payload walks below may descend. Both LM walks start
#: at depth 0 and their nest lists are one level long, so real payloads never go
#: past depth 1; the bound exists so a pathological (deeply nested or, via
#: ``data``, self-referential) payload degrades to "" — which the callers already
#: treat as "field absent" — instead of crashing the step with a RecursionError
#: traceback. The nests walked are exactly the keys a JSON wrapper envelope uses
#: for self-similar nesting, so an unbounded walk is not theoretical.
_WALK_MAX_DEPTH = 3


def _extract_version(payload: dict[str, object], _depth: int = 0) -> str:
    """Pull the installed version out of an ``/apps/{id}/info`` payload.

    Searches the nests BEFORE the top-level keys. LM's envelope carries the
    installed state under ``installed``, while the sibling ``catalog`` block
    describes the app in general — so a top-level-first search risks reading a
    catalogue-level version and reporting it as what the tenant is running, which
    would make the version check pass against the wrong thing. Recursion is
    depth-bounded (see ``_WALK_MAX_DEPTH``).
    """
    if _depth >= _WALK_MAX_DEPTH:
        return ""
    for nest in _VERSION_NESTS:
        inner = payload.get(nest)
        if isinstance(inner, dict):
            found = _extract_version(inner, _depth + 1)
            if found:
                return found
    for key in _VERSION_KEYS:
        value = payload.get(key)
        if not isinstance(value, str):
            continue
        found = value.strip()
        # A placeholder is not a version. Returning it would satisfy "we read
        # something" and then fail the comparison as if the tenant ran a version
        # called "unknown" — see _PLACEHOLDER_VERSIONS.
        if found and found.lower() not in _PLACEHOLDER_VERSIONS:
            return found
    return ""


def resolve_version_via_catalog(payload: dict[str, object]) -> str:
    """Return the installed version string, resolved through the catalog by UUID.

    LM's ``version_text`` is optional (see :data:`_PLACEHOLDER_VERSIONS`), but the
    UUID beside it is not, and the same payload carries the catalog entry that
    names it. From a live azure tenant whose ``version_text`` was ``unknown``::

        catalog.app_version.version_id = '019fdc06-dbe3-7992-93a0-1791575164b3'
        catalog.app_version.version    = 'sdr-test-1024d47f'
        installed.version_id           = '019fdc06-dbe3-7992-93a0-1791575164b3'

    Matching UUIDs make this exact identity rather than inference: the catalog
    says which version that UUID *is*, and the install record says that UUID is
    what is installed.

    **Only when they match.** ``/apps/{id}/info`` calls ``get_app_info(app_id)``
    with no version argument, so ``catalog`` describes the LATEST version, which
    is not necessarily the installed one. Reading its string whenever
    ``version_text`` is missing would report the newest version as installed —
    a silent wrong-version pass, which is the single failure FND-31 exists to
    prevent. A mismatch returns "" so the caller fails as unverifiable.
    """
    installed = payload.get("installed")
    catalog = payload.get("catalog")
    if not isinstance(installed, dict) or not isinstance(catalog, dict):
        return ""
    app_version = catalog.get("app_version")
    if not isinstance(app_version, dict):
        return ""

    installed_id = str(installed.get("version_id") or "").strip()
    catalog_id = str(app_version.get("version_id") or "").strip()
    if not installed_id or installed_id != catalog_id:
        return ""

    version = str(app_version.get("version") or "").strip()
    if not version or version.lower() in _PLACEHOLDER_VERSIONS:
        return ""
    print(
        "::notice::tenant reports version_text="
        f"{json.dumps(str(installed.get('version_text')))}, "
        f"resolved to '{version}' via catalog version_id={installed_id}. LM only "
        "populates version_text from an optional Atlas attribute; the UUID is the "
        "reliable identifier."
    )
    return version


def describe_info(payload: dict[str, object], _depth: int = 0) -> list[str]:
    """Return ``path = value`` lines for the identifying fields in an info payload.

    Printed when the version cannot be read, so the next step is decided from what
    the tenant actually returned rather than from a guess about its shape. Scoped
    to :data:`_INFO_DIAGNOSTIC_FIELDS` rather than dumping the payload: ``config``
    and ``app_configs`` are whole YAML/JSON documents, and burying six useful
    identifiers in them is how the last diagnostic gap happened.
    """
    if _depth >= _WALK_MAX_DEPTH:
        return []
    lines: list[str] = []
    for key, value in payload.items():
        if isinstance(value, dict):
            lines.extend(
                f"{key}.{nested}" for nested in describe_info(value, _depth + 1)
            )
        elif key in _INFO_DIAGNOSTIC_FIELDS and value not in (None, ""):
            lines.append(f"{key} = {value!r}")
    return lines


#: Cap on rendered response bodies in error messages. The token-mint path
#: withholds bodies entirely because they can echo request parameters; the
#: publish/install routes render a bounded prefix instead — enough of a live
#: tenant error page to diagnose a 4xx, not enough to dump a verbose framework
#: page (or anything auth-adjacent it carries) into the CI log unredacted.
_ERROR_BODY_CHARS = 2000


def _render_body(body: object) -> str:
    """Render a response body for an error message, length-bounded."""
    rendered = repr(body)
    if len(rendered) > _ERROR_BODY_CHARS:
        rendered = f"{rendered[:_ERROR_BODY_CHARS]}…(truncated)"
    return rendered


def _looks_like_cicd_managed(response: Response) -> bool:
    """True when a failed publish is GM's CI/CD-managed version guard.

    Matched on the rendered body: Heracles wraps GM's 409 inside its own 400, so
    the status alone does not identify it.
    """
    rendered = json.dumps(response.body).lower() if response.body else ""
    return "managed by ci/cd" in rendered or "cicd_managed" in rendered


#: Heracles' wording when its own call to the marketplace service did not come
#: back. It arrives as HTTP 400 with ``code 1000`` / "Please check your request
#: parameters" — i.e. Heracles reports an upstream that never answered *as if*
#: the caller had sent a bad payload — so neither the status nor the top-level
#: ``error`` distinguishes it from a real rejection. This message is the only
#: field that does.
_UPSTREAM_UNREACHABLE_MARKER = "error getting response from marketplace service"


def _looks_like_upstream_unreachable(response: Response) -> bool:
    """True when Heracles is saying the marketplace service did not answer *it*.

    Matched on the message text and deliberately not on the status. The status is
    400, indistinguishable from a genuine payload rejection, and treating every
    publish 400 as transient would make a real bad request wait out the whole
    retry budget before failing with the same error.

    Fails closed: if Heracles rewords this, the match stops firing and a publish
    is fatal on its first response again — today's behaviour, not a new one. That
    is the right direction to fail in, and the reason this is not widened to
    something loose like "marketplace" or "not reach".
    """
    rendered = json.dumps(response.body).lower() if response.body else ""
    return _UPSTREAM_UNREACHABLE_MARKER in rendered


def _publish_is_retryable(response: Response) -> bool:
    """True when a failed publish is worth sending again.

    The split is between "the marketplace service could not answer" and "the
    marketplace service answered, and the answer was no". Only the first
    self-heals; retrying the second just delays a failure that was already
    correct — and on the credential and provenance rejections it delays the one
    error a human actually needs to read.
    """
    # Credentials do not come good on a retry, and 401/403 already carries the
    # which-of-two-credentials hint. Checked before the marker so a reworded
    # upstream can never drag an auth failure into the retry loop.
    if response.status in (401, 403):
        return False
    if response.status == 429 or response.status >= 500:
        return True
    return _looks_like_upstream_unreachable(response)


def _wait_before_shared_retry(
    action: str, attempt: int, deadline: float, why: str
) -> None:
    """Sleep out one shared-service retry gap, never past ``deadline``.

    ``action`` names the call being retried ("marketplace publish", "install"),
    so the two callers read differently in the log while spacing themselves the
    same way — they are waiting on the same degraded service.
    """
    jitter = random.uniform(0, _SHARED_RETRY_JITTER_SECONDS)  # noqa: S311 — spacing retries across a fan-out, not a security decision
    remaining = deadline - time.monotonic()
    gap = max(0.0, min(_SHARED_RETRY_POLL_SECONDS + jitter, remaining))
    print(
        f"::warning::{action} attempt {attempt} failed ({why}); the "
        f"marketplace service is a shared dependency and this is its transient "
        f"shape — retrying in {gap:.0f}s, {max(0.0, remaining):.0f}s of budget left"
    )
    time.sleep(gap)


def _looks_like_scan_gate_text(text: str) -> bool:
    """Scan-gate detection over a plain message string.

    LM reports its outcome in the body rather than the HTTP status, so the
    install path matches on the message while the publish path still matches on
    a whole response.
    """
    lowered = text.lower()
    return any(
        marker in lowered
        for marker in (_SCAN_PENDING, _SCAN_FAILED, "scan", "not active", "draft")
    )


def _release_status(client: TenantClient, app_id: str, release_id: str) -> str:
    """Return GM's release status, or "" when it cannot be read.

    Informational only — nothing gates on it. It is reported so the first live
    run answers whether an install of a ``scan_pending`` release is accepted.
    """
    if not release_id:
        return ""
    response = client.get(
        RELEASE_SCAN_PATH.format(
            app_id=path_segment(app_id), release_id=path_segment(release_id)
        )
    )
    if not response.ok:
        return ""
    status = response.data().get("status")
    return status.strip() if isinstance(status, str) else ""


def _wait_for_scan(
    client: TenantClient, app_id: str, release_id: str, budget: int
) -> str:
    """Poll the release scan until it leaves ``scan_pending`` or the budget ends.

    Only called when ``--scan-wait-seconds`` is non-zero, i.e. when an operator
    has deliberately opted back into waiting.
    """
    deadline = time.monotonic() + budget
    status = _release_status(client, app_id, release_id)
    while status == _SCAN_PENDING and time.monotonic() < deadline:
        time.sleep(_SCAN_POLL_SECONDS)
        status = _release_status(client, app_id, release_id)
    return status


def _publish(
    client: TenantClient,
    request: PublishRequest,
    *,
    retry_seconds: int = 0,
) -> tuple[str, str]:
    """Register the version. Returns ``(version_id, release_id)``.

    Retries only the half of the failure space that self-heals — see
    :func:`_publish_is_retryable` for the split, and the module docstring for the
    outage that made it necessary. A transport-level failure (the read timeout
    Heracles produces when the marketplace service hangs rather than answers) is
    retried on the same budget: it is the client-side view of the same fault.

    On re-sending after an ambiguous failure
    ----------------------------------------
    A retry cannot know whether the attempt it is replacing reached GM, so this
    can re-register a version GM already has. That is a deliberate trade rather
    than an oversight, and it is cheap here for two specific reasons:

    * The version string is the image tag, so a retry re-registers *the same*
      version rather than a second, differently-named one.
    * The registration is ``allowed_tenants``-scoped to one e2e tenant, so the
      worst case is a duplicate row GM will never surface to a real tenant.

    Weighed against a fault that redded four connector PRs inside eight minutes,
    a duplicate row on a test tenant is the cheaper failure. If a retry does come
    back rejected because the version already exists, the error below says which
    attempt it was on, so that reads as what it is rather than as a mystery.
    """
    try:
        body = build(request)
    except PublishBodyError as exc:
        raise TenantAppError(str(exc)) from exc

    deadline = time.monotonic() + max(retry_seconds, 0)
    attempt = 0
    while True:
        attempt += 1
        try:
            response = client.post(PUBLISH_PATH, body=body)
        except TenantApiError as exc:
            # Transport-level, so there is no status to branch on and
            # _publish_is_retryable never sees it. Retried anyway: the tenant
            # resolved and was reachable minutes ago in this same job, so a
            # timeout here is the service hanging, not a misconfigured base URL.
            if time.monotonic() >= deadline:
                raise TenantAppError(
                    f"marketplace publish never completed — {attempt} attempt(s) "
                    f"over a {retry_seconds}s budget, none of which got a response. "
                    f"Last: {exc}"
                ) from exc
            _wait_before_shared_retry(
                "marketplace publish", attempt, deadline, str(exc)
            )
            continue

        if response.ok:
            break
        if _publish_is_retryable(response) and time.monotonic() < deadline:
            _wait_before_shared_retry(
                "marketplace publish",
                attempt,
                deadline,
                f"HTTP {response.status} {_render_body(response.body)}",
            )
            continue

        # 401/403 here is the credential question: publish authorises on the
        # OAuth client, so name that explicitly rather than leaving an operator
        # to guess which of two credentials was rejected.
        hint = ""
        if response.status in (401, 403):
            hint = (
                " Publish authorises on the OAuth client pair "
                "(E2E_OAUTH_CLIENT_ID/SECRET), not on ATLAN_API_KEY — check that "
                f"pair. Token realm roles: {client.token_roles() or 'none visible'}."
            )
        elif _looks_like_cicd_managed(response):
            # GM rejects a version-create that omits `repo` when the app has a
            # source_repo on file. Reaching here means the echo-back above found
            # nothing, so say which read failed rather than restating GM's
            # message, which points at atlan.yaml and is misleading here.
            hint = (
                " GM refuses a version-create without `repo` for an app that has "
                "a source_repo on file. This normally self-resolves by echoing "
                "GM's registered source_repo back, so reaching this means "
                "/marketplace/apps/<id>/info did not expose it — check that read, "
                "or pass --repo-url with the APP'S OWN repo (not the repo whose "
                "CI is running: GM would repoint the app's provenance to it)."
            )
        elif _looks_like_upstream_unreachable(response):
            # Retryable in shape, so getting here means the budget ran out. Say
            # that, because the body claims a bad request and an operator who
            # takes it at face value goes looking at the payload for a fault that
            # is not in it.
            hint = (
                f" The body says 'check your request parameters', but this is "
                f"Heracles reporting that the marketplace service did not answer "
                f"IT — the payload is not the problem. Retried for {retry_seconds}s "
                "and it stayed down, so this is an outage to raise rather than a "
                "run to re-trigger."
            )
        elif attempt > 1:
            hint = (
                f" This was attempt {attempt}; an earlier attempt may have reached "
                "GM before its response was lost, so a rejection naming an "
                "existing version means the registration landed and only the "
                "answer went missing."
            )
        raise TenantAppError(
            f"marketplace publish failed with HTTP {response.status}.{hint}\n"
            f"response={_render_body(response.body)}"
        )

    data = response.data()
    version_id = str(data.get("version_id") or "")
    release_id = str(data.get("release_id") or "")
    if not version_id:
        raise TenantAppError(
            f"publish returned no version_id (keys: {sorted(data)}); cannot install"
        )
    return version_id, release_id


@dataclass(frozen=True)
class _InstallReply:
    """LM's install response, whose HTTP status is not the whole story.

    ``POST /tenant/default/apps/{id}/install`` answers **HTTP 200 with an
    error-shaped envelope** for its two non-deploying outcomes
    (``atlan-local-marketplace-app``, ``marketplace_api/v1/router.py``)::

        {"status": "error",   "message": "App with ID '…' not found: …", "status_code": 404}
        {"status": "success", "message": "App already installed",        "status_code": 200}

    So ``response.ok`` alone would read a 404 as a success. The in-body
    ``status_code`` is authoritative and is what this parses.
    """

    http_status: int
    status: str
    status_code: int
    message: str
    deployment_id: str
    rendered_body: str

    @classmethod
    def parse(cls, response: Response) -> _InstallReply:
        data = response.data() if isinstance(response.body, dict) else {}
        raw_code = data.get("status_code")
        # `message` is LM's 200-envelope field; `detail` is what Heracles/FastAPI
        # put on a real HTTP error. Both have to be read, or a genuine 4xx loses
        # its text and the failure stops being self-explaining.
        message = str(data.get("message") or data.get("detail") or "").strip()
        return cls(
            http_status=response.status,
            status=str(data.get("status") or "").strip().lower(),
            # Fall back to the HTTP status when LM omits its own.
            status_code=raw_code if isinstance(raw_code, int) else response.status,
            message=message,
            deployment_id=str(data.get("deployment_id") or ""),
            rendered_body=_render_body(response.body),
        )

    @property
    def failed(self) -> bool:
        return self.status == "error" or self.status_code >= 400 or not self.http_ok

    @property
    def http_ok(self) -> bool:
        return 200 <= self.http_status < 300

    @property
    def not_found(self) -> bool:
        """The release is not resolvable in LM's tenant-catalog snapshot yet."""
        return self.status_code == 404 or "not found" in self.message.lower()

    @property
    def already_installed(self) -> bool:
        return not self.failed and "already installed" in self.message.lower()

    @property
    def transient(self) -> bool:
        """True when LM could not answer, rather than answered "no".

        The same split :func:`_publish_is_retryable` draws, read off the
        authoritative in-body ``status_code`` (which falls back to the HTTP
        status when LM omits its own, so a bare 502 from Heracles matches too).

        401/403 are excluded by construction: a credential does not come good on
        a retry, and burning the budget on it buries the one error a human needs
        to read. 404 is excluded the same way and handled by :attr:`not_found`,
        whose wait is tenant-local and unjittered.
        """
        return self.status_code == 429 or self.status_code >= 500


def _install(
    client: TenantClient,
    app_id: str,
    version_id: str,
    scan_hint: str,
    *,
    retry_seconds: int,
) -> str:
    """Trigger the install, tolerating LM's catalog-snapshot lag.

    Returns the deployment id, or "" when LM reports the app is already
    installed (it does not start a deployment, so there is nothing to poll).

    The retry exists because a freshly published release is not immediately
    installable, which LM documents against this very route: a release created
    via ``POST /publish`` starts ``scan_pending`` and is excluded from GM's tenant
    catalog, the publish-time refresh runs while it is still ``scan_pending``, and
    it therefore does not enter LM's snapshot until the next scheduled sync
    (~5 min). LM refreshes once inline on a miss, but that refresh can itself race
    the flip to ``active``.

    Waiting on GM's release status is NOT sufficient: the first run to get this
    far read ``active`` from GM and the install still missed, because what install
    resolves against is LM's snapshot, not GM.
    """
    deadline = time.monotonic() + max(retry_seconds, 0)
    attempt = 0
    while True:
        attempt += 1
        reply = _InstallReply.parse(
            client.post(
                INSTALL_PATH.format(app_id=path_segment(app_id)),
                body={"version_id": version_id, "force_install": True},
            )
        )

        if reply.already_installed:
            print(f"LM reports the app already installed: {reply.message}")
            return ""

        if not reply.failed and reply.deployment_id:
            return reply.deployment_id

        if not reply.failed:
            raise TenantAppError(
                "install reported success but carried no deployment_id, so the "
                f"deployment cannot be polled. message={reply.message!r} "
                f"status={reply.status!r} status_code={reply.status_code}"
            )

        # Retryable: LM cannot see the release yet.
        if reply.not_found and time.monotonic() < deadline:
            remaining = int(deadline - time.monotonic())
            print(
                f"attempt {attempt}: LM cannot resolve the release yet "
                f"({reply.message or 'not found'}) — its catalog snapshot lags a "
                f"fresh publish by up to ~5 min; retrying for {remaining}s"
            )
            time.sleep(_INSTALL_RETRY_POLL_SECONDS)
            continue

        # Retryable: the shared marketplace service is degraded (FND-2429).
        # Spends the deadline the catalog-lag branch already has rather than
        # adding a second budget: every caller's job `timeout-minutes` is
        # asserted against the sum of the waits this script can spend, so a new
        # budget would have to raise all of those ceilings to buy a wait the
        # existing one already covers.
        if reply.transient and time.monotonic() < deadline:
            _wait_before_shared_retry(
                "install",
                attempt,
                deadline,
                f"status_code={reply.status_code} {reply.message or reply.rendered_body}",
            )
            continue

        hint = ""
        if reply.transient:
            hint = (
                " That is LM failing to answer rather than refusing: the "
                "marketplace service is shared across the whole e2e fan-out and "
                "degrades for everyone at once. The retry budget "
                "(--install-retry-seconds) was spent without it recovering, so "
                "this is an outage to check, not an app change to fix."
            )
        elif reply.not_found:
            hint = (
                " LM never saw the release. Its tenant-catalog snapshot excludes a "
                "release while it is scan_pending and only picks it up on the next "
                "scheduled sync (~5 min), so a fresh publish is not immediately "
                "installable. Raise --install-retry-seconds if the sync is slower "
                "than the current budget."
                + (f" GM release status was {scan_hint!r}." if scan_hint else "")
            )
        elif _looks_like_scan_gate_text(reply.message):
            hint = (
                " This looks like GM's release-scan gate. e2e deliberately does "
                "not wait for the scan (a base-image CVE must not red an unrelated "
                "PR); re-run with --scan-wait-seconds set if it is required."
            )
        raise TenantAppError(
            f"install failed after {attempt} attempt(s): "
            f"status={reply.status!r} status_code={reply.status_code} "
            f"message={reply.message!r} (HTTP {reply.http_status}).{hint}\n"
            f"response={reply.rendered_body}"
        )


def _poll_deployment(client: TenantClient, deployment_id: str, timeout: int) -> None:
    """Wait for the deployment to reach a terminal state.

    A timeout is a failure, not a pass-with-a-warning: an install that was
    accepted but never reconciled is exactly the silent-wrong-version failure
    this whole change exists to remove.
    """
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        response = client.get(
            DEPLOYMENT_PATH.format(deployment_id=path_segment(deployment_id))
        )
        if response.ok:
            status = str(response.data().get("deployment_status") or "")
            if status != last:
                print(f"deployment {deployment_id}: {status or '<no status>'}")
                last = status
            if status == _SUCCEEDED:
                return
            if status == _FAILED:
                message = response.data().get("message")
                # A distinct type, because the caller treats this differently
                # from a timeout: LM's verdict is namespace-scoped and can be
                # about somebody else's pod (see DeploymentFailed).
                raise DeploymentFailed(
                    f"deployment {deployment_id} FAILED"
                    + (f": {message}" if message else "")
                )
        else:
            # Transient: keep polling rather than failing on one bad read.
            print(
                f"::warning::deployment status read returned HTTP {response.status}; retrying"
            )
        time.sleep(_DEPLOY_POLL_SECONDS)
    raise TenantAppError(
        f"deployment {deployment_id} did not reach a terminal state within "
        f"{timeout}s (last status: {last or 'none'}). Not treating this as "
        "installed — an accepted-but-unreconciled deploy is the silent "
        "wrong-version failure this check exists to catch."
    )


def _print_block(title: str, text: str, max_lines: int, keep: str = "tail") -> None:
    """Print one diagnostic section as real multi-line text.

    Two things this does that a ``json.dumps`` of the whole payload does not: the
    newlines are newlines (kubectl output rendered as one line of ``\\n`` escapes
    is not readable in a CI log), and an over-long section says how much it
    dropped and from which end, rather than stopping mid-word.
    """
    lines = text.rstrip().splitlines()
    if not lines:
        return
    note = ""
    if len(lines) > max_lines:
        note = f" (showing {keep} {max_lines} of {len(lines)} lines)"
        lines = lines[-max_lines:] if keep == "tail" else lines[:max_lines]
    print(f"--- {title}{note} ---")
    for line in lines:
        print(line)


def _hint_platform_mismatch(text: str) -> None:
    """Name the multi-arch cause when the diagnostics carry its signature.

    This is the single most expensive misdiagnosis in FND-31: the image was
    amd64-only, the tenant node was not, and the pull failure read as a pruned
    tag for three runs. The registry's own wording is unambiguous, so when it
    appears the cause is stated outright rather than left to be inferred again.
    """
    lowered = text.lower()
    if not any(marker in lowered for marker in _PLATFORM_MISMATCH_MARKERS):
        return
    print(
        "::error::the tenant could not pull the image because it has no variant "
        "for that node's architecture — the events above say so. The image must "
        "be multi-arch: build-app-image takes a `platforms` input, and the "
        "install path passes linux/amd64,linux/arm64 (amd64 is still needed, the "
        "per-leg worker runs on the runner). A single-arch image publishes, "
        "installs, and only fails here."
    )


def failing_images(diagnostics: str) -> list[str]:
    """Return the image references named by pull-failure lines, in order seen.

    Kubernetes phrases these as ``Failed to pull image "<ref>": …`` and
    ``Back-off pulling image "<ref>"``, both of which carry the ref in quotes. Only
    failure lines are read: a ``Successfully pulled image "<ref>"`` line names an
    image that is fine, and counting it would invert the conclusion.
    """
    found: list[str] = []
    for line in diagnostics.splitlines():
        lowered = line.lower()
        if not any(marker in lowered for marker in _PULL_FAILURE_MARKERS):
            continue
        for ref in _QUOTED_IMAGE_RE.findall(line):
            if ref not in found:
                found.append(ref)
    return found


def _image_repository(reference: str) -> str:
    """Return the part of an image reference before any ``@digest`` or ``:tag``.

    Two references in the same repository are the same image at different
    resolutions. ``reference.split("@")[0].rsplit(":", 1)[0]`` cannot express
    that: an UNtagged reference ends in a colon-free final segment, and rsplit
    would mistake that segment for a tag and cut it off — the safe direction of
    a misread here is treating too MUCH as the same image, never less, so the
    last colon only counts when a tag follows it.
    """
    reference = reference.strip().split("@", 1)[0]
    # The last colon is a tag separator only when it sits in the FINAL
    # slash-segment (the heuristic `_repo_from_image` already uses): in
    # ``ghcr.io:5000/org/repo`` the colon is the registry's port, and cutting
    # there reads the repository as bare ``ghcr.io`` — which can read OUR
    # failing image as foreign, the misread this module must never make.
    if ":" not in reference.rsplit("/", 1)[-1]:
        return reference
    return reference.rpartition(":")[0]


def _image_tag(reference: str) -> str:
    """Return the tag of an image reference, or "" when it carries none.

    Digest-free first: ``repo:tag@sha256:…`` and ``repo@sha256:…`` both lose the
    digest so only the ``repo[:tag]`` form is left. Then the last colon counts
    only when a tag follows it — on a colon-free reference ``rpartition`` hands
    back the whole string, which would read the repository AS the tag.
    """
    reference = _PINNED_IMAGE_RE.sub("", reference.strip())
    # Same final-segment rule as `_image_repository`: a colon left of the last
    # slash is a registry port (``ghcr.io:5000/org/repo``), not a tag, and
    # reading ``5000/org/repo`` as the tag breaks the same-repository compare.
    if ":" not in reference.rsplit("/", 1)[-1]:
        return ""
    head, sep, tag = reference.rpartition(":")
    return tag if sep and head else ""


def _is_our_image(reference: str, ours: str) -> bool:
    """Is *reference* the image under test, as far as can be proven?

    Deliberately biased toward YES. Kubelet and the pod spec can each name the
    same image in a different resolution — ``repo:tag``, ``repo@sha256:…``,
    ``repo:tag@sha256:…`` — and every caller of this uses "not ours" to excuse
    something. So a reference counts as ours whenever it shares our repository
    and its tag is ours, a digest, or absent; only a different repository, or a
    resolvably different tag of ours, is somebody else's.
    """
    if _image_repository(reference) != _image_repository(ours):
        return False
    reference_tag = _image_tag(reference)
    ours_tag = _image_tag(ours)
    return not reference_tag or not ours_tag or reference_tag == ours_tag


def foreign_failure(diagnostics: str, image: str) -> list[str]:
    """Return failing images that are NOT *image*, or [] if ours is among them.

    An empty list means "do not second-guess LM": either nothing identifiable is
    failing, or our own image is one of the things failing. Only when every
    failing image is provably a different version does the caller get to treat
    the verdict as being about somebody else's pod.

    Proven-different, not string-different: kubelet can report a pull failure
    pinned (``…@sha256:…``, optionally with the tag in front) while ``--image``
    arrives as a tag, and exact-equality reads that failure of OUR image as
    foreign — the one misread this override must never make. So a failing
    reference counts as ours whenever it shares our repository and its tag is
    ours, a digest, or absent; only a different repository, or a resolvably
    different tag of ours, is foreign.
    """
    failing = failing_images(diagnostics)
    if not failing:
        return []
    ours = image.strip()
    if any(_is_our_image(ref, ours) for ref in failing):
        return []  # same repository and tag, digest-pinned, or untagged
    return failing


@dataclass
class PodContainer:
    """One container's state, as ``kubectl describe pod`` reports it."""

    name: str
    init: bool
    image: str = ""
    state: str = ""
    reason: str = ""
    exit_code: str = ""
    last_state: str = ""
    last_reason: str = ""
    last_exit_code: str = ""
    ready: bool = False


@dataclass
class PodStatus:
    """One pod block from ``pod_describe``.

    ``lines`` is the block's own text, kept so the diagnostics can be re-rendered
    per pod instead of under one budget shared across every pod in the namespace.
    """

    name: str
    reason: str = ""
    phase: str = ""
    containers: list[PodContainer] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)


def parse_pod_describe(text: str) -> list[PodStatus]:
    """Split ``pod_describe`` into pods and their containers.

    Tolerant by construction: it is handed the whole diagnostics blob, most of
    which is events and logs, so anything that does not match the indentation
    schema is simply not a container. Lines before the first pod block are
    returned as a nameless leading ``PodStatus`` rather than dropped — the
    renderer prints everything it is given or the truncation this replaces is
    just moved somewhere else.
    """
    pods: list[PodStatus] = []
    pod: PodStatus | None = None
    init_section: bool | None = None
    container: PodContainer | None = None
    # Which of ``State:`` / ``Last State:`` the 6-space sub-fields belong to.
    in_last_state = False

    for line in text.splitlines():
        name = _DESCRIBE_NAME_RE.match(line)
        if name:
            pod = PodStatus(name=name.group(1))
            pods.append(pod)
            init_section, container, in_last_state = None, None, False
            pod.lines.append(line)
            continue

        if pod is None:
            # A preamble. Keep it under a nameless pod so nothing is lost.
            pod = PodStatus(name="")
            pods.append(pod)
        pod.lines.append(line)

        section = _DESCRIBE_SECTION_RE.match(line)
        if section:
            init_section = section.group(1) != "Containers"
            container, in_last_state = None, False
            continue

        if line[:1].strip():  # column 0: a pod-level field closes any container
            pod_reason = _DESCRIBE_POD_REASON_RE.match(line)
            if pod_reason:
                pod.reason = pod_reason.group(1)
            elif line.startswith("Status:"):
                pod.phase = line.partition(":")[2].strip()
            init_section, container, in_last_state = None, None, False
            continue

        if init_section is not None:
            header = _DESCRIBE_CONTAINER_RE.match(line)
            if header:
                container = PodContainer(name=header.group(1), init=init_section)
                pod.containers.append(container)
                in_last_state = False
                continue

        if container is None:
            continue

        field_match = _DESCRIBE_FIELD_RE.match(line)
        if field_match:
            key, value = field_match.group(1), field_match.group(2).strip()
            if key == "Image":
                container.image = value
            elif key == "State":
                container.state, in_last_state = value, False
            elif key == "Last State":
                container.last_state, in_last_state = value, True
            elif key == "Ready":
                container.ready = value == "True"
            continue

        sub = _DESCRIBE_SUBFIELD_RE.match(line)
        if sub:
            key, value = sub.group(1), sub.group(2).strip()
            if key == "Reason":
                if in_last_state:
                    container.last_reason = value
                else:
                    container.reason = value
            elif key == "Exit Code":
                if in_last_state:
                    container.last_exit_code = value
                else:
                    container.exit_code = value

    return [p for p in pods if p.name or p.containers or any(p.lines)]


def _container_is_unhealthy(container: PodContainer) -> bool:
    """Is this container broken, as opposed to merely not started yet?

    ``Ready: False`` is deliberately not the test. With KEDA scale-to-zero an
    app's steady state is no pods at all, and an init container that has done its
    job is terminated — both read as not-ready while nothing is wrong.
    """
    state = container.state.lower()
    if state == "terminated":
        return (
            container.reason.lower() not in _CLEAN_TERMINATION_REASONS
            or container.exit_code not in ("", "0")
        )
    if state == "waiting":
        return container.reason.lower() not in _BENIGN_WAITING_REASONS
    # Running, or no state parsed at all: nothing here is evidence of a failure.
    return False


def _pod_is_unhealthy(pod: PodStatus) -> bool:
    return any(_container_is_unhealthy(c) for c in pod.containers)


def _deletion_is_named(diagnostics: str, pod: str) -> bool:
    """Do the events positively tie *pod*'s deletion to a KEDA scale-down?

    Both halves are required, and the second must name the pod. A
    ``KEDAScaleTargetDeactivated`` event on its own is only a timestamp
    correlation with whatever else the namespace was doing; the ReplicaSet's
    ``Deleted pod: <name>`` is what makes it causal.
    """
    if not pod:
        return False
    if _KEDA_DEACTIVATED_MARKER not in diagnostics.lower():
        return False
    needle = pod.lower()
    return any(
        marker in lowered and needle in lowered
        for lowered in (line.lower() for line in diagnostics.splitlines())
        for marker in _POD_DELETED_MARKERS
    )


def _excuse_for(
    pod: PodStatus, container: PodContainer, diagnostics: str, image: str
) -> str:
    """Why this unhealthy container is not evidence about the app under test.

    Returns "" when it IS evidence, or when nothing recognisable excuses it —
    which keeps LM's verdict authoritative by default. Every clause below has to
    name something positively; "it does not look that bad" is not a clause.
    """
    # (1) Container ownership, the primary rule. The container under test is the
    # one running the image we published; every other container in the pod was
    # injected by the platform's pod template, so it can be neither broken by the
    # app nor fixed by it. Inverted rather than an allowlist of platform names, so
    # the platform can rename or add init containers without this going stale.
    # An UNREADABLE image falls through instead of being excused: the direction a
    # misread must never take is "not ours, so ignore it".
    if container.image and not _is_our_image(container.image, image.strip()):
        kind = "init" if container.init else "sidecar"
        return (
            f"the failing container is the platform-injected {kind} container "
            f"{container.name!r} running {container.image}, not the image under "
            "test"
        )

    # (3) Reason classifier, for the app's own container. Each of these is a
    # failure the app image cannot cause.
    reasons = {container.reason.lower(), container.last_reason.lower()}
    config = reasons & _NON_APP_CONTAINER_REASONS
    if config:
        return (
            f"{container.name} never started: {sorted(config)[0]} means the "
            "kubelet could not assemble the container from its secret/config, so "
            "the image was never run"
        )

    if pod.reason.lower() in _NODE_PRESSURE_POD_REASONS:
        return (
            f"the node took the pod away ({pod.reason}), which is a scheduling "
            "and capacity outcome, not an app fault"
        )

    if _SIGKILL_EXIT_CODE in {container.exit_code, container.last_exit_code}:
        if _OOM_REASON in reasons:
            # A genuine OOM exits 137 too, and says so. Stays fatal.
            return ""
        if _deletion_is_named(diagnostics, pod.name):
            return (
                f"{container.name} was SIGKILLed (exit "
                f"{_SIGKILL_EXIT_CODE}) because the events name this pod's own "
                "deletion after a KEDA scale-down — the platform deleted a pod "
                "that was still initialising"
            )

    return ""


def benign_pod_failure(diagnostics: str, image: str) -> str:
    """Explain why a FAILED verdict is not about the app, or return "".

    LM's health check is namespace-scoped and its verdict is a snapshot: any pod
    in the namespace that is unhealthy at that instant reds the install, including
    pods the platform itself deleted on purpose. ``foreign_failure`` already
    handles one shape of that (an orphan stuck pulling a different version); this
    handles the rest, by asking whose container broke and why.

    Fatal by default in both directions that matter. An empty string is returned
    when nothing unhealthy could be PARSED — unreadable diagnostics are not
    evidence of health — and as soon as one unhealthy container has no recognised
    excuse, because a real broken app usually sits alongside benign churn rather
    than instead of it.
    """
    unhealthy = [
        (pod, container)
        for pod in parse_pod_describe(diagnostics)
        for container in pod.containers
        if _container_is_unhealthy(container)
    ]
    if not unhealthy:
        return ""

    excuses: list[str] = []
    for pod, container in unhealthy:
        excuse = _excuse_for(pod, container, diagnostics, image)
        if not excuse:
            return ""
        excuses.append(f"{pod.name or '<unnamed pod>'}: {excuse}")
    # dict.fromkeys rather than a set: the order is the order the pods appear in,
    # which is the order a reader will find them in the dump above.
    return "; ".join(dict.fromkeys(excuses))


def _event_age_seconds(token: str) -> int | None:
    """Seconds behind ``token``, kubectl's relative ``LAST SEEN`` column.

    ``None`` for anything that is not an age — the header row's ``LAST``, an
    ``<unknown>``, a message that happens to start a line. A None is never read
    as young: an unaged line cannot say the namespace is still failing.
    """
    match = _EVENT_AGE_RE.fullmatch(token.strip())
    if not match or not any(match.groups()):
        return None
    days, hours, minutes, seconds = (int(g or 0) for g in match.groups())
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def ongoing_failures(events: str, window_seconds: int) -> list[str]:
    """Event lines showing something failed again inside the last *window_seconds*.

    The age column is what buys "again": the events behind the original verdict
    age past the window while we wait, so anything left inside it fired during
    the settle. A repeating warning keeps its ``LAST SEEN`` young, which is
    exactly the case that must stay fatal — a platform container that never
    recovers.

    Read the empty list precisely. It means "nothing failed again recently",
    NOT "the namespace is healthy": a ONE-SHOT warning on a still-wedged pod
    ages out of the window and takes the window quiet with it, and the incident's
    own ``secret not found`` lines fired once per pod. That gap is why nothing
    downstream may treat this as proof of health — the installed-version
    read-back is the authority, it is unconditional, and a wrongly quiet window
    only reaches it sooner.

    The boundary is exclusive: an age of exactly ``window_seconds`` counts as
    outside. kubectl also switches from seconds to minutes at two minutes, so
    around a 90s window the same instant can arrive as ``95s`` or ``2m1s``;
    both parse, and erring outside is the direction the read-back covers.
    """
    lines: list[str] = []
    for line in events.splitlines():
        head = line.split(maxsplit=1)
        if not head:
            continue
        age = _event_age_seconds(head[0])
        if age is None or age >= window_seconds:
            continue
        lowered = line.lower()
        if any(marker in lowered for marker in _UNHEALTHY_EVENT_MARKERS):
            lines.append(line.strip())
    return lines


def _print_pod_describe(text: str) -> None:
    """Render ``pod_describe`` per pod, unhealthy pods first.

    One budget across the whole concatenation is what made FND-831's own item (1)
    unverifiable from its CI log: ``pod_describe`` printed as "tail 200 of 542
    lines" and the only pod that failed the install was in the dropped head, so
    the visible evidence was two healthy workers. A per-pod budget cannot let one
    pod crowd out another, and unhealthy-first means the budget on the number of
    pods spends itself on the ones that failed.
    """
    pods = parse_pod_describe(text)
    if not any(pod.name for pod in pods):
        # Nothing recognisable as a pod block: print it as it came rather than
        # under a per-pod title that would misdescribe it.
        _print_block("pod_describe", text, _DESCRIBE_POD_MAX_LINES * 2, "tail")
        return
    # Stable, so pods keep their original order within each group.
    ordered = sorted(pods, key=lambda pod: not _pod_is_unhealthy(pod))
    for pod in ordered[:_DESCRIBE_MAX_PODS]:
        state = " — UNHEALTHY" if _pod_is_unhealthy(pod) else ""
        title = f"pod_describe: {pod.name or 'before the first pod'}{state}"
        _print_block(title, "\n".join(pod.lines), _DESCRIBE_POD_MAX_LINES, "head")
    dropped = ordered[_DESCRIBE_MAX_PODS:]
    if dropped:
        print(
            f"--- pod_describe: {len(dropped)} further pod(s) not printed: "
            f"{', '.join(pod.name or '<unnamed>' for pod in dropped)} ---"
        )


def _live_events(client: TenantClient, app_id: str, title: str) -> str | None:
    """Print and return live ``kubectl get events`` for the app's namespace.

    ``None`` — distinct from ``""`` — when the read did not succeed. A caller that
    is asking "has the namespace settled?" must not read an unreadable answer as
    a healthy one.
    """
    try:
        response = client.get(APP_EVENTS_PATH.format(app_id=path_segment(app_id)))
    except TenantApiError as exc:
        print(f"::warning::could not fetch live events: {exc}")
        return None
    if not response.ok:
        print(f"::warning::live events read returned HTTP {response.status}")
        return None
    body = response.body if isinstance(response.body, dict) else {}
    text = str(body.get("events") or "")
    _print_block(title, text, _EVENTS_MAX_LINES)
    return text


def _settle(client: TenantClient, app_id: str, seconds: int) -> list[str]:
    """Wait, re-read the live events, and report what failed again while we did.

    What makes the tolerance above safe: a platform container that genuinely
    never recovers keeps warning, and those warnings are what this returns.

    The re-read is of the LIVE EVENTS, and of nothing else. LM's
    ``deployment_status`` is a terminal record — it never flips back to
    SUCCEEDED. Its failure snapshot cannot help either, and the reason is
    stronger than "it does not change": the snapshot is **failure-triggered**, so
    it can only ever depict a failure. Even a snapshot overwritten by a later
    flap would depict that flap, never a recovery.

    The snapshot's ``pod_events`` must also never reach :func:`ongoing_failures`.
    Its ages are relative to its own capture moment, not to now — measured 8s
    behind the live read on the FND-831 run, and unbounded in general — so the
    same lines would read as young forever. The two sections have identical
    shape, which makes that a one-line mistake; hence one function that reads
    live events and one caller.
    """
    print(
        f"::notice::the FAILED verdict names only benign pod churn. Waiting "
        f"{seconds}s and re-reading the live events before honouring it: churn "
        "has stopped by then, and anything still warning after it is not churn."
    )
    time.sleep(seconds)
    events = _live_events(
        client, app_id, title=f"live namespace events after settling {seconds}s"
    )
    if events is None:
        return [
            "the live-events read failed, so nothing could be established either "
            "way — honouring LM's verdict rather than guessing"
        ]
    return ongoing_failures(events, seconds)


def _dump_failure(client: TenantClient, app_id: str) -> str:
    """Print LM's failure diagnostics. Best-effort — never masks the real error.

    Reads two routes, because they fail in different circumstances and the
    important one is the second:

    ``/apps/{id}/failure``
        The snapshot LM captured at the moment the HelmRelease went
        ``Ready=False`` — ``failure_reason``, ``pod_events``, ``pod_describe``,
        ``pod_logs``, ``helmrelease_conditions``
        (``deployment_orchestrator/failure_snapshot.py``). 404s when no snapshot
        was captured, which includes every case where we timed out rather than
        the deployment being declared failed.

    ``/apps/{id}/events``
        Live ``kubectl get events`` for the app's namespace. Works with no
        snapshot at all, and is where an image-pull failure names itself.

    Sections are rendered in the order they answer "why did this not become
    ready", each with its own line budget. The previous version dumped the whole
    JSON payload truncated at 8000 characters: ``sort_keys`` put ``pod_describe``
    ahead of ``pod_events``, so the cut landed *before* the events every time —
    and the events were where `no matching manifest for linux/arm64` was waiting.
    """
    diagnostics: list[str] = []

    snapshot: dict[str, object] = {}
    try:
        response = client.get(APP_FAILURE_PATH.format(app_id=path_segment(app_id)))
    except TenantApiError as exc:
        print(f"::warning::could not fetch the failure snapshot: {exc}")
    else:
        if response.ok:
            body = response.body if isinstance(response.body, dict) else {}
            nested = body.get("snapshot")
            snapshot = dict(nested) if isinstance(nested, dict) else dict(body)
        else:
            # Expected on the timeout path: a deployment that never reached
            # FAILED has no snapshot to read.
            print(
                f"::warning::no failure snapshot for {app_id} "
                f"(HTTP {response.status}); falling back to live events"
            )

    for name, max_lines, keep in _FAILURE_SECTIONS:
        text = str(snapshot.pop(name, "") or "")
        diagnostics.append(text)
        if name == "pod_describe":
            # Per pod, unhealthy first: see _print_pod_describe for why one
            # shared budget is not good enough here.
            _print_pod_describe(text)
        else:
            _print_block(name, text, max_lines, keep)

    # Whatever is left, so a new snapshot field is visible the day it ships
    # instead of being silently dropped by the list above.
    leftovers = {k: v for k, v in snapshot.items() if v not in ("", None, {}, [])}
    if leftovers:
        _print_block(
            "other snapshot fields",
            json.dumps(leftovers, indent=2, sort_keys=True),
            _OTHER_FIELDS_MAX_LINES,
            "head",
        )

    # Live events. Fetched even when the snapshot had its own copy: the snapshot
    # is from the moment of failure and these are from now, and on the timeout
    # path they are the only events there are.
    events = _live_events(client, app_id, title="live namespace events")
    if events is not None:
        diagnostics.append(events)

    collected = "\n".join(diagnostics)
    _hint_platform_mismatch(collected)
    # Returned so the caller can work out WHOSE pod failed without a second
    # round of API calls: everything needed is already in this text.
    return collected


def _tolerate_pod_churn(
    client: TenantClient,
    app_id: str,
    failure: DeploymentFailed,
    diagnostics: str,
    image: str,
    settle_seconds: int,
) -> str:
    """Downgrade a FAILED verdict caused by benign pod churn, or re-raise it.

    Two conditions, both required (FND-831). The diagnostics have to NAME why the
    unhealthy container is not the app under test, and nothing may then be seen
    to fail again while we wait. Naming alone is not enough — a platform
    container that never recovers names the same reason forever — and a quiet
    window alone is not enough either, since an app that crash-loops slower than
    the window, or fails once and stays wedged, would look calm.

    Neither condition proves the app is healthy, and this function does not
    claim it. It only establishes that LM's verdict is not evidence EITHER way,
    which hands the decision to the installed-version read-back — unconditional,
    direct, and the only positive evidence in the flow.

    Returns the reason, for the log lines and for the read-back's failure message.
    Never returns "": everything that is not tolerated leaves by ``raise``.
    """
    reason = benign_pod_failure(diagnostics, image)
    if not reason:
        raise failure
    if settle_seconds <= 0:
        print(
            f"::warning::the diagnostics name only benign pod churn ({reason}), "
            "but --settle-seconds is 0, so the verdict stands: without a settle "
            "there is nothing to say the churn stopped."
        )
        raise failure
    ongoing = _settle(client, app_id, settle_seconds)
    if ongoing:
        raise DeploymentFailed(
            f"{failure} The diagnostics named benign pod churn ({reason}), but "
            f"something failed again within {settle_seconds}s, so the verdict "
            "stands: " + " | ".join(ongoing[:5])
        ) from failure
    print(
        f"::warning::{failure} — but {reason}, and nothing in the namespace "
        f"failed again in the {settle_seconds}s after. LM's health check is "
        "namespace-scoped and its verdict is an instant, so pod churn the "
        "platform caused reds an install that is fine. That is not a clean bill "
        "of health, only the absence of a repeat: falling through to the "
        "installed-version read-back, which decides."
    )
    return reason


def _converged_outcome(
    read_client: TenantClient,
    app_id: str,
    version: str,
    info: dict[str, object],
    current: str,
    records_only: bool = False,
) -> InstallOutcome:
    """The no-op path: LM's install record already names the version under test.

    This is the path FND-1684 was about. Returning here on the record alone made
    the version check read its own input — ``verify`` read the same record
    ``install`` had just skipped on — so once the record existed for a connector
    SHA, every later run on that SHA skipped the install AND passed the verify,
    whatever the cluster was actually running. One connector SHA can also resolve
    to more than one image — the tag carries an optional digest suffix — so the
    record can go on naming a build the tenant no longer runs.

    It still skips. Re-publishing and re-installing would land in LM's "App
    already installed" branch, which starts no deployment, so forcing it through
    would establish nothing new at real cost. What changes is that the skip is
    now **corroborated where it can be**, and the outcome says which layer did
    it, so a skip resting on the record alone is reported as exactly that rather
    than as a verification.

    The skip also means the deploy config, and with it the
    ``ATLAN_STORE_ASSERT_ENABLED`` override, is not re-applied: the pod keeps
    the env its version was installed with. Re-publishing could not change
    that either, for the reason above. A version installed without the
    override fails store-asserting suites closed, as
    ``StoreAssertDisabledError``, whose message names this path.
    """
    pod = (
        RECORDS_ONLY_IDENTITY if records_only else read_pod_build_identity(read_client)
    )
    if pod.reachable and pod.build_id and pod.build_id != version:
        raise TenantAppError(
            f"LM's install record says {app_id} is at {version}, but the running "
            f"pod reports build {pod.build_id}. The record is written at install "
            "time and never revisited, so it can name a version the cluster "
            "never reconciled to; the pod cannot. Failing here rather than "
            "letting the legs test a version this tenant does not serve."
        )

    deployment_id = deployment_id_from_info(info)
    status = read_deployment_status(read_client, deployment_id)

    if pod.reachable and pod.build_id == version:
        layer = LAYER_POD
        print(
            f"tenant already runs {app_id} at {version} — nothing to do "
            "(confirmed by the pod's own build identity)"
        )
    elif status == _SUCCEEDED:
        layer = LAYER_DEPLOYMENT
        print(
            f"tenant already runs {app_id} at {version} — nothing to do "
            f"(LM's deployment {deployment_id} reports {status}; the pod could "
            "not be asked)"
        )
        _report_unreadable_pod(pod)
    else:
        layer = LAYER_INSTALL_RECORD
        deployment_note = (
            f" LM's deployment {deployment_id} reports {status or '<unreadable>'}."
            if deployment_id
            else " No deployment id is exposed in the app info payload, so the "
            "deployment layer could not be consulted either."
        )
        print(
            f"::warning::skipping the install for {app_id} at {version} on the "
            "strength of LM's install record ALONE. Neither the pod nor a "
            "SUCCEEDED deployment record corroborates it, so this run has NOT "
            "established that the tenant serves the version under test. "
            f"{_unreadable_pod_hint(pod)}{deployment_note}"
        )
    print(
        f"::notice::install skipped, so {STORE_ASSERT_ENV} is whatever {version} "
        "was first installed with; store-asserting suites fail closed if it is unset."
    )

    return InstallOutcome(
        version=version,
        installed_version=current,
        skipped=True,
        deployment_id=deployment_id,
        deployment_status=status,
        pod_build_id=pod.build_id,
        verified_layer=layer,
    )


#: Env var that opts an app's pod in to the SDK's ``sdk:store-assert`` e2e node
#: (FND-3571). Every e2e install sets it for the one tenant it targets; a
#: customer tenant never gets it, so the node there reads nothing.
STORE_ASSERT_ENV = "ATLAN_STORE_ASSERT_ENABLED"


def with_store_assert_override(deploy_config: str, tenant: str) -> str:
    """Return *deploy_config* with ``env_overrides.<tenant>`` opting in to store
    assertions.

    ``env_overrides`` is GM's per-tenant env mechanism, the same one a
    production ``atlan.yaml`` uses, so the install path itself is unchanged:
    only the deploy config this registration carries gains one entry. Existing
    overrides, for this tenant or any other, are kept.

    Args:
        deploy_config: The ``deploy:`` block from ``atlan.yaml`` as YAML text,
            or empty.
        tenant: The validated tenant ID the release is scoped to.

    Raises:
        TenantAppError: *deploy_config* is not a YAML mapping, or its
            ``env_overrides`` (or this tenant's entry) is not a mapping.
    """
    if not deploy_config.strip():
        # JSON scalars are valid YAML, so no YAML library is needed here.
        return (
            f"env_overrides:\n  {json.dumps(tenant)}:\n"
            f"    {STORE_ASSERT_ENV}: {json.dumps('true')}\n"
        )
    try:
        import yaml  # noqa: PLC0415 — lazy: see resolve_app_id
    except ModuleNotFoundError as exc:
        raise TenantAppError(
            "PyYAML is needed to add the store-assert env override to a "
            "non-empty deploy config; run the install on the runner's system "
            "Python, which has it."
        ) from exc
    parsed = yaml.safe_load(deploy_config)
    if not isinstance(parsed, dict):
        raise TenantAppError("deploy config is not a YAML mapping")
    overrides = parsed.setdefault("env_overrides", {})
    if not isinstance(overrides, dict):
        raise TenantAppError("deploy.env_overrides is not a mapping")
    tenant_env = overrides.setdefault(tenant, {})
    if not isinstance(tenant_env, dict):
        raise TenantAppError(f"deploy.env_overrides.{tenant} is not a mapping")
    tenant_env[STORE_ASSERT_ENV] = "true"
    return yaml.safe_dump(parsed, default_flow_style=False, sort_keys=False)


#: The flag a hosted api app sets to serve its routes from common-app-server.
COMMON_HOST_ROUTE_FLAG = "routeToCommonAPIServer"
#: Read by local-marketplace (``route_target``): a tenant-targeted release
#: carrying it, set to :data:`COMMON_HOST_E2E`, serves from the e2e-only host
#: instead of the app's own pods. Only this install sets it (FND-5377).
COMMON_HOST_TARGETED_ROUTE_FLAG = "routeToCommonAPIServerOnTargetedRelease"
#: The e2e-only common-app-server: the only value local-marketplace accepts.
COMMON_HOST_E2E = "common-api-server-e2e"


def with_common_host_route(deploy_config: str) -> str:
    """Return *deploy_config* routing the app to the e2e-only host.

    The run installs a common-app-server build carrying this PR's code as the
    e2e host, so the app's routes must be served there even though its release
    is targeted at one tenant. GM strips the ``deploy:`` wrapper, so the key
    sits at the top level of the block, beside ``routeToCommonAPIServer``.

    Raises:
        TenantAppError: *deploy_config* is not a YAML mapping, or the app does
            not route to common-app-server at all.
    """
    try:
        import yaml  # noqa: PLC0415 — lazy: see resolve_app_id
    except ModuleNotFoundError as exc:
        raise TenantAppError(
            "PyYAML is needed to add the common-host route flag; run the "
            "install on the runner's system Python, which has it."
        ) from exc
    parsed = yaml.safe_load(deploy_config) if deploy_config.strip() else None
    if not isinstance(parsed, dict):
        raise TenantAppError("deploy config is not a YAML mapping")
    if cast("dict[str, object]", parsed).get(COMMON_HOST_ROUTE_FLAG) is not True:
        raise TenantAppError(
            f"--route-to-common-host needs deploy.{COMMON_HOST_ROUTE_FLAG}: true "
            "in atlan.yaml; this app does not serve from common-app-server"
        )
    parsed[COMMON_HOST_TARGETED_ROUTE_FLAG] = COMMON_HOST_E2E
    return yaml.safe_dump(parsed, default_flow_style=False, sort_keys=False)


def _install_deploy_config(args: argparse.Namespace, tenant: str) -> str:
    deploy_config = with_store_assert_override(args.deploy_config, tenant)
    if getattr(args, "route_to_common_host", False):
        deploy_config = with_common_host_route(deploy_config)
    return deploy_config


def refuse_hosted_app(deploy_config: str, *, routed: bool = False) -> None:
    """Refuse an app that atlan.yaml routes to common-app-server.

    A tenant-scoped release runs a hosted app on its own pods, so its Service
    must change from the host's ``ExternalName`` to ``ClusterIP``. On the e2e
    tenants that change fails and the vcluster syncer re-creates the Service in
    a loop (FND-5588), so the tenant is not touched at all. *routed* is
    ``--route-to-common-host``: the release is then served by the e2e-only
    host (FND-5377), the Service stays ``ExternalName``, and nothing is refused.

    Raises:
        TenantAppError: *deploy_config* sets ``routeToCommonAPIServer: true``.
    """
    if routed or COMMON_HOST_ROUTE_FLAG not in deploy_config:
        return
    import yaml  # noqa: PLC0415 — lazy: see resolve_app_id

    parsed = yaml.safe_load(deploy_config)
    if (
        isinstance(parsed, dict)
        and cast("dict[str, object]", parsed).get(COMMON_HOST_ROUTE_FLAG) is True
    ):
        raise TenantAppError(
            f"this app sets deploy.{COMMON_HOST_ROUTE_FLAG}: true, so it serves "
            "from common-app-server. Its e2e cannot install it on the tenant yet: "
            "a tenant-scoped release moves it onto its own pods, and that Service "
            "change breaks the shared e2e tenant (FND-5588). Install it with "
            "--route-to-common-host, as the e2e workflow does, so the e2e-only "
            "host serves it."
        )


def install(args: argparse.Namespace) -> InstallOutcome:
    """Register + install + wait, converging by version."""
    refuse_hosted_app(
        args.deploy_config, routed=getattr(args, "route_to_common_host", False)
    )
    # app_id is a free-text workflow input that lands in request paths; the
    # base URL takes the OAuth secret. Validate both before any API call.
    #
    # Resolve BEFORE validating: an app_id read out of atlan.yaml must clear the
    # same UUID check as one passed on argv, or the fallback becomes a way around
    # the validator.
    app_id = validate_app_id(resolve_app_id(args.app_id))
    base_url = validate_tenant_base_url(args.base_url)
    publish_client, read_client = _clients(base_url)

    # One info read serves two purposes: the installed version (to converge on)
    # and the repo GM has on file (which the version-create needs echoed back).
    info = _app_info(read_client, app_id)
    if not info:
        print(f"::notice::app info unreadable for {app_id} — treating as not installed")
    # Resolve through the same catalog fallback the post-install read-back and
    # verify() use, or a re-run against a placeholder-version tenant re-installs
    # instead of taking the no-op path.
    current = _extract_version(info) or resolve_version_via_catalog(info)
    if current and current == args.version:
        # Skips the store-assert override below, by design. The version is the
        # per-commit image tag, and every consumer runs this script from main,
        # so once the override shipped every install of a new version carries
        # it. A version can only converge here without it if it was installed
        # before then, and that commit's pinned SDK predates store expectations,
        # so its suite cannot declare any. Should it happen anyway, the suite
        # fails closed with StoreAssertDisabledError, never a pass.
        return _converged_outcome(
            read_client,
            app_id,
            args.version,
            info,
            current,
            records_only=getattr(args, "records_only", False),
        )
    # Recorded BEFORE anything is published, so a failure anywhere below still
    # leaves the workflow what it needs to put the tenant back. Without it a
    # failed prepare-tenant strands a broken build on a shared pool tenant until
    # the next run happens to converge it — which is how an ai-memory build
    # looped its Service on two pool tenants for hours.
    #
    # Keyed on the UUID, not on `current`: the version string is optional in LM
    # (a "unknown" placeholder the catalog cannot resolve when it describes a
    # newer version), but the UUID is what the restore installs, so a tenant
    # with an unresolvable string is still a tenant that can be put back.
    previous_id = installed_version_id(info)
    if previous_id:
        set_outputs(
            {
                "previous_version": current or UNRESOLVED_PREVIOUS_VERSION,
                "previous_version_id": previous_id,
            }
        )
    if current:
        print(f"tenant runs {current}; installing {args.version}")
    elif previous_id:
        print(
            f"tenant runs version_id {previous_id} (version string unresolved); "
            f"installing {args.version}"
        )
    else:
        print(f"{app_id} is not installed on this tenant; installing {args.version}")

    # `repo` is mandatory in practice: GM rejects a version-create without it for
    # any app that has a source_repo on file. It prefers GM's own registered value
    # when readable (byte-for-byte, so no provenance rewrite), and otherwise takes
    # the caller's --repo-url, because LM's info does not expose it.
    repo_url = _resolve_repo_url(_registered_source_repo(info), args.repo_url)
    print(f"publishing with repo={repo_url}")

    # Cross-check against the repo the image implies. Passing the wrong repo is
    # the one destructive mistake available here — GM would repoint the app's
    # provenance — and it usually shows up as exactly this disagreement. Fail
    # closed when the image is a ghcr.io reference: GHCR is the confirmed e2e
    # registry, and there image-name == repo-name holds, so a disagreement is a
    # provenance-rewrite attempt, not a legitimate exception. Any other registry
    # only warns — the convention is not guaranteed to hold there, so a real
    # exception must still be able to publish.
    implied = _repo_from_image(args.image)
    if implied and _normalize_repo_url(implied) != _normalize_repo_url(repo_url):
        explanation = (
            f"repo {repo_url} does not match the repo implied by the image "
            f"({implied}). If {repo_url} is not this app's own repo, GM will "
            "repoint the app's source_repo to it and break its CI/CD publish "
            "gating."
        )
        if _is_ghcr_image(args.image):
            raise TenantAppError(
                f"refusing to publish: {explanation} The image is a ghcr.io "
                "reference, where image name == repo name holds across the "
                "fleet, so this disagreement is a wrong --repo-url, not a "
                "legitimate exception. Pass the app's own repo."
            )
        print(f"::warning::{explanation} Double-check before relying on this run.")

    tenant = validate_tenant_id(args.tenant)
    request = PublishRequest(
        app_id=app_id,
        image=args.image,
        version=args.version,
        branch=args.branch,
        repo_url=repo_url,
        # The whole registration is scoped to this one tenant, so a per-PR build
        # can never become visible to a real one.
        allowed_tenants=(tenant,),
        # Every publish carries the override. The converged early return above
        # skips it; see the comment there for why that cannot reach a suite
        # with store expectations, and why it fails closed if it does.
        deploy_config=_install_deploy_config(args, tenant),
        self_deployed_runtime=args.self_deployed_runtime,
        sdk_version=args.sdk_version,
        entrypoints=args.entrypoints,
        app_configs=args.app_configs,
        release_model=args.release_model,
        created_by=args.created_by,
        # commit_sha is the one release field left unset, deliberately. GM uses
        # it to resolve a worker's baked commit_sha to a release, and an
        # application-sdk PR dispatches e2e runs that build a connector at its
        # unchanged HEAD — the very commit its release was published from — once
        # per SDK commit. Sending it would register several tenant-scoped e2e
        # versions under the release's commit_sha, making that lookup ambiguous.
        # Nothing on the e2e side would read it either: the e2e image carries
        # ATLAN_BUILD_ID, not app/atlan_build.json, so its worker reports no
        # commit_sha to resolve.
    )
    version_id, release_id = _publish(
        publish_client, request, retry_seconds=args.publish_retry_seconds
    )
    print(f"registered version_id={version_id} release_id={release_id}")

    if args.scan_wait_seconds > 0:
        status = _wait_for_scan(
            publish_client, app_id, release_id, args.scan_wait_seconds
        )
        print(f"release status after waiting: {status or '<unreadable>'}")
    else:
        status = _release_status(publish_client, app_id, release_id)
        print(
            f"release status at install time: {status or '<unreadable>'} "
            "(not waiting for the scan by design)"
        )

    deployment_id = _install(
        publish_client,
        app_id,
        version_id,
        status,
        retry_seconds=args.install_retry_seconds,
    )
    # An empty deployment_id means LM reported the app already installed and
    # started no deployment, so there is nothing to poll. The version read-back
    # below is then the only thing that decides success — which is the right
    # authority anyway.
    foreign: list[str] = []
    churn = ""
    #: LM's own terminal verdict, recorded rather than inferred: the two
    #: tolerance paths below carry on past a FAILED one, and reporting that as
    #: SUCCEEDED in the outcome would put back exactly the kind of
    #: pass-shaped-record FND-1684 is about.
    deploy_verdict = ""
    if deployment_id:
        print(f"install accepted, deployment_id={deployment_id}")
        try:
            _poll_deployment(read_client, deployment_id, args.timeout_seconds)
            deploy_verdict = _SUCCEEDED
        except DeploymentFailed as exc:
            deploy_verdict = _FAILED
            diagnostics = _dump_failure(read_client, app_id)
            foreign = foreign_failure(diagnostics, args.image)
            if foreign:
                # LM's health check is namespace-scoped, so its FAILED verdict can
                # be about a pod this install never touched — an orphan from an
                # earlier version, which fails every subsequent install to that
                # tenant until someone deletes it. Every failing image here belongs
                # to a different version, so the verdict is not evidence about
                # ours.
                #
                # NOT a pass on its own: the read-back below has to confirm the
                # tenant actually serves the version we installed. Downgrading the
                # verdict only moves the decision to direct evidence — it does not
                # skip it.
                print(
                    f"::warning::{exc} — but the failing pod(s) want "
                    f"{', '.join(foreign)}, not {args.image}. LM's health check is "
                    "namespace-scoped, so an orphaned pod from an earlier version "
                    "fails this check for every later install. Falling through to "
                    "the installed-version read-back, which decides."
                )
            else:
                # The same namespace-scoping, one layer out: not an orphan pulling
                # a different version, but pod churn the platform itself caused.
                # Raises unless it can name the reason AND watch it stop.
                churn = _tolerate_pod_churn(
                    read_client,
                    app_id,
                    exc,
                    diagnostics,
                    args.image,
                    args.settle_seconds,
                )
        except TenantAppError:
            # Timeout, or an unrelated failure. Nobody else's fault; fatal.
            _dump_failure(read_client, app_id)
            raise
    else:
        print("no deployment started; relying on the version read-back below")

    installed = _installed_version(read_client, app_id)
    print(f"tenant reports installed version: {installed or '<unreported>'}")
    # Unconditional, not just on the foreign-pod path. This job exists to leave
    # the tenant serving the version under test, so it has to confirm that before
    # reporting success — otherwise every e2e leg rediscovers the same problem
    # separately, which is exactly what happened when the read-back returned a
    # placeholder: prepare-tenant went green and both legs then failed on their
    # own version check. One clear failure here beats N confusing ones after.
    if installed != args.version:
        orphans = (
            " The failing pod(s) want "
            f"{', '.join(foreign)} — orphans from an earlier version, worth "
            "deleting from the tenant's namespace either way, though with the "
            "read-back disagreeing they are not the whole story."
            if foreign
            else ""
        )
        tolerated = (
            f" The FAILED verdict was tolerated as benign pod churn ({churn}); "
            "with the read-back disagreeing, treat that as one thing that went "
            "wrong rather than the whole story."
            if churn
            else ""
        )
        unverifiable = (
            " The tenant reported no usable version: see the info dump above. "
            "That is not the same as running the wrong one — LM's version_text "
            "is an optional Atlas attribute, and the UUID fallback could not be "
            "resolved through the catalog either."
            if not installed
            else ""
        )
        raise TenantAppError(
            f"the tenant reports {installed or '<unreported>'} rather than "
            f"{args.version}, so this install cannot be confirmed. Heracles "
            "fetches the DAG from the deployed pod at AE submit, so letting the "
            "legs run now would test an unverified version."
            f"{unverifiable}{orphans}{tolerated}"
        )
    if churn:
        print(
            f"::notice::tenant serves {installed}; the FAILED verdict was benign "
            f"pod churn ({churn}) that did not repeat. Nothing to clean up "
            "on the tenant, but the churn itself is worth removing at the "
            "platform: KEDA's initialCooldownPeriod would stop a scale-down "
            "racing a still-initialising pod."
        )
    if foreign:
        print(
            f"::notice::tenant serves {installed}; the FAILED verdict was about "
            f"{', '.join(foreign)}, not this install. Those pods should still be "
            "cleaned up — they will fail this check on every future install."
        )

    # Ask the pod itself (FND-1684). This is the last thing the install does and
    # the strongest thing it can establish: everything above it — LM's install
    # record, LM's deployment verdict — is written by the install and never
    # revisited, and LM reporting SUCCEEDED while nothing moves is a known shape
    # (DISTR-921). A disagreement here is fatal, because the whole purpose of
    # this job is to leave the tenant serving the version under test.
    #
    # One read, not the wait `verify` does (FND-2057), and the reason is budget
    # rather than principle: `test_job_timeout_stays_above_the_scripts_own_waits`
    # sums this script's defaults against prepare-tenant's `timeout-minutes`, and
    # 240 + 600 + 600 + 90 already lands exactly on its 50-minute ceiling — so a
    # wait here would force that ceiling, and the tenant lease TTL behind it, up
    # for every run. `verify` runs inside the e2e leg, which budgets 120 minutes
    # and is where the race actually costs a leg. If the reconcile window is ever
    # measured to outlast a leg's own wait, this is the place to spend it, and
    # raising the job's ceiling is the price.
    if getattr(args, "records_only", False):
        pod = RECORDS_ONLY_IDENTITY
    else:
        pod = read_pod_build_identity(read_client)
    if pod.reachable and pod.build_id and pod.build_id != args.version:
        raise TenantAppError(
            f"the tenant's install record and deployment both report "
            f"{args.version}, but the running pod reports build {pod.build_id}. "
            "The deployment did not reconcile onto the pod serving traffic, so "
            "the legs would test whatever that pod runs. Nothing above this "
            "could have caught it: both records are written by the install and "
            "never revisited."
        )
    if pod.reachable and pod.build_id == args.version:
        pod_layer = LAYER_POD
        print(f"pod reports build {pod.build_id} — it is running this image")
    else:
        pod_layer = (
            LAYER_DEPLOYMENT if deploy_verdict == _SUCCEEDED else LAYER_INSTALL_RECORD
        )
        _report_unreadable_pod(pod)

    return InstallOutcome(
        version=args.version,
        version_id=version_id,
        release_id=release_id,
        deployment_id=deployment_id,
        installed_version=installed,
        release_status=status,
        deployment_status=deploy_verdict,
        pod_build_id=pod.build_id,
        verified_layer=pod_layer,
    )


def installed_version_id(payload: dict[str, object]) -> str:
    """Return the version UUID LM's install record names, or "" when absent.

    The UUID, not the version string: the string is an optional Atlas attribute
    (see :func:`resolve_version_via_catalog`), while the install endpoint takes
    the UUID, and it is the only identifier that round-trips into a restore.
    """
    raw = payload.get("installed")
    installed: dict[str, object] = dict(raw) if isinstance(raw, dict) else {}
    return str(installed.get("version_id") or "").strip()


def _await_pod_off_build(
    client: TenantClient, rolled_back_from: str, wait_seconds: int
) -> PodIdentity:
    """Ask the pod until it stops serving ``rolled_back_from``, or time runs out.

    Waits through both shapes a rollout in flight takes: silence (the new pod
    is not up yet) and the OLD pod still answering with the build being rolled
    away from. Returns the last answer, which the caller judges. Never raises.
    """
    deadline = time.monotonic() + max(wait_seconds, 0)
    while True:
        identity = read_pod_build_identity(client)
        still_old = identity.reachable and identity.build_id == rolled_back_from
        if not (identity.transient or still_old) or time.monotonic() >= deadline:
            return identity
        _progress(
            f"the app pod still reports build {identity.build_id}; waiting for the "
            f"rollout to replace it. Retrying in {_POD_POLL_SECONDS}s"
            if still_old
            else f"the app pod is not answering the build-identity route yet "
            f"({identity.detail}). Retrying in {_POD_POLL_SECONDS}s"
        )
        time.sleep(_POD_POLL_SECONDS)


def _pod_names_another_build(client: TenantClient, build: str) -> PodIdentity | None:
    """The pod's identity when it answers with a build id OTHER than ``build``.

    One read, no wait. ``None`` for every other answer — silence, a rejection,
    an empty build id, or ``build`` itself — because none of those shows the
    pod has left ``build``, and an unreadable pod can still be serving it.
    """
    pod = read_pod_build_identity(client)
    if pod.reachable and pod.build_id and pod.build_id != build:
        return pod
    return None


def restore(args: argparse.Namespace) -> str:
    """Force-install the version the tenant ran before this run's install.

    Runs only when prepare-tenant failed after ``install`` recorded the prior
    version. A pool tenant is shared, so a broken build left in place breaks
    every later run against it and can misbehave on the tenant itself. Returns
    the restored version.

    Success needs two things. LM's install record must name the restored UUID,
    and the pod must NOT still report the build under test
    (``--rolled-back-from``). The record alone is not enough: it is written by
    the install and never revisited, which is why :func:`install` asks the pod
    too. A pod that names the restored version is proof. A pod that cannot
    answer, or names some third build, falls back to the record with a warning,
    because an older image may predate the build-identity route or stamp a
    build id that is not its version string. LM's deployment verdict is
    advisory only: it is namespace-scoped, and the failing pod may be the very
    build being rolled away from.
    """
    app_id = validate_app_id(resolve_app_id(args.app_id))
    base_url = validate_tenant_base_url(args.base_url)
    version_id = validate_version_id(args.version_id)
    rolled_back_from = str(args.rolled_back_from).strip()
    publish_client, read_client = _clients(base_url)

    if installed_version_id(_app_info(read_client, app_id)) == version_id:
        # The no-op needs positive evidence the pod has left the build under
        # test. Anything weaker — including a pod that cannot answer — force-
        # installs anyway: re-installing the version the record already names is
        # harmless, while skipping it can leave a broken build serving.
        other = _pod_names_another_build(read_client, rolled_back_from)
        if other is not None:
            print(
                f"tenant already runs {args.expected} ({version_id}) and the pod "
                f"reports build {other.build_id}, not {rolled_back_from}; "
                "nothing to restore"
            )
            return args.expected
        print(
            f"LM's install record already names {version_id}, but the pod did "
            f"not show it has left {rolled_back_from}; force-installing anyway"
        )

    print(f"restoring {args.expected} (version_id={version_id})")
    deployment_id = _install(
        publish_client,
        app_id,
        version_id,
        "",
        retry_seconds=args.install_retry_seconds,
    )
    if deployment_id:
        print(f"restore accepted, deployment_id={deployment_id}")
        try:
            _poll_deployment(read_client, deployment_id, args.timeout_seconds)
        except DeploymentFailed as exc:
            # The read-back below decides; LM's verdict is namespace-scoped and
            # the failing pod may well be the build being rolled away from.
            _dump_failure(read_client, app_id)
            print(
                f"::warning::restore deployment reported {exc}; checking the install record"
            )
    else:
        print("no deployment started; relying on the install-record read-back")

    now = installed_version_id(_app_info(read_client, app_id))
    if now != version_id:
        raise TenantAppError(
            f"restore did not take: the tenant's install record names "
            f"{now or '<nothing>'} rather than {version_id} ({args.expected}). "
            "The tenant is still on the build under test — roll it back by hand "
            "before releasing the lease to another run."
        )

    pod = _await_pod_off_build(read_client, rolled_back_from, args.pod_wait_seconds)
    if pod.reachable and rolled_back_from and pod.build_id == rolled_back_from:
        raise TenantAppError(
            f"restore did not take: LM's install record names {version_id} "
            f"({args.expected}), but after {args.pod_wait_seconds}s the running "
            f"pod still reports build {pod.build_id}, the build under test. "
            "The install record is written by the install and never revisited, "
            "so it does not establish what the cluster serves. Roll the tenant "
            "back by hand."
        )
    if pod.reachable and pod.build_id and pod.build_id == args.expected:
        print(
            f"tenant restored to {args.expected} ({version_id}): verified at the "
            f"POD layer, the app pod reports build {pod.build_id}"
        )
    else:
        print(f"::warning::{_unreadable_pod_hint(pod)}")
        print(
            f"tenant restored to {args.expected} ({version_id}) at the "
            f"INSTALL-RECORD layer: the pod does not report {rolled_back_from}, "
            "but it did not confirm the restored build either"
        )
    return args.expected


def verify(args: argparse.Namespace) -> str:
    """Assert the tenant runs ``--expected``. Returns the installed version.

    Reads three layers, strongest first, and says which one decided (FND-1684).
    It used to read exactly one — LM's install record — which is the record
    ``install`` writes and then skips on, so the check was reading its own
    input: once that record existed for a build it could only agree with itself,
    whatever the cluster was serving.

    ``pod``
        ``/api/service/configmaps/atlan-build-identity``, which Heracles proxies
        to the app pod's own handler. The image under test is stamped with its
        tag at build time, so a matching answer here is proof the pod serving
        traffic IS the build under test. **Decides on its own, both ways.**

        Asked repeatedly, not once (FND-2057). One read samples an instant, and
        the instant this runs at is inside the window the layers below it are
        wrong about: LM's install record flips when the install lands, while the
        rollout that replaces the pod is still in flight. A read taken there
        reports silence, this function falls through to the records, and the leg
        proceeds against a pod nobody established anything about — then fails
        moments later in the setup-route check, whose reads go to that same pod.
        A *rejection* still decides immediately; only silence is waited out. See
        :func:`await_pod_build_identity`.
    ``deployment``
        LM's ``deployment_status``. Consulted only when the pod could not
        answer, and never on its own evidence: LM reporting SUCCEEDED while
        nothing moves is a known shape (DISTR-921).
    ``install-record``
        The version LM says is installed. The weakest layer and the one that was
        being reported as a verification; it is still checked, because a
        disagreement here is real, but a pass at this layer alone now says so.
    """
    # See install(): resolve from atlan.yaml first, then validate the result.
    app_id = validate_app_id(resolve_app_id(args.app_id))
    base_url = validate_tenant_base_url(args.base_url)
    _, read_client = _clients(base_url)

    pod_wait = int(getattr(args, "pod_wait_seconds", DEFAULT_POD_WAIT_SECONDS))
    if getattr(args, "records_only", False):
        pod = RECORDS_ONLY_IDENTITY
    else:
        pod = await_pod_build_identity(read_client, pod_wait, _progress)
    if pod.reachable and pod.build_id:
        if pod.build_id != args.expected:
            raise TenantAppError(
                f"the app pod on this tenant reports build {pod.build_id}, but "
                f"this leg tests {args.expected}. Read from the pod itself "
                f"(/api/service/configmaps/{BUILD_IDENTITY_CONFIGMAP_ID}), not "
                "from a marketplace record, so this is what the cluster is "
                "actually serving: the deployment did not reach the pod, or a "
                "concurrent run replaced it. Heracles fetches the DAG from the "
                "deployed pod at AE submit, so continuing would test that build "
                "rather than this one."
            )
        print(
            f"verified at the POD layer: the app pod reports build "
            f"{pod.build_id}, which is the version under test"
        )
        return pod.build_id

    # The pod could not answer — and, when the silence was the waitable kind, it
    # could not answer for `pod_wait` seconds of asking rather than for the
    # instant one read happened to sample. Everything below reads marketplace
    # records, which are written by the install and never revisited — so a pass
    # here is weaker than it looks, and the log has to say so rather than
    # printing the bare "verified" that hid this for as long as it did.
    _report_unreadable_pod(pod, pod_wait)

    installed, info = _read_install_record(read_client, app_id)
    if installed and installed == args.expected:
        deployment_id = deployment_id_from_info(info)
        status = read_deployment_status(read_client, deployment_id)
        if deployment_id and status and status != _SUCCEEDED:
            raise TenantAppError(
                f"LM's install record names {installed}, but its deployment "
                f"{deployment_id} reports {status} rather than {_SUCCEEDED}. The "
                "install record is written before the deployment reconciles, so "
                "it can name a version the cluster never reached."
            )
        layer = LAYER_DEPLOYMENT if status == _SUCCEEDED else LAYER_INSTALL_RECORD
        checked = (
            f"LM's install record AND deployment {deployment_id} ({status})"
            if layer == LAYER_DEPLOYMENT
            else "LM's install record ALONE"
        )
        print(
            f"verified at the {layer.upper()} layer: {checked} name "
            f"{installed}. The pod itself was NOT asked, so this does not "
            "establish that the cluster reconciled onto it — see the warning "
            "above."
        )
        return installed

    # Reached only when the install record disagrees: the matching case returned
    # above, at whichever layer established it.
    #
    # Two different situations, and the message has to distinguish them or the
    # reader chases the wrong one. An empty read means the tenant could not tell
    # us what it runs — which is NOT the same as running the wrong thing, and LM
    # reports it for a perfectly reconciled install whenever Atlas has no
    # `atlanAppCurrentVersion` attribute (see _PLACEHOLDER_VERSIONS). The shape
    # dump above says which.
    cause = (
        "the tenant did not report a version at all — see the info dump "
        "above. LM falls back to a placeholder when Atlas carries no "
        "`atlanAppCurrentVersion` attribute, so this can happen after a "
        "deployment that reconciled fine; it means the version is "
        "unverifiable here, not that the wrong one is installed."
        if not installed
        else "A concurrent e2e run against this tenant, or a manual deploy, "
        "is the usual cause."
    )
    raise TenantAppError(
        f"tenant is running {installed or '<nothing / unreported>'} for app "
        f"{app_id}, but this leg tests {args.expected}. Heracles fetches "
        "the DAG from the deployed pod at AE submit, so continuing would "
        f"test a different version than the one under test. {cause}"
    )


def _true_false(value: str) -> bool:
    """Parse a ``true``/``false`` step output, refusing anything else.

    Strict on purpose: a ``True`` or ``yes`` read as false would register an SDR
    app as not SDR-capable without a word.
    """
    if value not in ("true", "false"):
        raise argparse.ArgumentTypeError(f"expected 'true' or 'false', got {value!r}")
    return value == "true"


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--base-url", required=True, help="https://<tenant>")
    parser.add_argument(
        "--app-id",
        default="",
        help="GM app UUID. Omit to read app_id from atlan.yaml in the cwd.",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_install = sub.add_parser("install", help="register + install + wait")
    _add_common(p_install)
    p_install.add_argument("--image", required=True)
    p_install.add_argument(
        "--version", required=True, help="GM version (the image tag)"
    )
    p_install.add_argument("--branch", required=True)
    p_install.add_argument(
        "--tenant",
        required=True,
        help=(
            "The tenant's ID for allowed_tenants scoping — its vcluster instance "
            "name (e.g. 'markeznp37'), NOT its hostname. GM matches this exactly; "
            "a hostname yields a release visible to no tenant."
        ),
    )
    p_install.add_argument("--repo-url", default="")
    p_install.add_argument("--deploy-config", default="")
    p_install.add_argument(
        "--self-deployed-runtime",
        type=_true_false,
        nargs="?",
        const=True,
        default=False,
        help=(
            "atlan.yaml's enable_sdr as parse_atlan_yaml.py emits it ('true' or "
            "'false'), so the workflow can pass it unconditionally. A bare flag "
            "means true."
        ),
    )
    p_install.add_argument("--sdk-version", default="")
    p_install.add_argument("--entrypoints", default="")
    p_install.add_argument("--app-configs", default="")
    p_install.add_argument("--release-model", default="")
    p_install.add_argument("--created-by", default="")
    p_install.add_argument(
        "--route-to-common-host",
        type=_true_false,
        nargs="?",
        const=True,
        default=False,
        help=(
            "'true' for a hosted api app whose e2e runs through common-app-server "
            f"(FND-5377): sets {COMMON_HOST_TARGETED_ROUTE_FLAG} in the deploy "
            "config, so LM serves the app's routes from the host this run "
            "installed. 'false' (the default) changes nothing."
        ),
    )
    p_install.add_argument(
        "--records-only",
        type=_true_false,
        nargs="?",
        const=True,
        default=False,
        help=(
            "Skip the pod read and settle on LM's records. For common-app-server "
            "(FND-5377): the build-identity route answers for an app pod, never "
            "for the host."
        ),
    )
    p_install.add_argument(
        "--scan-wait-seconds",
        type=int,
        default=0,
        help=(
            "Seconds to wait for GM's release scan before installing. 0 (the "
            "default) does not wait: a base-image CVE must not red an unrelated "
            "PR's e2e. Raise only if GM refuses to install an unscanned release."
        ),
    )
    p_install.add_argument(
        "--publish-retry-seconds",
        type=int,
        default=DEFAULT_PUBLISH_RETRY_SECONDS,
        help=(
            "How long to keep retrying the version-create while the marketplace "
            "service is not answering. Covers Heracles' HTTP 400 'error getting "
            "response from marketplace service', its 5xx, and the client-side "
            "read timeout — not a real rejection, which stays fatal on the first "
            "response. 0 disables the retry."
        ),
    )
    p_install.add_argument(
        "--install-retry-seconds",
        type=int,
        default=DEFAULT_INSTALL_RETRY_SECONDS,
        help=(
            "How long to keep retrying the install while LM's tenant-catalog "
            "snapshot catches up with a fresh publish. LM excludes a release "
            "while it is scan_pending and picks it up on the next scheduled sync "
            "(~5 min), so a just-published release is not immediately "
            "installable. 0 disables the retry."
        ),
    )
    p_install.add_argument(
        "--timeout-seconds",
        type=int,
        default=DEFAULT_DEPLOYMENT_TIMEOUT_SECONDS,
        help="Budget for the deployment to reconcile. A timeout fails.",
    )
    p_install.add_argument(
        "--settle-seconds",
        type=int,
        default=DEFAULT_SETTLE_SECONDS,
        help=(
            "How long to let the namespace settle before honouring a FAILED "
            "verdict whose diagnostics name only benign pod churn — a "
            "platform-injected init container, a config/secret that had not "
            "synced, a node eviction, or a pod KEDA deleted mid-init. 0 disables "
            "the tolerance: without a settle there is no evidence the churn "
            "stopped, so every FAILED verdict is honoured."
        ),
    )

    p_verify = sub.add_parser("verify", help="assert the installed version")
    _add_common(p_verify)
    p_verify.add_argument("--expected", required=True)
    p_verify.add_argument(
        "--records-only",
        type=_true_false,
        nargs="?",
        const=True,
        default=False,
        help=(
            "Skip the pod layer and decide on LM's records. For common-app-server "
            "(FND-5377): the build-identity route answers for an app pod, never "
            "for the host."
        ),
    )
    p_verify.add_argument(
        "--pod-wait-seconds",
        type=int,
        default=DEFAULT_POD_WAIT_SECONDS,
        help=(
            "How long to keep asking the app pod for its build identity while "
            "it is not answering at all. 0 reads once."
        ),
    )

    p_restore = sub.add_parser(
        "restore", help="force-install the version the tenant ran before"
    )
    _add_common(p_restore)
    p_restore.add_argument("--version-id", required=True)
    p_restore.add_argument(
        "--expected",
        required=True,
        help="The version string the UUID names, for messages and the output.",
    )
    p_restore.add_argument(
        "--rolled-back-from",
        required=True,
        help="The build under test; the pod must stop reporting it.",
    )
    p_restore.add_argument(
        "--pod-wait-seconds", type=int, default=DEFAULT_RESTORE_POD_WAIT_SECONDS
    )
    p_restore.add_argument(
        "--install-retry-seconds",
        type=int,
        default=DEFAULT_RESTORE_INSTALL_RETRY_SECONDS,
    )
    p_restore.add_argument(
        "--timeout-seconds", type=int, default=DEFAULT_DEPLOYMENT_TIMEOUT_SECONDS
    )

    args = parser.parse_args(argv)

    try:
        if args.command == "install":
            outcome = install(args)
            set_outputs(outcome.as_outputs())
        elif args.command == "restore":
            set_outputs({"restored_version": restore(args)})
        else:
            set_outputs({"installed_version": verify(args)})
    except (TenantAppError, TenantApiError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
