# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class OpaqueJsonGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "opaque-json"
    argo_package_name = "@atlan/opaque-json"
    argo_template_name = "atlan-opaque-json"
    app_service_url = "http://opaque-json.opaque-json-app.svc.cluster.local"
