from datetime import datetime
from typing import Protocol

from pydantic import AwareDatetime, Field

from umbod.core.persistence import DatabaseSession, ReadSession

from ....models import ConnectorDefinitionModel, DomainModel
from ....personal.connections import PersonalConnectionKey, RejectPersonalAuthorization
from ....personal.tools import PersonalDiscoveryAdmission, PersonalRuntimeAuthorizationQuery, PersonalRuntimeBinding, PersonalRuntimeTarget, PersonalToolAdmission


class ProjectedPersonalBinding(DomainModel):
    key: PersonalConnectionKey
    endpoint_url: str = Field(min_length=1)
    authorization_revision: str = Field(min_length=1)
    expected_authorization_revision: str = Field(min_length=1)
    configuration_revision: str = Field(min_length=1)
    inventory_valid_from: AwareDatetime
    inventory_expires_at: AwareDatetime
    usable: bool


class UnavailablePersonalBinding(DomainModel):
    pass


class PersonalAuthorizationBindingPolicy(Protocol):
    def supports(self, definition: ConnectorDefinitionModel) -> bool: ...

    async def bind(
        self, session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery, definition: ConnectorDefinitionModel,
    ) -> PersonalRuntimeBinding: ...

    async def require_usable(
        self, session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery, binding: PersonalRuntimeBinding,
    ) -> None: ...

    async def read_projected_binding(
        self, session: ReadSession, key: PersonalConnectionKey, now: datetime,
    ) -> ProjectedPersonalBinding | UnavailablePersonalBinding: ...


class PersonalAdmissionRevalidator(Protocol):
    async def revalidate(
        self, session: DatabaseSession, admission: PersonalDiscoveryAdmission | PersonalToolAdmission, now: datetime,
    ) -> PersonalRuntimeBinding: ...


class DeferredPersonalCredential(Protocol):
    async def resolve(self) -> PersonalRuntimeTarget: ...


class PersonalCredentialStrategy(Protocol):
    async def prepare(
        self, session: DatabaseSession, binding: PersonalRuntimeBinding,
    ) -> PersonalRuntimeTarget | DeferredPersonalCredential: ...

    async def reject_authorization(self, command: RejectPersonalAuthorization) -> None: ...
