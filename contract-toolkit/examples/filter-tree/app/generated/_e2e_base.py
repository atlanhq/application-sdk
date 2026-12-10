# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class FilterTreeGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "filter-tree"
    argo_package_name = "@atlan/filter-tree"
    argo_template_name = "atlan-filter-tree"
    app_service_url = "http://filter-tree.filter-tree-app.svc.cluster.local"
