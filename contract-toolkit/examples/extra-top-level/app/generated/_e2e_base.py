# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import SQLAppE2ETest


class ExtraTopLevelGeneratedE2EBase(SQLAppE2ETest):
    connector_short_name = "extra-top-level"
    argo_package_name = "@atlan/extra-top-level"
    argo_template_name = "atlan-extra-top-level"
    app_service_url = "http://extra-top-level.extra-top-level-app.svc.cluster.local"
    connection_type = "postgres"
    connection_category = "database"
