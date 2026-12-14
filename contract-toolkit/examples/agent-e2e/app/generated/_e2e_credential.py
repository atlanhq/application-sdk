# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e.credential import CredentialBody
from pydantic import BaseModel, ConfigDict, Field


class AgentE2eCredentialBodyExtra(BaseModel):
    model_config = ConfigDict(
        frozen=True, populate_by_name=True, serialize_by_alias=True
    )

    instance_uri: str = Field(default="", alias="instance_uri")


class AgentE2eCredentialBody(CredentialBody):
    name: str = Field(alias="name")
    auth_type: str = Field(default="basic", alias="authType")
    host: str = Field(alias="host")
    username: str = Field(default="", alias="username")
    password: str = Field(default="", alias="password")
    extra: AgentE2eCredentialBodyExtra = Field(
        default_factory=AgentE2eCredentialBodyExtra, alias="extra"
    )


class AgentE2eAgentCredentialBody(CredentialBody):
    name: str = Field(alias="name")
    auth_type: str = Field(default="basic", alias="authType")
    connector_config_name: str = Field(
        default="atlan-connectors-agent-e2e", alias="connectorConfigName"
    )
    extra: dict = Field(default_factory=dict, alias="extra")
