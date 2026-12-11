# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class OwnInputModelGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "own-input-model"
    argo_package_name = "@atlan/own-input-model"
    argo_template_name = "atlan-own-input-model"
    app_service_url = "http://own-input-model.own-input-model-app.svc.cluster.local"
