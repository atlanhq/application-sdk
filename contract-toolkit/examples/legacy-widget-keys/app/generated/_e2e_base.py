# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import SQLAppE2ETest


class LegacyWidgetKeysGeneratedE2EBase(SQLAppE2ETest):
    connector_short_name = "legacy-widget-keys"
    argo_package_name = "@atlan/legacy-widget-keys"
    argo_template_name = "atlan-legacy-widget-keys"
    app_service_url = (
        "http://legacy-widget-keys.legacy-widget-keys-app.svc.cluster.local"
    )
    connection_type = "postgres"
    connection_category = "database"
