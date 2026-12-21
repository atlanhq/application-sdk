from __future__ import annotations

import contextlib
import contextvars
import re
import time
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from typing_extensions import deprecated

from application_sdk.common.aws_utils_errors import (
    AwsAssumeRoleError,
    AwsClientCreationError,
    AwsCredentialSourceConflictError,
    AwsCredentialSourceMissingError,
    AwsPartialCredentialsError,
    AwsRdsTokenError,
    AwsRegionNotFoundError,
)
from application_sdk.constants import AWS_SESSION_NAME

if TYPE_CHECKING:
    import boto3
    from botocore.config import Config
    from sqlalchemy.engine.url import URL

from application_sdk._logging import get_logger

__all__ = [
    "create_aws_client",
    "create_aws_session",
    "create_engine_url",
    "generate_aws_rds_token_with_iam_role",
    "generate_aws_rds_token_with_iam_user",
    "get_all_aws_regions",
    "get_cluster_credentials",
    "get_cluster_identifier",
    "get_region_name_from_hostname",
]


logger = get_logger(__name__)

#: Timeouts for the STS client behind ``AssumeRole``. botocore's defaults (60 s
#: connect, 60 s read, retried) let one unreachable STS endpoint hold a SQL
#: client's ``load()`` for minutes. Bounded, the worst case is two attempts of
#: connect + read, about 40 s; a caller with less time left than that shrinks
#: them further through ``_sts_deadline``.
_STS_CONNECT_TIMEOUT_SECONDS = 5.0
_STS_READ_TIMEOUT_SECONDS = 15.0
_STS_MAX_ATTEMPTS = 2
#: Floor for each shrunk timeout: a zero or negative timeout means "none" to
#: some socket layers, the opposite of what an expired deadline wants.
_STS_MIN_TIMEOUT_SECONDS = 1.0

#: Age at which an RDS IAM auth token is replaced before the next new
#: connection. RDS accepts a token for new connections for 15 minutes after it
#: is generated; refreshing at 10 leaves room for the time spent building it
#: and for clock skew. An open connection is unaffected by its token expiring.
_RDS_AUTH_TOKEN_REFRESH_SECONDS = 10 * 60.0

#: ``time.monotonic()`` by which an STS call made in this context must finish,
#: or None for the fixed bounds above. A context variable rather than a
#: parameter so it reaches ``AssumeRole`` through any connector's override of
#: ``get_sqlalchemy_connection_string``; ``run_in_thread`` copies it into the
#: worker thread.
_STS_DEADLINE: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "_STS_DEADLINE", default=None
)


@contextlib.contextmanager
def _sts_deadline(seconds: float) -> Iterator[None]:
    """Fit STS calls made in this context into the next ``seconds``.

    Cancelling the await of an offloaded call does not stop its thread, so a
    caller that gives up at a deadline must also have the call itself stop by
    then — otherwise a hung ``AssumeRole`` holds a blocking-pool thread for
    the full fixed bounds after the caller has moved on.

    Only ever shrinks the fixed bounds; a deadline further out than they reach
    changes nothing. Enter it before ``run_in_thread`` so the copied context
    carries it.
    """
    token = _STS_DEADLINE.set(time.monotonic() + seconds)
    try:
        yield
    finally:
        _STS_DEADLINE.reset(token)


def _sts_client_config() -> Config:
    """The STS client's timeouts and retries, fitted to any ``_sts_deadline``."""
    from botocore.config import Config  # noqa: PLC0415 — optional dep: botocore

    connect = _STS_CONNECT_TIMEOUT_SECONDS
    read = _STS_READ_TIMEOUT_SECONDS
    attempts = _STS_MAX_ATTEMPTS
    deadline = _STS_DEADLINE.get()
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining < attempts * (connect + read):
            # One attempt, its connect and read sharing what is left.
            attempts = 1
            connect = max(_STS_MIN_TIMEOUT_SECONDS, min(connect, remaining / 4))
            read = max(_STS_MIN_TIMEOUT_SECONDS, min(read, remaining - connect))
    return Config(
        connect_timeout=connect,
        read_timeout=read,
        retries={"total_max_attempts": attempts, "mode": "standard"},
    )


def _normalize_external_id(external_id: str | None) -> str | None:
    """Return the STS ``ExternalId`` to send, or ``None`` to omit it.

    Shared by every ``AssumeRole`` call site so they agree on what counts as
    "set". Surrounding whitespace is stripped: STS's ExternalId pattern
    (``[\\w+=,.@:/-]*``) admits none, so a padded value pasted into a credential
    form can only ever fail. A blank result is ``None``, because STS rejects an
    empty ExternalId (min length 2) and trust policies without an external-id
    condition must not be forced to send one.
    """
    if external_id is None:
        return None
    return external_id.strip() or None


def get_region_name_from_hostname(hostname: str) -> str:
    """
    Extract region name from AWS RDS endpoint.
    Example: database-1.abc123xyz.us-east-1.rds.amazonaws.com -> us-east-1

    Args:
        hostname (str): The RDS host endpoint

    Returns:
        str: AWS region name
    """
    match = re.search(r"\.([a-z]{2}(?:-gov|-iso[a-z]?)?-[a-z]+-\d)\.", hostname)
    if match:
        return match.group(1)
    # Some services may use - instead of . (rare)
    match = re.search(r"-([a-z]{2}(?:-gov|-iso[a-z]?)?-[a-z]+-\d)\.", hostname)
    if match:
        return match.group(1)
    raise AwsRegionNotFoundError()


def generate_aws_rds_token_with_iam_role(
    role_arn: str,
    host: str,
    user: str,
    external_id: str | None = None,
    session_name: str = AWS_SESSION_NAME,
    port: int = 5432,
    region: str | None = None,
    aws_access_key_id: str | None = None,
    aws_secret_access_key: str | None = None,
    aws_session_token: str | None = None,
) -> str:
    """
    Get temporary AWS credentials by assuming a role and generate RDS auth token.

    Args:
        role_arn (str): The ARN of the role to assume
        host (str): The RDS host endpoint
        user (str): The database username
        external_id (str, optional): The external ID to use for the session
        session_name (str, optional): Name of the temporary session
        port (int, optional): Database port
        region (str, optional): AWS region name
        aws_access_key_id (str, optional): Access key for the STS ``assume_role``
            call. Supply with ``aws_secret_access_key`` to authenticate
            explicitly instead of via boto3's default credential chain.
        aws_secret_access_key (str, optional): Secret key paired with
            ``aws_access_key_id``. Both must be given, or both omitted (``None``);
            a half-supplied pair raises ``AwsPartialCredentialsError`` rather
            than falling through to the default chain.
        aws_session_token (str, optional): Session token for temporary caller
            credentials. Requires the access-key pair; omitted when using
            long-lived keys.
    Returns:
        str: RDS authentication token

    Raises:
        AwsPartialCredentialsError: If exactly one of ``aws_access_key_id`` /
            ``aws_secret_access_key`` is supplied, or if ``aws_session_token``
            is supplied without the pair.
    """
    # Fail closed on a partial pair before any AWS call: falling through to
    # the default chain would assume the role as whatever ambient identity is
    # present, not the account the caller meant. Default chain only when both
    # keys are omitted (None). A session token is only valid with the pair.
    has_access_key = aws_access_key_id is not None
    has_secret_key = aws_secret_access_key is not None
    has_session_token = aws_session_token is not None
    if has_access_key != has_secret_key or (
        has_session_token and not (has_access_key and has_secret_key)
    ):
        raise AwsPartialCredentialsError()

    from botocore.exceptions import (  # noqa: PLC0415 — optional dep: botocore
        ClientError,
    )

    try:
        from boto3 import client  # noqa: PLC0415 — optional dep: boto3

        resolved_region = region or get_region_name_from_hostname(host)
        # Take credentials explicitly when the caller has them, mirroring
        # generate_aws_rds_token_with_iam_user above. Without this parameter a
        # caller holding resolved credentials can only reach the default chain
        # by staging them into os.environ and restoring them afterwards — and
        # os.environ is process-global, so concurrent callers race: one can
        # observe another's staged value as the "original" and restore a live
        # credential into the ambient environment instead of clearing it.
        sts_kwargs: dict[str, Any] = {
            "region_name": resolved_region,
            "config": _sts_client_config(),
        }
        if has_access_key and has_secret_key:
            sts_kwargs["aws_access_key_id"] = aws_access_key_id
            sts_kwargs["aws_secret_access_key"] = aws_secret_access_key
            if has_session_token:
                sts_kwargs["aws_session_token"] = aws_session_token
        sts_client = client("sts", **sts_kwargs)
        assume_role_kwargs: dict[str, Any] = {
            "RoleArn": role_arn,
            "RoleSessionName": session_name,
        }
        resolved_external_id = _normalize_external_id(external_id)
        if resolved_external_id:
            assume_role_kwargs["ExternalId"] = resolved_external_id
        assumed_role = sts_client.assume_role(**assume_role_kwargs)

        credentials = assumed_role["Credentials"]
        aws_client = create_aws_client(
            service="rds",
            region=resolved_region,
            temp_credentials=credentials,
        )
        token: str = aws_client.generate_db_auth_token(
            DBHostname=host, Port=port, DBUsername=user
        )
        return token

    except ClientError as e:
        raise AwsAssumeRoleError(cause=e) from e


def generate_aws_rds_token_with_iam_user(
    aws_access_key_id: str,
    aws_secret_access_key: str,
    host: str,
    user: str,
    port: int = 5432,
    region: str | None = None,
) -> str:
    """
    Generate RDS auth token using IAM user credentials.

    Args:
        aws_access_key_id (str): AWS access key ID
        aws_secret_access_key (str): AWS secret access key
        host (str): The RDS host endpoint
        user (str): The database username
        port (int, optional): Database port
        region (str, optional): AWS region name
    Returns:
        str: RDS authentication token
    """
    try:
        from boto3 import client  # noqa: PLC0415 — optional dep: boto3

        aws_client = client(
            "rds",
            aws_access_key_id=aws_access_key_id,
            aws_secret_access_key=aws_secret_access_key,
            region_name=region or get_region_name_from_hostname(host),
        )
        token = aws_client.generate_db_auth_token(
            DBHostname=host, Port=port, DBUsername=user
        )
        return token
    # conformance: ignore[E004] exception translation layer; broad catch converts to typed AwsRdsTokenError and re-raises
    except Exception as e:
        raise AwsRdsTokenError(cause=e) from e


def _get_cluster_identifier(aws_client) -> str | None:
    """
    Retrieve the cluster identifier from AWS Redshift clusters.

    Args:
        aws_client: Boto3 Redshift client instance

    Returns:
        str: The cluster identifier

    Raises:
        RuntimeError: If no clusters are found
    """
    clusters = aws_client.describe_clusters()

    for cluster in clusters["Clusters"]:
        cluster_identifier = cluster.get("ClusterIdentifier")
        if cluster_identifier:
            # Optionally, you can add logic to filter clusters if needed
            # we are reading first clusters ID if not provided
            return cluster_identifier  # Just return the string
    return None


@deprecated(
    "get_cluster_identifier is deprecated; use the Redshift client's describe_clusters() directly instead — will be "
    "removed in v4.0."
)
def get_cluster_identifier(aws_client) -> str | None:
    """The first Redshift cluster's identifier, or ``None`` when there is none.

    .. deprecated:: 3.58.0
        Call ``describe_clusters()`` on the boto3 Redshift client. Will be
        removed in v4.0.
    """
    return _get_cluster_identifier(aws_client)


@deprecated(
    "create_aws_session is deprecated; use boto3.Session(aws_access_key_id=..., aws_secret_access_key=...) instead — will be "
    "removed in v4.0."
)
def create_aws_session(credentials: dict[str, Any]) -> boto3.Session:
    """
    Create a boto3 session with AWS credentials.

    .. deprecated:: 3.58.0
        Build ``boto3.Session`` directly. Will be removed in v4.0.

    Args:
        credentials: Dictionary containing AWS credentials

    Returns:
        boto3.Session: Configured boto3 session
    """
    import boto3  # noqa: PLC0415 — optional dep: boto3

    aws_access_key_id = credentials.get("aws_access_key_id") or credentials.get(
        "username"
    )
    aws_secret_access_key = credentials.get("aws_secret_access_key") or credentials.get(
        "password"
    )

    return boto3.Session(
        aws_access_key_id=aws_access_key_id,
        aws_secret_access_key=aws_secret_access_key,
    )


@deprecated(
    "get_cluster_credentials is deprecated; use the Redshift client's get_cluster_credentials_with_iam() directly instead — will be "
    "removed in v4.0."
)
def get_cluster_credentials(
    aws_client, credentials: dict[str, Any], extra: dict[str, Any]
) -> dict[str, str]:
    """
    Retrieve cluster credentials using IAM authentication.

    .. deprecated:: 3.58.0
        Call ``get_cluster_credentials_with_iam()`` on the boto3 Redshift client. Will be removed in v4.0.

    Args:
        aws_client: Boto3 Redshift client instance
        credentials: Dictionary containing connection credentials

    Returns:
        Dict[str, str]: Dictionary containing DbUser and DbPassword
    """
    database = extra["database"]
    cluster_identifier = credentials.get("cluster_id") or _get_cluster_identifier(
        aws_client
    )
    return aws_client.get_cluster_credentials_with_iam(
        DbName=database,
        ClusterIdentifier=cluster_identifier,
    )


def create_aws_client(
    service: str,
    region: str,
    session: boto3.Session | None = None,
    temp_credentials: dict[str, str] | None = None,
    use_default_credentials: bool = False,
) -> Any:
    """
    Create an AWS client with flexible credential options.

    Args:
        service: AWS service name (e.g., 'redshift', 'redshift-serverless', 'sts', 'rds')
        region: AWS region name
        session: Optional boto3 session instance. If provided, uses session credentials
        temp_credentials: Optional dictionary containing temporary credentials from assume_role.
                         Must contain 'AccessKeyId', 'SecretAccessKey', and 'SessionToken'
        use_default_credentials: If True, uses default AWS credentials (environment, IAM role, etc.)
                                This is the fallback if no other credentials are provided

    Returns:
        AWS client instance

    Raises:
        AwsCredentialSourceMissingError: If no credential source is provided
        AwsCredentialSourceConflictError: If more than one credential source is provided
        AwsClientCreationError: If client creation fails

    Examples:
        Using temporary credentials::

            client = create_aws_client(
                service="redshift",
                region="us-east-1",
                temp_credentials={
                    "AccessKeyId": "AKIA...",
                    "SecretAccessKey": "...",
                    "SessionToken": "..."
                }
            )

        Using a session::

            session = boto3.Session(profile_name="my-profile")
            client = create_aws_client(
                service="rds",
                region="us-west-2",
                session=session
            )

        Using default credentials::

            client = create_aws_client(
                service="sts",
                region="us-east-1",
                use_default_credentials=True
            )
    """
    # Validate credential options
    credential_sources = sum(
        [session is not None, temp_credentials is not None, use_default_credentials]
    )

    if credential_sources == 0:
        raise AwsCredentialSourceMissingError()
    if credential_sources > 1:
        raise AwsCredentialSourceConflictError()

    import boto3  # noqa: PLC0415 — optional dep: boto3

    try:
        # Priority 1: Use provided session
        if session is not None:
            logger.debug(
                "Creating AWS client using provided session service=%s region=%s",
                service,
                region,
            )
            return session.client(service, region_name=region)  # pyright: ignore[reportArgumentType, reportCallIssue, reportUnknownMemberType]

        # Priority 2: Use temporary credentials
        if temp_credentials is not None:
            logger.debug(
                "Creating AWS client using temporary credentials service=%s region=%s",
                service,
                region,
            )
            return boto3.client(  # pyright: ignore[reportCallIssue, reportUnknownMemberType]
                service,
                aws_access_key_id=temp_credentials["AccessKeyId"],
                aws_secret_access_key=temp_credentials["SecretAccessKey"],
                aws_session_token=temp_credentials["SessionToken"],
                region_name=region,
            )

        # Priority 3: Use default credentials
        if use_default_credentials:
            logger.debug(
                "Creating AWS client using default credentials service=%s region=%s",
                service,
                region,
            )
            return boto3.client(service, region_name=region)  # pyright: ignore[reportArgumentType, reportCallIssue, reportUnknownMemberType]

    # conformance: ignore[E004] exception translation layer; broad catch converts to typed AwsClientCreationError and re-raises
    except Exception as e:
        raise AwsClientCreationError(service=service, cause=e) from e


@deprecated(
    "create_engine_url is deprecated; use sqlalchemy.engine.URL.create() instead — will be "
    "removed in v4.0."
)
def create_engine_url(
    drivername: str,
    credentials: dict[str, Any],
    cluster_credentials: dict[str, str],
    extra: dict[str, Any],
) -> URL:
    """
    Create SQLAlchemy engine URL for Redshift connection.

    .. deprecated:: 3.58.0
        Call ``sqlalchemy.engine.URL.create()``. Will be removed in v4.0.

    Args:
        credentials: Dictionary containing connection credentials
        cluster_credentials: Dictionary containing DbUser and DbPassword

    Returns:
        URL: SQLAlchemy engine URL
    """
    from sqlalchemy.engine.url import URL  # noqa: PLC0415 — optional dep: sqlalchemy

    host = credentials["host"]
    port = credentials.get("port")
    database = extra["database"]

    return URL.create(
        drivername=drivername,
        username=cluster_credentials["DbUser"],
        password=cluster_credentials["DbPassword"],
        host=host,
        port=port,
        database=database,
    )


@deprecated(
    "get_all_aws_regions is deprecated; use the EC2 client's describe_regions() directly instead — will be "
    "removed in v4.0."
)
def get_all_aws_regions() -> list[str]:
    """
    Get all available AWS regions dynamically using EC2 describe_regions API.

    .. deprecated:: 3.58.0
        Call ``describe_regions()`` on a boto3 EC2 client. Will be removed in v4.0.

    Returns:
        list[str]: List of all AWS region names
    Raises:
        Exception: If unable to retrieve regions from AWS
    """
    try:
        import boto3  # noqa: PLC0415 — optional dep: boto3

        # Use us-east-1 as the default region for the EC2 client since it's always available
        ec2_client = boto3.client("ec2", region_name="us-east-1")
        response = ec2_client.describe_regions()
        regions = [region["RegionName"] for region in response["Regions"]]
        return sorted(regions)  # Sort for consistent ordering
    except Exception:
        # Fallback to a comprehensive hardcoded list if API call fails
        logger.warning(
            "Failed to retrieve AWS regions dynamically, using fallback list",
            exc_info=True,
        )
        return [
            "ap-northeast-1",
            "ap-south-1",
            "ap-southeast-1",
            "ap-southeast-2",
            "aws-global",
            "ca-central-1",
            "eu-central-1",
            "eu-north-1",
            "eu-west-1",
            "eu-west-2",
            "eu-west-3",
            "sa-east-1",
            "us-east-1",
            "us-east-2",
            "us-west-1",
            "us-west-2",
        ]
