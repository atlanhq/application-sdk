"""MockStateStore and DaprStateStore give the same answers to the same calls.

DaprStateStore is the only production StateStore. Each test runs once against
MockStateStore and once against a DaprStateStore whose real AsyncDaprClient
talks to an in-memory fake of the Dapr sidecar's state HTTP API. A test that
passes against the mock therefore also describes what production does.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import orjson
import pytest

from application_sdk.infrastructure._dapr._dapr_errors import (
    DaprListKeysUnsupportedError,
)
from application_sdk.infrastructure._dapr.client import DaprStateStore
from application_sdk.infrastructure._dapr.http import AsyncDaprClient
from application_sdk.infrastructure.state import StateStore
from application_sdk.testing.mocks import MockStateStore

_STATE_PREFIX = "/v1.0/state/statestore"


class _FakeDaprStateSidecar:
    """In-memory stand-in for the Dapr sidecar's state endpoints.

    Stores the raw JSON bytes of each value, like a real state store, and
    answers a GET for a missing key with 204 and a DELETE of a missing key
    with 204, as Dapr does.
    """

    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    async def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == _STATE_PREFIX:
            for item in orjson.loads(request.content):
                self.data[item["key"]] = orjson.dumps(item["value"])
            return httpx.Response(204)
        key = path.removeprefix(_STATE_PREFIX + "/")
        if request.method == "GET":
            stored = self.data.get(key)
            if stored is None:
                return httpx.Response(204)
            return httpx.Response(200, content=stored)
        if request.method == "DELETE":
            self.data.pop(key, None)
            return httpx.Response(204)
        return httpx.Response(405)


@pytest.fixture(params=["mock", "dapr"])
async def store(request: pytest.FixtureRequest) -> AsyncIterator[StateStore]:
    if request.param == "mock":
        yield MockStateStore()
        return
    sidecar = _FakeDaprStateSidecar()
    client = AsyncDaprClient()
    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(sidecar.handle),
        base_url="http://localhost:3500",
    )
    try:
        yield DaprStateStore(client)
    finally:
        await client.close()


async def _outcome(call: Any) -> tuple[str, object]:
    """Run one awaitable store call and return its result or exception type."""
    try:
        return ("ok", await call)
    except Exception as exc:  # noqa: BLE001 — the exception type is the outcome
        return ("raised", type(exc))


class TestSameFourCalls:
    async def test_save_load_delete_list_keys(self, store: StateStore) -> None:
        outcomes = [
            await _outcome(store.save("k", {"a": [1], "n": {"m": None}})),
            await _outcome(store.load("k")),
            await _outcome(store.load("missing")),
            await _outcome(store.delete("missing")),
            await _outcome(store.delete("k")),
            await _outcome(store.load("k")),
            await _outcome(store.list_keys()),
            await _outcome(store.list_keys("k")),
        ]

        assert outcomes == [
            ("ok", None),
            ("ok", {"a": [1], "n": {"m": None}}),
            ("ok", None),
            ("ok", True),
            ("ok", True),
            ("ok", None),
            ("raised", DaprListKeysUnsupportedError),
            ("raised", DaprListKeysUnsupportedError),
        ]


class TestSaveAndLoadAreCopies:
    async def test_mutating_after_save_does_not_change_stored_value(
        self, store: StateStore
    ) -> None:
        value: dict[str, Any] = {"items": [1]}
        await store.save("k", value)
        value["items"].append(2)
        value["extra"] = True

        assert await store.load("k") == {"items": [1]}

    async def test_mutating_a_loaded_value_without_save_is_not_stored(
        self, store: StateStore
    ) -> None:
        await store.save("k", {"items": [1]})
        loaded = await store.load("k")
        assert loaded is not None
        loaded["items"].append(2)

        assert await store.load("k") == {"items": [1]}

    async def test_tuple_round_trips_as_list(self, store: StateStore) -> None:
        await store.save("k", {"t": (1, 2)})

        assert await store.load("k") == {"t": [1, 2]}

    async def test_empty_dict_round_trips(self, store: StateStore) -> None:
        await store.save("k", {})

        assert await store.load("k") == {}


class TestDelete:
    async def test_missing_key_returns_true(self, store: StateStore) -> None:
        assert await store.delete("never-saved") is True


class TestListKeys:
    async def test_raises_even_with_saved_keys(self, store: StateStore) -> None:
        await store.save("k", {"x": 1})

        with pytest.raises(DaprListKeysUnsupportedError):
            await store.list_keys()


class TestMockOnlyBehaviour:
    """Mock features with no production counterpart, kept opt-in."""

    async def test_list_keys_opt_in_lists_by_prefix(self) -> None:
        store = MockStateStore(list_keys_supported=True)
        await store.save("app:1", {})
        await store.save("other", {})

        assert await store.list_keys("app:") == ["app:1"]
        assert sorted(await store.list_keys()) == ["app:1", "other"]

    async def test_list_keys_call_is_tracked_when_it_raises(self) -> None:
        store = MockStateStore()

        with pytest.raises(DaprListKeysUnsupportedError):
            await store.list_keys("pref")

        assert store.get_list_keys_calls() == ["pref"]

    async def test_save_call_log_is_not_changed_by_caller_mutation(self) -> None:
        store = MockStateStore()
        value: dict[str, Any] = {"x": 1}
        await store.save("k", value)
        value["x"] = 2

        assert store.get_save_calls() == [("k", {"x": 1})]
