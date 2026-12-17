# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class SetupFormWidgetsGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "setup-form-widgets"
    argo_package_name = "@atlan/setup-form-widgets"
    argo_template_name = "atlan-setup-form-widgets"
    app_service_url = (
        "http://setup-form-widgets.setup-form-widgets-app.svc.cluster.local"
    )
