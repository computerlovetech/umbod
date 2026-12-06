import asyncio
import hashlib
import json
import secrets
from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import uuid4

from pydantic import SecretStr

from umbod.core.connectors.downstream_mcp.models import OAuthConnectorDefinition
from umbod.core.invocation.diagnostics import NoDownstreamResponse
from umbod.core.connectors.downstream_mcp.stores.ports import (
    ConnectorDefinitionFound,
    ConnectorDefinitionStore,
    ConnectorIdQuery,
)

from ..configuration import (
    PersonalOAuthConfigurationStore, PersonalOAuthConfigurationQuery,
    PersonalOAuthConfigurationUnavailable, parse_oauth_scopes,
)

from ...connections import (
    PersonalCaller,
    PersonalConnection,
    PersonalConnectionKey,
    PersonalConnectionStore,
    PersonalConnectorInventory,
    PersonalConnectorQuery,
    PersonalConnectorUnavailable,
    UnavailablePersonalCaller,
    require_personal_caller,
)
from .cleanup import CLEANUP_TIMEOUT_SECONDS, settle_failed_attempt
from .models import (
    ClaimPersonalOAuthAttempt,
    CompletePersonalOAuthAttempt,
    ExchangePersonalOAuth,
    FailPersonalOAuthAttempt,
    FinishCallback,
    PersonalOAuthAttemptQuery,
    PersonalOAuthAttemptView,
    PersonalOAuthConflict,
    PersonalOAuthProviderFailure,
    PersonalOAuthProviderUnsupported,
    PersonalOAuthStartResult,
    PersonalOAuthUnavailable,
    PreparePersonalOAuth,
    PublishPersonalOAuthAttempt,
    ReservePersonalOAuthAttempt,
)
from .ports import PersonalOAuthAttemptStore, PersonalOAuthProvider
from ..diagnostics import OAuthCleanupOperation, PersonalOAuthFailureObserver
from ..failures import OAuthFailureEvidence, oauth_failure_evidence


class PersonalOAuthService:
    def __init__(
        self,
        caller: PersonalCaller | UnavailablePersonalCaller,
        inventory: PersonalConnectorInventory,
        definitions: ConnectorDefinitionStore,
        connections: PersonalConnectionStore,
        attempts: PersonalOAuthAttemptStore,
        provider: PersonalOAuthProvider,
        redirect_uri: str,
        clock: Callable[[], datetime],
        configurations: PersonalOAuthConfigurationStore,
        *, failures: PersonalOAuthFailureObserver, cleanup_timeout_seconds: float,
    ) -> None:
        self._caller = caller
        self._inventory = inventory
        self._definitions = definitions
        self._connections = connections
        self._attempts = attempts
        self._provider = provider
        self._redirect_uri = redirect_uri
        self._clock = clock
        self._configurations = configurations
        self._failures = failures
        self._cleanup_timeout_seconds = cleanup_timeout_seconds

    async def _key(self, connector_id: str) -> PersonalConnectionKey:
        principal = require_personal_caller(self._caller).principal
        return PersonalConnectionKey(principal=principal, connector_id=connector_id)

    async def start(self, connector_id: str) -> PersonalOAuthStartResult:
        key = await self._key(connector_id)
        try:
            selection = await self._inventory.get(PersonalConnectorQuery(connector_id=connector_id))
        except PersonalConnectorUnavailable:
            raise PersonalOAuthUnavailable() from None
        if not selection.enabled:
            raise PersonalOAuthUnavailable()
        result = await self._definitions.get(ConnectorIdQuery(connector_id=connector_id))
        if (
            not isinstance(result, ConnectorDefinitionFound)
            or not isinstance(result.definition, OAuthConnectorDefinition)
            or result.definition.authorization_mode != "personal"
        ):
            raise PersonalOAuthUnavailable()
        connection = await self._connections.get(key)
        if not isinstance(connection, PersonalConnection) or not connection.enabled:
            raise PersonalOAuthUnavailable()
        try:
            configuration = await self._configurations.get(PersonalOAuthConfigurationQuery(connector_id=connector_id))
        except PersonalOAuthConfigurationUnavailable:
            raise PersonalOAuthUnavailable() from None
        attempt_id = uuid4().hex
        now = self._clock()
        preparation = PreparePersonalOAuth(
            connector_id=connector_id,
            endpoint_url=str(result.definition.endpoint_url),
            redirect_uri=self._redirect_uri,
            state=SecretStr(attempt_id + "." + secrets.token_urlsafe(32)),
            code_verifier=SecretStr(secrets.token_urlsafe(64)),
            policy=configuration.policy,
        )
        reservation = ReservePersonalOAuthAttempt(
            key=key,
            attempt_id=attempt_id,
            expected_revision=connection.revision,
            definition_fingerprint=hashlib.sha256(json.dumps(
                result.definition.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
            ).encode()).hexdigest(),
            endpoint_url=preparation.endpoint_url,
            group_ids=require_personal_caller(self._caller).groups.group_ids,
            preparation=preparation,
            created_at=now,
            expires_at=now + timedelta(minutes=10),
        )
        await self._attempts.reserve(reservation)
        try:
            prepared = await self._provider.prepare(reservation.preparation)
            attempt = await self._attempts.publish(PublishPersonalOAuthAttempt(
                query=PersonalOAuthAttemptQuery(key=key, attempt_id=attempt_id, now=self._clock()),
                prepared=prepared,
            ))
        except BaseException as error:
            evidence = oauth_failure_evidence(error, "discovery")
            if isinstance(error, Exception) and not isinstance(error, (PersonalOAuthUnavailable, PersonalOAuthConflict)):
                self._failures.report(connector_id, evidence)
            await settle_failed_attempt(
                lambda: self._attempts.abort_preparation(PersonalOAuthAttemptQuery(
                    key=key, attempt_id=attempt_id, now=self._clock(),
                )),
                error, connector_id, OAuthCleanupOperation.ABORT_PREPARATION, self._failures,
                timeout_seconds=self._cleanup_timeout_seconds,
            )
            if isinstance(error, (PersonalOAuthProviderUnsupported, PersonalOAuthProviderFailure,
                                  PersonalOAuthUnavailable, PersonalOAuthConflict, asyncio.CancelledError)):
                raise
            if not isinstance(error, Exception):
                raise
            raise PersonalOAuthProviderFailure(evidence=evidence) from None
        return PersonalOAuthStartResult(attempt=attempt, authorization_url=prepared.authorization_url)

    async def get(self, connector_id: str, attempt_id: str) -> PersonalOAuthAttemptView:
        return await self._attempts.get(PersonalOAuthAttemptQuery(
            key=await self._key(connector_id), attempt_id=attempt_id, now=self._clock(),
        ))

    async def cancel(self, connector_id: str, attempt_id: str) -> PersonalOAuthAttemptView:
        return await self._attempts.cancel(PersonalOAuthAttemptQuery(
            key=await self._key(connector_id), attempt_id=attempt_id, now=self._clock(),
        ))


class PersonalOAuthCallbackService:
    def __init__(
        self, attempts: PersonalOAuthAttemptStore, provider: PersonalOAuthProvider,
        clock: Callable[[], datetime],
        *, failures: PersonalOAuthFailureObserver,
    ) -> None:
        self._failures = failures
        self._attempts = attempts
        self._provider = provider
        self._clock = clock

    async def finish(self, command: FinishCallback) -> None:
        attempt = await self._attempts.claim(ClaimPersonalOAuthAttempt(
            state=command.state, claim_id=uuid4().hex, now=self._clock(),
            route=command.route, issuer=command.issuer,
        ))
        try:
            if command.error or not set(parse_oauth_scopes(command.scope)).issubset(attempt.preparation.policy.requested_scopes):
                raise PersonalOAuthProviderFailure(evidence=OAuthFailureEvidence(
                    stage="token_exchange", reason="provider_rejected", downstream_response=NoDownstreamResponse(),
                ))
            authorization = await self._provider.exchange(ExchangePersonalOAuth(
                attempt=attempt, code=command.code, issuer=command.issuer, route=command.route,
            ))
            await self._attempts.complete(CompletePersonalOAuthAttempt(
                query=attempt.query.model_copy(update={"now": self._clock()}),
                claim_id=attempt.claim_id, authorization=authorization,
            ))
        except BaseException as failure:
            evidence = oauth_failure_evidence(failure, "token_exchange")
            if isinstance(failure, Exception):
                self._failures.report(attempt.query.key.connector_id, evidence)
            await settle_failed_attempt(
                lambda: self._attempts.fail(FailPersonalOAuthAttempt(
                    query=attempt.query.model_copy(update={"now": self._clock()}),
                    claim_id=attempt.claim_id,
                )),
                failure, attempt.query.key.connector_id, OAuthCleanupOperation.FAIL_ATTEMPT, self._failures,
                timeout_seconds=CLEANUP_TIMEOUT_SECONDS,
            )
            if not isinstance(failure, Exception):
                raise
            raise PersonalOAuthProviderFailure(evidence=evidence) from None
