# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class BooleanRulesGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "boolean-rules"
    argo_package_name = "@atlan/boolean-rules"
    argo_template_name = "atlan-boolean-rules"
    app_service_url = "http://boolean-rules.boolean-rules-app.svc.cluster.local"
