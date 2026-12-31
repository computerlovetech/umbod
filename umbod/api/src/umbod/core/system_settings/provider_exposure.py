from dataclasses import dataclass

from messaging.models import MessagingEvent
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import Database, DatabaseSession, ReadSession
from umbod.core.tool_exposure import (
    CONFIGURABLE_INTERNAL_PROVIDERS,
    ExposureDefaults,
    ExposureMode,
    ExposureState,
    InternalProvider,
    ProviderExposure,
    ProviderExposureMap,
)

from .models import SystemSettings
from .ports import ExposureReader
from .store import read_settings_in_session, save_settings_in_session


async def read_provider_exposure(database: Database) -> ProviderExposureMap:
    async with database.read_session() as session:
        settings = await read_settings_in_session(session)
    return {
        key: ProviderExposure(groups=state.policy.groups)
        for key, state in settings.provider_exposure.items()
        if state.policy.groups
    }


async def read_exposure_state(
    session: ReadSession, key: str, default_mode: ExposureMode,
) -> ExposureState:
    settings = await read_settings_in_session(session)
    return settings.provider_exposure.get(key, ExposureState.direct()).for_deployment(default_mode, direct_only=False)


@dataclass(frozen=True)
class ExposureRejection:
    code: str
    message: str


def revise_exposure(
    current: ExposureState, expected_revision: int, policy: ProviderExposure,
) -> ExposureState | ExposureRejection:
    if expected_revision != current.revision:
        return ExposureRejection("tool_exposure_revision_conflict", "Tool exposure changed concurrently")
    if policy.mode != current.policy.mode:
        return ExposureRejection("deployment_default_required", "The default exposure mode is managed by the deployment")
    if policy == current.policy:
        return current
    return ExposureState(revision=current.revision + 1, policy=policy)


async def save_exposure_state(session: DatabaseSession, key: str, state: ExposureState) -> None:
    settings = await read_settings_in_session(session)
    await save_provider_state(session, settings, key, state)


async def save_provider_state(
    session: DatabaseSession, settings: SystemSettings, key: str, state: ExposureState,
) -> None:
    stored = ExposureState(revision=state.revision, policy=ProviderExposure(groups=state.policy.groups))
    await _save_exposures(session, settings, {**settings.provider_exposure, key: stored})


async def remove_group_exposures(session: DatabaseSession, group_id: str) -> None:
    settings = await read_settings_in_session(session)
    states = settings.provider_exposure.copy()
    for key, state in settings.provider_exposure.items():
        if group_id not in state.policy.groups:
            continue
        groups = state.policy.groups.copy()
        del groups[group_id]
        states[key] = ExposureState(
            revision=state.revision + 1,
            policy=ProviderExposure(groups=groups),
        )
    if states != settings.provider_exposure:
        await _save_exposures(session, settings, states)


async def _save_exposures(
    session: DatabaseSession, settings: SystemSettings, states: dict[str, ExposureState],
) -> None:
    updated = SystemSettings.model_validate({**settings.model_dump(exclude_unset=True), "provider_exposure": states})
    await save_settings_in_session(session, updated)
    await emit_exposure_change(session)


async def emit_exposure_change(session: DatabaseSession) -> None:
    await append_event_in_session(
        session,
        MessagingEvent(event_type="mcp.provider_exposure.changed", subject="provider-exposure"),
    )


class ExposureStore(ExposureReader):
    def __init__(self, database: Database, defaults: ExposureDefaults) -> None:
        self._database = database
        self._defaults = defaults

    async def get(self, key: str) -> ExposureState:
        async with self._database.read_session() as session:
            return await read_exposure_state(session, key, self._defaults.for_key(key))


class InternalExposureSettings:
    def __init__(self, database: Database, default_mode: ExposureMode) -> None:
        self._database = database
        self._default_mode = default_mode

    async def read(self, provider: InternalProvider) -> ExposureState:
        definition = CONFIGURABLE_INTERNAL_PROVIDERS[provider]
        async with self._database.read_session() as session:
            return await read_exposure_state(session, definition.key, self._default_mode)
