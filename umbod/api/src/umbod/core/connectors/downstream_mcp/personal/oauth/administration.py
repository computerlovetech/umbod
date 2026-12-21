from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from typing import Literal

from umbod.core.connectors.downstream_mcp.management.create import DownstreamConnectorCreator
from umbod.core.connectors.downstream_mcp.models import CreatePersonalOAuthConnectorDefinition
from umbod.proxies import Model

from .configuration import (
    PersonalOAuthConfigurationQuery,
    PersonalOAuthConfigurationStore,
    PersonalOAuthConfigurationUnavailable,
    ReplacePersonalOAuthConfiguration,
)
from .diagnostics import PersonalOAuthFailureObserver
from .failures import oauth_failure_evidence
from .setup import PersonalOAuthSetupConflict, PersonalOAuthSetupQuery, PersonalOAuthSetupService, PersonalOAuthSetupStore
from .setup.state import PersonalOAuthSnapshot, SetupFailed, SetupInProgress, SetupRequired, SetupUnavailable, SetupValidated


AvailableOutcome = Literal["required", "in_progress", "ready", "changes_required", "failed"]
SetupOutcome = AvailableOutcome | Literal["unavailable"]
SetupServiceFactory = Callable[[], AbstractAsyncContextManager[PersonalOAuthSetupService]]


class PersonalOAuthSetupInitializationFailed(Exception):
    pass


class RefreshRequired(Model):
    connector_id: str
    saved_revision: str
    outcome: Literal["refresh_required"] = "refresh_required"


def setup_outcome(snapshot: PersonalOAuthSnapshot) -> SetupOutcome:
    if isinstance(snapshot.setup, SetupUnavailable):
        return "unavailable"
    state = snapshot.setup.state
    if isinstance(state, (SetupRequired, SetupInProgress)):
        return state.status
    if isinstance(state, SetupValidated):
        return "ready"
    if isinstance(state, SetupFailed) and state.reason in {"timeout", "network_failure", "unexpected_failure"}:
        return "failed"
    return "changes_required"


class PersonalOAuthAdministration[Overview]:
    def __init__(
        self,
        store: PersonalOAuthSetupStore,
        service: SetupServiceFactory,
        failures: PersonalOAuthFailureObserver,
        query: Callable[[str], PersonalOAuthSetupQuery | PersonalOAuthConfigurationQuery],
        present: Callable[[PersonalOAuthSnapshot, SetupOutcome], Awaitable[Overview]],
    ) -> None:
        self._store = store
        self._service = service
        self._failures = failures
        self._query = query
        self._present = present

    async def get(self, connector_id: str) -> Overview:
        return await self._overview(await self._store.snapshot(self._query(connector_id)))

    async def create(
        self, creator: DownstreamConnectorCreator, command: CreatePersonalOAuthConnectorDefinition,
    ) -> Overview | RefreshRequired:
        definition, revision = await creator.create_personal_oauth(command)
        return await self._after_commit(definition.connector_id, revision, installation_id="")

    async def replace(
        self, configurations: PersonalOAuthConfigurationStore, command: ReplacePersonalOAuthConfiguration,
    ) -> Overview | RefreshRequired:
        saved = await configurations.replace(command)
        return await self._after_commit(command.connector_id, saved.policy.revision, saved.installation_id)

    async def _after_commit(self, connector_id: str, revision: str, installation_id: str) -> Overview | RefreshRequired:
        try:
            snapshot = await self._store.snapshot(self._query(connector_id))
            if snapshot.policy.revision != revision or (installation_id and snapshot.installation_id != installation_id):
                return RefreshRequired(connector_id=connector_id, saved_revision=revision)
            if isinstance(snapshot.setup, SetupUnavailable):
                return await self._overview(snapshot)
            return await self._check(snapshot, snapshot.setup.revision)
        except (PersonalOAuthSetupConflict, PersonalOAuthConfigurationUnavailable, PersonalOAuthSetupInitializationFailed):
            return RefreshRequired(connector_id=connector_id, saved_revision=revision)
        except Exception as error:
            self._failures.report(connector_id, oauth_failure_evidence(error, "discovery"))
            return RefreshRequired(connector_id=connector_id, saved_revision=revision)

    async def check(self, connector_id: str, expected_revision: str) -> Overview:
        snapshot = await self._store.snapshot(self._query(connector_id))
        return await self._check(snapshot, expected_revision)

    async def _check(self, snapshot: PersonalOAuthSnapshot, expected_revision: str) -> Overview:
        status = snapshot.setup
        if isinstance(status, SetupUnavailable) or status.revision != expected_revision or isinstance(status.state, SetupInProgress):
            raise PersonalOAuthSetupConflict("Personal OAuth setup revision conflict")
        try:
            async with AsyncExitStack() as stack:
                service = await self._open_service(stack, status.connector_id)
                result = await service.check(
                    status, expected_installation_id=snapshot.installation_id,
                    preconfigured=snapshot.policy.client.kind in {"preconfigured_public", "preconfigured_confidential"},
                )
            return await self._overview(snapshot.model_copy(update={"setup": result}))
        except PersonalOAuthConfigurationUnavailable:
            raise PersonalOAuthSetupConflict("Personal OAuth setup changed") from None

    async def _open_service(self, stack: AsyncExitStack, connector_id: str) -> PersonalOAuthSetupService:
        try:
            return await stack.enter_async_context(self._service())
        except (PersonalOAuthSetupConflict, PersonalOAuthConfigurationUnavailable):
            raise
        except Exception as error:
            self._failures.report(connector_id, oauth_failure_evidence(error, "discovery"))
        raise PersonalOAuthSetupInitializationFailed

    async def _overview(self, snapshot: PersonalOAuthSnapshot) -> Overview:
        overview = await self._present(snapshot, setup_outcome(snapshot))
        if await self._store.snapshot(self._query(snapshot.definition.connector_id)) != snapshot:
            raise PersonalOAuthSetupConflict("Personal OAuth setup changed")
        return overview
