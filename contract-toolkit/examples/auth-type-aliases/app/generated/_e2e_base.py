# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import SQLAppE2ETest


class AuthTypeAliasesGeneratedE2EBase(SQLAppE2ETest):
    connector_short_name = "auth-type-aliases"
    argo_package_name = "@atlan/auth-type-aliases"
    argo_template_name = "atlan-auth-type-aliases"
    app_service_url = "http://auth-type-aliases.auth-type-aliases-app.svc.cluster.local"
    connection_type = "trino"
    connection_category = "database"
