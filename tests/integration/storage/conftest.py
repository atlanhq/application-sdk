"""Shared fixtures and helpers for storage integration tests.

Local-filesystem tests (``integration`` marker):
    Run against a real obstore ``LocalStore`` rooted in a pytest temp
    directory — no cloud credentials and no Temporal server needed:

    uv run pytest tests/integration/storage -m integration -v

Cloud-binding integration tests run against real cloud services using KEYLESS
auth (GitHub OIDC in CI — no static secrets). The binding carries no embedded
credentials; the SDK uses the ambient/federated credential the runtime provides
(the production SDR / customer-infra path). Embedded-credential resolution
(static keys, account keys, SA-key JSON) is covered hermetically by the
``test_emulator_*`` tests. All markers are deselected by default via
``pyproject.toml``'s ``addopts``.

S3 tests (``s3_integration`` marker) — ambient AWS credential chain:
    # ambient AWS creds (OIDC role in CI; locally an env-detectable signal —
    # exported keys, AWS_PROFILE, or a web-identity token file. A pure IMDS /
    # SSO-cached-only chain is NOT detected and the tests skip silently) +
    export S3_BUCKET=<existing-bucket>
    export AWS_DEFAULT_REGION=<region>     # default: us-east-1
    uv run pytest tests/integration/storage/test_binding_s3.py -m s3_integration -v

Azure tests (``azure_integration`` marker) — Workload Identity Federation:
    export AZURE_STORAGE_ACCOUNT=<account-name>
    export AZURE_STORAGE_CONTAINER=<existing-container>   # default: integ-test
    export AZURE_CLIENT_ID=<workload-identity-app-id>
    export AZURE_TENANT_ID=<tenant-id>
    export AZURE_FEDERATED_TOKEN_FILE=<path-to-oidc-token-file>
    uv run pytest tests/integration/storage/test_binding_azure.py -m azure_integration -v

GCS tests (``gcs_integration`` marker) — Application Default Credentials:
    export GCS_BUCKET=<existing-bucket>
    export GCS_PROJECT_ID=<project-id>
    export GOOGLE_APPLICATION_CREDENTIALS=<ADC / WIF credential file>
    uv run pytest tests/integration/storage/test_binding_gcs.py -m gcs_integration -v
"""

from __future__ import annotations

import os
from typing import NoReturn

import pytest

from application_sdk import constants
from application_sdk.storage import delete_prefix, list_folders, upload_bytes
from application_sdk.storage.factory import create_local_store

# ---------------------------------------------------------------------------
# Emulator availability (``storage_emulator`` marker)
# ---------------------------------------------------------------------------

# CI sets this: the job started the emulators, so an unreachable one is a broken
# harness, not a missing local sidecar. Skipping there turned a dead emulator
# into a green job made entirely of skips.
_EMULATOR_REQUIRED = os.environ.get("STORAGE_EMULATOR_REQUIRED") == "1"


def emulator_unavailable(reason: str) -> NoReturn:
    """Fail when ``STORAGE_EMULATOR_REQUIRED=1`` (CI), otherwise skip.

    Every emulator reachability guard routes through here so local runs without
    a sidecar still skip, while CI cannot pass on skips.
    """
    if _EMULATOR_REQUIRED:
        pytest.fail(f"{reason} (STORAGE_EMULATOR_REQUIRED=1)", pytrace=False)
    pytest.skip(reason)


#: Where each storage emulator listens. CI's service containers set the env
#: vars; the defaults match ``uv run poe start-deps``.
MINIO_ENDPOINT = os.environ.get("AWS_ENDPOINT_URL", "http://localhost:9000")
AZURITE_ENDPOINT = os.environ.get(
    "AZURE_STORAGE_ENDPOINT", "http://localhost:10000"
).rstrip("/")
#: Azurite's well-known dev account — public, emulator-only.
AZURITE_ACCOUNT = "devstoreaccount1"
GCS_EMULATOR_ENDPOINT = os.environ.get(
    "GCS_EMULATOR_ENDPOINT", "http://localhost:9095"
).rstrip("/")


def require_reachable(url: str, name: str) -> None:
    """Fail (CI) or skip (local) unless *url* answers below 500.

    Unreachable and 5xx are both "unavailable": a reachable but unhealthy
    emulator should stop here with a clear message, not fail a round-trip with
    an opaque one.
    """
    import httpx

    try:
        with httpx.Client(timeout=3.0) as client:
            resp = client.get(url)
    except httpx.HTTPError as exc:  # pragma: no cover — env guard
        emulator_unavailable(f"{name} not reachable at {url}: {exc}")
    if resp.status_code >= 500:  # pragma: no cover — env guard
        emulator_unavailable(f"{name} unhealthy at {url}: HTTP {resp.status_code}")


# Opt a module in with ``pytestmark = pytest.mark.usefixtures("require_minio")``.


@pytest.fixture(scope="module")
def require_minio() -> None:
    """Fail (CI) or skip (local) the module when MinIO isn't reachable or healthy."""
    require_reachable(f"{MINIO_ENDPOINT}/minio/health/live", "MinIO")


@pytest.fixture(scope="module")
def require_azurite() -> None:
    """Fail (CI) or skip (local) the module when Azurite isn't reachable or healthy."""
    # Azurite answers the bare account URL with 400, not 5xx: reachable.
    require_reachable(f"{AZURITE_ENDPOINT}/{AZURITE_ACCOUNT}", "Azurite")


@pytest.fixture(scope="module")
def require_testbench() -> None:
    """Fail (CI) or skip (local) the module when the GCS emulator (proxy) isn't
    reachable or healthy."""
    require_reachable(
        f"{GCS_EMULATOR_ENDPOINT}/storage/v1/b?project=test", "GCS emulator"
    )


# CI sets this on the real-cloud jobs: they log in to all three clouds and export
# the bucket variables, so a missing one is a broken job (a renamed repo variable,
# a dropped env line), not a developer without cloud access. Skipping there turned
# the job green with no cloud test run.
_CLOUD_REQUIRED = os.environ.get("STORAGE_CLOUD_REQUIRED") == "1"


def cloud_unavailable(reason: str) -> NoReturn:
    """Fail when ``STORAGE_CLOUD_REQUIRED=1`` (CI), otherwise skip.

    The ``require_s3`` / ``require_azure`` / ``require_gcs`` guards route through
    here so local runs without cloud access still skip, while CI cannot pass on
    skips.
    """
    if _CLOUD_REQUIRED:
        pytest.fail(f"{reason} (STORAGE_CLOUD_REQUIRED=1)", pytrace=False)
    pytest.skip(reason)


# ---------------------------------------------------------------------------
# Local-filesystem fixtures (no cloud credentials needed)
# ---------------------------------------------------------------------------


@pytest.fixture
def local_store(tmp_path):
    """Real obstore ``LocalStore`` rooted in an isolated temp directory."""
    return create_local_store(tmp_path / "objectstore")


@pytest.fixture
def staging(tmp_path, monkeypatch):
    """Staging directory wired up as the SDK's ``TEMPORARY_PATH``.

    v2-era callers pass workflow staging paths (``./local/tmp/...``) as
    object-store keys; ``normalize_key`` strips the staging root.  This
    fixture redirects the staging root to a temp directory so v2-style path
    inputs can be exercised hermetically.
    """
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    monkeypatch.setenv("ATLAN_TEMPORARY_PATH", str(staging_dir))
    monkeypatch.setattr(constants, "TEMPORARY_PATH", str(staging_dir))
    return staging_dir


# ---------------------------------------------------------------------------
# Real AWS S3 connection settings (env-var driven) — KEYLESS
#
# S3_BUCKET           — bucket that already exists (required)
# AWS_DEFAULT_REGION  — region (default: us-east-1)
# Credentials are ambient (no key in the binding): the CI OIDC role exports the
# chain; locally, an env-detectable signal (see _AWS_AMBIENT_ENV) must be set.
# ---------------------------------------------------------------------------

S3_REGION = os.environ.get(
    "AWS_DEFAULT_REGION", os.environ.get("AWS_REGION", "us-east-1")
)
S3_BUCKET = os.environ.get("S3_BUCKET", "")

# Env-detectable ambient AWS credential signals. The gate skips when none of
# these is set. NOTE: a pure IMDS (EC2/EKS node-role) or SSO-cached chain leaves
# no env var, so it is NOT detected here — export creds or set AWS_PROFILE
# locally. We can't probe the chain at collection time without networking.
_AWS_AMBIENT_ENV = (
    "AWS_ACCESS_KEY_ID",  # static / OIDC-exported keys
    "AWS_PROFILE",  # named profile (SSO / shared config)
    "AWS_WEB_IDENTITY_TOKEN_FILE",  # IRSA / OIDC web-identity
    "AWS_ROLE_ARN",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",  # ECS task role
    "AWS_CONTAINER_CREDENTIALS_FULL_URI",
)
S3_HAS_AMBIENT_CREDS = any(os.environ.get(v) for v in _AWS_AMBIENT_ENV)

# ---------------------------------------------------------------------------
# Real Azure Blob Storage connection settings (env-var driven) — KEYLESS
#
# Workload Identity Federation only (the storage account has shared-key access
# disabled). No account key; obstore exchanges the federated token file using
# the SP client/tenant id.
#
# AZURE_STORAGE_ACCOUNT    — storage account name (required)
# AZURE_CLIENT_ID          — workload-identity app id (required)
# AZURE_TENANT_ID          — tenant id (required)
# AZURE_FEDERATED_TOKEN_FILE — path to the OIDC token file (required)
# AZURE_STORAGE_CONTAINER  — container that already exists; default "integ-test"
# ---------------------------------------------------------------------------

AZURE_ACCOUNT = os.environ.get("AZURE_STORAGE_ACCOUNT", "")
AZURE_CONTAINER = os.environ.get("AZURE_STORAGE_CONTAINER", "integ-test")
AZURE_CLIENT_ID = os.environ.get("AZURE_CLIENT_ID", "")
AZURE_TENANT_ID = os.environ.get("AZURE_TENANT_ID", "")
AZURE_FEDERATED_TOKEN_FILE = os.environ.get("AZURE_FEDERATED_TOKEN_FILE", "")

# ---------------------------------------------------------------------------
# Real GCS connection settings (env-var driven) — KEYLESS
#
# GCS_BUCKET                     — bucket that already exists (required)
# GCS_PROJECT_ID                 — GCP project ID (required)
# GOOGLE_APPLICATION_CREDENTIALS — path to the ambient ADC file (Workload
#                                  Identity Federation in CI); obstore / the
#                                  WIF carve-out resolve creds from it
# ---------------------------------------------------------------------------

GCS_BUCKET = os.environ.get("GCS_BUCKET", "")
GCS_PROJECT_ID = os.environ.get("GCS_PROJECT_ID", "")
GOOGLE_APPLICATION_CREDENTIALS = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")


# ---------------------------------------------------------------------------
# Credential guards — autouse, marker-gated
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def require_s3(request):
    """Skip (or fail, see ``cloud_unavailable``) ``s3_integration`` tests unless keyless AWS creds are present.

    Keyless: the CI OIDC step (configure-aws-credentials) exports the ambient
    chain (AWS_ACCESS_KEY_ID/SECRET/SESSION_TOKEN); tests omit creds from the
    binding so obstore uses that chain. We gate on S3_BUCKET + an ambient key.
    """
    if not request.node.get_closest_marker("s3_integration"):
        return
    missing = []
    if not S3_BUCKET:
        missing.append("S3_BUCKET")
    if not S3_HAS_AMBIENT_CREDS:  # ambient chain from the OIDC role / local creds
        missing.append(
            "ambient AWS credentials "
            "(AWS_ACCESS_KEY_ID / AWS_PROFILE / AWS_WEB_IDENTITY_TOKEN_FILE / …)"
        )
    if missing:
        cloud_unavailable(
            f"Real AWS access required. Missing: {', '.join(missing)}. "
            "In CI these come from the keyless OIDC role; locally set "
            "S3_BUCKET + an env-detectable AWS credential signal (exported keys "
            "or AWS_PROFILE) and AWS_DEFAULT_REGION."
        )


@pytest.fixture(autouse=True)
def require_azure(request):
    """Skip (or fail) ``azure_integration`` tests unless keyless Azure WI creds are present.

    Keyless: the storage account has shared-key access disabled, so auth is
    Workload Identity Federation — the SP client/tenant id plus a federated
    token file (the GitHub OIDC token) that obstore exchanges for an AAD token.
    """
    if not request.node.get_closest_marker("azure_integration"):
        return
    missing = []
    if not AZURE_ACCOUNT:
        missing.append("AZURE_STORAGE_ACCOUNT")
    if not AZURE_CLIENT_ID:
        missing.append("AZURE_CLIENT_ID")
    if not AZURE_TENANT_ID:
        missing.append("AZURE_TENANT_ID")
    if not AZURE_FEDERATED_TOKEN_FILE or not os.path.exists(AZURE_FEDERATED_TOKEN_FILE):
        missing.append("AZURE_FEDERATED_TOKEN_FILE (existing)")
    if missing:
        cloud_unavailable(
            f"Real Azure (Workload Identity) access required. Missing: {', '.join(missing)}. "
            "In CI these come from the keyless OIDC federated SP."
        )


@pytest.fixture(autouse=True)
def require_gcs(request):
    """Skip (or fail) ``gcs_integration`` tests unless keyless GCS (ADC) access is present.

    Keyless: the CI WIF step (google-github-actions/auth) sets ADC via
    GOOGLE_APPLICATION_CREDENTIALS; tests omit creds so obstore uses ADC.
    """
    if not request.node.get_closest_marker("gcs_integration"):
        return
    missing = []
    if not GCS_BUCKET:
        missing.append("GCS_BUCKET")
    if not GCS_PROJECT_ID:
        missing.append("GCS_PROJECT_ID")
    if not GOOGLE_APPLICATION_CREDENTIALS:  # ADC file from the WIF step
        missing.append("GOOGLE_APPLICATION_CREDENTIALS (ADC)")
    if missing:
        cloud_unavailable(
            f"Real GCS access required. Missing: {', '.join(missing)}. "
            "In CI these come from the keyless WIF auth step."
        )


# ---------------------------------------------------------------------------
# Component YAML helper
# ---------------------------------------------------------------------------


def write_dapr_component(
    components_dir: object,
    name: str,
    binding_type: str,
    metadata: dict[str, str],
) -> None:
    """Write a Dapr Component YAML into *components_dir*.

    Args:
        components_dir: ``pathlib.Path`` to the components directory.
        name: Dapr component ``metadata.name`` value.
        binding_type: ``spec.type`` (e.g. ``"bindings.aws.s3"``).
        metadata: Flat dict of metadata key → value pairs.
    """
    from pathlib import Path

    d = Path(str(components_dir))
    d.mkdir(parents=True, exist_ok=True)

    meta_lines = "\n".join(
        f"    - name: {k}\n      value: {v!r}" for k, v in metadata.items()
    )
    yaml_text = f"""\
apiVersion: dapr.io/v1alpha1
kind: Component
metadata:
  name: {name}
spec:
  version: v1
  type: {binding_type}
  metadata:
{meta_lines}
"""
    (d / f"{name}.yaml").write_text(yaml_text)


async def assert_list_folders_is_one_level(store) -> None:
    """``list_folders`` on *store*: one name per folder, and none for a key or a missing prefix."""
    base = "sdk-emulator/list-folders"
    for key in (f"{base}/1/deep/a.txt", f"{base}/12/a.txt", f"{base}/top.txt"):
        await upload_bytes(key, b"x", store=store, write_sidecar=False)
    try:
        assert await list_folders(base, store=store) == ["1", "12"]
        assert await list_folders(f"{base}/1", store=store) == ["deep"]
        assert await list_folders(f"{base}/missing", store=store) == []
    finally:
        await delete_prefix(base, store=store)
