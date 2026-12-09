# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import SQLAppE2ETest


class ConnectorTypeDefaultGeneratedE2EBase(SQLAppE2ETest):
    connector_short_name = "connector-type-default"
    argo_package_name = "@atlan/connector-type-default"
    argo_template_name = "atlan-connector-type-default"
    app_service_url = (
        "http://connector-type-default.connector-type-default-app.svc.cluster.local"
    )
    connection_type = "databricks"
    connection_category = "lake"
