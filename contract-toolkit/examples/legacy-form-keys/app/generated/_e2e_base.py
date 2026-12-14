# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import SQLAppE2ETest


class LegacyFormKeysGeneratedE2EBase(SQLAppE2ETest):
    connector_short_name = "legacy-form-keys"
    argo_package_name = "@atlan/legacy-form-keys"
    argo_template_name = "atlan-legacy-form-keys"
    app_service_url = "http://legacy-form-keys.legacy-form-keys-app.svc.cluster.local"
    connection_type = "postgres"
    connection_category = "database"
