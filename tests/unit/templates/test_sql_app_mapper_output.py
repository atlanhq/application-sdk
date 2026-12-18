"""What SqlApp.transform_entity writes for each mapped record.

Covers mapper result serialisation (FND-2056), lastSync* stamping on the v3
transform path (FND-2097) and the entity envelope policy and per-record
decorations (FND-2137).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import msgspec
import pytest

from application_sdk.common.entity_envelope import (
    EntityDecorations,
    EntityEnvelopePolicy,
    EnvelopeShape,
)
from application_sdk.common.errors import UnserializableMapperResultError
from application_sdk.common.last_sync import resolve_last_sync_details
from application_sdk.contracts.types import (
    ConnectionAttributes,
    ConnectionRef,
)
from application_sdk.observability import (
    CorrelationContext,
    ExecutionContext,
    set_correlation_context,
    set_execution_context,
)
from tests.unit.templates._sql_app_support import (
    TestSqlApp,
    _make_task_input,
    _seed_raw,
    app_fixture,  # noqa: F401
)

# The concrete SqlApp subclasses below register into AppRegistry and
# TaskRegistry when they are defined (``_app_registered`` is only read from a
# class's own ``__dict__``), and RecordingSqlApp is defined inside a test.
# Reset both registries around every test so none of them leaks into another
# module's registry assertions.
pytestmark = pytest.mark.usefixtures("clean_app_registry", "clean_task_registry")

# ---------------------------------------------------------------------------
# Mapper result serialisation (FND-2056)
# ---------------------------------------------------------------------------
#
# ``transform_entity`` used to probe ``to_nested_dict`` / ``model_dump`` /
# ``dict`` on the mapper's return value and, finding none, write the raw source
# row. A pyatlan_v9 asset — the type ``map_<entity>()`` is annotated to return —
# has none of those three, so the entity file filled with unmapped SQL rows and
# the run reported SUCCESS. These pin the seam that replaced that chain.


class AssetMapperSqlApp(TestSqlApp):
    """A connector whose mappers return real pyatlan_v9 assets."""

    def map_database(self, record: dict[str, Any], connection_qn: str):
        from pyatlan_v9.model.assets import Database

        return Database.creator(
            name=record["database_name"], connection_qualified_name=connection_qn
        )

    def map_table(self, record: dict[str, Any], connection_qn: str):
        from pyatlan_v9.model.assets import Table

        return Table.creator(
            name=record["table_name"],
            schema_qualified_name=f"{connection_qn}/db/sch",
        )


class BadMapperSqlApp(TestSqlApp):
    """A connector whose mapper returns something unserialisable."""

    def map_table(self, record: dict[str, Any], connection_qn: str):
        return object()


def _connection_ref(name: str = "", qualified_name: str = "default/mysql/1"):
    return ConnectionRef(
        attributes=ConnectionAttributes(name=name, qualified_name=qualified_name)
    )


class TestMapperResultSerialisation:
    async def test_pyatlan_asset_is_written_not_the_raw_record(self, tmp_path):
        """The regression: this row used to land in entities.json unmapped."""
        app = AssetMapperSqlApp()
        _seed_raw(tmp_path, "database", [{"database_name": "db1", "junk": "raw"}])
        input_ = _make_task_input(
            output_path=str(tmp_path), connection=_connection_ref()
        )

        result = await app.transform_databases(input_)

        assert result.total_record_count == 1
        entity = msgspec.json.decode(
            (tmp_path / "transformed" / "database" / "entities.json")
            .read_text()
            .strip()
        )
        assert entity["typeName"] == "Database"
        assert entity["attributes"]["qualifiedName"] == "default/mysql/1/db1"
        # The raw source column is nowhere in the transformed entity.
        assert "junk" not in msgspec.json.encode(entity).decode()

    async def test_connection_name_lands_on_an_asset_mapper_result(self, tmp_path):
        """Previously injected only on the dict branch, so assets lost it."""
        app = AssetMapperSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": "users"}])
        input_ = _make_task_input(
            output_path=str(tmp_path), connection=_connection_ref(name="My MySQL")
        )

        await app.transform_tables(input_)

        entity = msgspec.json.decode(
            (tmp_path / "transformed" / "table" / "entities.json").read_text().strip()
        )
        assert entity["attributes"]["connectionName"] == "My MySQL"

    async def test_multiple_asset_rows_stay_one_per_line(self, tmp_path):
        app = AssetMapperSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": n} for n in ("a", "b", "c")])
        input_ = _make_task_input(
            output_path=str(tmp_path), connection=_connection_ref()
        )

        result = await app.transform_tables(input_)

        lines = (
            (tmp_path / "transformed" / "table" / "entities.json")
            .read_text()
            .strip()
            .split("\n")
        )
        assert result.total_record_count == 3
        assert len(lines) == 3
        assert [msgspec.json.decode(line)["typeName"] for line in lines] == [
            "Table"
        ] * 3

    async def test_unserialisable_mapper_result_fails_the_transform(self, tmp_path):
        """No silent fallback: an unrecognised return value fails the run."""
        app = BadMapperSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": "users"}])
        input_ = _make_task_input(
            output_path=str(tmp_path), connection=_connection_ref()
        )

        with pytest.raises(UnserializableMapperResultError) as exc:
            await app.transform_tables(input_)

        assert exc.value.observed == "object"
        assert exc.value.location == "table"

    async def test_dict_mapper_keeps_its_own_output(self, tmp_path):
        """A dict-returning mapper keeps every field it produced.

        The seam only *adds* the framework-injected attributes — here
        ``connectionName`` (FND-2056), ``lastSyncRunAt`` (FND-2097) and the
        root ``status`` default (FND-3928); the other two lastSync values are
        empty outside a run context and so are not written. Nothing the mapper
        itself emitted is rewritten.
        """
        app = TestSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": "users"}])
        input_ = _make_task_input(
            output_path=str(tmp_path), connection=_connection_ref(name="My MySQL")
        )

        await app.transform_tables(input_)

        entity = msgspec.json.decode(
            (tmp_path / "transformed" / "table" / "entities.json").read_text().strip()
        )
        attributes = entity.pop("attributes")
        assert attributes.pop("lastSyncRunAt") > 0
        assert attributes == {"connectionName": "My MySQL"}
        assert entity == {
            "typeName": "Table",
            "qualifiedName": "default/mysql/1/users",
            "status": "ACTIVE",
        }


# ---------------------------------------------------------------------------
# lastSync* stamping on the v3 transform path (FND-2097)
# ---------------------------------------------------------------------------
#
# Nothing on this path ever set lastSyncRun / lastSyncWorkflowName /
# lastSyncRunAt. The SDK had the primitive but only the v2 AtlasTransformer
# called it, so every v3-crawled asset lost the "which run last touched this"
# affordance — no last-sync run in the UI, and no path from an asset back to
# the AE run that produced it. Publish already strips these three before diff
# hashing, which only makes sense if the connector is expected to emit them.


class TestTransformStampsLastSync:
    @pytest.fixture(autouse=True)
    def _run_context(self):
        """Stand in for what the Temporal interceptor populates in production."""
        set_execution_context(
            ExecutionContext(
                execution_type="activity",
                workflow_id="child-wf-id",
                parent_workflow_id="4b9eade4-de53-4b69-9010-2446e0a8f85c",
            )
        )
        set_correlation_context(
            CorrelationContext(correlation_id="d637c39c-81a0-48b5-bf36-312108e4615c")
        )
        yield
        set_execution_context(ExecutionContext())
        set_correlation_context(CorrelationContext())

    async def test_transformed_entities_carry_the_three_attributes(self, app, tmp_path):
        _seed_raw(tmp_path, "table", [{"table_name": "users"}])

        await app.transform_tables(_make_task_input(output_path=str(tmp_path)))

        out = (tmp_path / "transformed" / "table" / "entities.json").read_text()
        attributes = msgspec.json.decode(out.strip())["attributes"]
        # parent_workflow_id, not workflow_id: the AE-dispatched run is what
        # is clickable from an asset, and the child id is not.
        assert attributes["lastSyncWorkflowName"] == (
            "4b9eade4-de53-4b69-9010-2446e0a8f85c"
        )
        assert attributes["lastSyncRun"] == "d637c39c-81a0-48b5-bf36-312108e4615c"
        assert attributes["lastSyncRunAt"] > 0

    async def test_every_record_in_a_run_shares_one_timestamp(self, app, tmp_path):
        """One crawl, one ``lastSyncRunAt`` — not a per-row ``time.time()``."""
        _seed_raw(
            tmp_path,
            "table",
            [{"table_name": n} for n in ("users", "orders", "products")],
        )

        await app.transform_tables(_make_task_input(output_path=str(tmp_path)))

        lines = (
            (tmp_path / "transformed" / "table" / "entities.json")
            .read_text()
            .strip()
            .split("\n")
        )
        stamps = {
            msgspec.json.decode(line)["attributes"]["lastSyncRunAt"] for line in lines
        }
        assert len(stamps) == 1

    async def test_resolution_happens_once_per_activity(self, app, tmp_path):
        """Pins the *mechanism*, not just its observable effect.

        Three rows finishing inside the same millisecond would satisfy the
        shared-timestamp assertion above even with a per-record resolve, so
        the call count is asserted directly.
        """
        _seed_raw(
            tmp_path,
            "table",
            [{"table_name": n} for n in ("users", "orders", "products")],
        )

        with patch(
            "application_sdk.templates._sql_app_entity.resolve_last_sync_details",
            wraps=resolve_last_sync_details,
        ) as resolver:
            await app.transform_tables(_make_task_input(output_path=str(tmp_path)))

        assert resolver.call_count == 1


# ---------------------------------------------------------------------------
# Entity envelope (FND-2137)
# ---------------------------------------------------------------------------
#
# ``transform_entity`` owns three framework injections now: connectionName
# (FND-2056), lastSync* (FND-2097), and the envelope the finished line takes.
# These pin that the declared policy and the per-record hook actually reach
# ``entity_bytes`` — a seam nothing threads is the same as no seam.


class FlattenedEnvelopeSqlApp(AssetMapperSqlApp):
    """Takes the SDK default: flattened, no dialect, no decorations."""


class PinnedEnvelopeSqlApp(AssetMapperSqlApp):
    """A connector pinning the pre-FND-2137 shape for one migration cycle."""

    entity_envelope = EntityEnvelopePolicy(shape=EnvelopeShape.PYATLAN)


class DialectSqlApp(TestSqlApp):
    """A connector declaring its SQL dialect, mapping views with DDL."""

    entity_envelope = EntityEnvelopePolicy(sql_dialect="teradata")

    def map_table(self, record: dict[str, Any], connection_qn: str):
        from pyatlan_v9.model.assets import View

        asset = View.creator(
            name=record["table_name"], schema_qualified_name=f"{connection_qn}/db/sch"
        )
        asset.definition = record["definition"]
        return asset


class DecoratingSqlApp(AssetMapperSqlApp):
    """A connector owing a downstream app two root-level fields."""

    def decorate_entity(self, *, entity_type: str, record: dict[str, Any]):
        return EntityDecorations(
            default_catalog_name=record.get("db"),
            default_schema_name=record.get("sch"),
        )


def _one_entity(tmp_path, entity_type: str) -> dict[str, Any]:
    path = tmp_path / "transformed" / entity_type / "entities.json"
    return msgspec.json.decode(path.read_text().strip())


class TestTransformAppliesTheEnvelope:
    async def test_default_flattens_relationship_refs_into_attributes(self, tmp_path):
        """What ``atlan-publish-app``'s diff engine reads."""
        app = FlattenedEnvelopeSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": "users"}])

        await app.transform_tables(
            _make_task_input(output_path=str(tmp_path), connection=_connection_ref())
        )

        entity = _one_entity(tmp_path, "table")
        assert "relationshipAttributes" not in entity
        assert entity["attributes"]["atlanSchema"]["uniqueAttributes"] == {
            "qualifiedName": "default/mysql/1/db/sch"
        }

    async def test_declared_lever_keeps_the_nested_shape(self, tmp_path):
        app = PinnedEnvelopeSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": "users"}])

        await app.transform_tables(
            _make_task_input(output_path=str(tmp_path), connection=_connection_ref())
        )

        entity = _one_entity(tmp_path, "table")
        assert entity["relationshipAttributes"]["atlanSchema"]["uniqueAttributes"] == {
            "qualifiedName": "default/mysql/1/db/sch"
        }
        assert "atlanSchema" not in entity["attributes"]

    async def test_declared_dialect_reaches_a_definition_bearing_asset(self, tmp_path):
        app = DialectSqlApp()
        _seed_raw(
            tmp_path, "table", [{"table_name": "v1", "definition": "CREATE VIEW ..."}]
        )

        await app.transform_tables(
            _make_task_input(output_path=str(tmp_path), connection=_connection_ref())
        )

        assert _one_entity(tmp_path, "table")["attributes"]["sqlDialect"] == "teradata"

    async def test_decorations_land_at_the_entity_root(self, tmp_path):
        app = DecoratingSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": "users", "db": "D", "sch": "S"}])

        await app.transform_tables(
            _make_task_input(output_path=str(tmp_path), connection=_connection_ref())
        )

        entity = _one_entity(tmp_path, "table")
        assert entity["defaultCatalogName"] == "D"
        assert entity["defaultSchemaName"] == "S"
        assert "defaultCatalogName" not in entity["attributes"]

    async def test_the_hook_sees_the_raw_row_and_the_stream(self, tmp_path):
        """Its aperture, pinned: a decoration is derived from the source row,
        so a hook handed the mapped asset instead could not produce one."""
        seen: list[tuple[str, dict[str, Any]]] = []

        class RecordingSqlApp(AssetMapperSqlApp):
            def decorate_entity(self, *, entity_type: str, record: dict[str, Any]):
                seen.append((entity_type, record))
                return None

        _seed_raw(tmp_path, "table", [{"table_name": "users", "junk": "raw"}])

        await RecordingSqlApp().transform_tables(
            _make_task_input(output_path=str(tmp_path), connection=_connection_ref())
        )

        assert seen == [("table", {"table_name": "users", "junk": "raw"})]

    async def test_base_hook_returns_none_so_nothing_is_added(self, tmp_path):
        """A connector that owes no decorations pays no envelope keys for it."""
        app = FlattenedEnvelopeSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": "users"}])

        await app.transform_tables(
            _make_task_input(output_path=str(tmp_path), connection=_connection_ref())
        )

        entity = _one_entity(tmp_path, "table")
        assert "defaultCatalogName" not in entity
        assert "defaultSchemaName" not in entity
