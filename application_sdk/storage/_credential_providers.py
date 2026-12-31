"""The obstore credential provider for S3 ``AssumeRole``, which obstore doesn't
natively handle via static config keys.

Ships in the api distribution (the ``cloudstore`` extra), so it needs only
``boto3`` and ``obstore``. The Azure certificate and Google ADC providers, which
only the worker uses, are in ``_worker_credential_providers``.
"""

from __future__ import annotations

import os
from datetime import UTC
from typing import TYPE_CHECKING, Any

import boto3
from botocore.exceptions import ClientError
from obstore.auth.boto3 import StsCredentialProvider

from application_sdk import _deprecation
from application_sdk.common.aws_utils import _normalize_external_id
from application_sdk.common.logger import lazy_logger

if TYPE_CHECKING:
    from typing import Unpack

    from obstore.auth.boto3 import AssumeRoleRequestRequestTypeDef
    from obstore.store import S3Credential

_log = lazy_logger(__name__)

_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "make_azure_certificate_provider": (
        "application_sdk.storage._worker_credential_providers.make_azure_certificate_provider",
        "azure-identity is not in the api distribution",
    ),
    "make_gcs_adc_provider": (
        "application_sdk.storage._worker_credential_providers.make_gcs_adc_provider",
        "google-auth is not in the api distribution",
    ),
}

__getattr__ = _deprecation.deprecated_module_getattr(
    __name__, _DEPRECATED_CONSTANTS, remove_in="4.0.0"
)


class _UtcExpiryStsCredentialProvider(StsCredentialProvider):
    """``StsCredentialProvider`` that normalises the STS expiry to stdlib UTC.

    obstore's Rust binding requires ``expires_at`` to carry exactly
    ``datetime.timezone.utc``. botocore deserialises STS timestamps with
    dateutil, so a live AssumeRole response carries ``dateutil.tz.tzutc()``.
    obstore's Python-side validation only checks ``tzinfo is not None``, so the
    value passes there and is rejected at the Rust boundary::

        UnauthenticatedError: The operation lacked valid authentication
        credentials for path External AWS credential provider:
        ValueError: expected datetime.timezone.utc

    The failure is deterministic, so the retry budget is exhausted without
    progress. Only the AssumeRole path is affected — obstore's
    ``Boto3CredentialProvider`` builds its own expiry with
    ``datetime.now(timezone.utc)``.

    ``astimezone`` preserves the instant, so the credential's real lifetime is
    unchanged; only the ``tzinfo`` representation is converted.
    """

    def __call__(self) -> S3Credential:
        """Fetch credentials, with ``expires_at`` converted to stdlib UTC."""
        credential = super().__call__()
        expires_at = credential.get("expires_at")
        if expires_at is not None:
            credential["expires_at"] = expires_at.astimezone(UTC)
        return credential


#: STS error codes that mean "this endpoint cannot serve this caller", so the
#: next endpoint may. ``InvalidClientTokenId`` is what STS in an opt-in region
#: returns when the caller's account has not enabled that region (or the base
#: credentials are a token that region does not accept). Any other error
#: (``AccessDenied``, a bad ``ExternalId``) is the same on every endpoint and
#: is raised at once.
_STS_ENDPOINT_FALLBACK_CODES = frozenset(
    {"InvalidClientTokenId", "RegionDisabledException"}
)

#: STS region tried after the bucket's region when the caller has no ambient
#: region. A regional endpoint, never the global one: the global endpoint
#: issues version 1 session tokens by default (``GlobalEndpointTokenVersion``),
#: which S3 in an opt-in region rejects with ``InvalidToken``, while every
#: regional endpoint issues version 2 tokens, valid in every region.
#: ``us-east-1`` is enabled by default in every account, so the caller can
#: always reach it.
_STS_DEFAULT_REGIONAL_FALLBACK = "us-east-1"


class _RegionFallbackStsCredentialProvider(_UtcExpiryStsCredentialProvider):
    """``AssumeRole`` against an ordered list of STS endpoints.

    Each session in *sessions* targets one STS endpoint (its region, or the
    global endpoint when it has none). The first is tried; the next only when
    the call fails with a code in ``_STS_ENDPOINT_FALLBACK_CODES``. The session
    that succeeds moves to the front, so a credential refresh calls it first.
    """

    def __init__(
        self,
        sessions: list[boto3.Session],
        **kwargs: Unpack[AssumeRoleRequestRequestTypeDef],
    ) -> None:
        super().__init__(sessions[0], **kwargs)
        self._sessions = list(sessions)

    def __call__(self) -> S3Credential:
        """Fetch credentials from the first STS endpoint that serves the call."""
        for index, session in enumerate(self._sessions):
            self.session = session
            try:
                credential = super().__call__()
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "")
                if (
                    code not in _STS_ENDPOINT_FALLBACK_CODES
                    or index == len(self._sessions) - 1
                ):
                    raise
                _log().warning(
                    "S3 assume-role: STS endpoint %s rejected the call (%s); "
                    "trying the next endpoint",
                    session.region_name or "global",
                    code,
                )
                continue
            if index:
                self._sessions.insert(0, self._sessions.pop(index))
                _log().info(
                    "S3 assume-role: using STS endpoint %s",
                    session.region_name or "global",
                )
            return credential
        raise AssertionError("unreachable: the last endpoint re-raises")


def make_s3_assume_role_provider(
    *,
    role_arn: str,
    session_name: str = "atlan-application-sdk",
    region: str | None = None,
    base_access_key: str | None = None,
    base_secret_key: str | None = None,
    base_session_token: str | None = None,
    external_id: str | None = None,
    fallback_region: str | None = None,
) -> Any:
    """Return an obstore S3CredentialProvider that calls STS::AssumeRole.

    Wraps ``obstore.auth.boto3.StsCredentialProvider``.

    When *base_access_key* / *base_secret_key* are supplied they are used as
    the base credentials for the STS call (e.g., an operator-supplied IAM
    user with ``sts:AssumeRole`` permission).  *base_session_token* is
    required when those base credentials are themselves temporary (STS-derived).
    When all three are omitted the boto3 session falls back to its default
    credential chain (instance profile, env vars, etc.) for the STS call.

    *external_id* is sent as ``ExternalId`` after surrounding whitespace is
    stripped; a ``None`` or blank value is omitted (see
    ``_normalize_external_id``).

    *fallback_region* is the bucket's region. It adds a second STS endpoint
    for when the session's own endpoint cannot serve the call:

    * The session has a region (*region*, ``AWS_DEFAULT_REGION``, config, or
      the pod's ``AWS_REGION``): STS is
      called there first, then in *fallback_region*.
    * The session has no region: STS is called in *fallback_region* first,
      then in ``us-east-1`` (its regional endpoint, not the global one). STS
      in an opt-in region the caller's account has not enabled rejects the
      call with ``InvalidClientTokenId``; the global endpoint would serve it
      but issues a version 1 session token that S3 in an opt-in region
      rejects with ``InvalidToken``. A regional endpoint always issues a
      version 2 token, valid in every region, so both cases get a usable
      credential.

    The next endpoint is tried only on ``InvalidClientTokenId`` or
    ``RegionDisabledException``; the endpoint that works is kept for later
    refreshes. When *fallback_region* is unset, or both endpoints are the same
    region, the provider is the plain single-endpoint one.
    """
    session_kwargs: dict[str, Any] = {}
    if region:
        session_kwargs["region_name"] = region
    if base_access_key and base_secret_key:
        session_kwargs["aws_access_key_id"] = base_access_key
        session_kwargs["aws_secret_access_key"] = base_secret_key
        if base_session_token:
            session_kwargs["aws_session_token"] = base_session_token

    session = boto3.Session(**session_kwargs)

    sts_kwargs: dict[str, Any] = {
        "RoleArn": role_arn,
        "RoleSessionName": session_name,
    }
    resolved_external_id = _normalize_external_id(external_id)
    if resolved_external_id:
        sts_kwargs["ExternalId"] = resolved_external_id

    if not fallback_region:
        return _UtcExpiryStsCredentialProvider(session, **sts_kwargs)

    # botocore reads AWS_DEFAULT_REGION and config, not AWS_REGION, so the
    # pod's AWS_REGION is applied here.
    if session.region_name is None and os.environ.get("AWS_REGION"):
        session = boto3.Session(
            **{**session_kwargs, "region_name": os.environ["AWS_REGION"]}
        )
    # With an ambient region (the pod's own region, or an explicit *region*)
    # its regional endpoint is tried first: a caller can always reach STS in
    # the region it runs in. Without one, the bucket's regional endpoint goes
    # first, then us-east-1's regional endpoint — never the session default
    # (the global endpoint), whose version 1 token an opt-in region's S3
    # rejects after AssumeRole has already succeeded, too late to fall back.
    if session.region_name:
        regions = [session.region_name, fallback_region]
    else:
        regions = [fallback_region, _STS_DEFAULT_REGIONAL_FALLBACK]
    regions = list(dict.fromkeys(regions))
    sessions = [
        session
        if region == session.region_name
        else boto3.Session(**{**session_kwargs, "region_name": region})
        for region in regions
    ]
    if len(sessions) == 1:
        return _UtcExpiryStsCredentialProvider(sessions[0], **sts_kwargs)
    return _RegionFallbackStsCredentialProvider(sessions, **sts_kwargs)
