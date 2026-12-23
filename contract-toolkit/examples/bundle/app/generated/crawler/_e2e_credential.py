# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e.credential import CredentialBody
from pydantic import BaseModel, ConfigDict, Field


class BundleCrawlerCredentialBodyExtra(BaseModel):
    model_config = ConfigDict(
        frozen=True, populate_by_name=True, serialize_by_alias=True
    )

    connect_type: str = Field(default="public", alias="connect_type")
    private_link_id: str = Field(default="", alias="private_link_id")


class BundleCrawlerCredentialBody(CredentialBody):
    name: str = Field(alias="name")
    auth_type: str = Field(default="basic", alias="authType")
    host: str = Field(alias="host")
    private_host: str = Field(default="", alias="private_host")
    username: str = Field(default="", alias="username")
    password: str = Field(default="", alias="password")
    extra: BundleCrawlerCredentialBodyExtra = Field(
        default_factory=BundleCrawlerCredentialBodyExtra, alias="extra"
    )


class BundleCrawlerAgentCredentialBody(CredentialBody):
    name: str = Field(alias="name")
    auth_type: str = Field(default="basic", alias="authType")
    connector_config_name: str = Field(
        default="atlan-connectors-bundle", alias="connectorConfigName"
    )
    extra: dict = Field(default_factory=dict, alias="extra")
