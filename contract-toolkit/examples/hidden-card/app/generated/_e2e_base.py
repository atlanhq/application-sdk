# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class HiddenCardGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "hidden-card"
    argo_package_name = "@atlan/hidden-card"
    argo_template_name = "atlan-hidden-card"
    app_service_url = "http://hidden-card.hidden-card-app.svc.cluster.local"
