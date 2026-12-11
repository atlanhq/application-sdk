# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class TriggerOnlyGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "trigger-only"
    argo_package_name = "@atlan/trigger-only"
    argo_template_name = "atlan-trigger-only"
    app_service_url = "http://trigger-only.trigger-only-app.svc.cluster.local"
