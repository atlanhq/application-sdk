# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import SQLAppE2ETest


class ListOrMapGeneratedE2EBase(SQLAppE2ETest):
    connector_short_name = "list-or-map"
    argo_package_name = "@atlan/list-or-map"
    argo_template_name = "atlan-list-or-map"
    app_service_url = "http://list-or-map.list-or-map-app.svc.cluster.local"
    connection_type = "postgres"
    connection_category = "database"
