import asyncio
from collections.abc import Callable
from datetime import datetime

from umbod.core.connectors.downstream_mcp.personal.oauth.diagnostics import PersonalOAuthFailureObserver
from umbod.core.connectors.downstream_mcp.personal.oauth.callback import issuer_callback_uri
from umbod.core.connectors.downstream_mcp.personal.oauth.failures import OAuthFailureEvidence, oauth_failure_evidence
from umbod.core.connectors.downstream_mcp.personal.oauth.authorization import PersonalOAuthProviderUnsupported
from umbod.core.invocation.diagnostics import NoDownstreamResponse
from .models import DiscoverPersonalOAuthSetup, PersonalOAuthSetupDiscovery, PersonalOAuthSetupValidation, PersonalOAuthSetupScopeMismatch, ValidatePersonalOAuthSetup
from .ports import PersonalOAuthSetupProvider, PersonalOAuthSetupStore
from .state import CompletePersonalOAuthSetup, PersonalOAuthSetupStatus, SetupCompletion, SetupDiscovered, SetupFailed, SetupScopeMismatch, SetupValidated, StartPersonalOAuthSetup


class PersonalOAuthSetupService:
    def __init__(self, store: PersonalOAuthSetupStore, provider: PersonalOAuthSetupProvider, failures: PersonalOAuthFailureObserver, clock: Callable[[], datetime]) -> None:
        self._store = store
        self._provider = provider
        self._failures = failures
        self._clock = clock

    async def check(
        self, status: PersonalOAuthSetupStatus, *, preconfigured: bool,
    ) -> PersonalOAuthSetupStatus:
        validation = StartPersonalOAuthSetup(
            connector_id=status.connector_id, redirect_uri=status.redirect_uri,
            expected_revision=status.revision, operation="validation",
        )
        result = await self.run(validation)
        failure = result.state
        if (
            preconfigured and isinstance(failure, SetupFailed)
            and failure.stage == "discovery" and failure.reason == "issuer_mismatch"
        ):
            return await self.run(StartPersonalOAuthSetup(
                connector_id=status.connector_id, redirect_uri=status.redirect_uri,
                expected_revision=result.revision, operation="discovery",
            ))
        return result

    async def run(self, command: StartPersonalOAuthSetup) -> PersonalOAuthSetupStatus:
        started = await self._store.start(command)
        request_type = DiscoverPersonalOAuthSetup if command.operation == "discovery" else ValidatePersonalOAuthSetup
        request = request_type(endpoint_url=started.endpoint_url, redirect_uri=command.redirect_uri, policy=started.policy)
        result = await self._run_provider(command.connector_id, request)
        state = self._check_result(command, result)
        return await self._store.complete(CompletePersonalOAuthSetup(started=started, state=state))

    async def _run_provider(
        self, connector_id: str, request: DiscoverPersonalOAuthSetup,
    ) -> PersonalOAuthSetupDiscovery | PersonalOAuthSetupValidation | SetupFailed:
        try:
            async with asyncio.timeout(65):
                if isinstance(request, ValidatePersonalOAuthSetup):
                    return await self._provider.validate(request)
                return await self._provider.discover(request)
        except PersonalOAuthProviderUnsupported as error:
            self._failures.report(connector_id, error.evidence)
            return SetupFailed(
                stage=error.evidence.stage,
                reason="unsupported" if error.evidence.reason == "invalid_response" else error.evidence.reason,
                checked_at=self._clock(),
            )
        except Exception as error:
            return self._record_failure(connector_id, oauth_failure_evidence(error, "discovery"))

    def _record_failure(self, connector_id: str, evidence: OAuthFailureEvidence) -> SetupFailed:
        self._failures.report(connector_id, evidence)
        return SetupFailed(stage=evidence.stage, reason=evidence.reason, checked_at=self._clock())

    def _check_result(
        self, command: StartPersonalOAuthSetup, result: PersonalOAuthSetupDiscovery | PersonalOAuthSetupValidation | SetupFailed,
    ) -> SetupCompletion:
        if isinstance(result, SetupFailed):
            return result
        expected_type = PersonalOAuthSetupDiscovery if command.operation == "discovery" else PersonalOAuthSetupValidation
        if not isinstance(result, expected_type):
            return self._record_failure(command.connector_id, OAuthFailureEvidence(
                stage="discovery", reason="unexpected_failure", downstream_response=NoDownstreamResponse(),
            ))
        if isinstance(result, PersonalOAuthSetupScopeMismatch):
            self._failures.report(command.connector_id, OAuthFailureEvidence(
                stage="registration", reason="scope_mismatch", downstream_response=result.downstream_response,
            ))
        discovery = result if isinstance(result, PersonalOAuthSetupDiscovery) else result.discovery
        if not _has_expected_callback(discovery, command.redirect_uri):
            return self._record_failure(command.connector_id, OAuthFailureEvidence(
                stage="discovery", reason="unexpected_failure", downstream_response=NoDownstreamResponse(),
            ))
        checked_at = self._clock()
        if isinstance(result, PersonalOAuthSetupDiscovery):
            return SetupDiscovered(discovery=result, checked_at=checked_at)
        if isinstance(result, PersonalOAuthSetupScopeMismatch):
            return SetupScopeMismatch(result=result, checked_at=checked_at)
        return SetupValidated(result=result, checked_at=checked_at)


def _has_expected_callback(discovery: PersonalOAuthSetupDiscovery, redirect_uri: str) -> bool:
    try:
        issuer_redirect_uri = issuer_callback_uri(redirect_uri, discovery.issuer_url)
    except ValueError:
        return False
    return discovery.redirect_uri in {redirect_uri, issuer_redirect_uri}
