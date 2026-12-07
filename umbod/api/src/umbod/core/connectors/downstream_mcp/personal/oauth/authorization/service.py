import hashlib
import json
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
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


def _report_provider_failure(
    failures: PersonalOAuthFailureObserver, connector_id: str,
    failure: PersonalOAuthProviderFailure | PersonalOAuthProviderUnsupported,
) -> None:
    try:
        failures.report(connector_id, failure.evidence)
    except Exception:  # nosemgrep: python.no-catch-all
        BaseException.add_note(failure, "Personal OAuth failure diagnostic could not be published")


@asynccontextmanager
async def _settle_attempt_on_failure(
    cleanup: Callable[[], Awaitable[None]], connector_id: str,
    operation: OAuthCleanupOperation, failures: PersonalOAuthFailureObserver,
    *, timeout_seconds: float,
) -> AsyncIterator[None]:
    try:
        yield
    except BaseException as failure:
        await settle_failed_attempt(cleanup, failure, connector_id, operation, failures, timeout_seconds=timeout_seconds)
        raise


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
        async with _settle_attempt_on_failure(
            lambda: self._attempts.abort_preparation(PersonalOAuthAttemptQuery(
                key=key, attempt_id=attempt_id, now=self._clock(),
            )),
            connector_id, OAuthCleanupOperation.ABORT_PREPARATION, self._failures,
            timeout_seconds=self._cleanup_timeout_seconds,
        ):
            try:
                prepared = await self._provider.prepare(reservation.preparation)
                attempt = await self._attempts.publish(PublishPersonalOAuthAttempt(
                    query=PersonalOAuthAttemptQuery(key=key, attempt_id=attempt_id, now=self._clock()),
                    prepared=prepared,
                ))
            except (PersonalOAuthUnavailable, PersonalOAuthConflict):
                raise
            except (PersonalOAuthProviderUnsupported, PersonalOAuthProviderFailure) as failure:
                _report_provider_failure(self._failures, connector_id, failure)
                raise
            except Exception as failure:  # nosemgrep: python.no-catch-all
                provider_failure = PersonalOAuthProviderFailure(evidence=oauth_failure_evidence(failure, "discovery"))
                _report_provider_failure(self._failures, connector_id, provider_failure)
                raise provider_failure from None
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
        connector_id = attempt.query.key.connector_id
        async with _settle_attempt_on_failure(
            lambda: self._attempts.fail(FailPersonalOAuthAttempt(
                query=attempt.query.model_copy(update={"now": self._clock()}),
                claim_id=attempt.claim_id,
            )),
            connector_id, OAuthCleanupOperation.FAIL_ATTEMPT, self._failures,
            timeout_seconds=CLEANUP_TIMEOUT_SECONDS,
        ):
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
            except Exception as failure:  # nosemgrep: python.no-catch-all
                provider_failure = PersonalOAuthProviderFailure(evidence=oauth_failure_evidence(failure, "token_exchange"))
                _report_provider_failure(self._failures, connector_id, provider_failure)
                raise provider_failure from None
