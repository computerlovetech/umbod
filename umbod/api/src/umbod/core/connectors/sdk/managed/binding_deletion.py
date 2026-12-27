from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field, field_validator
from umbod_sdk.connectors.api.targets import TargetRef

from umbod.core.persistence import DatabaseSession, ReadSession
from umbod.proxies import Model

from .binding_management import BindingSelection
from .catalog_models import StaleConfiguration
from .configuration import finalize_binding_removal
from .configuration_evidence import read_configuration_evidence
from .http_authentication_store import decode_http_metadata, remove_http_in_session
from .http_binding_store import HTTP_BINDINGS
from .http_inventory import HTTP_INVENTORY
from .ports import ManagedConnectorNotFound
from .schema import ManagedTargetKey


HTTP_REMOVAL_CONSEQUENCE = (
    "This permanently removes the saved HTTP destination and any credentials from Umbod. It does not revoke them at the provider."
)


class BindingFailure(StrEnum):
    MISSING = "sdk_connector_not_found"
    CHANGED = "sdk_binding_changed"


class PreparedBindingDeletion(Model):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    connector_id: UUID
    active_revision_id: UUID
    target_id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    version: UUID
    revision: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)

    @field_validator("connector_id", "active_revision_id", "version", mode="before")
    @classmethod
    def stored_uuid(cls, value: object) -> UUID:
        if isinstance(value, UUID):
            return value
        if isinstance(value, str) and str(parsed := UUID(value)) == value:
            return parsed
        raise ValueError("Invalid binding identifier")


async def prepare_binding_in_session(
    session: ReadSession, selection: BindingSelection,
) -> PreparedBindingDeletion | BindingFailure:
    if selection.target.kind != HTTP_INVENTORY.kind:
        return BindingFailure.CHANGED
    try:
        evidence = await read_configuration_evidence(session, selection.connector_id)
    except StaleConfiguration:
        return BindingFailure.CHANGED
    except ManagedConnectorNotFound:
        return BindingFailure.MISSING
    scope = evidence.scope
    if scope.pin.revision.revision_id != selection.active_revision_id or selection.target not in scope.targets.references:
        return BindingFailure.CHANGED
    key = ManagedTargetKey.for_revision(selection.connector_id, selection.active_revision_id, selection.target.target_id)
    row = await HTTP_BINDINGS.credentials.find(session, key)
    if row is None or decode_http_metadata(row)[1] != selection.version:
        return BindingFailure.CHANGED
    return PreparedBindingDeletion(
        connector_id=selection.connector_id, active_revision_id=selection.active_revision_id,
        target_id=key.target_id, version=selection.version, revision=evidence.current.revision,
    )


async def recheck_binding_in_session(
    session: ReadSession, target: PreparedBindingDeletion,
) -> PreparedBindingDeletion | BindingFailure:
    current = await prepare_binding_in_session(session, BindingSelection(
        target.connector_id, target.active_revision_id, TargetRef(HTTP_INVENTORY.kind, target.target_id), target.version,
    ))
    if isinstance(current, BindingFailure):
        return current
    return current if current == target else BindingFailure.CHANGED


async def delete_binding_in_session(
    session: DatabaseSession, target: PreparedBindingDeletion,
) -> Literal[True] | BindingFailure:
    current = await recheck_binding_in_session(session, target)
    if isinstance(current, BindingFailure):
        return current
    key = ManagedTargetKey.for_revision(current.connector_id, current.active_revision_id, current.target_id)
    await remove_http_in_session(session, key)
    await finalize_binding_removal(session, current.connector_id)
    return True
