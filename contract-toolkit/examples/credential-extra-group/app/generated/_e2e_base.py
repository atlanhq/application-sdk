# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class CredentialExtraGroupGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "credential-extra-group"
    argo_package_name = "@atlan/credential-extra-group"
    argo_template_name = "atlan-credential-extra-group"
    app_service_url = (
        "http://credential-extra-group.credential-extra-group-app.svc.cluster.local"
    )
    connection_type = "api"
    connection_category = "API"
