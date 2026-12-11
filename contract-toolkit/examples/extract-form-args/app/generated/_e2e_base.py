# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class ExtractFormArgsGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "extract-form-args"
    argo_package_name = "@atlan/extract-form-args"
    argo_template_name = "atlan-extract-form-args"
    app_service_url = "http://extract-form-args.extract-form-args-app.svc.cluster.local"
