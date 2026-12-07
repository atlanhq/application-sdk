"""Helpers shared by the CloudStore unit tests.

Shared by ``test_cloud.py``, ``test_cloud_region.py`` and
``test_cloud_auth_errors.py``: the async-return stub factory, the autouse
fixture that stubs out the S3 bucket-region lookup for every test, and the
GCS VPC Service Controls 403 message.
"""

import pytest

from application_sdk.storage import cloud as _cloud_module


def _async_return(value):
    async def _inner(*_args, **_kwargs):
        return value

    return _inner


@pytest.fixture(autouse=True)
def _no_region_lookup(monkeypatch):
    monkeypatch.setattr(_cloud_module, "_lookup_bucket_region", _async_return(""))


_GCS_VPC_SC_403 = (
    "Generic GCS error: Error performing list request: Error performing GET "
    "https://storage.googleapis.com/storage/v1/b/example-bucket/o: Client error "
    "with status 403 Forbidden: <?xml version='1.0'?><Error>"
    "<Code>SecurityPolicyViolated</Code>"
    "<Message>Request violates VPC Service Controls.</Message></Error>"
)
