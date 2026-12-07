import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Literal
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
from .models import (
    CompletePersonalRefresh,
    FailPersonalRefresh,
    PersonalRefreshChanged,
    PersonalRefreshCommand,
    PersonalRefreshReconnectRequired,
    PersonalRefreshUnavailable,
    ReservePersonalRefresh,
)
from .ports import PersonalRefreshStore
from .provider_models import PersonalOAuthRefreshDenied, PersonalOAuthRefreshUncertain, RefreshPersonalOAuth
from .provider_ports import PersonalOAuthRefreshProvider
from ..diagnostics import PersonalOAuthFailureObserver
from ..failures import oauth_failure_evidence


class PersonalRefreshService:
    def __init__(self, caller: PersonalCaller | UnavailablePersonalCaller, inventory: PersonalConnectorInventory, store: PersonalRefreshStore, provider: PersonalOAuthRefreshProvider, clock: Callable[[], datetime], *, failures: PersonalOAuthFailureObserver) -> None:
        self._caller = caller
        self._inventory = inventory
        self._store = store
        self._provider = provider
        self._clock = clock
        self._failures = failures

    async def refresh(self, connector_id: str) -> None:
        caller = require_personal_caller(self._caller)
        owner = caller.principal
        await self._inventory.get(PersonalConnectorQuery(connector_id=connector_id))
        key = PersonalConnectionKey(principal=owner, connector_id=connector_id)
        claim_id = uuid4().hex
        claim = await self._store.reserve(ReservePersonalRefresh(key=key, group_ids=caller.groups.group_ids, claim_id=claim_id, now=self._clock()))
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
                raise TimeoutError()
            command = RefreshPersonalOAuth(grant=claim.grant, policy=claim.policy, now=self._clock(), timeout_seconds=remaining)
            authorization = await self._refresh_at_provider(command)
            await self._store.complete(CompletePersonalRefresh(key=key, claim_id=claim_id, now=self._clock(), authorization=authorization))
        except PersonalOAuthRefreshDenied as error:
            self._failures.report(connector_id, oauth_failure_evidence(error, "refresh"))
            await self._fail(key, claim_id, reason="refresh_denied")
            raise PersonalRefreshReconnectRequired() from None
        except (
            PersonalOAuthRefreshUncertain,
            PersonalRefreshChanged,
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

    async def _refresh_at_provider(self, command: RefreshPersonalOAuth) -> Authorized:
        async with asyncio.timeout(command.timeout_seconds):
            try:
                return await self._provider.refresh(command)
            except (PersonalOAuthRefreshDenied, PersonalOAuthRefreshUncertain) as error:
                failure = error
            except Exception as error:
                failure = PersonalOAuthRefreshUncertain(oauth_failure_evidence(error, "refresh"))
        raise failure from None

    async def _fail(self, key: PersonalConnectionKey, claim_id: str, *, reason: Literal["refresh_uncertain", "refresh_denied"]) -> None:
        async def record_failure() -> None:
            try:
                command = FailPersonalRefresh(key=key, claim_id=claim_id, now=self._clock(), reason=reason)
                await asyncio.wait_for(self._store.fail(command), timeout=2)
            except asyncio.CancelledError as error:
                self._failures.report(key.connector_id, oauth_failure_evidence(error, "refresh"))
            except Exception as error:
                self._failures.report(key.connector_id, oauth_failure_evidence(error, "refresh"))

        await complete_cleanup(record_failure())
