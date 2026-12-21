from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from application_sdk.common import aws_utils
from application_sdk.common.aws_utils import (
    _normalize_external_id,
    _sts_client_config,
    _sts_deadline,
    create_aws_client,
    create_aws_session,
    create_engine_url,
    generate_aws_rds_token_with_iam_role,
    generate_aws_rds_token_with_iam_user,
    get_all_aws_regions,
    get_cluster_credentials,
    get_cluster_identifier,
    get_region_name_from_hostname,
)
from application_sdk.common.aws_utils_errors import (
    AwsClientCreationError,
    AwsCredentialSourceConflictError,
    AwsCredentialSourceMissingError,
    AwsPartialCredentialsError,
    AwsRdsTokenError,
    AwsRegionNotFoundError,
)


class TestAWSUtils:
    """Test suite for AWS utility functions."""

    def test_get_region_name_from_hostname_valid(self):
        """Test extracting region from valid hostname."""
        hostname = "database-1.abc123xyz.us-east-1.rds.amazonaws.com"
        result = get_region_name_from_hostname(hostname)
        assert result == "us-east-1"

    def test_get_region_name_from_hostname_invalid(self):
        """Test extracting region from invalid hostname."""
        hostname = "invalid.hostname.com"
        with pytest.raises(AwsRegionNotFoundError):
            get_region_name_from_hostname(hostname)

    @patch("boto3.client")
    def test_generate_aws_rds_token_with_iam_role_success(self, mock_client):
        """Test successful RDS token generation with IAM role."""
        mock_sts = MagicMock()
        mock_rds = MagicMock()
        mock_client.side_effect = [mock_sts, mock_rds]

        mock_sts.assume_role.return_value = {
            "Credentials": {
                "AccessKeyId": "test_key",
                "SecretAccessKey": "test_secret",
                "SessionToken": "test_token",
            }
        }
        mock_rds.generate_db_auth_token.return_value = "test_token"

        result = generate_aws_rds_token_with_iam_role(
            role_arn="arn:aws:iam::123456789012:role/test-role",
            host="database-1.abc123xyz.us-east-1.rds.amazonaws.com",
            user="test_user",
            port=6543,
        )

        assert result == "test_token"
        rds_call = mock_client.call_args_list[1]
        assert rds_call.args == ("rds",)
        assert rds_call.kwargs == {
            "aws_access_key_id": "test_key",
            "aws_secret_access_key": "test_secret",
            "aws_session_token": "test_token",
            "region_name": "us-east-1",
        }
        mock_rds.generate_db_auth_token.assert_called_once_with(
            DBHostname="database-1.abc123xyz.us-east-1.rds.amazonaws.com",
            Port=6543,
            DBUsername="test_user",
        )

    @patch("boto3.client")
    def test_generate_aws_rds_token_with_iam_user_success(self, mock_client):
        """Test successful RDS token generation with IAM user."""
        mock_rds = MagicMock()
        mock_client.return_value = mock_rds
        mock_rds.generate_db_auth_token.return_value = "test_token"

        result = generate_aws_rds_token_with_iam_user(
            aws_access_key_id="test_key",
            aws_secret_access_key="test_secret",
            host="database-1.abc123xyz.us-east-1.rds.amazonaws.com",
            user="test_user",
            port=6543,
        )

        assert result == "test_token"
        # The IAM user's keys must reach the RDS client; without them boto3
        # falls back to the default chain and signs as the pod's role.
        mock_client.assert_called_once_with(
            "rds",
            aws_access_key_id="test_key",
            aws_secret_access_key="test_secret",
            region_name="us-east-1",
        )
        mock_rds.generate_db_auth_token.assert_called_once_with(
            DBHostname="database-1.abc123xyz.us-east-1.rds.amazonaws.com",
            Port=6543,
            DBUsername="test_user",
        )

    @patch("boto3.client")
    def test_generate_aws_rds_token_with_iam_role_with_explicit_region(
        self, mock_client
    ):
        """Test RDS token generation with IAM role using explicit region."""
        mock_sts = MagicMock()
        mock_rds = MagicMock()
        mock_client.side_effect = [mock_sts, mock_rds]

        mock_sts.assume_role.return_value = {
            "Credentials": {
                "AccessKeyId": "test_key",
                "SecretAccessKey": "test_secret",
                "SessionToken": "test_token",
            }
        }
        mock_rds.generate_db_auth_token.return_value = "test_token"

        result = generate_aws_rds_token_with_iam_role(
            role_arn="arn:aws:iam::123456789012:role/test-role",
            host="test.host.com",
            user="test_user",
            region="us-west-2",
        )

        assert result == "test_token"
        rds_call = mock_client.call_args_list[1]
        assert rds_call.args == ("rds",)
        assert rds_call.kwargs == {
            "aws_access_key_id": "test_key",
            "aws_secret_access_key": "test_secret",
            "aws_session_token": "test_token",
            "region_name": "us-west-2",
        }
        mock_rds.generate_db_auth_token.assert_called_once_with(
            DBHostname="test.host.com", Port=5432, DBUsername="test_user"
        )

    @patch("boto3.client")
    def test_generate_aws_rds_token_with_iam_user_with_explicit_region(
        self, mock_client
    ):
        """Test RDS token generation with IAM user using explicit region."""
        mock_rds = MagicMock()
        mock_client.return_value = mock_rds
        mock_rds.generate_db_auth_token.return_value = "test_token"

        result = generate_aws_rds_token_with_iam_user(
            aws_access_key_id="test_key",
            aws_secret_access_key="test_secret",
            host="test.host.com",
            user="test_user",
            region="us-west-2",
        )

        assert result == "test_token"
        mock_client.assert_called_once_with(
            "rds",
            aws_access_key_id="test_key",
            aws_secret_access_key="test_secret",
            region_name="us-west-2",
        )
        mock_rds.generate_db_auth_token.assert_called_once_with(
            DBHostname="test.host.com", Port=5432, DBUsername="test_user"
        )

    @patch("boto3.client")
    def test_generate_aws_rds_token_with_iam_role_omits_external_id_when_blank(
        self, mock_client
    ):
        """ExternalId must NOT be sent to STS when external_id is None or empty.

        AWS STS rejects ExternalId shorter than 2 characters with
        ParamValidationError. Trust policies that don't require an external
        ID are valid; the SDK must not force one. Regression test for HYP-1445.
        """
        for blank in (None, "", "   "):
            mock_client.reset_mock()
            mock_sts = MagicMock()
            mock_rds = MagicMock()
            mock_client.side_effect = [mock_sts, mock_rds]
            mock_sts.assume_role.return_value = {
                "Credentials": {
                    "AccessKeyId": "test_key",
                    "SecretAccessKey": "test_secret",
                    "SessionToken": "test_token",
                }
            }
            mock_rds.generate_db_auth_token.return_value = "test_token"

            generate_aws_rds_token_with_iam_role(
                role_arn="arn:aws:iam::123456789012:role/test-role",
                host="database-1.abc123xyz.us-east-1.rds.amazonaws.com",
                user="test_user",
                external_id=blank,
            )

            kwargs = mock_sts.assume_role.call_args.kwargs
            assert "ExternalId" not in kwargs, (
                f"ExternalId must not be passed when external_id={blank!r}; "
                f"got {kwargs!r}"
            )

    @patch("boto3.client")
    def test_generate_aws_rds_token_with_iam_role_passes_external_id_when_set(
        self, mock_client
    ):
        """ExternalId must be forwarded verbatim to STS when provided."""
        mock_sts = MagicMock()
        mock_rds = MagicMock()
        mock_client.side_effect = [mock_sts, mock_rds]
        mock_sts.assume_role.return_value = {
            "Credentials": {
                "AccessKeyId": "test_key",
                "SecretAccessKey": "test_secret",
                "SessionToken": "test_token",
            }
        }
        mock_rds.generate_db_auth_token.return_value = "test_token"

        generate_aws_rds_token_with_iam_role(
            role_arn="arn:aws:iam::123456789012:role/test-role",
            host="database-1.abc123xyz.us-east-1.rds.amazonaws.com",
            user="test_user",
            external_id="my-external-id",
        )

        kwargs = mock_sts.assume_role.call_args.kwargs
        assert kwargs.get("ExternalId") == "my-external-id"

    @patch("boto3.client")
    def test_generate_aws_rds_token_with_iam_role_strips_external_id(self, mock_client):
        """A padded external ID reaches STS trimmed (STS admits no whitespace)."""
        mock_sts = MagicMock()
        mock_rds = MagicMock()
        mock_client.side_effect = [mock_sts, mock_rds]
        mock_sts.assume_role.return_value = {
            "Credentials": {
                "AccessKeyId": "test_key",
                "SecretAccessKey": "test_secret",
                "SessionToken": "test_token",
            }
        }
        mock_rds.generate_db_auth_token.return_value = "test_token"

        generate_aws_rds_token_with_iam_role(
            role_arn="arn:aws:iam::123456789012:role/test-role",
            host="database-1.abc123xyz.us-east-1.rds.amazonaws.com",
            user="test_user",
            external_id="  my-external-id\n",
        )

        kwargs = mock_sts.assume_role.call_args.kwargs
        assert kwargs.get("ExternalId") == "my-external-id"

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("ext-id-123", "ext-id-123"),
            ("  ext-id-123\t", "ext-id-123"),
            ("", None),
            ("   ", None),
            (None, None),
        ],
    )
    def test_normalize_external_id(self, raw: str | None, expected: str | None):
        """The one rule every AssumeRole call site applies to ExternalId."""
        assert _normalize_external_id(raw) == expected

    @patch("boto3.client")
    def test_generate_aws_rds_token_with_iam_role_passes_explicit_credentials(
        self, mock_client
    ):
        """Explicit credentials must reach the STS client, not the default chain.

        Without them a caller holding resolved credentials can only authenticate
        by staging them into ``os.environ``; ``os.environ`` is process-global, so
        concurrent callers race over it.
        """
        mock_sts = MagicMock()
        mock_rds = MagicMock()
        mock_client.side_effect = [mock_sts, mock_rds]
        mock_sts.assume_role.return_value = {
            "Credentials": {
                "AccessKeyId": "assumed_key",
                "SecretAccessKey": "assumed_secret",
                "SessionToken": "assumed_token",
            }
        }
        mock_rds.generate_db_auth_token.return_value = "test_token"

        generate_aws_rds_token_with_iam_role(
            role_arn="arn:aws:iam::123456789012:role/test-role",
            host="database-1.abc123xyz.us-east-1.rds.amazonaws.com",
            user="test_user",
            aws_access_key_id="caller_key",
            aws_secret_access_key="caller_secret",
        )

        sts_kwargs = mock_client.call_args_list[0].kwargs
        assert sts_kwargs.get("aws_access_key_id") == "caller_key"
        assert sts_kwargs.get("aws_secret_access_key") == "caller_secret"
        assert "aws_session_token" not in sts_kwargs
        assert sts_kwargs.get("region_name") == "us-east-1"

    @patch("boto3.client")
    def test_generate_aws_rds_token_with_iam_role_passes_session_token(
        self, mock_client
    ):
        """Temporary caller credentials must reach STS with the session token."""
        mock_sts = MagicMock()
        mock_rds = MagicMock()
        mock_client.side_effect = [mock_sts, mock_rds]
        mock_sts.assume_role.return_value = {
            "Credentials": {
                "AccessKeyId": "assumed_key",
                "SecretAccessKey": "assumed_secret",
                "SessionToken": "assumed_token",
            }
        }
        mock_rds.generate_db_auth_token.return_value = "test_token"

        generate_aws_rds_token_with_iam_role(
            role_arn="arn:aws:iam::123456789012:role/test-role",
            host="database-1.abc123xyz.us-east-1.rds.amazonaws.com",
            user="test_user",
            aws_access_key_id="caller_key",
            aws_secret_access_key="caller_secret",
            aws_session_token="caller_session",
        )

        sts_kwargs = mock_client.call_args_list[0].kwargs
        assert sts_kwargs.get("aws_access_key_id") == "caller_key"
        assert sts_kwargs.get("aws_secret_access_key") == "caller_secret"
        assert sts_kwargs.get("aws_session_token") == "caller_session"

    @patch("boto3.client")
    def test_generate_aws_rds_token_with_iam_role_bounds_sts_calls(self, mock_client):
        """The STS client carries explicit timeouts and a retry cap.

        botocore's defaults (60 s connect, 60 s read, retried) let one
        unreachable STS endpoint hold a SQL client's load() for minutes.
        """
        mock_sts = MagicMock()
        mock_client.side_effect = [mock_sts, MagicMock()]
        mock_sts.assume_role.return_value = {
            "Credentials": {
                "AccessKeyId": "assumed_key",
                "SecretAccessKey": "assumed_secret",
                "SessionToken": "assumed_token",
            }
        }

        generate_aws_rds_token_with_iam_role(
            role_arn="arn:aws:iam::123456789012:role/test-role",
            host="database-1.abc123xyz.us-east-1.rds.amazonaws.com",
            user="test_user",
        )

        assert mock_client.call_args_list[0].args == ("sts",)
        config = mock_client.call_args_list[0].kwargs["config"]
        assert config.connect_timeout == 5
        assert config.read_timeout == 15
        assert config.retries == {"total_max_attempts": 2, "mode": "standard"}

    def test_sts_config_keeps_fixed_bounds_without_a_deadline(self):
        config = _sts_client_config()
        assert (config.connect_timeout, config.read_timeout) == (5, 15)
        assert config.retries == {"total_max_attempts": 2, "mode": "standard"}

    def test_sts_config_keeps_fixed_bounds_when_the_deadline_is_far(self):
        with _sts_deadline(100):
            config = _sts_client_config()
        assert (config.connect_timeout, config.read_timeout) == (5, 15)
        assert config.retries == {"total_max_attempts": 2, "mode": "standard"}

    def test_sts_config_fits_one_attempt_into_a_near_deadline(self):
        """A call that would outlive its caller's deadline shrinks to fit it.

        The caller stops waiting at the deadline but cannot stop the worker
        thread, so the call itself must end by then.

        The module's clock is frozen, so "what is left" is exactly the 10s set
        rather than whatever the runner left of it by the second reading.
        """
        frozen = SimpleNamespace(monotonic=lambda: 1000.0)
        with patch.object(aws_utils, "time", frozen), _sts_deadline(10):
            config = _sts_client_config()
        assert config.retries == {"total_max_attempts": 1, "mode": "standard"}
        assert (config.connect_timeout, config.read_timeout) == (2.5, 7.5)

    def test_sts_config_floors_an_expired_deadline(self):
        # Zero would mean "no timeout" to some socket layers.
        with _sts_deadline(-5):
            config = _sts_client_config()
        assert (config.connect_timeout, config.read_timeout) == (1, 1)
        assert config.retries == {"total_max_attempts": 1, "mode": "standard"}

    def test_sts_deadline_is_scoped_to_its_context(self):
        with _sts_deadline(10):
            pass
        assert _sts_client_config().retries["total_max_attempts"] == 2

    def test_generate_aws_rds_token_with_iam_role_raises_when_partial(self):
        """A half-supplied pair must fail closed, not fall through to the default chain.

        Falling through would assume the role as whatever ambient identity is
        present (env / instance profile), not the account the caller meant.
        """
        with pytest.raises(AwsPartialCredentialsError) as exc_info:
            generate_aws_rds_token_with_iam_role(
                role_arn="arn:aws:iam::123456789012:role/test-role",
                host="database-1.abc123xyz.us-east-1.rds.amazonaws.com",
                user="test_user",
                aws_access_key_id="caller_key",
            )
        assert exc_info.value.code == "INVALID_INPUT_AWS_PARTIAL_CREDENTIALS"

    def test_generate_aws_rds_token_with_iam_role_raises_when_secret_only(self):
        """Secret without access key is the other half of a partial pair."""
        with pytest.raises(AwsPartialCredentialsError):
            generate_aws_rds_token_with_iam_role(
                role_arn="arn:aws:iam::123456789012:role/test-role",
                host="database-1.abc123xyz.us-east-1.rds.amazonaws.com",
                user="test_user",
                aws_secret_access_key="caller_secret",
            )

    def test_generate_aws_rds_token_with_iam_role_raises_when_token_without_pair(
        self,
    ):
        """A session token without the key pair is incomplete explicit credentials."""
        with pytest.raises(AwsPartialCredentialsError):
            generate_aws_rds_token_with_iam_role(
                role_arn="arn:aws:iam::123456789012:role/test-role",
                host="database-1.abc123xyz.us-east-1.rds.amazonaws.com",
                user="test_user",
                aws_session_token="caller_session",
            )

    @patch("boto3.client")
    def test_generate_aws_rds_token_with_iam_role_error(self, mock_client):
        """Test error handling in RDS token generation with IAM role."""
        from botocore.exceptions import ClientError

        mock_client.side_effect = ClientError(
            error_response={
                "Error": {"Code": "AccessDenied", "Message": "Access denied"}
            },
            operation_name="AssumeRole",
        )

        from application_sdk.common.aws_utils_errors import AwsAssumeRoleError

        with pytest.raises(AwsAssumeRoleError) as exc_info:
            generate_aws_rds_token_with_iam_role(
                role_arn="arn:aws:iam::123456789012:role/test-role",
                host="database-1.abc123xyz.us-east-1.rds.amazonaws.com",
                user="test_user",
            )
        assert exc_info.value.code == "PERMISSION_AWS_ROLE"

    @patch("boto3.client")
    def test_generate_aws_rds_token_with_iam_user_error(self, mock_client):
        """Test error handling in RDS token generation with IAM user."""
        mock_client.side_effect = Exception("AWS service error")

        with pytest.raises(AwsRdsTokenError):
            generate_aws_rds_token_with_iam_user(
                aws_access_key_id="test_key",
                aws_secret_access_key="test_secret",
                host="database-1.abc123xyz.us-east-1.rds.amazonaws.com",
                user="test_user",
            )

    def test_get_region_name_from_hostname_various_regions(self):
        """Test region extraction from various AWS regions."""
        test_cases = [
            ("db.us-west-2.rds.amazonaws.com", "us-west-2"),
            ("db.eu-west-1.rds.amazonaws.com", "eu-west-1"),
            ("db.ap-southeast-1.rds.amazonaws.com", "ap-southeast-1"),
            ("db.ca-central-1.rds.amazonaws.com", "ca-central-1"),
            ("db.me-south-1.rds.amazonaws.com", "me-south-1"),
            ("db.sa-east-1.rds.amazonaws.com", "sa-east-1"),
            ("db.af-south-1.rds.amazonaws.com", "af-south-1"),
            ("db.us-gov-west-1.rds.amazonaws.com", "us-gov-west-1"),
            ("db.us-gov-east-1.rds.amazonaws.com", "us-gov-east-1"),
            ("db.us-iso-east-1.rds.c2s.ic.gov", "us-iso-east-1"),
        ]

        for hostname, expected_region in test_cases:
            result = get_region_name_from_hostname(hostname)
            assert result == expected_region

    def test_get_region_name_from_hostname_with_dash_separator(self):
        """Test region extraction with dash separator (rare case)."""
        test_cases = [
            ("db-us-west-2.rds.amazonaws.com", "us-west-2"),
            ("my-db-us-west-2.rds.amazonaws.com", "us-west-2"),
            ("my-db-us-gov-west-1.rds.amazonaws.com", "us-gov-west-1"),
        ]

        for hostname, expected_region in test_cases:
            assert get_region_name_from_hostname(hostname) == expected_region

    # Tests for get_cluster_identifier
    def test_get_cluster_identifier_success(self):
        """Test successful cluster identifier retrieval."""
        mock_client = MagicMock()
        mock_client.describe_clusters.return_value = {
            "Clusters": [
                {"ClusterIdentifier": "test-cluster-1"},
                {"ClusterIdentifier": "test-cluster-2"},
            ]
        }

        result = get_cluster_identifier(mock_client)
        assert result == "test-cluster-1"

    def test_get_cluster_identifier_no_clusters(self):
        """Test cluster identifier retrieval when no clusters exist."""
        mock_client = MagicMock()
        mock_client.describe_clusters.return_value = {"Clusters": []}

        result = get_cluster_identifier(mock_client)
        assert result is None

    def test_get_cluster_identifier_no_identifier(self):
        """Test cluster identifier retrieval when cluster has no identifier."""
        mock_client = MagicMock()
        mock_client.describe_clusters.return_value = {
            "Clusters": [{"ClusterStatus": "available"}]
        }

        result = get_cluster_identifier(mock_client)
        assert result is None

    # Tests for create_aws_session
    def test_create_aws_session_with_aws_credentials(self):
        """Test creating AWS session with aws_access_key_id and aws_secret_access_key."""
        credentials = {
            "aws_access_key_id": "test_key",
            "aws_secret_access_key": "test_secret",
        }

        with patch("boto3.Session") as mock_session:
            create_aws_session(credentials)
            mock_session.assert_called_once_with(
                aws_access_key_id="test_key",
                aws_secret_access_key="test_secret",
            )

    def test_create_aws_session_with_username_password(self):
        """Test creating AWS session with username and password (fallback)."""
        credentials = {
            "username": "test_key",
            "password": "test_secret",
        }

        with patch("boto3.Session") as mock_session:
            create_aws_session(credentials)
            mock_session.assert_called_once_with(
                aws_access_key_id="test_key",
                aws_secret_access_key="test_secret",
            )

    def test_create_aws_session_priority_aws_credentials(self):
        """Test that aws_access_key_id takes priority over username."""
        credentials = {
            "aws_access_key_id": "aws_key",
            "username": "user_key",
            "aws_secret_access_key": "aws_secret",
            "password": "user_secret",
        }

        with patch("boto3.Session") as mock_session:
            create_aws_session(credentials)
            mock_session.assert_called_once_with(
                aws_access_key_id="aws_key",
                aws_secret_access_key="aws_secret",
            )

    # Tests for get_cluster_credentials
    def test_get_cluster_credentials_success(self):
        """Test successful cluster credentials retrieval."""
        mock_client = MagicMock()
        mock_client.get_cluster_credentials_with_iam.return_value = {
            "DbUser": "test_user",
            "DbPassword": "test_password",
        }

        credentials = {"cluster_id": "test-cluster"}
        extra = {"database": "test_db"}

        result = get_cluster_credentials(mock_client, credentials, extra)

        assert result == {"DbUser": "test_user", "DbPassword": "test_password"}
        mock_client.get_cluster_credentials_with_iam.assert_called_once_with(
            DbName="test_db", ClusterIdentifier="test-cluster"
        )

    def test_get_cluster_credentials_without_cluster_id(self):
        """Test cluster credentials retrieval without explicit cluster_id."""
        mock_client = MagicMock()
        mock_client.get_cluster_credentials_with_iam.return_value = {
            "DbUser": "test_user",
            "DbPassword": "test_password",
        }

        # Mock the cluster lookup to return a cluster ID
        with patch(
            "application_sdk.common.aws_utils._get_cluster_identifier"
        ) as mock_get_cluster:
            mock_get_cluster.return_value = "auto-detected-cluster"

            credentials = {}
            extra = {"database": "test_db"}

            result = get_cluster_credentials(mock_client, credentials, extra)

            assert result == {"DbUser": "test_user", "DbPassword": "test_password"}
            mock_client.get_cluster_credentials_with_iam.assert_called_once_with(
                DbName="test_db", ClusterIdentifier="auto-detected-cluster"
            )

    # Tests for create_aws_client
    def test_create_aws_client_with_session(self):
        """Test creating AWS client with session."""
        mock_session = MagicMock()
        mock_client = MagicMock()
        mock_session.client.return_value = mock_client

        result = create_aws_client(
            service="redshift", region="us-east-1", session=mock_session
        )

        assert result == mock_client
        mock_session.client.assert_called_once_with("redshift", region_name="us-east-1")

    def test_create_aws_client_with_default_credentials(self):
        """Test creating AWS client with default credentials."""
        with patch("boto3.client") as mock_client:
            mock_client_instance = MagicMock()
            mock_client.return_value = mock_client_instance

            result = create_aws_client(
                service="ec2", region="eu-west-1", use_default_credentials=True
            )

            assert result == mock_client_instance
            mock_client.assert_called_once_with("ec2", region_name="eu-west-1")

    def test_create_aws_client_no_credentials(self):
        """Test creating AWS client with no credentials provided."""
        with pytest.raises(AwsCredentialSourceMissingError):
            create_aws_client(service="s3", region="us-east-1")

    def test_create_aws_client_multiple_credentials(self):
        """Test creating AWS client with multiple credential sources."""
        mock_session = MagicMock()
        temp_credentials = {
            "AccessKeyId": "temp_key",
            "SecretAccessKey": "temp_secret",
            "SessionToken": "temp_token",
        }

        with pytest.raises(AwsCredentialSourceConflictError):
            create_aws_client(
                service="s3",
                region="us-east-1",
                session=mock_session,
                temp_credentials=temp_credentials,
            )

    def test_create_aws_client_exception(self):
        """Test creating AWS client with exception."""
        with patch("boto3.client") as mock_client:
            mock_client.side_effect = Exception("AWS service error")

            with pytest.raises(AwsClientCreationError):
                create_aws_client(
                    service="s3", region="us-east-1", use_default_credentials=True
                )

    # Tests for create_engine_url
    def test_create_engine_url_success(self):
        """Test successful engine URL creation."""
        credentials = {"host": "test-host", "port": 5432}
        cluster_credentials = {"DbUser": "test_user", "DbPassword": "test_password"}
        extra = {"database": "test_db"}

        result = create_engine_url(
            drivername="postgresql+psycopg2",
            credentials=credentials,
            cluster_credentials=cluster_credentials,
            extra=extra,
        )

        assert result.drivername == "postgresql+psycopg2"
        assert result.username == "test_user"
        assert result.password == "test_password"
        assert result.host == "test-host"
        assert result.port == 5432
        assert result.database == "test_db"

    def test_create_engine_url_without_port(self):
        """Test engine URL creation without port."""
        credentials = {"host": "test-host"}
        cluster_credentials = {"DbUser": "test_user", "DbPassword": "test_password"}
        extra = {"database": "test_db"}

        result = create_engine_url(
            drivername="redshift+psycopg2",
            credentials=credentials,
            cluster_credentials=cluster_credentials,
            extra=extra,
        )

        assert result.drivername == "redshift+psycopg2"
        assert result.username == "test_user"
        assert result.password == "test_password"
        assert result.host == "test-host"
        assert result.port is None
        assert result.database == "test_db"

    # Tests for get_all_aws_regions
    @patch("boto3.client")
    def test_get_all_aws_regions_success(self, mock_client):
        """Test successful retrieval of AWS regions."""
        mock_ec2 = MagicMock()
        mock_client.return_value = mock_ec2
        mock_ec2.describe_regions.return_value = {
            "Regions": [
                {"RegionName": "us-east-1"},
                {"RegionName": "us-west-2"},
                {"RegionName": "eu-west-1"},
                {"RegionName": "ap-southeast-1"},
            ]
        }

        result = get_all_aws_regions()

        assert result == ["ap-southeast-1", "eu-west-1", "us-east-1", "us-west-2"]
        mock_client.assert_called_once_with("ec2", region_name="us-east-1")
        mock_ec2.describe_regions.assert_called_once()

    @patch("boto3.client")
    def test_get_all_aws_regions_fallback(self, mock_client):
        """Test fallback to hardcoded regions when API call fails."""
        mock_ec2 = MagicMock()
        mock_client.return_value = mock_ec2
        mock_ec2.describe_regions.side_effect = Exception("API error")

        result = get_all_aws_regions()

        expected_regions = [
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
        assert result == expected_regions
        mock_client.assert_called_once_with("ec2", region_name="us-east-1")
        mock_ec2.describe_regions.assert_called_once()

    @patch("boto3.client")
    def test_get_all_aws_regions_empty_response(self, mock_client):
        """Test handling of empty regions response."""
        mock_ec2 = MagicMock()
        mock_client.return_value = mock_ec2
        mock_ec2.describe_regions.return_value = {"Regions": []}

        result = get_all_aws_regions()

        assert result == []
        mock_client.assert_called_once_with("ec2", region_name="us-east-1")
        mock_ec2.describe_regions.assert_called_once()


class TestRedshiftHelperDeprecations:
    """The five Redshift helpers warn, each exactly once per call."""

    @pytest.mark.parametrize(
        ("name", "call"),
        [
            ("get_cluster_identifier", lambda: get_cluster_identifier(MagicMock())),
            ("create_aws_session", lambda: create_aws_session({})),
            (
                "get_cluster_credentials",
                lambda: get_cluster_credentials(
                    MagicMock(), {"cluster_id": "c"}, {"database": "d"}
                ),
            ),
            (
                "get_cluster_credentials",
                # No cluster_id: the lookup runs, and must not warn a second time.
                lambda: get_cluster_credentials(MagicMock(), {}, {"database": "d"}),
            ),
            (
                "create_engine_url",
                lambda: create_engine_url(
                    "redshift+psycopg2",
                    {"host": "h"},
                    {"DbUser": "u", "DbPassword": "p"},
                    {"database": "d"},
                ),
            ),
        ],
    )
    def test_warns_once(self, name, call):
        import warnings

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            call()
        messages = [str(w.message) for w in caught if w.category is DeprecationWarning]
        assert len(messages) == 1, messages
        assert messages[0].startswith(f"{name} is deprecated")
        assert "removed in v4.0" in messages[0]

    @patch("boto3.client")
    def test_get_all_aws_regions_warns(self, mock_client):
        mock_client.return_value.describe_regions.return_value = {"Regions": []}
        with pytest.warns(DeprecationWarning, match="get_all_aws_regions"):
            get_all_aws_regions()
