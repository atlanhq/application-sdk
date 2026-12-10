"""``list_keys`` on every state store is deprecated until v4.0.0 (FND-6220).

A Dapr state store cannot list keys, so the method never worked against the
store apps run on. The notice must say so and point at the replacement; the
bodies keep their behaviour until removal.
"""

import contextlib
from unittest.mock import MagicMock

import pytest

from application_sdk.infrastructure._dapr._dapr_errors import (
    DaprListKeysUnsupportedError,
)
from application_sdk.infrastructure._dapr.client import DaprStateStore
from application_sdk.infrastructure.state import StateStore
from application_sdk.testing.mocks import MockStateStore

_NOTICE = r"list_keys is deprecated and will be removed in v4\.0\.0"


@pytest.mark.parametrize("cls", [StateStore, DaprStateStore, MockStateStore])
def test_list_keys_carries_a_notice_naming_the_replacement(cls: type) -> None:
    notice = cls.list_keys.__deprecated__
    assert notice.startswith(f"{cls.__name__}.list_keys is deprecated")
    assert "v4.0.0" in notice
    assert "saved state document" in notice


async def test_dapr_list_keys_warns_and_still_raises() -> None:
    store = DaprStateStore(MagicMock(), store_name="statestore")
    with pytest.warns(DeprecationWarning, match=_NOTICE):
        with pytest.raises(DaprListKeysUnsupportedError):
            await store.list_keys()


async def test_mock_list_keys_warns() -> None:
    # Whether the mock answers or raises like Dapr (FND-6162) is pinned in
    # its own tests; this one pins only the notice.
    with pytest.warns(DeprecationWarning, match=_NOTICE):
        with contextlib.suppress(DaprListKeysUnsupportedError):
            await MockStateStore().list_keys()
