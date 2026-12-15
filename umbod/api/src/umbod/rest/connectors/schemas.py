from typing import Annotated, Literal, Union

from pydantic import Field

from umbod.core.capabilities.descriptions import CapabilityDescription
from umbod.proxies import Model

ConnectorPublicationStatus = Literal["unconfigured", "draft", "published", "unpublished"]
ConnectorInvocationMode = Literal["direct", "ask"]


class SystemInitialCapabilityDescriptionOverride(Model):
    state: Literal["system"] = "system"


class OverriddenInitialCapabilityDescriptionOverride(Model):
    state: Literal["overridden"] = "overridden"
    description: CapabilityDescription


InitialCapabilityDescriptionOverride = Annotated[
    Union[SystemInitialCapabilityDescriptionOverride, OverriddenInitialCapabilityDescriptionOverride],
    Field(discriminator="state"),
]


class CapabilityDescriptionOverrideResponse(Model):
    state: Literal["system", "overridden"]
    revision: int


class ConnectorToolInvocationPolicyConflictItemResponse(Model):
    tool_id: str = Field(min_length=1)
    expected_revision: int = Field(ge=0)
    current_mode: ConnectorInvocationMode
    current_revision: int = Field(ge=0)


class ConnectorToolInvocationPolicyConflictResponse(Model):
    code: Literal["invocation_policy_revision_conflict"]
    conflicts: list[ConnectorToolInvocationPolicyConflictItemResponse]


class ConnectorPublicationResponse(Model):
    connector_id: str = Field(min_length=1)
    publication_status: Literal["published", "unpublished"]
