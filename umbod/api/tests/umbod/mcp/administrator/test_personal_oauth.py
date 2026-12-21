from datetime import UTC, datetime

import pytest

from umbod.core.connectors.downstream_mcp.models import OAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.personal.oauth.administration import setup_outcome
from umbod.core.connectors.downstream_mcp.personal.oauth.setup.models import (
    PersonalOAuthSetupDiscovery, PersonalOAuthSetupScopeMismatch,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.setup.state import (
    ConfidentialClientSummary, PersonalOAuthConfigurationResponse, PersonalOAuthSetupConflict, PersonalOAuthSetupStatus,
    PersonalOAuthSnapshot, SetupInProgress, SetupScopeMismatch, SetupState,
)
from umbod.core.invocation.diagnostics import DownstreamHttpResponse
from umbod.mcp.administrator.personal_oauth import present_oauth


_NOW = datetime(2026, 1, 1, tzinfo=UTC)
_POLICY = PersonalOAuthConfigurationResponse(
    connector_id="reports", revision="policy", requested_scopes=("write",),
    client=ConfidentialClientSummary(
        kind="preconfigured_confidential", issuer_url="https://issuer.test", client_id="private-id",
        token_endpoint_auth_method="client_secret_post", client_secret_configured=True,
    ),
)


def _snapshot(state: SetupState, revision: str = "policy") -> PersonalOAuthSnapshot:
    return PersonalOAuthSnapshot(
        definition=OAuthConnectorDefinition(
            connector_id="reports", display_name="Reports", authorization_mode="personal",
            endpoint_url="https://reports.test/mcp",
        ),
        policy=_POLICY,
        setup=PersonalOAuthSetupStatus(
            connector_id="reports", revision="check", policy_revision=revision,
            redirect_uri="https://workspace.test/callback", state=state,
        ),
    )


@pytest.mark.asyncio
async def test_scope_mismatch_exposes_only_safe_client_and_registration_evidence() -> None:
    snapshot = _snapshot(SetupScopeMismatch(
        checked_at=_NOW, result=PersonalOAuthSetupScopeMismatch(
            discovery=PersonalOAuthSetupDiscovery(
                issuer_url="https://issuer.test", available_scopes=("read", "write"),
                registration_mode="preconfigured_confidential", redirect_uri="https://private.test/callback",
            ),
            returned_scopes=("read",), downstream_response=DownstreamHttpResponse(status_code=200),
        ),
    ))

    result = (await present_oauth(snapshot, setup_outcome(snapshot))).overview.model_dump(mode="json")

    assert result["policy"]["client"] == {
        "kind": "preconfigured_confidential", "issuer_url": "https://issuer.test",
        "token_endpoint_auth_method": "client_secret_post", "client_secret_configured": True,
    }
    assert result["setup"]["state"] == {
        "status": "scope_mismatch", "checked_at": "2026-01-01T00:00:00Z", "returned_scopes": ["read"],
        "discovery": {
            "issuer_url": "https://issuer.test", "available_scopes": ["read", "write"],
            "registration_mode": "preconfigured_confidential",
        },
    }
    assert result["next_action"] == "review_configuration"


@pytest.mark.asyncio
async def test_active_check_exposes_lease_but_not_attempt_identity() -> None:
    snapshot = _snapshot(SetupInProgress(operation="validation", attempt_id="private", lease_expires_at=_NOW))
    result = (await present_oauth(snapshot, setup_outcome(snapshot))).overview.model_dump()
    assert result["setup"]["state"] == {
        "status": "in_progress", "operation": "validation", "lease_expires_at": _NOW,
    }
    assert result["next_action"] == "inspect_later"


@pytest.mark.asyncio
async def test_evidence_from_another_policy_is_rejected() -> None:
    snapshot = _snapshot(SetupInProgress(operation="validation", attempt_id="private", lease_expires_at=_NOW), "old")
    with pytest.raises(PersonalOAuthSetupConflict):
        await present_oauth(snapshot, setup_outcome(snapshot))
