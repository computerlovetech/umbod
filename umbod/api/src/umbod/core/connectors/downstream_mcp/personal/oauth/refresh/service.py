import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Literal, TypedDict, Unpack
from uuid import uuid4

from pydantic import ValidationError

from umbod.async_lifecycle import complete_cleanup
from umbod.core.configuration.exceptions import ConnectorConfigurationDecryptionError
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError

from ...connections import (
    Authorized,
    PersonalCaller,
    PersonalConnectionKey,
    PersonalConnectorInventory,
    PersonalConnectorQuery,
    UnavailablePersonalCaller,
    require_personal_caller,
)
from .metrics import RefreshMetrics, refresh_metrics
from .models import (
    CompletePersonalRefresh,
    FailPersonalRefresh,
    PersonalRefreshChanged,
    PersonalRefreshClaim,
    PersonalRefreshClientUnsupported,
    PersonalRefreshCommand,
    PersonalRefreshConflict,
    PersonalRefreshSuccessor,
    PersonalRefreshTemporary,
    PersonalRefreshUnsupported,
    ReservePersonalRenewal,
    PersonalRefreshReconnectRequired,
    PersonalRefreshUnavailable,
    ReservePersonalRefresh,
)
from .ports import PersonalRefreshStore
from .provider_models import PersonalOAuthRefreshDenied, PersonalOAuthRefreshTemporary, PersonalOAuthRefreshUncertain, PersonalOAuthRefreshUnsupported, RefreshPersonalOAuth
from .provider_ports import PersonalOAuthRefreshProvider
from ..diagnostics import PersonalOAuthFailureObserver
from ..failures import oauth_failure_evidence


class RefreshOptions(TypedDict, total=False):
    wait_seconds: float
    metrics: RefreshMetrics


class PersonalRefreshService:
    def __init__(self, caller: PersonalCaller | UnavailablePersonalCaller, inventory: PersonalConnectorInventory, store: PersonalRefreshStore, provider: PersonalOAuthRefreshProvider, clock: Callable[[], datetime], *, failures: PersonalOAuthFailureObserver, **options: Unpack[RefreshOptions]) -> None:
        self._caller = caller
        self._inventory = inventory
        self._store = store
        self._provider = provider
        self._clock = clock
        self._failures = failures
        self._wait_seconds = min(22.0, options.get("wait_seconds", 22.0))
        self._metrics = options.get("metrics", refresh_metrics)

    async def refresh(self, connector_id: str) -> None:
        await self._run(await self._reservation(connector_id))

    async def renew(self, connector_id: str, expected_revision: str) -> str:
        reservation = await self._reservation(connector_id)
        return await self._run(ReservePersonalRenewal(**reservation.model_dump(), expected_revision=expected_revision))

    async def _reservation(self, connector_id: str) -> ReservePersonalRefresh:
        caller = require_personal_caller(self._caller)
        await self._inventory.get(PersonalConnectorQuery(connector_id=connector_id))
        key = PersonalConnectionKey(principal=caller.principal, connector_id=connector_id)
        return ReservePersonalRefresh(key=key, group_ids=caller.groups.group_ids, claim_id=uuid4().hex, now=self._clock())

    async def _run(self, command: ReservePersonalRefresh) -> str:
        try:
            if isinstance(command, ReservePersonalRenewal):
                result = await self._reserve_or_wait(command)
                if isinstance(result, PersonalRefreshSuccessor):
                    self._metrics.record("joined")
                    return result.revision
                claim = result
            else:
                claim = await self._store.reserve(command)
            return await self._exchange(claim, automatic=isinstance(command, ReservePersonalRenewal))
        except PersonalRefreshUnsupported:
            self._metrics.record("unsupported")
            raise
        except PersonalRefreshConflict:
            self._metrics.record("conflict")
            raise
        except PersonalRefreshChanged:
            self._metrics.record("changed")
            raise
        except PersonalRefreshReconnectRequired:
            self._metrics.record("reconnect_required")
            raise
        except PersonalRefreshTemporary:
            self._metrics.record("temporary")
            raise

    async def _reserve_or_wait(self, command: ReservePersonalRenewal) -> PersonalRefreshClaim | PersonalRefreshSuccessor:
        try:
            return await self._store.reserve_renewal(command)
        except PersonalRefreshConflict:
            pass
        try:
            async with asyncio.timeout(self._wait_seconds):
                delay = 0.025
                while True:
                    await asyncio.sleep(delay)
                    try:
                        return await self._store.successor(command)
                    except PersonalRefreshConflict:
                        delay = min(delay * 2, 0.25)
        except TimeoutError:
            raise PersonalRefreshConflict() from None

    async def _exchange(self, claim: PersonalRefreshClaim, *, automatic: bool) -> str:
        key, claim_id = claim.key, claim.claim_id
        connector_id = key.connector_id
        try:
            now = self._clock()
            preparation = RefreshPersonalOAuth(grant=claim.grant, policy=claim.policy, now=now, timeout_seconds=min(20, (claim.deadline - now).total_seconds()))
            claim = await self._store.exchange(PersonalRefreshCommand(key=key, claim_id=claim_id, now=self._clock()))
        except BaseException:
            await asyncio.shield(asyncio.wait_for(self._store.release(PersonalRefreshCommand(key=key, claim_id=claim_id, now=self._clock())), timeout=2))
            raise
        try:
            remaining = min(preparation.timeout_seconds, (claim.deadline - self._clock()).total_seconds())
            if remaining <= 0:
                raise PersonalOAuthRefreshTemporary()
            command = RefreshPersonalOAuth(grant=claim.grant, policy=claim.policy, now=self._clock(), timeout_seconds=remaining)
            self._metrics.record("attempt")
            authorization = await self._refresh_at_provider(command)
            revision = await self._store.complete(CompletePersonalRefresh(key=key, claim_id=claim_id, now=self._clock(), authorization=authorization))
        except PersonalOAuthRefreshTemporary as error:
            self._failures.report(connector_id, oauth_failure_evidence(error, "refresh"))
            await self._fail(key, claim_id, reason="not_sent")
            raise PersonalRefreshTemporary() from None
        except PersonalOAuthRefreshUnsupported as error:
            self._failures.report(connector_id, oauth_failure_evidence(error, "refresh"))
            await self._fail(key, claim_id, reason="client_unsupported")
            raise PersonalRefreshClientUnsupported() from None
        except PersonalOAuthRefreshDenied as error:
            self._metrics.record("denied")
            self._failures.report(connector_id, oauth_failure_evidence(error, "refresh"))
            await self._fail(key, claim_id, reason="refresh_denied")
            raise PersonalRefreshReconnectRequired() from None
        except PersonalRefreshChanged as error:
            self._failures.report(connector_id, oauth_failure_evidence(error, "refresh"))
            await self._fail(key, claim_id, reason="refresh_uncertain")
            if automatic:
                raise
            raise PersonalRefreshUnavailable() from None
        except (
            PersonalOAuthRefreshUncertain,
            PersistenceBusyError,
            PersistenceDecodingError,
            PersistenceOperationError,
            ConnectorConfigurationDecryptionError,
            ValidationError,
            TimeoutError,
        ) as error:
            self._failures.report(connector_id, oauth_failure_evidence(error, "refresh"))
            await self._fail(key, claim_id, reason="refresh_uncertain")
            raise PersonalRefreshUnavailable() from None
        except BaseException:
            await self._fail(key, claim_id, reason="refresh_uncertain")
            raise

        self._metrics.record("success")
        return revision

    async def _refresh_at_provider(self, command: RefreshPersonalOAuth) -> Authorized:
        async with asyncio.timeout(command.timeout_seconds):
            try:
                return await self._provider.refresh(command)
            except (PersonalOAuthRefreshDenied, PersonalOAuthRefreshTemporary, PersonalOAuthRefreshUncertain) as error:
                failure = error
            except Exception as error:
                failure = PersonalOAuthRefreshUncertain(oauth_failure_evidence(error, "refresh"))
        raise failure from None

    async def _fail(self, key: PersonalConnectionKey, claim_id: str, *, reason: Literal["refresh_uncertain", "refresh_denied", "not_sent", "client_unsupported"]) -> None:
        if reason == "refresh_uncertain":
            self._metrics.record("uncertain")

        async def record_failure() -> None:
            try:
                command = FailPersonalRefresh(key=key, claim_id=claim_id, now=self._clock(), reason=reason)
                await asyncio.wait_for(self._store.fail(command), timeout=2)
            except asyncio.CancelledError as error:
                self._failures.report(key.connector_id, oauth_failure_evidence(error, "refresh"))
            except Exception as error:
                self._failures.report(key.connector_id, oauth_failure_evidence(error, "refresh"))

        await complete_cleanup(record_failure())
