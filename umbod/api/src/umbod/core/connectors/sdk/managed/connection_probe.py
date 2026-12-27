from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from typing import Protocol
from uuid import UUID

from umbod_sdk.connectors.api.http import HttpPolicyDenied

from umbod.core.persistence import Database, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, ReadSession

from ..connection_test import ConnectionTestAuthorization, ConnectionTestResult
from ..contracts import PreparedSdkConnector
from ..ports import SdkExecutionError
from ..targets import HttpBinding
from .configuration_evidence import read_configuration_evidence
from .http_authentication import SdkHttpAuthenticationSnapshot
from .http_authentication_store import DatabaseSdkHttpAuthenticationStore
from .pinned_source import EffectiveSdkPin, PinnedSdkBundleReader, PinnedSdkSourceUnavailable, PinnedTargets
from .ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from .readiness import prepare_sdk_bundle
from .readiness_ports import ManagedSdkPreparationRuntime


class ConnectionProbeRuntime(ManagedSdkPreparationRuntime, Protocol):
    async def test_connection(
        self, connector: PreparedSdkConnector, authorization: ConnectionTestAuthorization,
    ) -> ConnectionTestResult: ...


type BindProbe = Callable[[UUID, SdkHttpAuthenticationSnapshot, Callable[[], Awaitable[None]]], HttpBinding]


@dataclass(frozen=True, slots=True)
class ManagedConnectionProbe:
    database: Database
    source: PinnedSdkBundleReader
    authentication: DatabaseSdkHttpAuthenticationStore
    runtime: ConnectionProbeRuntime
    bind: BindProbe
    authorized: Callable[[], bool]

    async def run(self, connector_id: UUID, expected_revision: str) -> ConnectionTestResult:
        if not self.authorized():
            return ConnectionTestResult.FAILED
        try:
            bundle = await self.source.read_pinned_bundle(connector_id)
            operation = bundle.inventory.capabilities.connection_test
            if not operation:
                return ConnectionTestResult.FAILED
            revalidate = partial(self._revalidate, connector_id, expected_revision, bundle.pin)
            await revalidate()
            prepared = await prepare_sdk_bundle(self.runtime, bundle)
            target = bundle.inventory.capabilities.connection_test_target
            snapshot = await self._approved_snapshot(connector_id, expected_revision, bundle.pin)

            authorization = ConnectionTestAuthorization(
                prepared.source_sha256, prepared.manifest_sha256, operation, target,
                self.bind(connector_id, snapshot, revalidate),
            )
            return await self.runtime.test_connection(prepared, authorization)
        except (
            HttpPolicyDenied, ManagedCatalogUnavailable, ManagedConnectorNotFound, PinnedSdkSourceUnavailable,
            SdkExecutionError, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
        ):
            return ConnectionTestResult.FAILED

    async def _revalidate(self, connector_id: UUID, expected_revision: str, pin: EffectiveSdkPin) -> None:
        async with self.database.read_session() as session:
            await self._approved_scope(session, connector_id, expected_revision, pin)
        if not self.authorized():
            raise HttpPolicyDenied("Connection test no longer authorized")

    async def _approved_snapshot(
        self, connector_id: UUID, expected_revision: str, pin: EffectiveSdkPin,
    ) -> SdkHttpAuthenticationSnapshot:
        async with self.database.read_session() as session:
            scope = await self._approved_scope(session, connector_id, expected_revision, pin)
            snapshot = await self.authentication.read_for_scope(session, connector_id, scope)
        if not snapshot.ready or not self.authorized():
            raise HttpPolicyDenied("Connection test unavailable")
        return snapshot

    async def _approved_scope(
        self, session: ReadSession, connector_id: UUID, expected_revision: str, pin: EffectiveSdkPin,
    ) -> PinnedTargets:
        evidence = await read_configuration_evidence(session, connector_id)
        if (
            evidence.current.revision != expected_revision or evidence.scope.pin != pin
            or not evidence.connection_test or not self.authorized()
        ):
            raise HttpPolicyDenied("Connection test no longer authorized")
        return evidence.scope
