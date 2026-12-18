"""Shared card, configmap and entrypoint fixtures for the workflow-setup route tests.

The real-shape builders (marketplace cards, configmap envelopes, form schemas,
entrypoints) and the scripted ``TenantRoutes`` stand-in used by
``test_setup_routes.py``, ``test_setup_routes_artifacts.py``,
``test_setup_routes_verify.py`` and ``test_setup_routes_transport.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import msgspec

from application_sdk.testing._setup_routes import (
    AppIdentity,
    Entrypoint,
)

# ---------------------------------------------------------------------------
# Fixtures — the real shapes
# ---------------------------------------------------------------------------


def _card_payload(
    card_id: str, *, entrypoint: str = "crawler", name: str = "clickhouse"
) -> dict[str, Any]:
    """A marketplace card as the catalog returns it, trimmed to the read fields.

    The untrimmed card carries ~45 keys; these are the three the check reads
    plus two that must be *ignored* (``package_id`` and ``installed``), so a
    future reader can see they are deliberately not part of the decision.
    """
    return {
        "id": card_id,
        "name": name,
        "displayName": "ClickHouse Assets",
        "type": "connector",
        "entrypoint": entrypoint,
        "isNewApp": True,
        "execution_mode": "native",
        "installed": True,
        "package_id": "",
        "version": "v0.3.1",
    }


def _workflow_config(config_id: str = "clickhouse-crawler") -> dict[str, Any]:
    """A generated workflow config, trimmed to the read fields.

    ``config`` carries ``steps`` and ``anyOf`` alongside ``properties`` on a
    real one. ``anyOf`` is here precisely so a test proves it is NOT read as an
    input set.

    ``steps`` is different, and the difference is load-bearing: it *is* read,
    because the UI draws the wizard from it and a field no step names never
    reaches a user (FND-1680). So the panels here name their fields the way
    every canonical connector's do — verified against ``atlan-metabase-app``,
    ``atlan-openapi-app`` and ``atlan-mysql-app``, where the set of step-named
    properties equals the set of declared properties exactly, in both
    directions, with no exceptions.

    An earlier revision stubbed this as ``[{"id": "credentials"}]``, naming no
    fields at all. That was harmless while only ``properties`` was read and
    became a fixture asserting the opposite of reality the moment rendering
    was checked.
    """
    return {
        "id": config_id,
        "name": "ClickHouse Assets",
        "logo": "https://assets.example.invalid/logo.svg",
        "config": {
            "properties": {
                "extraction-method": {"type": "conditional"},
                "credential-guid": {"type": "string"},
                "connection": {"type": "string"},
            },
            "steps": [
                {
                    "title": "Credential",
                    "description": "Credential Details",
                    "id": "credential",
                    "properties": ["extraction-method", "credential-guid"],
                },
                {
                    "title": "Connection",
                    "description": "Connection Details",
                    "id": "connection",
                    "properties": ["connection"],
                },
            ],
            "anyOf": [{"properties": {}}],
        },
    }


def _id(name: str, display_name: str = "") -> AppIdentity:
    """The committed identity `read_app_identity` builds from `atlan.yaml`."""
    return AppIdentity(name=name, display_name=display_name)


def _eps(*names: str) -> list[Entrypoint]:
    """Named entrypoints, as a bundle's `atlan.yaml` declares them."""
    return [Entrypoint(name=name, config_id=f"clickhouse-{name}") for name in names]


def _sole(config_id: str) -> list[Entrypoint]:
    """The single entry point of an app declaring no `entrypoints[]`.

    Labelled by its committed config id — never by an empty string, which is
    the magic value this module deliberately has no place for.
    """
    return [Entrypoint(name=config_id, config_id=config_id, is_sole=True)]


def _configmap_response(
    schema: dict[str, Any], name: str = "clickhouse-crawler"
) -> dict[str, Any]:
    """The ConfigMap a tenant serves: ``data.config`` is a JSON *string*."""
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": name},
        "data": {"config": msgspec.json.encode(schema).decode()},
    }


def _form_schema(*names: str, extra: tuple[str, ...] = ()) -> dict[str, Any]:
    """A served form carrying *names*, laid out across real wizard steps.

    Steps are not decoration in this fixture and must not be dropped from it.
    The UI draws the form from ``steps``, so a fixture with ``properties``
    alone is a payload that renders blank — and a suite built on those cannot
    tell a rendered form from an invisible one, which is exactly the gap
    FND-1680's metabase page fell through.

    The layout mirrors the shape every canonical connector commits: a
    ``credential`` panel and a ``connection`` panel, each naming the fields it
    puts on screen.

    Args:
        names: Fields that are both defined and drawn.
        extra: Fields defined by the platform and named by no step, so the
            subset tolerance is exercised without pretending they render.
    """
    first, rest = names[:2], names[2:]
    steps = [{"title": "Credential", "id": "credential", "properties": list(first)}]
    if rest:
        steps.append(
            {"title": "Connection", "id": "connection", "properties": list(rest)}
        )
    return {
        "properties": {name: {} for name in (*names, *extra)},
        "steps": steps,
    }


# ---------------------------------------------------------------------------
# The artifact readers
# ---------------------------------------------------------------------------


def _write_bundle(root: Path) -> None:
    """A two-entrypoint bundle, laid out exactly as the toolkit emits one."""
    (root / "atlan.yaml").write_text(
        "name: clickhouse\n"
        "app_id: 019c72eb-f048-7a40-bb42-e5689dd8c150\n"
        "entrypoints:\n"
        "- name: crawler\n"
        "  display_name: ClickHouse Assets\n"
        "  type: connector\n"
        "- name: miner\n"
        "  display_name: ClickHouse Miner\n"
        "  type: miner\n"
    )
    generated = root / "app" / "generated"
    # The credential template the toolkit hoists to the bundle root. Its real
    # shape carries a `config` and NO top-level `id` — verified against
    # atlan-clickhouse-app and atlan-mysql-app.
    (generated).mkdir(parents=True)
    (generated / "atlan-connectors-clickhouse.json").write_text(
        msgspec.json.encode(
            {"connector": "clickhouse", "config": {"properties": {}}}
        ).decode()
    )
    for entrypoint, config_id in (
        ("crawler", "clickhouse-crawler"),
        ("miner", "clickhouse-miner"),
    ):
        directory = generated / entrypoint
        directory.mkdir()
        (directory / "manifest.json").write_text("{}")
        # A bundle emits one per entrypoint. It sorts FIRST of the three —
        # see `_write_flat` and TestNonFormSiblings for why that matters.
        (directory / "artifact_schemas.json").write_text(
            msgspec.json.encode({"version": 1, "artifacts": {}}).decode()
        )
        (directory / f"{config_id}.json").write_text(
            msgspec.json.encode(_workflow_config(config_id)).decode()
        )


def _write_flat(root: Path) -> None:
    """A single-generated-contract app: everything at the generated root."""
    (root / "atlan.yaml").write_text(
        "name: mysql\napp_id: 019c72eb-f048-7a40-bb42-e5689dd8c151\n"
    )
    generated = root / "app" / "generated"
    generated.mkdir(parents=True)
    (generated / "manifest.json").write_text("{}")
    # The full sibling set a generated tree really carries, in the order it
    # sorts: `artifact_schemas` first, then the credential template, then the
    # manifest, then the form. Both of the first two sort BEFORE `mysql.json`,
    # which is the whole point — see TestNonFormSiblings.
    (generated / "artifact_schemas.json").write_text(
        msgspec.json.encode({"version": 1, "artifacts": {}}).decode()
    )
    # Real shape: a `config`, no top-level `id`.
    (generated / "atlan-connectors-mysql.json").write_text(
        msgspec.json.encode(
            {"connector": "mysql", "config": {"properties": {"host": {}}}}
        ).decode()
    )
    (generated / "mysql.json").write_text(
        msgspec.json.encode(_workflow_config("mysql")).decode()
    )


# ---------------------------------------------------------------------------
# verify() — the negative control and the bounded poll
# ---------------------------------------------------------------------------


class _FakeRoutes:
    """Stands in for :class:`TenantRoutes` with scripted responses.

    Not a mock: the tests below assert on *sequencing* — how many catalog reads
    happened, and that the bogus-name probe happened before any real fetch — so
    the fake records calls rather than only answering them.
    """

    def __init__(
        self,
        catalogs: list[list[dict[str, Any]]],
        configmaps: dict[str, tuple[int, dict[str, Any]]],
        *,
        unknown_status: int = 404,
    ) -> None:
        self._catalogs = catalogs
        self._configmaps = configmaps
        self._unknown_status = unknown_status
        self.catalog_reads = 0
        self.asked: list[str] = []

    def catalog(self) -> list[dict[str, Any]]:
        index = min(self.catalog_reads, len(self._catalogs) - 1)
        self.catalog_reads += 1
        return self._catalogs[index]

    def configmap(self, name: str) -> tuple[int, dict[str, Any]]:
        self.asked.append(name)
        if name in self._configmaps:
            return self._configmaps[name]
        return self._unknown_status, {}


def _both_cards() -> list[dict[str, Any]]:
    return [
        _card_payload("clickhouse-crawler", entrypoint="crawler"),
        _card_payload("clickhouse-miner", entrypoint="miner"),
    ]
