from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from uuid import UUID

from umbod_sdk.connectors.api.targets import TargetRef
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.connectors.configuration_submission import ConfigurationInvalid
from umbod.core.persistence import DatabaseSession, PersistenceOperationError, ReadSession

from ..settings import SettingValue, same_settings
from .administration import SdkRuntimeUnavailable
from .catalog import check_configuration
from .catalog_models import (
    ConfigurationRejection, ManagedConfigurationField, SavedConfiguration, StaleConfiguration, UnsavedConfiguration,
)
from .catalog_store import KeepSettings
from .configuration_evidence import ConfigurationEvidence, read_configuration_evidence
from .ports import ManagedCatalogUnavailable
from .readiness_store import finalize_configuration_generation
from .target_binding_store import BindingChange, PreparedBindingChange
from .target_readiness import TargetReadiness


type SettingsCheck = Callable[[UUID, UUID, SavedConfiguration], Awaitable[ConnectorConfigurationCheckResult]]
type CommitGuard = Callable[[ReadSession], Awaitable[bool]]
type Settings = tuple[tuple[str, SettingValue], ...] | UnsavedConfiguration


class ConfigurationAccessDenied(Exception):
    pass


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


@dataclass(frozen=True, slots=True)
class _Coverage:
    entries: frozenset[tuple[TargetRef, UUID, bool]]
    supported: bool

    @property
    def versions(self) -> dict[TargetRef, UUID]:
        return {ref: version for ref, version, _ in self.entries}

    @property
    def available(self) -> set[TargetRef]:
        return {ref for ref, _, available in self.entries if available}


@dataclass(frozen=True, slots=True)
class PreparedConfiguration:
    connector_id: UUID
    active_revision_id: UUID
    _revision: str = field(repr=False)
    _values: Settings = field(repr=False)
    _supplied: bool
    _published: bool
    _bindings: tuple[PreparedBindingChange, ...] = field(repr=False)
    _targets: TargetReadiness = field(repr=False)
    _coverage: _Coverage = field(repr=False)

    @property
    def generations(self) -> dict[str, str]:
        return {name: marker for binding in self._bindings for name, marker in binding.generations.items()}

    @property
    def edited(self) -> frozenset[TargetRef]:
        return frozenset(TargetRef(edit.kind, name) for edit in self._bindings for name in edit.generations)

    @property
    def removed(self) -> frozenset[TargetRef]:
        return frozenset(TargetRef(edit.kind, name) for edit in self._bindings for name in edit.removed)

    @property
    def requires_complete(self) -> bool:
        return self._published and not self.removed

    @property
    def validation_input(self) -> Settings | KeepSettings:
        return self._values if self._supplied or self.requires_complete else KeepSettings.UNCHANGED


@dataclass(frozen=True, slots=True)
class CheckedCandidate:
    _prepared: PreparedConfiguration = field(repr=False)
    _validated: Settings | KeepSettings = field(repr=False)


@dataclass(frozen=True, slots=True)
class CommittedConfiguration:
    generation: str
    versions: dict[TargetRef, UUID]


async def _coverage(session: ReadSession, evidence: ConfigurationEvidence, targets: TargetReadiness) -> _Coverage:
    report = await targets.assess(session, evidence.current.connector.connector_id)
    if report.snapshots.keys() != {group.key.kind for group in evidence.scope.targets.groups}:
        raise ManagedCatalogUnavailable()
    entries: set[tuple[TargetRef, UUID, bool]] = set()
    for kind, snapshot in report.snapshots.items():
        if snapshot.active_revision_id != evidence.scope.pin.revision.revision_id:
            raise StaleConfiguration()
        entries.update((TargetRef(kind, name), status.version, status.available) for name, status in snapshot.configured.items())
    coverage = _Coverage(frozenset(entries), report.support == "supported")
    if coverage.versions.keys() - evidence.scope.targets.references:
        raise ConfigurationInvalid()
    return coverage


async def _require_evidence(
    session: ReadSession, connector_id: UUID, revision: str, active_revision_id: UUID,
) -> ConfigurationEvidence:
    evidence = await read_configuration_evidence(session, connector_id)
    if evidence.current.revision != revision or evidence.scope.pin.revision.revision_id != active_revision_id:
        raise StaleConfiguration()
    return evidence


def _require_candidate(prepared: PreparedConfiguration, evidence: ConfigurationEvidence) -> None:
    edited = prepared.edited
    if len(edited) != sum(len(edit.generations) for edit in prepared._bindings):
        raise ConfigurationInvalid()
    if not prepared._supplied and not edited:
        raise ConfigurationInvalid()
    if evidence.published and prepared.removed and (prepared._supplied or edited != prepared.removed):
        raise ConfigurationInvalid()
    if prepared.requires_complete:
        if prepared._values is UnsavedConfiguration.NOT_SAVED:
            raise ConfigurationInvalid()
        if prepared._coverage.available | edited != set(evidence.scope.targets.references):
            raise ConfigurationInvalid()


async def prepare_configuration_in_session(
    session: ReadSession, connector_id: UUID, values: Mapping[str, object] | KeepSettings,
    *, expected_revision: str, expected_active_revision_id: UUID, changes: tuple[BindingChange, ...],
    targets: TargetReadiness,
) -> PreparedConfiguration:
    evidence = await _require_evidence(session, connector_id, expected_revision, expected_active_revision_id)
    bindings = tuple([await change(session, connector_id, evidence.scope) for change in changes])
    supplied = values is not KeepSettings.UNCHANGED
    effective = evidence.current.configuration
    if values is not KeepSettings.UNCHANGED:
        effective = prepare_settings(evidence.current.fields, values)
    prepared = PreparedConfiguration(
        connector_id, expected_active_revision_id, expected_revision,
        tuple(effective.values.items()) if isinstance(effective, SavedConfiguration) else effective,
        supplied, evidence.published, bindings, targets, await _coverage(session, evidence, targets),
    )
    _require_candidate(prepared, evidence)
    return prepared


async def validate_candidate(prepared: PreparedConfiguration, check: SettingsCheck) -> CheckedCandidate:
    values = prepared.validation_input
    if values is UnsavedConfiguration.NOT_SAVED:
        raise ConfigurationInvalid()
    if values is not KeepSettings.UNCHANGED:
        settings = SavedConfiguration(dict(values))
        result = await check(prepared.connector_id, prepared.active_revision_id, settings)
        if not isinstance(result, ConnectorConfigurationCheckResult):
            raise SdkRuntimeUnavailable()
        if not result.valid or not same_settings(settings.values, dict(values)):
            raise ConfigurationInvalid()
    return CheckedCandidate(prepared, values)


async def _require_current(session: ReadSession, prepared: PreparedConfiguration) -> ConfigurationEvidence:
    evidence = await _require_evidence(session, prepared.connector_id, prepared._revision, prepared.active_revision_id)
    if evidence.published != prepared._published or await _coverage(session, evidence, prepared._targets) != prepared._coverage:
        raise StaleConfiguration()
    _require_candidate(prepared, evidence)
    for edit in prepared._bindings:
        await edit.require(session, prepared.connector_id, evidence.scope)
    return evidence


def _require_installed(prepared: PreparedConfiguration, installed: _Coverage) -> None:
    previous = prepared._coverage.versions
    versions = installed.versions
    replacements = prepared.edited - prepared.removed
    retained = previous.keys() - prepared.edited
    if (
        versions.keys() != retained | replacements or replacements - installed.available
        or any(versions[key] != previous[key] for key in retained)
        or any(versions[key] == previous.get(key) for key in replacements)
        or (prepared.requires_complete and not installed.supported)
    ):
        raise PersistenceOperationError("Reviewed binding installation failed")


async def _install(
    session: DatabaseSession, prepared: PreparedConfiguration, evidence: ConfigurationEvidence,
) -> CommittedConfiguration:
    for edit in prepared._bindings:
        await edit.write(session)
    installed = await _coverage(session, evidence, prepared._targets)
    _require_installed(prepared, installed)
    values = prepared.validation_input
    generation = await finalize_configuration_generation(
        session, prepared.connector_id, checked=SavedConfiguration(dict(values)) if isinstance(values, tuple) else "retain",
        bindings_changed=bool(prepared.edited),
    )
    return CommittedConfiguration(generation, installed.versions)


async def apply_reviewed_configuration_in_session(
    session: DatabaseSession, prepared: PreparedConfiguration, checked: CheckedCandidate, *, guard: CommitGuard,
) -> CommittedConfiguration:
    if (
        not isinstance(checked, CheckedCandidate) or checked._prepared is not prepared
        or checked._validated is not prepared.validation_input
    ):
        raise StaleConfiguration()
    evidence = await _require_current(session, prepared)
    if not await guard(session):
        raise ConfigurationAccessDenied()
    try:
        return await _install(session, prepared, evidence)
    except Exception:
        failure = PersistenceOperationError("Reviewed configuration write failed")
    raise failure from None


async def finalize_binding_removal(session: DatabaseSession, connector_id: UUID) -> None:
    await finalize_configuration_generation(session, connector_id, checked="retain", bindings_changed=True)
