"""The worker and the API host serve an app's generated files identically.

Both register :func:`application_sdk.handler.metadata_routes.register_metadata_routes`:
the worker over ``CONTRACT_GENERATED_DIR``, the host over the ``generated/``
folder ``gen_app_api.py`` ships inside the app's package. For the same files and
the same deployment, the configmaps and the manifest (task queue included) must
be byte-for-byte equal, or a run submitted through the host would target a queue
the app's worker does not poll.
"""

from __future__ import annotations

import warnings
from pathlib import Path

import msgspec
import pytest
from fastapi.testclient import TestClient

from application_sdk.handler.asgi import app_env, build_asgi_app
from tests.unit._doubles import StaticHandler

_MANIFEST = {
    "execution_mode": "native",
    "dag": {
        "extract": {
            "activity_name": "extract",
            "task_queue": "atlan-parity-{deployment_name}",
        }
    },
}


@pytest.fixture
def generated(tmp_path: Path) -> Path:
    gen = tmp_path / "generated"
    gen.mkdir()
    (gen / "manifest.json").write_text(msgspec.json.encode(_MANIFEST).decode())
    (gen / "parity.json").write_text(
        msgspec.json.encode({"config": {"properties": {"a": 1}}}).decode()
    )
    (gen / "atlan-connectors-parity.json").write_text(
        msgspec.json.encode(
            {"config": {"cred": True}, "defaultConnectorType": "parity"}
        ).decode()
    )
    return gen


@pytest.fixture
def clients(
    generated: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, TestClient]:
    import application_sdk.handler.service as svc_module
    from application_sdk.handler.service import create_app_handler_service

    monkeypatch.setenv("ATLAN_APPLICATION_NAME", "parity")
    # The worker reads its own bare name; the host only the app's prefixed copy.
    monkeypatch.setenv("ATLAN_DEPLOYMENT_NAME", "prod")
    monkeypatch.setenv("ATLAN_APPENV__PARITY__ATLAN_DEPLOYMENT_NAME", "prod")
    monkeypatch.setattr(svc_module, "CONTRACT_GENERATED_DIR", generated)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        worker = create_app_handler_service(StaticHandler(), app_name="parity")
    host = build_asgi_app(StaticHandler(), app_name="parity", generated_dir=generated)
    return (
        TestClient(worker, raise_server_exceptions=False),
        TestClient(host, raise_server_exceptions=False),
    )


# An id that names no file falls back to the app's default entry point. The
# worker resolves that from its app registry, which this bare handler does not
# populate, so it is checked on the host alone below
# (test_the_host_resolves_an_app_id_to_the_single_form) and against a real
# app's worker end to end.
REQUESTS = [
    ("GET", "/workflows/v1/configmaps", None),
    ("GET", "/workflows/v1/configmap/parity", None),
    ("GET", "/workflows/v1/configmap/atlan-connectors-parity", None),
    ("GET", "/workflows/v1/manifest", None),
    ("GET", "/workflows/v1/manifest?entrypoint=extract-metadata", None),
    ("GET", "/workflows/v1/manifest?entrypoint=bad%20name", None),
    ("POST", "/workflows/v1/manifest", {"entrypoint": "extract-metadata"}),
    ("POST", "/workflows/v1/manifest", [1, 2]),
    ("GET", "/manifest", None),
    ("POST", "/manifest", {}),
]


@pytest.mark.parametrize(("method", "path", "body"), REQUESTS)
def test_worker_and_host_answer_identically(
    clients: tuple[TestClient, TestClient], method: str, path: str, body: object
) -> None:
    worker, host = clients
    w = worker.request(method, path, json=body)
    h = host.request(method, path, json=body)
    assert (w.status_code, w.content) == (h.status_code, h.content)


def test_the_served_task_queue_is_the_one_the_worker_polls(
    clients: tuple[TestClient, TestClient],
) -> None:
    _, host = clients
    manifest = host.post("/manifest", json={}).json()
    assert manifest["dag"]["extract"]["task_queue"] == "atlan-parity-prod"


def test_a_per_app_deployment_name_wins_on_the_host(
    generated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ATLAN_DEPLOYMENT_NAME", "host-wide")
    monkeypatch.setenv("ATLAN_APPENV__PARITY__ATLAN_DEPLOYMENT_NAME", "prod")
    assert app_env("parity", "ATLAN_DEPLOYMENT_NAME") == "prod"
    host = TestClient(
        build_asgi_app(StaticHandler(), app_name="parity", generated_dir=generated)
    )
    manifest = host.get("/workflows/v1/manifest").json()
    assert manifest["dag"]["extract"]["task_queue"] == "atlan-parity-prod"


def test_the_host_resolves_an_app_id_to_the_single_form(
    clients: tuple[TestClient, TestClient],
) -> None:
    _, host = clients
    response = host.get("/workflows/v1/configmap/atlan-parity")
    assert response.status_code == 200
    config = msgspec.json.decode(response.json()["data"]["data"]["config"])
    assert config == {"properties": {"a": 1}}


def test_without_generated_files_the_host_serves_no_metadata_routes() -> None:
    host = TestClient(
        build_asgi_app(StaticHandler(), app_name="bare", app_package="app")
    )
    assert host.get("/workflows/v1/configmaps").status_code == 404


def test_the_workers_queue_override_is_stamped_on_the_host(
    generated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ATLAN_DEPLOYMENT_NAME", "prod")
    monkeypatch.setenv("ATLAN_APPENV__PARITY__ATLAN_TASK_QUEUE", "custom-queue")
    host = TestClient(
        build_asgi_app(StaticHandler(), app_name="parity", generated_dir=generated)
    )
    manifest = host.post("/manifest", json={}).json()
    assert manifest["dag"]["extract"]["task_queue"] == "custom-queue"


def test_the_host_never_reads_its_own_bare_queue_settings(
    generated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ATLAN_TASK_QUEUE", "host-wide-queue")
    monkeypatch.setenv("ATLAN_DEPLOYMENT_NAME", "host-wide")
    monkeypatch.setenv("ATLAN_APPENV__PARITY__ATLAN_DEPLOYMENT_NAME", "prod")
    assert app_env("parity", "ATLAN_TASK_QUEUE") == ""
    host = TestClient(
        build_asgi_app(StaticHandler(), app_name="parity", generated_dir=generated)
    )
    manifest = host.post("/manifest", json={}).json()
    assert manifest["dag"]["extract"]["task_queue"] == "atlan-parity-prod"


def test_the_host_uses_its_own_deployment_name_but_never_its_bare_queue(
    generated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chart gives the host and every app's worker the same tenant-wide
    deployment name, so the host's own is the worker's. A queue override is one
    app's, so the host's bare one is never used."""
    monkeypatch.setenv("ATLAN_TASK_QUEUE", "host-wide-queue")
    monkeypatch.setenv("ATLAN_DEPLOYMENT_NAME", "prod")
    host = TestClient(
        build_asgi_app(StaticHandler(), app_name="parity", generated_dir=generated)
    )
    manifest = host.post("/manifest", json={}).json()
    assert manifest["dag"]["extract"]["task_queue"] == "atlan-parity-prod"


def test_without_any_deployment_name_the_host_never_falls_back_to_its_bare_queue(
    generated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ATLAN_TASK_QUEUE", "host-wide-queue")
    monkeypatch.delenv("ATLAN_DEPLOYMENT_NAME", raising=False)
    host = TestClient(
        build_asgi_app(StaticHandler(), app_name="parity", generated_dir=generated)
    )
    manifest = host.post("/manifest", json={}).json()
    assert manifest["dag"]["extract"]["task_queue"] != "host-wide-queue"


@pytest.fixture
def bundle_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, TestClient]:
    """A two-entry-point tree with no default, as a bundle app generates it."""
    import application_sdk.handler.service as svc_module
    from application_sdk.handler.service import create_app_handler_service

    gen = tmp_path / "generated"
    for ep in ("crawler", "miner"):
        ep_dir = gen / ep
        ep_dir.mkdir(parents=True)
        (ep_dir / "manifest.json").write_text(msgspec.json.encode(_MANIFEST).decode())
        (ep_dir / f"parity-{ep}.json").write_text(
            msgspec.json.encode({"config": {"form": ep}}).decode()
        )
    monkeypatch.setenv("ATLAN_APPLICATION_NAME", "parity")
    monkeypatch.setattr(svc_module, "CONTRACT_GENERATED_DIR", gen)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        worker = create_app_handler_service(StaticHandler(), app_name="parity")
    host = build_asgi_app(StaticHandler(), app_name="parity", generated_dir=gen)
    return (
        TestClient(worker, raise_server_exceptions=False),
        TestClient(host, raise_server_exceptions=False),
    )


def test_worker_and_host_resolve_an_unmatched_id_through_its_entrypoint(
    bundle_clients: tuple[TestClient, TestClient],
) -> None:
    """FND-5759: Heracles calls whichever of the two serves the app, so both
    resolve a card id that names no form through the ``?entrypoint=`` it
    forwards, from the generated tree rather than the worker's registry."""
    worker, host = bundle_clients
    path = "/workflows/v1/configmap/parity%20app-miner?entrypoint=miner"
    w, h = worker.get(path), host.get(path)
    assert (w.status_code, w.content) == (h.status_code, h.content)
    assert w.status_code == 200
    configmap = w.json()["data"]
    assert configmap["metadata"]["name"] == "parity-miner"
    assert msgspec.json.decode(configmap["data"]["config"]) == {"form": "miner"}


@pytest.fixture
def shared_stem_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, TestClient]:
    """Two entry points, ``alpha`` and ``beta``, that each ship a form and a
    manifest under the same names, so only ``?entrypoint=`` tells them apart."""
    import application_sdk.handler.service as svc_module
    from application_sdk.handler.service import create_app_handler_service

    gen = tmp_path / "generated"
    for ep in ("alpha", "beta"):
        ep_dir = gen / ep
        ep_dir.mkdir(parents=True)
        (ep_dir / "manifest.json").write_text(msgspec.json.encode(_MANIFEST).decode())
        (ep_dir / "form.json").write_text(
            msgspec.json.encode({"config": {"form": ep}}).decode()
        )
    (gen / "flat.json").write_text(
        msgspec.json.encode({"config": {"form": "flat"}}).decode()
    )
    (gen / "beta" / "flat.json").write_text(
        msgspec.json.encode({"config": {"form": "nested"}}).decode()
    )
    monkeypatch.setenv("ATLAN_APPLICATION_NAME", "parity")
    monkeypatch.setattr(svc_module, "CONTRACT_GENERATED_DIR", gen)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        worker = create_app_handler_service(StaticHandler(), app_name="parity")
    host = build_asgi_app(StaticHandler(), app_name="parity", generated_dir=gen)
    return (
        TestClient(worker, raise_server_exceptions=False),
        TestClient(host, raise_server_exceptions=False),
    )


def _served_form(client: TestClient, path: str) -> object:
    response = client.get(path)
    assert response.status_code == 200, response.text
    return msgspec.json.decode(response.json()["data"]["data"]["config"])


@pytest.mark.parametrize("ep", ["alpha", "beta"])
def test_a_shared_stem_resolves_under_the_named_entrypoint(
    shared_stem_clients: tuple[TestClient, TestClient], ep: str
) -> None:
    """FND-6137: a stem present under two entry points is served from the one
    ``?entrypoint=`` names, not whichever the directory listing yields first."""
    for client in shared_stem_clients:
        assert _served_form(
            client, f"/workflows/v1/configmap/form?entrypoint={ep}"
        ) == {"form": ep}


def test_a_shared_stem_without_an_entrypoint_resolves_in_sorted_order(
    shared_stem_clients: tuple[TestClient, TestClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The directory listing is forced into reverse order, so a resolver that
    takes the first file ``rglob`` yields would serve ``beta``'s copy."""
    real_rglob = Path.rglob

    def reverse_rglob(self: Path, pattern: str, **kwargs: object) -> list[Path]:
        return sorted(real_rglob(self, pattern, **kwargs), reverse=True)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "rglob", reverse_rglob)
    worker, host = shared_stem_clients
    path = "/workflows/v1/configmap/form"
    w, h = worker.get(path), host.get(path)
    assert (w.status_code, w.content) == (h.status_code, h.content)
    assert _served_form(worker, path) == {"form": "alpha"}


def test_the_flat_root_wins_over_another_entrypoints_copy(
    shared_stem_clients: tuple[TestClient, TestClient],
) -> None:
    """``alpha`` has no ``flat.json``; the flat root's copy is served, not
    ``beta``'s, which only ``?entrypoint=beta`` reaches."""
    for client in shared_stem_clients:
        assert _served_form(
            client, "/workflows/v1/configmap/flat?entrypoint=alpha"
        ) == {"form": "flat"}
        assert _served_form(client, "/workflows/v1/configmap/flat?entrypoint=beta") == {
            "form": "nested"
        }


@pytest.mark.parametrize("query", ["", "?entrypoint=alpha", "?entrypoint=../beta"])
def test_the_configmap_route_never_serves_the_manifest(
    shared_stem_clients: tuple[TestClient, TestClient], query: str
) -> None:
    """FND-6137: the manifest goes out only through ``/workflows/v1/manifest``,
    which stamps its task queue; this route would serve the raw DAG."""
    worker, host = shared_stem_clients
    path = f"/workflows/v1/configmap/manifest{query}"
    w, h = worker.get(path), host.get(path)
    assert (w.status_code, w.content) == (h.status_code, h.content)
    assert w.status_code == 404
    assert "/workflows/v1/manifest" in w.text


def test_an_unknown_entrypoint_is_never_joined_onto_the_path(
    shared_stem_clients: tuple[TestClient, TestClient],
) -> None:
    """A query value that is not one of the tree's entry points falls back to
    the flat root, so it cannot name a directory outside ``generated/``."""
    for client in shared_stem_clients:
        assert _served_form(
            client, "/workflows/v1/configmap/flat?entrypoint=beta%2F..%2Fbeta"
        ) == {"form": "flat"}
