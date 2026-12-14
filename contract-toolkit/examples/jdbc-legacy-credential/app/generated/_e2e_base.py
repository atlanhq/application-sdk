# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import SQLAppE2ETest


class JdbcLegacyGeneratedE2EBase(SQLAppE2ETest):
    connector_short_name = "jdbc-legacy"
    argo_package_name = "@atlan/jdbc-legacy"
    argo_template_name = "atlan-jdbc-legacy"
    app_service_url = "http://jdbc-legacy.jdbc-legacy-app.svc.cluster.local"
    connection_type = "jdbc-legacy"
    connection_category = "database"
