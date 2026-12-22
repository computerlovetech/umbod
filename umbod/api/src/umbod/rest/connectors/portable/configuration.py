from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from pydantic import ConfigDict, Field
from starlette.requests import ClientDisconnect

from umbod.core.connectors.portable.managed.configuration import save_configuration
from umbod.core.connectors.portable.managed.catalog_store import ConfigurationSnapshot, KeepSettings
from umbod.core.connectors.portable.managed.catalog_models import (
    ConfigurationFieldRejection, ConfigurationRejection,
)
from umbod.core.connectors.portable.managed.configuration_schema import MAX_CONFIGURATION_FIELDS, MAX_CONFIGURATION_VALUE_LENGTH
from umbod.core.connectors.portable.setup.models import ConfigurationInput
from umbod.proxies import Model

from ..configuration_contract import ConfigurationResponse, portable_response
from .dependencies import PortableAdministrationAccess, PortableCatalogStore, canonical_managed_id
from .request_body import json_object
from .target_interfaces import MAX_TARGET_BYTES, TargetChanges, TargetInspection, TargetReadinessAccess, TargetUpdates, TargetWriterAccess, inspect_targets


MAX_PORTABLE_BYTES = MAX_CONFIGURATION_FIELDS * (12 * MAX_CONFIGURATION_VALUE_LENGTH + 320) + 1024


class ConfigurationFields(Model):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    expected_active_revision_id: UUID = Field(strict=False)
    expected_revision: str = Field(pattern="^[0-9a-f]{64}$")
    configuration: ConfigurationInput = Field(default_factory=dict, repr=False)

    def settings(self) -> dict[str, str] | KeepSettings:
        return self.configuration if "configuration" in self.model_fields_set else KeepSettings.UNCHANGED


class ConfigurationChanges(ConfigurationFields, TargetChanges):
    pass


class ConfigurationUpdates(ConfigurationFields, TargetUpdates):
    pass


CHANGES_BODY = {"requestBody": {"required": True, "content": {
    "application/json": {"schema": ConfigurationUpdates.model_json_schema()},
}}}


class PortableConfigurationResponse(ConfigurationResponse, TargetInspection):
    pass


def _response(snapshot: ConfigurationSnapshot) -> PortableConfigurationResponse:
    form = portable_response(snapshot.settings)
    return PortableConfigurationResponse.model_validate({
        **form.model_dump(by_alias=True), **dict(inspect_targets(snapshot.targets)),
    })


async def read_portable_configuration(
    connector_id: str, store: PortableCatalogStore, readiness: TargetReadinessAccess,
) -> PortableConfigurationResponse:
    return _response(await store.read_with_targets(canonical_managed_id(connector_id), readiness))


async def read_updates(request: Request) -> ConfigurationUpdates:
    content_types = request.headers.getlist("content-type")
    if len(content_types) != 1 or content_types[0].partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(422, detail={"code": "invalid_portable_request"})
    try:
        return ConfigurationUpdates.model_validate(await json_object(
            request, MAX_PORTABLE_BYTES + MAX_TARGET_BYTES, too_large_code="invalid_portable_request",
        ))
    except (ValueError, RecursionError, ClientDisconnect):
        raise HTTPException(422, detail={"code": "invalid_portable_request"}) from None


async def save_portable_changes(
    connector_id: str, store: PortableCatalogStore, body: Annotated[ConfigurationUpdates, Depends(read_updates)],
    targets: TargetWriterAccess,
    administration: PortableAdministrationAccess, readiness: TargetReadinessAccess,
) -> PortableConfigurationResponse:
    updated = await save_configuration(
        store, canonical_managed_id(connector_id), body.settings(),
        expected_revision=body.expected_revision, check=administration.check_settings,
        expected_active_revision_id=body.expected_active_revision_id, changes=targets(body), targets=readiness,
    )
    if not isinstance(updated, ConfigurationSnapshot):
        raise rejection(updated)
    return _response(updated)


def rejection(error: ConfigurationRejection) -> HTTPException:
    if isinstance(error, ConfigurationFieldRejection):
        return HTTPException(422, detail={"code": error.code, "field": error.field_name})
    return HTTPException(422, detail={"code": "unknown_field"})
