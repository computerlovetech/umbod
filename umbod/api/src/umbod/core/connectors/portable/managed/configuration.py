from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from uuid import UUID

from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.connectors.configuration_submission import ConfigurationInvalid, submit_configuration
from umbod.core.persistence import DatabaseSession, PersistenceOperationError, ReadSession

from .administration import PortableRuntimeUnavailable
from .catalog import check_configuration
from .catalog_models import (
    CheckedSettings, ConfigurationRejection, ManagedConfigurationField, ManagedConnectorConfiguration,
    SavedConfiguration, StaleConfiguration,
)
from .catalog_store import (
    ConfigurationSnapshot, DatabaseManagedConnectorCatalogStore, KeepSettings,
    configuration_scope, require_binding_changes, require_ordinary_changes, write_configuration,
)
from .pinned_source import PinnedTargets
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
class PreparedConfiguration:
    connector_id: UUID
    active_revision_id: UUID
    _revision: str = field(repr=False)
    _scope: PinnedTargets = field(repr=False)
    _values: tuple[tuple[str, str], ...] | KeepSettings = field(repr=False)
    _bindings: tuple[PreparedBindingChange, ...] = field(repr=False)

    @property
    def settings(self) -> SavedConfiguration | KeepSettings:
        return self._values if self._values is KeepSettings.UNCHANGED else SavedConfiguration(dict(self._values))

    @property
    def generations(self) -> dict[str, str]:
        return {name: marker for binding in self._bindings for name, marker in binding.generations.items()}


async def prepare_configuration_in_session(
    session: ReadSession, connector_id: UUID, values: Mapping[str, object] | KeepSettings,
    *, expected_revision: str, expected_active_revision_id: UUID, changes: tuple[BindingChange, ...],
) -> PreparedConfiguration:
    current, scope = await configuration_scope(session, connector_id, expected_revision, expected_active_revision_id)
    bindings = tuple([await change(session, connector_id, scope) for change in changes])
    settings = values if values is KeepSettings.UNCHANGED else tuple(prepare_settings(current.fields, values).values.items())
    return PreparedConfiguration(connector_id, expected_active_revision_id, expected_revision, scope, settings, bindings)


async def require_configuration_in_session(
    session: ReadSession, prepared: PreparedConfiguration,
) -> ManagedConnectorConfiguration:
    current, scope = await configuration_scope(
        session, prepared.connector_id, prepared._revision, prepared.active_revision_id,
    )
    if scope != prepared._scope:
        raise StaleConfiguration()
    await require_binding_changes(session, prepared.connector_id, scope, prepared._bindings)
    return current


async def apply_reviewed_configuration_in_session(
    session: DatabaseSession, prepared: PreparedConfiguration, checked: CheckedSettings | KeepSettings,
) -> None:
    current = await require_configuration_in_session(session, prepared)
    expected = prepared._values
    if expected is not KeepSettings.UNCHANGED:
        expected = CheckedSettings(prepared.connector_id, prepared.active_revision_id, expected)
    if checked != expected:
        raise StaleConfiguration()
    try:
        await write_configuration(session, current, checked, prepared._bindings)
    except Exception:
        raise PersistenceOperationError("Reviewed configuration write failed") from None


async def save_configuration(
    store: DatabaseManagedConnectorCatalogStore, connector_id: UUID, values: Mapping[str, object] | KeepSettings,
    *, expected_revision: str, expected_active_revision_id: UUID, changes: tuple[BindingChange, ...],
    targets: TargetReadiness, check: SettingsCheck,
) -> ConfigurationSnapshot | ConfigurationRejection:
    async def prepare() -> PreparedConfiguration:
        async with store.configuration_read() as session:
            candidate = await prepare_configuration_in_session(
                session, connector_id, values, expected_revision=expected_revision,
                expected_active_revision_id=expected_active_revision_id, changes=changes,
            )
            require_ordinary_changes(candidate._bindings)
            return candidate

    async def validate(candidate: PreparedConfiguration) -> tuple[CheckedSettings | KeepSettings, tuple[PreparedBindingChange, ...]]:
        checked = await validate_settings(connector_id, expected_active_revision_id, candidate.settings, check)
        return checked, candidate._bindings

    async def commit(checked: tuple[CheckedSettings | KeepSettings, tuple[PreparedBindingChange, ...]]) -> ConfigurationSnapshot:
        settings, bindings = checked
        return await store.replace_with_targets(
            connector_id, settings, expected_revision=expected_revision,
            expected_active_revision_id=expected_active_revision_id, changes=bindings, targets=targets,
        )

    try:
        return await submit_configuration(prepare=prepare, validate=validate, commit=commit)
    except RejectedSettings as error:
        return error.rejection
