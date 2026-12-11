# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e.credential import CredentialBody
from pydantic import BaseModel, ConfigDict, Field


class CredentialRevealFieldCredentialBodyExtra(BaseModel):
    model_config = ConfigDict(
        frozen=True, populate_by_name=True, serialize_by_alias=True
    )

    network_mode: str = Field(default="public", alias="network_mode")


class CredentialRevealFieldCredentialBody(CredentialBody):
    name: str = Field(alias="name")
    auth_type: str = Field(default="basic", alias="authType")
    host: str = Field(default="https://api.example.com", alias="host")
    port: int = Field(default=443, alias="port")
    username: str = Field(default="", alias="username")
    password: str = Field(default="", alias="password")
    extra: CredentialRevealFieldCredentialBodyExtra = Field(
        default_factory=CredentialRevealFieldCredentialBodyExtra, alias="extra"
    )


class CredentialRevealFieldAgentCredentialBody(CredentialBody):
    name: str = Field(alias="name")
    auth_type: str = Field(default="basic", alias="authType")
    connector_config_name: str = Field(
        default="atlan-connectors-credential-reveal-field", alias="connectorConfigName"
    )
    extra: dict = Field(default_factory=dict, alias="extra")
