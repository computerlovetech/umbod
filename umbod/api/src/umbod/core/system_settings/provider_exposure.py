from dataclasses import dataclass

from messaging.models import MessagingEvent
from umbod.core.groups.stores.reads import read_registered_group_ids
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import Database, DatabaseSession, ReadSession, TransactionMode
from umbod.core.tool_exposure import ExposureState, InternalProvider, ProviderExposure, ProviderExposureMap

from .models import SystemSettings
from .ports import ExposureReader
from .store import read_settings_in_session, save_settings_in_session


async def read_provider_exposure(database: Database) -> ProviderExposureMap:
    async with database.read_session() as session:
        settings = await read_settings_in_session(session)
    default = ProviderExposure()
    return {
        key: state.policy
        for key, state in settings.provider_exposure.items()
        if state.policy != default
    }


async def read_exposure_state(session: ReadSession, key: str) -> ExposureState:
    settings = await read_settings_in_session(session)
    return settings.provider_exposure.get(key, ExposureState.direct())


@dataclass(frozen=True)
class ExposureRejection:
    code: str
    message: str


async def prepare_exposure(
    session: DatabaseSession, key: str, expected_revision: int, policy: ProviderExposure,
) -> ExposureState | ExposureRejection | None:
    current = await read_exposure_state(session, key)
    if expected_revision != current.revision:
        return ExposureRejection("tool_exposure_revision_conflict", "Tool exposure changed concurrently")
    if policy.groups and policy.groups.keys() - await read_registered_group_ids(session):
        return ExposureRejection("unknown_group", "Exposure policy refers to an unknown group")
    if policy == current.policy:
        return None
    return ExposureState(revision=current.revision + 1, policy=policy)


async def save_exposure_state(session: DatabaseSession, key: str, state: ExposureState) -> None:
    settings = await read_settings_in_session(session)
    states = {**settings.provider_exposure, key: state}
    updated = SystemSettings.model_validate({**settings.model_dump(exclude_unset=True), "provider_exposure": states})
    await save_settings_in_session(session, updated)
    await append_event_in_session(
        session,
        MessagingEvent(event_type="mcp.provider_exposure.changed", subject="provider-exposure"),
    )


class ExposureStore(ExposureReader):
    def __init__(self, database: Database) -> None:
        self._database = database

    async def get(self, key: str) -> ExposureState:
        async with self._database.read_session() as session:
            return await read_exposure_state(session, key)


class InternalExposureSettings:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def read(self, provider: InternalProvider) -> ExposureState:
        async with self._database.read_session() as session:
            return await read_exposure_state(session, f"internal:{provider}")

    async def update(
        self, provider: InternalProvider, expected_revision: int, policy: ProviderExposure,
    ) -> ExposureState | ExposureRejection:
        key = f"internal:{provider}"
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            change = await prepare_exposure(session, key, expected_revision, policy)
            if isinstance(change, ExposureRejection):
                return change
            if change is None:
                return await read_exposure_state(session, key)
            await save_exposure_state(session, key, change)
            return change
