from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Literal
from uuid import UUID

from umbod.core.capabilities.descriptions.domain import CapabilityDescription

from ..draft_validation.models import PortableToolDescription
from ..drafts import DraftAuthor, DraftReceipt


@dataclass(frozen=True, slots=True)
class ManagedConnectorReceipt:
    connector_id: UUID
    revision_id: UUID
    status: Literal["inactive"]


class MissingPortableCapabilityDescription(Enum):
    NOT_RECORDED = auto()


@dataclass(frozen=True, slots=True)
class InactiveConnectorSnapshot:
    declared_connector_id: str
    display_name: str
    description: str
    configuration_schema_json: str = field(repr=False)
    tools: tuple[PortableToolDescription, ...]
    capability_description: CapabilityDescription | MissingPortableCapabilityDescription = (
        MissingPortableCapabilityDescription.NOT_RECORDED
    )


@dataclass(frozen=True, slots=True)
class PortableConnectorSubmission:
    revision: DraftReceipt = field(repr=False)
    profile_id: str
    snapshot: InactiveConnectorSnapshot = field(repr=False)
    submitted_by: DraftAuthor = field(repr=False)
