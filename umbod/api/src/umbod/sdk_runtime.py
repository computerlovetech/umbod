from asyncio import Lock, Semaphore
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from enum import Enum, auto

from pydantic import JsonValue
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.connectors.sdk import ConnectionTestAuthorization, ConnectionTestResult, SdkConnectorRuntime
from umbod.core.connectors.sdk.contracts import PreparedSdkConnector
from umbod.core.connectors.sdk.draft_validation import DraftValidationUnavailable, ValidationOutcome
from umbod.core.connectors.sdk.draft_validation.ports import DraftSourceValidator
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.persistence import Database
from umbod.infrastructure import open_sdk_draft_validator, open_sdk_tool_runtime


def create_sdk_http_store(database: Database, ciphers: ConnectorCiphers) -> DatabaseSdkHttpAuthenticationStore:
    return DatabaseSdkHttpAuthenticationStore(
        database, ciphers.sdk_http, bearer_encryption_available=ciphers.bearer_encryption_available,
    )


class BoundedDraftValidator:
    def __init__(self, validator: DraftSourceValidator) -> None:
        self._validator = validator
        self._slots = Semaphore(1)

    @property
    def profile_id(self) -> str:
        return self._validator.profile_id

    async def validate(self, source: str) -> ValidationOutcome:
        if self._slots.locked():
            raise DraftValidationUnavailable()
        async with self._slots:
            return await self._validator.validate(source)


class _RuntimeStartup(Enum):
    NOT_STARTED = auto()


class AdminSdkRuntime:
    def __init__(self, resources: AsyncExitStack) -> None:
        self._resources = resources
        self._startup = Lock()
        self._runtime_instance: SdkConnectorRuntime | _RuntimeStartup = _RuntimeStartup.NOT_STARTED
        self._draft_validator: BoundedDraftValidator | _RuntimeStartup = _RuntimeStartup.NOT_STARTED

    async def draft_validator(self) -> BoundedDraftValidator:
        async with self._startup:
            if isinstance(self._draft_validator, _RuntimeStartup):
                validator = await self._resources.enter_async_context(open_sdk_draft_validator(
                    max_processes=1, deadline_seconds=8.0,
                ))
                self._draft_validator = BoundedDraftValidator(validator)
            return self._draft_validator

    async def prepare(self, source: str) -> PreparedSdkConnector:
        runtime = await self._runtime()
        return await runtime.prepare(source)

    async def check_configuration(
        self, connector: PreparedSdkConnector, configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult:
        runtime = await self._runtime()
        return await runtime.check_configuration(connector, configuration)

    async def test_connection(
        self, connector: PreparedSdkConnector, authorization: ConnectionTestAuthorization,
    ) -> ConnectionTestResult:
        runtime = await self._runtime()
        return await runtime.test_connection(connector, authorization)

    async def _runtime(self) -> SdkConnectorRuntime:
        async with self._startup:
            if isinstance(self._runtime_instance, _RuntimeStartup):
                self._runtime_instance = await self._resources.enter_async_context(open_sdk_tool_runtime())
            return self._runtime_instance


@asynccontextmanager
async def open_admin_sdk_runtime() -> AsyncIterator[AdminSdkRuntime]:
    async with AsyncExitStack() as resources:
        yield AdminSdkRuntime(resources)
