from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field

from umbod.proxies import Model

ReviewMechanism = Literal["embedded_review", "browser_review"]
_Identity = Annotated[str, Field(strict=True, pattern=r"\S")]


class _IdentityModel(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class SetupActor(_IdentityModel):
    workspace_origin: _Identity
    issuer: _Identity
    subject: _Identity


class SetupOwner(_IdentityModel):
    actor: SetupActor
    client_id: _Identity


class ReviewedReplacement(_IdentityModel):
    setup_id: UUID
    actor: SetupActor
    expected_revision: str = Field(strict=True, pattern=r"^[0-9a-f]{64}$")
    review_version: int = Field(strict=True, ge=0, le=0)


class ReviewedRegistration(_IdentityModel):
    setup_id: UUID
    actor: SetupActor
