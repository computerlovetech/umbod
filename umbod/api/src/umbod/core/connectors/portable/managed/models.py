from dataclasses import dataclass, field
from typing import Literal
from typing import Annotated
from uuid import UUID

from pydantic import ConfigDict, Field, StringConstraints

from umbod.proxies import Model

from umbod.core.capabilities.descriptions.domain import CapabilityDescription

from ..draft_validation.models import PortableToolDescription
from ..drafts import DraftAuthor, DraftReceipt


@dataclass(frozen=True, slots=True)
class ManagedConnectorReceipt:
    connector_id: UUID
    revision_id: UUID
    status: Literal["inactive"]


class ManagedHttpTargetDeclaration(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    token_headers: dict[str, str] = Field(default_factory=dict, max_length=16)
    target_id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]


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
