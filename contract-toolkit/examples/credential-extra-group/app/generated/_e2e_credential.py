# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e.credential import CredentialBody
from pydantic import BaseModel, ConfigDict, Field


class CredentialExtraGroupCredentialBodyExtra(BaseModel):
    model_config = ConfigDict(
        frozen=True, populate_by_name=True, serialize_by_alias=True
    )

    network_config: str = Field(default="public_endpoint", alias="network_config")
    tenant_id: str = Field(default="", alias="tenant_id")
    private_link: str = Field(default="", alias="private_link")


class CredentialExtraGroupCredentialBody(CredentialBody):
    name: str = Field(alias="name")
    auth_type: str = Field(default="service_principal", alias="authType")
    username: str = Field(default="", alias="username")
    password: str = Field(default="", alias="password")
    extra: CredentialExtraGroupCredentialBodyExtra = Field(
        default_factory=CredentialExtraGroupCredentialBodyExtra, alias="extra"
    )


class CredentialExtraGroupAgentCredentialBody(CredentialBody):
    name: str = Field(alias="name")
    auth_type: str = Field(default="service_principal", alias="authType")
    connector_config_name: str = Field(
        default="atlan-connectors-credential-extra-group", alias="connectorConfigName"
    )
    extra: dict = Field(default_factory=dict, alias="extra")
