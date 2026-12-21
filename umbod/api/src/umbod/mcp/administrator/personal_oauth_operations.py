from collections.abc import Callable
from dataclasses import dataclass

from umbod.core.connectors.downstream_mcp.models import ConnectorDefinition
from umbod.core.connectors.downstream_mcp.personal.config import PersonalConnectionsConfig
from umbod.core.connectors.downstream_mcp.personal.oauth.administration import (
    PersonalOAuthAdministration, PersonalOAuthSetupInitializationFailed,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthConfigurationUnavailable
from umbod.core.connectors.downstream_mcp.personal.oauth.setup import PersonalOAuthSetupConflict
from umbod.core.connectors.downstream_mcp.setup import RegisteredDownstreamSetup
from umbod.core.responses import RetryAdvice
from umbod.mcp.responses.progress import operation_rejected_before_work, operation_started
from umbod.mcp.tools.errors import operation_rejected

from .personal_oauth import (
    AvailableOAuth, CurrentOAuth, CurrentWithoutCallback, OAuthObservation, OAuthOverview,
    PresentedOAuth, UnavailableOAuthRead, UnconfirmedOAuth,
)


CHECK_RECOVERY = "Inspect read_connector_configuration for the same connector before another check. Never retry automatically."


@dataclass(frozen=True, slots=True)
class PersonalOAuthOperations:
    settings: PersonalConnectionsConfig
    workflow: Callable[[], PersonalOAuthAdministration[PresentedOAuth]]

    async def _local(self, connector_id: str) -> PresentedOAuth | UnavailableOAuthRead:
        if not self.settings.enabled:
            return UnavailableOAuthRead()
        try:
            return await self.workflow().get(connector_id)
        except Exception:
            return UnavailableOAuthRead()

    async def read(self, definition: ConnectorDefinition) -> OAuthOverview | UnavailableOAuthRead:
        result = await self._local(definition.connector_id)
        if isinstance(result, UnavailableOAuthRead) or result.definition != definition:
            return UnavailableOAuthRead()
        return result.overview

    async def observe(self, receipt: RegisteredDownstreamSetup) -> tuple[OAuthObservation, str]:
        inspect = "Inspect the current connector before relying on OAuth readiness."
        if not receipt.installation_id or not receipt.saved_policy_revision:
            return UnconfirmedOAuth(observation="unknown", next_action="inspect_again"), inspect
        result = await self._local(receipt.connector_id)
        if isinstance(result, UnavailableOAuthRead) or not result.installation_id or result.definition.connector_id != receipt.connector_id:
            return UnconfirmedOAuth(observation="unavailable", next_action="inspect_again"), inspect
        overview = result.overview
        if result.installation_id != receipt.installation_id or overview.policy.revision != receipt.saved_policy_revision:
            return UnconfirmedOAuth(observation="superseded", next_action="inspect_again"), inspect
        if isinstance(overview, AvailableOAuth):
            return CurrentOAuth(
                observation="current", outcome=overview.outcome, next_action=overview.next_action, setup=overview.setup,
            ), overview.guidance
        return CurrentWithoutCallback(observation="current", outcome=overview.outcome, next_action=overview.next_action), overview.guidance

    async def check(self, connector_id: str, expected_revision: str) -> OAuthOverview:
        if not self.settings.enabled or not self.settings.oauth_enabled:
            raise operation_rejected(
                "personal_oauth_unavailable", "Enable personal connections and OAuth before checking setup.",
                RetryAdvice.AFTER_CORRECTION,
            )
        administration = self.workflow()
        operation_started()
        try:
            return (await administration.check(connector_id, expected_revision)).overview
        except PersonalOAuthConfigurationUnavailable:
            operation_rejected_before_work()
            raise operation_rejected(
                "personal_oauth_setup_unavailable", "Select an existing personal OAuth connector with list_connectors.",
                RetryAdvice.AFTER_CORRECTION,
            ) from None
        except PersonalOAuthSetupInitializationFailed:
            operation_rejected_before_work()
            raise operation_rejected(
                "personal_oauth_setup_failed", "The setup provider could not start. Review deployment settings. " + CHECK_RECOVERY,
                RetryAdvice.INSPECT_BEFORE_RETRY,
            ) from None
        except PersonalOAuthSetupConflict:
            raise operation_rejected(
                "personal_oauth_setup_conflict", "Setup changed or a check is active. " + CHECK_RECOVERY,
                RetryAdvice.INSPECT_BEFORE_RETRY,
            ) from None
        except Exception:
            raise operation_rejected(
                "personal_oauth_setup_unconfirmed", "The setup check could not be confirmed. " + CHECK_RECOVERY,
                RetryAdvice.INSPECT_BEFORE_RETRY,
            ) from None
