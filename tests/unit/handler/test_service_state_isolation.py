"""Handler service: each service built in one process keeps its own state.

``create_app_handler_service`` used to keep config, storage, the secret store
and the Temporal client in module globals, so building a second service
rewired the first: its config reads and uploads went to the second service's
store and Temporal namespace. These tests build two services side by side and
check that each one's routes read only its own.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import orjson
from fastapi.testclient import TestClient
from obstore.store import MemoryStore

from application_sdk.handler.service import (
    _get_temporal_client,
    _service_state,
    create_app_handler_service,
)
from tests.unit.handler._service_support import _TestHandler

_CONFIG_PATH = "/workflows/v1/config/shared-id"


def _seeded_store(app_label: str) -> MemoryStore:
    """A memory store holding one workflow config that names *app_label*."""
    from application_sdk.handler.service import _config_objectstore_key

    store = MemoryStore()
    store.put(
        _config_objectstore_key("shared-id"),
        orjson.dumps({"owner": app_label}),
    )
    return store


class TestTwoServicesInOneProcess:
    def test_each_config_route_reads_its_own_store(self) -> None:
        app_a = create_app_handler_service(
            _TestHandler(), app_name="svc-a", storage=_seeded_store("a")
        )
        app_b = create_app_handler_service(
            _TestHandler(), app_name="svc-b", storage=_seeded_store("b")
        )

        a = TestClient(app_a).get(_CONFIG_PATH)
        b = TestClient(app_b).get(_CONFIG_PATH)

        assert a.status_code == 200, a.text
        assert b.status_code == 200, b.text
        assert a.json()["data"] == {"owner": "a"}
        assert b.json()["data"] == {"owner": "b"}

    def test_a_later_service_with_a_store_does_not_give_one_to_an_earlier_one(
        self,
    ) -> None:
        """A service built without storage keeps answering 503 after another
        service with a store is built: it must not start reading that store."""
        app_a = create_app_handler_service(_TestHandler(), app_name="svc-a")
        create_app_handler_service(
            _TestHandler(), app_name="svc-b", storage=_seeded_store("b")
        )

        response = TestClient(app_a).get(_CONFIG_PATH)

        assert response.status_code == 503, response.text

    def test_a_config_write_lands_only_in_its_own_store(self) -> None:
        store_a, store_b = MemoryStore(), MemoryStore()
        app_a = create_app_handler_service(
            _TestHandler(), app_name="svc-a", storage=store_a
        )
        create_app_handler_service(_TestHandler(), app_name="svc-b", storage=store_b)

        response = TestClient(app_a).post(
            _CONFIG_PATH, params={"type": "credentials"}, json={"k": "v"}
        )

        assert response.status_code == 200, response.text
        assert len(store_a.list().collect()) == 1
        assert store_b.list().collect() == []

    async def test_each_service_builds_its_own_temporal_client(self) -> None:
        app_a = create_app_handler_service(
            _TestHandler(),
            app_name="svc-a",
            temporal_host="temporal-a:7233",
            temporal_namespace="ns-a",
        )
        app_b = create_app_handler_service(
            _TestHandler(),
            app_name="svc-b",
            temporal_host="temporal-b:7233",
            temporal_namespace="ns-b",
        )
        client_a, client_b = object(), object()

        with patch(
            "application_sdk.execution._temporal.backend.create_temporal_client",
            new=AsyncMock(side_effect=[client_a, client_b]),
        ) as create:
            got_a = await _get_temporal_client(_service_state(app_a))
            got_b = await _get_temporal_client(_service_state(app_b))
            # Cached per service: a second call connects nothing new.
            assert await _get_temporal_client(_service_state(app_a)) is got_a

        assert got_a is client_a
        assert got_b is client_b
        assert [c.args[:2] for c in create.call_args_list] == [
            ("temporal-a:7233", "ns-a"),
            ("temporal-b:7233", "ns-b"),
        ]
