from fastapi import HTTPException
from pydantic import ConfigDict, Field

from umbod.core.connectors.sdk.managed.catalog_store import ConfigurationSnapshot, KeepSettings
from umbod.core.connectors.sdk.managed.catalog_models import (
    ConfigurationFieldRejection, ConfigurationRejection,
)
from umbod_sdk.connectors.api.settings import MAX_CONFIGURATION_FIELDS, MAX_CONFIGURATION_VALUE_LENGTH
from umbod.core.connectors.sdk.settings import ConfigurationInput, SettingValue

from ..configuration_contract import ConfigurationResponse, sdk_response
from .dependencies import SdkCatalogStore, canonical_managed_id
from .request_body import CanonicalId
from .target_interfaces import TargetChanges, TargetInspection, TargetReadinessAccess, inspect_targets


MAX_SDK_BYTES = MAX_CONFIGURATION_FIELDS * (12 * MAX_CONFIGURATION_VALUE_LENGTH + 320) + 1024


class ConfigurationChanges(TargetChanges):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    expected_active_revision_id: CanonicalId
    expected_revision: str = Field(pattern="^[0-9a-f]{64}$")
    configuration: ConfigurationInput = Field(default_factory=dict, repr=False)

    def settings(self) -> dict[str, SettingValue] | KeepSettings:
        return self.configuration if "configuration" in self.model_fields_set else KeepSettings.UNCHANGED


class SdkConfigurationResponse(ConfigurationResponse, TargetInspection):
    published: bool
    connection_test: bool


def _response(snapshot: ConfigurationSnapshot) -> SdkConfigurationResponse:
    form = sdk_response(snapshot.settings)
    return SdkConfigurationResponse.model_validate({
        **form.model_dump(by_alias=True), "published": snapshot.published, "connection_test": snapshot.connection_test,
        **dict(inspect_targets(snapshot.targets)),
    })


async def read_sdk_configuration(
    connector_id: str, store: SdkCatalogStore, readiness: TargetReadinessAccess,
) -> SdkConfigurationResponse:
    return _response(await store.read_with_targets(canonical_managed_id(connector_id), readiness))


def rejection(error: ConfigurationRejection) -> HTTPException:
    if isinstance(error, ConfigurationFieldRejection):
        return HTTPException(422, detail={"code": error.code, "field": error.field_name})
    return HTTPException(422, detail={"code": "unknown_field"})
