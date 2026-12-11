# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class InputModelGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "input-model"
    argo_package_name = "@atlan/input-model"
    argo_template_name = "atlan-input-model"
    app_service_url = "http://input-model.input-model-app.svc.cluster.local"
