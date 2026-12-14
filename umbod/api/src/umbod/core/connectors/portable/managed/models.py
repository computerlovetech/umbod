from dataclasses import dataclass, field
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import ConfigDict, Field, StringConstraints, field_validator, model_validator
from umbod_sdk.connectors.declaration import normalize_oauth_scopes

from umbod.core.capabilities.descriptions.domain import CapabilityDescription
from umbod.proxies import Model

from ..contracts import PortableHttpTarget
from ..draft_validation.models import PortableToolDescription
from ..drafts import DraftAuthor, DraftReceipt


@dataclass(frozen=True, slots=True)
class ManagedConnectorReceipt:
    connector_id: UUID
    revision_id: UUID
    status: Literal["inactive"]


class ManagedHttpRequirement(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    authentication: Literal["unspecified", "none", "bearer", "oauth2"] = "unspecified"
    scopes: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("scopes")
    @classmethod
    def validate_scopes(cls, scopes: list[str]) -> list[str]:
        return normalize_oauth_scopes(scopes)

    @model_validator(mode="after")
    def check_scopes(self) -> Self:
        if self.scopes and self.authentication != "oauth2":
            raise ValueError("Scopes require OAuth2 authentication")
        return self


class ManagedHttpTargetDeclaration(ManagedHttpRequirement):
    token_headers: dict[str, str] = Field(default_factory=dict, max_length=16)
    target_id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]

    @model_validator(mode="after")
    def check_token_headers(self) -> Self:
        if self.token_headers and self.authentication != "unspecified":
            raise ValueError("Token headers cannot be combined with explicit authentication")
        return self

    def manifest_entry(self) -> str | PortableHttpTarget:
        if self.authentication == "unspecified":
            return self.description
        entry: PortableHttpTarget = {"description": self.description, "authentication": self.authentication}
        if self.scopes:
            entry["scopes"] = list(self.scopes)
        return entry


@dataclass(frozen=True, slots=True)
class InactiveConnectorSnapshot:
    declared_connector_id: str
    display_name: str
    description: str
    configuration_schema_json: str = field(repr=False)
    tools: tuple[PortableToolDescription, ...]
    capability_description: CapabilityDescription
    http_targets: tuple[ManagedHttpTargetDeclaration, ...] = ()
    http_operations_sha256: str = ""


@dataclass(frozen=True, slots=True)
class PortableConnectorSubmission:
    revision: DraftReceipt = field(repr=False)
    profile_id: str
    snapshot: InactiveConnectorSnapshot = field(repr=False)
    submitted_by: DraftAuthor = field(repr=False)
