from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, HTTPException
from pydantic import ConfigDict, Field, RootModel, WithJsonSchema, field_validator
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.connectors.portable.managed.binding_batch import BindingBatch, BindingBatchService
from umbod.core.connectors.portable.managed.catalog_models import SavedConfiguration
from umbod.core.connectors.portable.managed.configuration import SettingsCheck
from umbod.core.connectors.portable.managed.http_authentication import (
    PortableHttpAuthenticationError, PortableHttpAuthenticationErrorCode,
)
from umbod.proxies import Model
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories

from .configuration import ConfigurationChanges, MAX_PORTABLE_BYTES
from .dependencies import PortableAdministrationFactory, PortableHttpAuthenticationAccess
from .target_interfaces import MAX_TARGET_BYTES


MAX_BATCH_BYTES = MAX_PORTABLE_BYTES + MAX_TARGET_BYTES + 1024


class BindingEdit(Model):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    connector_id: str = Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
    changes: Annotated[ConfigurationChanges, WithJsonSchema(ConfigurationChanges.model_json_schema())] = Field(repr=False)

    @field_validator("changes")
    @classmethod
    def require_removal(cls, changes: ConfigurationChanges) -> ConfigurationChanges:
        if None not in changes.http_targets.values():
            raise ValueError("Missing binding removal")
        return changes

    def command(self) -> BindingBatch:
        changes = self.changes
        return BindingBatch(
            connector_id=UUID(self.connector_id), expected_active_revision_id=changes.expected_active_revision_id,
            expected_revision=changes.expected_revision, configuration=changes.settings(),
            http_targets=changes.http_changes(), expected_http_versions=changes.expected_http_versions,
            supplied=frozenset(changes.model_fields_set),
        )


class PrepareBindings(BindingEdit):
    operation: Literal["save_portable_bindings"]


class ApproveBindings(BindingEdit):
    decision: Literal["approve"]


class CancelBindings(Model):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    decision: Literal["cancel"]


class BindingDecision(RootModel[ApproveBindings | CancelBindings]):
    root: ApproveBindings | CancelBindings = Field(discriminator="decision")


def get_binding_service(
    authentication: PortableHttpAuthenticationAccess,
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> BindingBatchService:
    return BindingBatchService(authentication, factories.settings.connector_security.approval_state_key)


def get_settings_check(administration: PortableAdministrationFactory) -> SettingsCheck:
    async def check(connector_id: UUID, revision_id: UUID, settings: SavedConfiguration) -> ConnectorConfigurationCheckResult:
        return await (await administration()).check_settings(connector_id, revision_id, settings)

    return check


BindingService = Annotated[BindingBatchService, Depends(get_binding_service)]
CheckSettings = Annotated[SettingsCheck, Depends(get_settings_check)]


def binding_error(error: PortableHttpAuthenticationError) -> HTTPException:
    match error.code:
        case PortableHttpAuthenticationErrorCode.TYPE_MISMATCH:
            return HTTPException(422, detail={"code": "configuration_invalid"})
        case PortableHttpAuthenticationErrorCode.STALE | PortableHttpAuthenticationErrorCode.TARGET_UNDECLARED:
            return HTTPException(409, detail={"code": "portable_binding_changed"})
        case _:
            return HTTPException(503, detail={"code": "portable_bindings_unavailable"})
