from dataclasses import dataclass
from typing import Literal

from messaging.models import MessagingEvent
from umbod.core.groups.models import GroupInstanceId
from umbod.core.groups.stores.reads import group_instance_exists, read_registered_group_ids
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import Database, DatabaseSession, ReadSession, TransactionMode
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


async def prepare_exposure(
    session: DatabaseSession, key: str, expected_revision: int, policy: ProviderExposure,
    default_mode: ExposureMode,
) -> ExposureState | ExposureRejection | None:
    current = await read_exposure_state(session, key, default_mode)
    if expected_revision != current.revision:
        return ExposureRejection("tool_exposure_revision_conflict", "Tool exposure changed concurrently")
    if policy.mode != default_mode:
        return ExposureRejection("deployment_default_required", "The default exposure mode is managed by the deployment")
    if policy.groups:
        unknown = policy.groups.keys() - await read_registered_group_ids(session)
        if any(current.policy.groups.get(key) != policy.groups[key] for key in unknown):
            return ExposureRejection("unknown_group", "Exposure policy refers to an unknown group")
        if unknown:
            policy = ProviderExposure(
                mode=policy.mode,
                groups={group: rule for group, rule in policy.groups.items() if group not in unknown},
            )
    if policy == current.policy:
        return None
    return ExposureState(revision=current.revision + 1, policy=policy)


async def save_exposure_state(session: DatabaseSession, key: str, state: ExposureState) -> None:
    settings = await read_settings_in_session(session)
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

    async def update(
        self, provider: InternalProvider, expected_revision: int, policy: ProviderExposure,
        *, group_instance: GroupInstanceId | Literal["all"],
    ) -> ExposureState | ExposureRejection:
        if provider not in CONFIGURABLE_INTERNAL_PROVIDERS:
            return ExposureRejection("unknown_provider", "Unknown internal provider")
        definition = CONFIGURABLE_INTERNAL_PROVIDERS[provider]
        if not definition.supports(policy):
            return ExposureRejection("unsupported_exposure", "Provider does not support this exposure policy")
        key = definition.key
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            if group_instance != "all" and not await group_instance_exists(session, group_instance):
                return ExposureRejection("group_instance_changed", "The selected group has changed")
            change = await prepare_exposure(session, key, expected_revision, policy, self._default_mode)
            if isinstance(change, ExposureRejection):
                return change
            if change is None:
                return await read_exposure_state(session, key, self._default_mode)
            await save_exposure_state(session, key, change)
            return change
