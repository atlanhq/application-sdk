"""Build the AE submit payload for full-DAG e2e tests.

Captured shape from the devex UI by inspecting the network tab on a real
"submit MySQL extract" click. The payload nests the same connection
attributes in three places (top-level ``payload[].body``,
``parameters['connection']`` as a JSON string, and a long list of flat
``connection.<key>`` parameter rows) — this duplication is what the
tenant's package-workflows service expects, so we faithfully reproduce
it from a single :class:`ConnectionSpec` source of truth.

Two modes:

* :data:`RunMode.DIRECT` — the AE workflow's ``extract`` activity
  dispatches to ``task_queue: atlan-<app>-<deployment>`` and the
  tenant's *production-deployed* connector pod picks it up. Tier 5.
* :data:`RunMode.AGENT` — same queue, but ``agent-name`` routes to a
  caller-deployed worker (e.g. CI-side compose with a unique
  agent-name + S3 binding). Tier 4.

The submitter's responsibility is to ensure the connector worker that
listens on the resulting Temporal queue is actually running before the
AE DAG dispatches to it. For tier 4 that's the docker compose worker;
for tier 5 that's the prod-deployed pod.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import msgspec
from typing_extensions import deprecated

from application_sdk import _deprecation
from application_sdk.testing.full_dag._errors import AgentSpecRequiredError


@deprecated(
    "application_sdk.testing.full_dag.payload.RunMode is deprecated; use "
    "application_sdk.testing.e2e.RunMode — will be removed in v4.0.0."
)
class RunMode(str, Enum):
    """Whether the connector runs in tenant or in caller-controlled CI."""

    DIRECT = "direct"
    AGENT = "agent"


@deprecated(
    "application_sdk.testing.full_dag.payload.ConnectionSpec is deprecated; use "
    "application_sdk.testing.e2e.payload.ConnectionSpec — will be removed in v4.0.0."
)
@dataclass(frozen=True)
class ConnectionSpec:
    """Identity of the Connection the AE workflow will create.

    The ``qualified_name`` should be unique per test run — the tenant
    treats Connection QN as the upsert key, so colliding QNs across
    test runs will overwrite each other and confuse asset assertions.
    Convention: ``default/<connector>/<test-prefix>-<run_id>``.
    """

    name: str
    qualified_name: str
    connector_name: str  # mysql, mssql, etc — must match the @atlan/<conn> package
    source_logo: str
    admin_users: tuple[str, ...] = ()
    admin_groups: tuple[str, ...] = ()
    admin_roles: tuple[str, ...] = ()
    category: str = "warehouse"
    row_limit: int = 10_000
    allow_query: bool = True
    allow_query_preview: bool = True
    is_discoverable: bool = True
    is_editable: bool = False

    def attributes(self) -> dict[str, Any]:
        """Pyatlan-style ``Connection.attributes`` block."""
        return {
            "name": self.name,
            "qualifiedName": self.qualified_name,
            "allowQuery": self.allow_query,
            "allowQueryPreview": self.allow_query_preview,
            "rowLimit": self.row_limit,
            "defaultCredentialGuid": "{{credentialGuid}}",
            "connectorName": self.connector_name,
            "sourceLogo": self.source_logo,
            "isDiscoverable": self.is_discoverable,
            "isEditable": self.is_editable,
            "category": self.category,
            "adminUsers": list(self.admin_users),
            "adminGroups": list(self.admin_groups),
            "adminRoles": list(self.admin_roles),
        }


@deprecated(
    "application_sdk.testing.full_dag.payload.DatabaseSpec is deprecated; use "
    "application_sdk.testing.e2e.payload.DatabaseSpec — will be removed in v4.0.0."
)
@dataclass(frozen=True)
class DatabaseSpec:
    """DB connection details for the credential payload."""

    host: str
    port: int
    username: str
    password: str
    auth_type: str = "basic"
    extra: dict[str, Any] = field(default_factory=dict)
    connector_config_name: str = ""  # e.g. atlan-connectors-mysql


@deprecated(
    "application_sdk.testing.full_dag.payload.AgentSpec is deprecated; use "
    "application_sdk.testing.e2e.payload.AgentSpec — will be removed in v4.0.0."
)
@dataclass(frozen=True)
class AgentSpec:
    """Optional agent routing (tier 4 only).

    ``agent_name`` is used by the Argo cluster template to derive the
    Temporal task queue (``atlan-<app>-<agent_name>``). The CI worker
    listens on the same queue; AE then dispatches the extract to it.
    """

    agent_name: str
    agent_type: str = "new-app-framework"
    key_type: str = "single-key"
    aws_auth_method: str = "iam"
    azure_auth_method: str = "managed_identity"


@deprecated(
    "application_sdk.testing.full_dag.payload.build_seed_dag is deprecated; use "
    "application_sdk.testing.e2e.payload.build_seed_dag — will be removed in v4.0.0."
)
def build_seed_dag(
    *,
    connector_short_name: str,
    extract_task_queue: str,
    publish_task_queue: str = "atlan-publish-production",
    qi_task_queue: str = "atlan-query-intelligence-production",
    lineage_task_queue: str = "atlan-lineage-production",
    connection: ConnectionSpec,
    include_filter: str = '{"^def$":[".*"]}',
    exclude_filter: str = "{}",
    temp_table_regex: str = "",
    extract_workflow_type: str | None = None,
    qi_parsing_mode: str | None = None,
    qi_mine_output_type: str = "json",
    qi_input_prefix_field: str = "view_data_prefix",
    lake_provider: str = "aws",
    mode: RunMode = RunMode.DIRECT,
    agent: AgentSpec | None = None,
    database: DatabaseSpec | None = None,
) -> dict[str, Any]:
    """Deprecated (v4.0) — seed-version DAG; use ``application_sdk.testing.e2e.payload``.

    Build a seed-version DAG matching the connector's manifest.json shape.

    Workflows need at least one PUBLISHED version before package-
    workflows submit will accept them; the seed version is a no-op
    placeholder (uses ``credential_guid: __placeholder__``) that
    package-workflows replaces on every submit. What matters for the
    seed is that the DAG topology + task_queue references are correct
    — the actual extract args get overridden at submit time.

    Per-connector overrides (subclasses pass via kwargs):
        - ``extract_workflow_type`` — must match what the connector's
          worker actually registers as. v3 mysql registers ``"mysql"``
          (just the connector name); v2 mssql registers
          ``"mssql-metadata-extractor"``. Default = ``connector_short_name``
          (the v3 convention); override for v2-style connectors.
        - ``qi_parsing_mode`` — deprecated and ignored: QI picks its
          parsing strategy itself. Will be removed in v4.0.0.
        - Task queue names default to the tenant's production publish/
          qi/lineage queues; override for non-production tenants.
    """
    if qi_parsing_mode is not None:
        _deprecation.warn_deprecated(
            "build_seed_dag(qi_parsing_mode=...)",
            "build_seed_dag() without it",
            "4.0.0",
            note="QI picks its parsing strategy itself and ignores this value",
            stacklevel=3,  # through the @deprecated wrapper
        )
    if extract_workflow_type is None:
        extract_workflow_type = connector_short_name

    # The orchestrator's `submit=true` endpoint only substitutes Mustache
    # placeholders it recognises (today: `{{credentialGuid}}`). It does
    # NOT splat the submit's flat parameters back into the seed's
    # extract_args. So:
    #   - credential_guid must be `{{credentialGuid}}` (not a string
    #     literal like `__placeholder__` — that would propagate verbatim
    #     and the runtime CredentialRef.resolve would later try to look
    #     up a credential named `__placeholder__` → AAF-CRD-002).
    #   - include_filter / exclude_filter / temp_table_regex must be the
    #     ACTUAL values the run should use — leaving them empty here
    #     makes the connector extract nothing (which then propagates as
    #     `connection_qualified_name=""` from extract → publish sees no
    #     entities → AE workflow raises ApplicationError on assert).
    #   - extraction_method + agent_json must mirror the submit's mode
    #     (AGENT vs DIRECT) for credential resolution to land on the
    #     right path at runtime.
    extract_args: dict[str, Any] = {
        "credential_guid": "{{credentialGuid}}",
        "connection": {
            "connection_name": connection.name,
            "connection_qualified_name": connection.qualified_name,
        },
        "extraction_method": mode.value,
        "include_filter": include_filter,
        "exclude_filter": exclude_filter,
        "temp_table_regex": temp_table_regex,
    }
    if mode is RunMode.AGENT and agent is not None and database is not None:
        # Same agent-json shape build_ae_payload uses for the submit
        # parameter — keeps the seed consistent with the new version
        # so the activity input has a populated agent_spec.
        extract_args["agent_json"] = {
            "host": database.host,
            "port": database.port,
            "auth-type": database.auth_type,
            "agent-name": agent.agent_name,
            "agent-type": agent.agent_type,
            "key-type": agent.key_type,
            "aws-auth-method": agent.aws_auth_method,
            "azure-auth-method": agent.azure_auth_method,
            "basic.username": f"SDR_{connector_short_name.upper()}_USERNAME",
            "basic.password": f"SDR_{connector_short_name.upper()}_PASSWORD",
        }

    return {
        "extract": {
            "node_type": "workflow",
            "activity_name": "execute_workflow",
            "activity_display_name": f"Extract {connector_short_name.title()} Metadata",
            "app_name": connector_short_name,
            "app_task_queue": extract_task_queue,
            "inputs": {
                "workflow_type": extract_workflow_type,
                "task_queue": extract_task_queue,
                "args": extract_args,
            },
        },
        "qi": {
            "node_type": "workflow",
            "activity_name": "execute_workflow",
            "activity_display_name": "Parse View Lineage",
            "app_name": "query-intelligence",
            "app_task_queue": qi_task_queue,
            "inputs": {
                "workflow_type": "QueryIntelligenceWorkflow",
                "task_queue": qi_task_queue,
                "args": {
                    # Inline the connection_qualified_name rather than
                    # reading from `$.extract.outputs.connection_qualified_name`
                    # — v3 connectors don't echo the input CQN back on
                    # their output (the field is present but empty),
                    # which would silently feed empty CQN into publish
                    # / qi / lineage and produce 0 entities even though
                    # everything else "succeeded".
                    "connection_qualified_name": connection.qualified_name,
                    "vendor_name": connector_short_name,
                    "sql_key": "attributes.definition",
                    "catalog_key": "attributes.databaseName",
                    "schema_key": "attributes.schemaName",
                    "mine_output_type": qi_mine_output_type,
                    "lake_provider": lake_provider,
                    "storage_bucket": "$.extract.outputs.storage_bucket",
                    # `view_data_prefix` is the field name mssql-style
                    # extracts emit when they write view definitions to
                    # a dedicated subfolder. v3 connectors that bundle
                    # views into the main transformed output (e.g.
                    # mysql) override `qi_input_prefix_field` to
                    # `transformed_data_prefix`. QI scans rows and
                    # only acts on those where `sql_key` is non-null,
                    # so reading from the bundled prefix is harmless
                    # for non-view rows.
                    "input_prefix": f"$.extract.outputs.{qi_input_prefix_field}",
                    "output_prefix": "$.extract.outputs.view_lineage_output_prefix",
                },
            },
            "depends_on": {"node_id": "extract", "tag": "success"},
        },
        "publish": {
            "node_type": "workflow",
            "activity_name": "execute_workflow",
            "activity_display_name": "Publish to Atlas",
            "app_name": "publish",
            "app_task_queue": publish_task_queue,
            "inputs": {
                "workflow_type": "PublishWorkflow",
                "task_queue": publish_task_queue,
                "args": {
                    # PublishWorkflow reads the Connection asset from
                    # the JSONL bundle under `transformed_data_prefix`
                    # (which includes the full Connection object with
                    # `qualifiedName` on its attributes). Passing a
                    # populated `connection_qualified_name` here makes
                    # the tenant publish app silently switch to an
                    # "update only" mode where the asset POSTs land in
                    # an unrelated namespace — confirmed empirically:
                    # historic runs with CQN="" landed assets in Atlas;
                    # runs with CQN populated reported entities-created
                    # in the publish metric but Atlas got nothing. Pass
                    # empty string so publish takes its QN from JSONL.
                    "connection_qualified_name": "",
                    "transformed_data_prefix": "$.extract.outputs.transformed_data_prefix",
                    "publish_state_prefix": "$.extract.outputs.publish_state_prefix",
                    "current_state_prefix": "$.extract.outputs.current_state_prefix",
                },
            },
            "depends_on": {"node_id": "extract", "tag": "success"},
        },
        "lineage-app": {
            "node_type": "workflow",
            "activity_name": "execute_workflow",
            "activity_display_name": "Build Lineage Entities",
            "app_name": "automation-engine",
            "app_task_queue": lineage_task_queue,
            "inputs": {
                "workflow_type": "LineageWorkflow",
                "task_queue": lineage_task_queue,
                "args": {
                    "connection_qualified_name": connection.qualified_name,  # inlined (see qi node)
                    "connector_name": connector_short_name,
                    "session_key": "view-lineage",
                    "sql_unquoted_case": "lower",
                    "ignore_all_case": False,
                    "input_path": "",
                    "parsed_views_path": "$.extract.outputs.view_lineage_output_prefix",
                    "lineage_output_path": "$.extract.outputs.lineage_stage_prefix",
                    "file_type": "json",
                    "lake_provider": lake_provider,
                    "cloud_storage_bucket": "$.extract.outputs.storage_bucket",
                },
            },
            "depends_on": {
                "and_conditions": [
                    {"node_id": "qi", "tag": "success"},
                    {"node_id": "publish", "tag": "success"},
                ]
            },
        },
        "lineage-publish": {
            "node_type": "workflow",
            "activity_name": "execute_workflow",
            "activity_display_name": "Publish Lineage to Atlas",
            "app_name": "publish",
            "app_task_queue": publish_task_queue,
            "inputs": {
                "workflow_type": "PublishWorkflow",
                "task_queue": publish_task_queue,
                "args": {
                    "connection_qualified_name": connection.qualified_name,  # inlined (see qi node)
                    "transformed_data_prefix": "$.extract.outputs.lineage_stage_prefix",
                    "publish_state_prefix": "$.extract.outputs.lineage_publish_state_prefix",
                    "current_state_prefix": "$.extract.outputs.lineage_current_state_prefix",
                },
            },
            "depends_on": {"node_id": "lineage-app", "tag": "success"},
        },
    }


@deprecated(
    "application_sdk.testing.full_dag.payload.build_ae_payload is deprecated; use "
    "application_sdk.testing.e2e.payload.build_ae_payload — will be removed in v4.0.0."
)
def build_ae_payload(
    *,
    run_id: int,
    mode: RunMode,
    connector_short_name: str,
    argo_package_name: str,
    argo_template_name: str,
    app_service_url: str,
    connection: ConnectionSpec,
    database: DatabaseSpec,
    include_filter: str = '{"^def$":[".*"]}',
    exclude_filter: str = "{}",
    agent: AgentSpec | None = None,
    agent_json: dict[str, Any] | None = None,
    ae_workflow_slug: str = "",
) -> dict[str, Any]:
    """Deprecated (v4.0) — AE submit body; use ``application_sdk.testing.e2e.payload``.

    Assemble the AE submit body.

    Args:
        run_id: Run identifier (typically ``int(time.time())`` or
            ``int(os.environ["GITHUB_RUN_ID"])``). Used as a unique
            tag in the AE workflow name and labels.
        mode: ``DIRECT`` (tier 5) or ``AGENT`` (tier 4).
        connector_short_name: ``mysql``, ``mssql``, ``saperp``, etc.
            Drives label keys + Argo template selection.
        argo_package_name: The ``@atlan/<connector>`` Argo package name.
        argo_template_name: Cluster-scoped WorkflowTemplate name
            (``atlan-mysql``, ``atlan-mssql``).
        app_service_url: HTTP URL the AE workflow can reach the
            connector at. For tier 4 / agent flow this is metadata only
            (Temporal-queue routing handles dispatch). For tier 5 /
            direct flow this is the in-cluster service URL of the prod
            pod (``http://<app>.<app>-app.svc.cluster.local``).
        connection: Where the Atlas Connection will be created.
        database: Real DB the connector will introspect.
        include_filter / exclude_filter: JSON-encoded dict filter
            strings (the tenant orchestrator deserializes these before
            handing to the connector). Defaults match the "all schemas
            in the default catalog" case.
        agent: Required when ``mode == AGENT``. Ignored in DIRECT mode.
        agent_json: Optional agent-mode routing override. When supplied (a
            connector's ``agent_json()`` hook returning a keypair/token/iam
            shape), it replaces the basic username/password ``agent-json``
            row derived from *agent* — so the submit's routing block matches
            the ``{{agent-json}}`` seed-DAG blob. Ignored in DIRECT mode and
            when ``None`` (the derived basic shape is used).

    Returns:
        Dict ready to ``msgspec.json.encode`` and POST to
        ``/api/service/package-workflows?submit=true``.
    """
    if mode is RunMode.AGENT and agent is None:
        raise AgentSpecRequiredError()

    label_key = f"orchestration.atlan.com/default-{connector_short_name}-{run_id}"
    ae_workflow_name = f"atlan-{connector_short_name}-{run_id}"
    ae_atlan_name = (
        f"atlan-{connector_short_name}-default-{connector_short_name}-{run_id}"
    )

    parameters: list[dict[str, Any]] = []
    parameters.append({"name": "extraction-method", "value": mode.value})
    parameters.append({"name": "credential-guid", "value": "{{credentialGuid}}"})

    if mode is RunMode.AGENT:
        assert agent is not None
        # A connector's agent_json() override (keypair/token/iam) wins over the
        # basic shape so the submit's routing row matches the {{agent-json}}
        # seed-DAG blob build_seed_dag fills from the same override.
        submit_agent_json = (
            agent_json
            if agent_json is not None
            else {
                "host": database.host,
                "port": database.port,
                "auth-type": database.auth_type,
                "agent-name": agent.agent_name,
                "agent-type": agent.agent_type,
                "key-type": agent.key_type,
                "aws-auth-method": agent.aws_auth_method,
                "azure-auth-method": agent.azure_auth_method,
                # In agent mode the username/password fields are *secret-store
                # keys*, not literal values — the agent's local Dapr
                # secret-store resolves them at workflow time. Callers should
                # pre-populate the secret store with these keys.
                "basic.username": f"SDR_{connector_short_name.upper()}_USERNAME",
                "basic.password": f"SDR_{connector_short_name.upper()}_PASSWORD",
            }
        )
        parameters.append(
            {
                "name": "agent-json",
                "value": msgspec.json.encode(submit_agent_json).decode(),
            }
        )

    # Connection (full nested JSON string)
    parameters.append(
        {
            "name": "connection",
            "value": msgspec.json.encode(
                {"attributes": connection.attributes(), "typeName": "Connection"}
            ).decode(),
        }
    )

    # Filters
    parameters.append({"name": "include-filter", "value": include_filter})
    parameters.append({"name": "exclude-filter", "value": exclude_filter})

    # Credential overrides — in DIRECT mode these go straight through to
    # the prod pod; in AGENT mode they're ignored in favour of the
    # agent-json secret-store keys above.
    parameters.append(
        {
            "name": "credential-guid.credential-type",
            "value": database.connector_config_name
            or f"atlan-connectors-{connector_short_name}",
        }
    )
    parameters.append({"name": "credential-guid.port", "value": database.port})
    parameters.append(
        {"name": "credential-guid.auth-type", "value": database.auth_type}
    )
    if mode is RunMode.DIRECT:
        parameters.append({"name": "credential-guid.host", "value": database.host})
        parameters.append(
            {
                "name": "credential-guid.basic.username",
                "value": database.username,
            }
        )
        parameters.append(
            {
                "name": "credential-guid.basic.password",
                "value": database.password,
            }
        )
    else:
        # Agent mode duplicates a subset under agent-json.* — flat rows the
        # UI sends and no backend consumer reads (agent routing parses the
        # agent-json blob). Emitted for submit-shape fidelity only.
        assert agent is not None
        parameters.extend(
            [
                {"name": "agent-json.host", "value": database.host},
                {"name": "agent-json.port", "value": database.port},
                {"name": "agent-json.auth-type", "value": database.auth_type},
                {"name": "agent-json.agent-name", "value": agent.agent_name},
                {"name": "agent-json.agent-type", "value": agent.agent_type},
                {"name": "agent-json.key-type", "value": agent.key_type},
                {"name": "agent-json.aws-auth-method", "value": agent.aws_auth_method},
                {
                    "name": "agent-json.azure-auth-method",
                    "value": agent.azure_auth_method,
                },
                {
                    "name": "agent-json.basic.username",
                    "value": f"SDR_{connector_short_name.upper()}_USERNAME",
                },
                {
                    "name": "agent-json.basic.password",
                    "value": f"SDR_{connector_short_name.upper()}_PASSWORD",
                },
            ]
        )

    # Flat connection.* parameter rows (UI sends both the nested JSON
    # and these for the orchestrator's convenience).
    attrs = connection.attributes()
    parameters.extend(
        [
            {"name": "connection.name", "value": attrs["name"]},
            {"name": "connection.qualifiedName", "value": attrs["qualifiedName"]},
            {"name": "connection.allowQuery", "value": attrs["allowQuery"]},
            {
                "name": "connection.allowQueryPreview",
                "value": attrs["allowQueryPreview"],
            },
            {"name": "connection.rowLimit", "value": attrs["rowLimit"]},
            {"name": "connection.connectorName", "value": attrs["connectorName"]},
            {"name": "connection.sourceLogo", "value": attrs["sourceLogo"]},
            {"name": "connection.isDiscoverable", "value": attrs["isDiscoverable"]},
            {"name": "connection.isEditable", "value": attrs["isEditable"]},
            {"name": "connection.category", "value": attrs["category"]},
            {
                "name": "connection.adminUsers",
                "value": msgspec.json.encode(attrs["adminUsers"]).decode(),
            },
            {
                "name": "connection.adminGroups",
                "value": msgspec.json.encode(attrs["adminGroups"]).decode(),
            },
            {
                "name": "connection.adminRoles",
                "value": msgspec.json.encode(attrs["adminRoles"]).decode(),
            },
        ]
    )

    # `payload[]` tells the orchestrator to create a credential and
    # substitute `{{credentialGuid}}` in the parameters with the
    # resulting GUID. The body shape *differs by mode*:
    #
    # - DIRECT: full credential record (host + port + username +
    #   password) — the prod-deployed connector pod looks up this
    #   GUID at runtime and uses the full record to connect.
    # - AGENT: lightweight record (no host/username/password — those
    #   live in the agent's local secret-store via agent-json). The
    #   credential carries auth-type + connectorConfigName metadata;
    #   the actual creds resolve at the worker via
    #   `secret://<secret-path>/<key>`.
    #
    # Mixing these — sending the DIRECT body shape in agent mode —
    # causes the orchestrator to skip credential creation (insufficient
    # validation pass), leaving `{{credentialGuid}}` unsubstituted as
    # the literal "__placeholder__" string the seed DAG defaults to.
    # The worker then resolves credential_guid=__placeholder__, gets
    # HTTP 500 from the Dapr credential vault binding, and the
    # activity fails with AAF-CRD-002. Validated against the devex
    # AGENT-mode payload sample.
    credential_body: dict[str, Any] = {
        "name": f"default-{connector_short_name}-{run_id}-0",
        "authType": database.auth_type,
        "extra": dict(database.extra),
        "connectorConfigName": database.connector_config_name
        or f"atlan-connectors-{connector_short_name}",
    }
    if mode is RunMode.DIRECT:
        credential_body.update(
            {
                "host": database.host,
                "port": database.port,
                "username": database.username,
                "password": database.password,
            }
        )

    return {
        "metadata": {
            "labels": {
                label_key: "true",
                "orchestration.atlan.com/atlan-ui": "true",
            },
            "annotations": {
                "orchestration.atlan.com/name": f"{connector_short_name.title()} Assets (full-DAG e2e)",
                "package.argoproj.io/name": argo_package_name,
                "orchestration.atlan.com/atlanName": ae_atlan_name,
            },
            "name": ae_workflow_name,
            "namespace": "default",
            # If the caller passes an existing slug, the AE submit
            # endpoint creates a new version under it rather than
            # rejecting with HTTP 404 ("Workflow not found, create
            # first"). Per-run slugs only work on tenants that auto-
            # create workflows on submit (none we've seen).
            "ae_workflow_slug": ae_workflow_slug
            or f"{connector_short_name}-e2e-{run_id}",
            "app_service_url": app_service_url,
        },
        "spec": {
            "templates": [
                {
                    "name": "main",
                    "dag": {
                        "tasks": [
                            {
                                "name": "run",
                                "arguments": {"parameters": parameters},
                                "templateRef": {
                                    "name": argo_template_name,
                                    "template": "main",
                                    "clusterScope": True,
                                },
                            }
                        ]
                    },
                }
            ],
            "entrypoint": "main",
            "workflowMetadata": {
                "annotations": {"package.argoproj.io/name": argo_package_name}
            },
        },
        "payload": [
            {
                "parameter": "credentialGuid",
                "type": "credential",
                "body": credential_body,
            }
        ],
        "execution_mode": "native",
    }
