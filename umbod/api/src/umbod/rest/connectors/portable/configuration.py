from uuid import UUID

from fastapi import HTTPException, Request
from pydantic import ConfigDict, Field
from starlette.requests import ClientDisconnect

from umbod.core.connectors.portable.managed.catalog_store import ConfigurationSnapshot, KeepSettings
from umbod.core.connectors.portable.managed.catalog_models import (
    ConfigurationFieldRejection, ConfigurationRejection, StaleConfiguration,
)
from umbod.core.connectors.portable.managed.configuration_schema import MAX_CONFIGURATION_FIELDS, MAX_CONFIGURATION_VALUE_LENGTH
from umbod.core.connectors.portable.setup.models import ConfigurationInput

from ..configuration_contract import ConfigurationResponse, portable_response
from .dependencies import PortableAdministrationAccess, PortableCatalogStore, canonical_managed_id
from .diagnostics import PortableRecheckDiagnostics
from .request_body import json_object
from .target_interfaces import MAX_TARGET_BYTES, TargetChanges, TargetInspection, TargetReadinessAccess, TargetWriterAccess, inspect_targets


MAX_PORTABLE_BYTES = MAX_CONFIGURATION_FIELDS * (12 * MAX_CONFIGURATION_VALUE_LENGTH + 320) + 1024


class ConfigurationChanges(TargetChanges):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    expected_active_revision_id: UUID = Field(strict=False)
    expected_revision: str = Field(pattern="^[0-9a-f]{64}$")
    configuration: ConfigurationInput = Field(default_factory=dict, repr=False)


CHANGES_BODY = {"requestBody": {"required": True, "content": {
    "application/json": {"schema": ConfigurationChanges.model_json_schema()},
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


async def save_portable_changes(
    connector_id: str, request: Request, store: PortableCatalogStore, targets: TargetWriterAccess,
    administration: PortableAdministrationAccess, diagnostics: PortableRecheckDiagnostics, readiness: TargetReadinessAccess,
) -> PortableConfigurationResponse:
    identifier = canonical_managed_id(connector_id)
    content_types = request.headers.getlist("content-type")
    if len(content_types) != 1 or content_types[0].partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(422, detail={"code": "invalid_portable_request"})
    try:
        body = ConfigurationChanges.model_validate(await json_object(
            request, MAX_PORTABLE_BYTES + MAX_TARGET_BYTES, too_large_code="invalid_portable_request",
        ))
    except (ValueError, RecursionError, ClientDisconnect):
        raise HTTPException(422, detail={"code": "invalid_portable_request"}) from None
    try:
        updated = await store.replace_with_targets(
            identifier, body.configuration if "configuration" in body.model_fields_set else KeepSettings.UNCHANGED,
            expected_revision=body.expected_revision,
            expected_active_revision_id=body.expected_active_revision_id, changes=targets(body), targets=readiness,
        )
    except StaleConfiguration:
        raise HTTPException(409, detail={"code": "configuration_changed"}) from None
    if not isinstance(updated, ConfigurationSnapshot):
        raise rejection(updated)
    if updated.settings.revision != body.expected_revision and await administration.recheck_published_configuration(identifier) == "unavailable":
        diagnostics.report_unavailable()
    return _response(updated)


def rejection(error: ConfigurationRejection) -> HTTPException:
    if isinstance(error, ConfigurationFieldRejection):
        return HTTPException(422, detail={"code": error.code, "field": error.field_name})
    return HTTPException(422, detail={"code": "unknown_field"})
