# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import SQLAppE2ETest


class WireOnlyInputsGeneratedE2EBase(SQLAppE2ETest):
    connector_short_name = "wire-only-inputs"
    argo_package_name = "@atlan/wire-only-inputs"
    argo_template_name = "atlan-wire-only-inputs"
    app_service_url = "http://wire-only-inputs.wire-only-inputs-app.svc.cluster.local"
    connection_type = "postgres"
    connection_category = "database"
