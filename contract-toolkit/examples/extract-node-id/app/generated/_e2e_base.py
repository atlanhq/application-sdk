# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import SQLAppE2ETest


class ExtractNodeIdGeneratedE2EBase(SQLAppE2ETest):
    connector_short_name = "extract-node-id"
    argo_package_name = "@atlan/extract-node-id"
    argo_template_name = "atlan-extract-node-id"
    app_service_url = "http://extract-node-id.extract-node-id-app.svc.cluster.local"
    connection_type = "postgres"
    connection_category = "database"
    required_dag_nodes = ("sync",)
