from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from uuid import UUID

from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.connectors.configuration_submission import ConfigurationInvalid, submit_configuration

from .administration import PortableRuntimeUnavailable
from .catalog import check_configuration
from .catalog_models import CheckedSettings, ConfigurationRejection, ManagedConfigurationField, SavedConfiguration
from .catalog_store import ConfigurationSnapshot, DatabaseManagedConnectorCatalogStore, KeepSettings
from .target_binding_store import BindingChange, PreparedBindingChange
from .target_readiness import TargetReadiness


type SettingsCheck = Callable[[UUID, UUID, SavedConfiguration], Awaitable[ConnectorConfigurationCheckResult]]


class RejectedSettings(Exception):
    def __init__(self, rejection: ConfigurationRejection) -> None:
        self.rejection = rejection


def prepare_settings(
    fields: tuple[ManagedConfigurationField, ...], values: Mapping[str, object],
) -> SavedConfiguration:
    candidate = check_configuration(fields, values)
    if not isinstance(candidate, SavedConfiguration):
        raise RejectedSettings(candidate)
    return candidate


async def validate_settings(
    connector_id: UUID, revision_id: UUID, candidate: SavedConfiguration | KeepSettings, check: SettingsCheck,
) -> CheckedSettings | KeepSettings:
    if candidate is KeepSettings.UNCHANGED:
        return candidate
    values = tuple(candidate.values.items())
    result = await check(connector_id, revision_id, SavedConfiguration(dict(values)))
    if not isinstance(result, ConnectorConfigurationCheckResult):
        raise PortableRuntimeUnavailable()
    if not result.valid:
        raise ConfigurationInvalid()
    return CheckedSettings(connector_id, revision_id, values)


@dataclass(frozen=True, slots=True)
class _Changes[S]:
    settings: S
    bindings: tuple[PreparedBindingChange, ...]


async def save_configuration(
    store: DatabaseManagedConnectorCatalogStore, connector_id: UUID, values: Mapping[str, object] | KeepSettings,
    *, expected_revision: str, expected_active_revision_id: UUID, changes: tuple[BindingChange, ...],
    targets: TargetReadiness, check: SettingsCheck,
) -> ConfigurationSnapshot | ConfigurationRejection:
    async def prepare() -> _Changes[SavedConfiguration | KeepSettings]:
        current, bindings = await store.prepare_changes(connector_id, expected_revision, expected_active_revision_id, changes)
        settings = values if values is KeepSettings.UNCHANGED else prepare_settings(current.fields, values)
        return _Changes(settings, bindings)

    async def validate(candidate: _Changes[SavedConfiguration | KeepSettings]) -> _Changes[CheckedSettings | KeepSettings]:
        checked = await validate_settings(connector_id, expected_active_revision_id, candidate.settings, check)
        return _Changes(checked, candidate.bindings)

    async def commit(checked: _Changes[CheckedSettings | KeepSettings]) -> ConfigurationSnapshot:
        return await store.replace_with_targets(
            connector_id, checked.settings, expected_revision=expected_revision,
            expected_active_revision_id=expected_active_revision_id, changes=checked.bindings, targets=targets,
        )

    try:
        return await submit_configuration(prepare=prepare, validate=validate, commit=commit)
    except RejectedSettings as error:
        return error.rejection
