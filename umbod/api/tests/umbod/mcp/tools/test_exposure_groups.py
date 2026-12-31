from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken

from umbod.core.group_grants.models import AgentGrantTarget
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.core.permissions.authority import ConnectorGrantEvidence, ConnectorGrantSnapshot
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.system_settings.target_exposure import TargetExposure
from umbod.mcp.tools import exposure_groups
from umbod.mcp.tools.exposure import ProviderRouting


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> FastMCP:
    server = FastMCP()
    server.group_connector_tool_permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=("teams",))
    token = AccessToken(
        token="test", client_id="client", scopes=[],
        claims={"teams": ["readers", "owners", "writers", "viewers"], "groups": ["outsiders"]},
    )
    monkeypatch.setattr(exposure_groups, "get_access_token", Mock(return_value=token))
    return server


def test_connector_attributes_only_exact_tool_grants_among_caller_groups(server: FastMCP) -> None:
    permissions = server.group_connector_tool_permissions
    permissions.grant_tool("readers", "mail", "read")
    permissions.grant_connector("owners", "mail")
    permissions.grant_tool("writers", "mail", "write")
    permissions.grant_tool("viewers", "other", "read")
    permissions.grant_capability("viewers", "mail", "prompt", "read")
    permissions.grant_tool("outsiders", "mail", "read")

    assert exposure_groups.granting_groups(server, "connector:mail", "read") == frozenset({"readers"})


def test_only_bound_target_can_make_direct_provider_searchable_and_never_when_enforced(
    server: FastMCP, monkeypatch: pytest.MonkeyPatch,
) -> None:
    connector = sdk_permission_id(uuid4())
    key = f"connector:{connector}"
    target = AgentGrantTarget(kind="agent", agent_id=uuid4().hex)
    ref = ConnectorCapabilityRef(connector, "tool", "read")
    grants = ConnectorGrantSnapshot(
        target=target, revision=1, direct=(ref,), inherited=(), memberships=(),
        evidence=(ConnectorGrantEvidence(ref, target, uuid4().hex),),
        target_exposure=TargetExposure(True, {key: "code_mode"}),
    )
    routing = ProviderRouting(server, {}, connector_mode="direct")
    with monkeypatch.context() as request:
        request.setattr("umbod.mcp.tools.exposure.current_restricted_grants", Mock(return_value=grants))
        assert routing.searchable(key)
        assert not routing.searchable("connector:mail")
        routing.replace_managed_direct(frozenset({connector}))
        assert not routing.searchable(key)
        routing.replace_managed_direct(frozenset())
        assert routing.searchable(key)
    assert not routing.searchable(key)
    assert routing.resolve(connector, "read").mode == "direct"


def test_sdk_attributes_only_exact_tool_grants(server: FastMCP) -> None:
    permissions = server.group_connector_tool_permissions
    raw_id = uuid4()
    key = sdk_permission_id(raw_id)
    permissions.grant_connector("owners", key)
    permissions.grant_tool("readers", key, "read")
    permissions.grant_tool("writers", key, "write")
    permissions.grant_tool("viewers", str(raw_id), "read")

    assert exposure_groups.granting_groups(server, f"sdk:{raw_id}", "read") == frozenset({"readers"})


@pytest.mark.parametrize("key", ["internal:filesystem", "internal:agent-behaviour"])
def test_internal_tools_use_membership_without_connector_grants(server: FastMCP, key: str) -> None:
    assert exposure_groups.granting_groups(server, key, "read") == frozenset({"readers", "owners", "writers", "viewers"})


@pytest.mark.parametrize("key", ["internal:unknown", "unknown:mail", "sdk:mail", "connector:"])
def test_invalid_provider_has_no_granting_groups(server: FastMCP, key: str) -> None:
    server.group_connector_tool_permissions.grant_tool("readers", "mail", "read")
    assert exposure_groups.granting_groups(server, key, "read") == frozenset()


def test_agent_credentials_cannot_attribute_token_claims_to_groups(server: FastMCP, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("umbod.mcp.auth.caller.is_managed_access_token", Mock(return_value=True))
    assert exposure_groups.granting_groups(server, "internal:filesystem", "read") == frozenset()


def test_missing_token_has_no_granting_groups(server: FastMCP, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exposure_groups, "get_access_token", Mock(return_value=None))
    assert exposure_groups.granting_groups(server, "internal:filesystem", "read") == frozenset()
