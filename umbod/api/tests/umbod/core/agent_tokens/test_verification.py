from base64 import urlsafe_b64decode
from datetime import datetime, timedelta

import pytest
from pydantic import SecretStr

from tests.support.groups import delete_group
from umbod.core.persistence import Database
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import (
    AgentCredentialService,
    CreateAgent,
    InvalidAgentCredential,
    IssuedAgentCredential,
    PublicMcpAgentIdentity,
)
from umbod.core.groups import (
    GroupInstance,
    GroupManagementService,
    RegisterGroupMetadata,
    UpdateGroupMetadata,
)
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.personal_access_tokens.factory import SecurePersonalAccessTokenGenerator
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError

from .conftest import MutableClock, MutableGroups

pytestmark = pytest.mark.asyncio


async def test_current_bearer_verifies_as_only_the_assigned_public_mcp_agent(
    service: AgentCredentialService,
    issued: IssuedAgentCredential,
) -> None:
    prefix = f"umbod_agent_v1_{issued.metadata.agent_id}_"
    bearer = issued.token.get_secret_value()
    assert bearer.startswith(prefix)
    assert len(urlsafe_b64decode(bearer.removeprefix(prefix) + "=")) >= 32
    assert await service.verify_for_public_mcp(issued.token) == PublicMcpAgentIdentity(
        agent_id=issued.metadata.agent_id,
        credential_id=issued.metadata.credential_id,
        audience="umbod:mcp",
    )


async def test_wrong_secret_with_the_same_public_agent_locator_is_denied(
    service: AgentCredentialService, issued: IssuedAgentCredential
) -> None:
    bearer = issued.token.get_secret_value()
    wrong = bearer[:-1] + ("A" if not bearer.endswith("A") else "B")
    with pytest.raises(
        InvalidAgentCredential, match=r"^Invalid agent credential$"
    ) as failure:
        await service.verify_for_public_mcp(SecretStr(wrong))
    assert wrong not in repr(failure.value)


@pytest.mark.parametrize(
    "bearer",
    [
        "",
        "x" * 100_000,
        "umbod_agent_v1_" + "f" * 32 + "_" + "A" * 43,
        "umbod_agent_v1_" + "0" * 32 + "_" + "é" * 43,
    ],
    ids=["empty", "oversized", "unknown", "non_ascii"],
)
async def test_malformed_and_unknown_bearers_are_denied_uniformly(
    service: AgentCredentialService, bearer: str
) -> None:
    with pytest.raises(InvalidAgentCredential, match=r"^Invalid agent credential$"):
        await service.verify_for_public_mcp(SecretStr(bearer))


async def test_personal_access_token_cannot_verify_as_an_agent(
    service: AgentCredentialService,
) -> None:
    generated = SecurePersonalAccessTokenGenerator().generate()
    with pytest.raises(InvalidAgentCredential, match=r"^Invalid agent credential$"):
        await service.verify_for_public_mcp(generated.token)


@pytest.mark.parametrize("offset", [timedelta(0), timedelta(seconds=1)])
async def test_verification_denies_at_and_after_expiry(
    service: AgentCredentialService,
    clock: MutableClock,
    issued: IssuedAgentCredential,
    offset: timedelta,
) -> None:
    expiry = issued.metadata.expires_at
    assert isinstance(expiry, datetime)
    clock.instant = expiry + offset
    with pytest.raises(InvalidAgentCredential, match=r"^Invalid agent credential$"):
        await service.verify_for_public_mcp(issued.token)


async def test_non_expiring_credentials_still_verify_after_the_clock_advances(
    service: AgentCredentialService,
    clock: MutableClock,
    non_expiring: IssuedAgentCredential,
) -> None:
    clock.instant += timedelta(days=36500)

    verified = await service.verify_for_public_mcp(non_expiring.token)
    assert verified.agent_id == non_expiring.metadata.agent_id


async def test_verification_denies_a_revoked_non_expiring_credential(
    service: AgentCredentialService,
    administrator: AdministratorPrincipal,
    non_expiring: IssuedAgentCredential,
) -> None:
    assert await service.revoke(administrator, non_expiring.metadata.agent_id)

    with pytest.raises(InvalidAgentCredential):
        await service.verify_for_public_mcp(non_expiring.token)


async def test_verification_denies_when_group_id_is_deleted_even_with_same_label_present(
    service: AgentCredentialService,
    database: Database,
    group_management: GroupManagementService,
    issued: IssuedAgentCredential,
) -> None:
    await delete_group(database, issued.metadata.memberships[0].group_id)
    await group_management.register_group_metadata(
        RegisterGroupMetadata(group_id="unrelated", label="Agent group", description="")
    )
    with pytest.raises(InvalidAgentCredential, match=r"^Invalid agent credential$"):
        await service.verify_for_public_mcp(issued.token)


async def test_recreating_the_group_does_not_reactivate_an_old_token(
    service: AgentCredentialService,
    administrator: AdministratorPrincipal,
    database: Database,
    group_management: GroupManagementService,
    create_request: CreateAgent,
    issued: IssuedAgentCredential,
) -> None:
    original = issued.metadata.memberships[0]
    await delete_group(database, original.group_id)
    await group_management.register_group_metadata(
        RegisterGroupMetadata(
            group_id=original.group_id, label="Agent group", description=""
        )
    )
    with pytest.raises(InvalidAgentCredential):
        await service.verify_for_public_mcp(issued.token)

    current = await DatabaseGroupInstanceLookup(database).find_group_instance(original.group_id)
    assert current is not None
    assert current.group_id == original.group_id
    assert current.instance_id != original.instance_id
    replacement = await service.create(
        administrator, create_request.model_copy(update={"memberships": (current,)})
    )
    verified = await service.verify_for_public_mcp(replacement.token)
    assert verified.agent_id == replacement.metadata.agent_id


async def test_editing_group_metadata_preserves_token_verification(
    service: AgentCredentialService,
    group_management: GroupManagementService,
    issued: IssuedAgentCredential,
) -> None:
    original = await service.verify_for_public_mcp(issued.token)
    await group_management.update_group_metadata(
        issued.metadata.memberships[0].group_id,
        UpdateGroupMetadata(
            label="Renamed", description="Updated", expected_revision=1
        ),
    )

    assert await service.verify_for_public_mcp(issued.token) == original


class FailingGroupLookup:
    def __init__(self, failure: Exception) -> None:
        self._failure = failure

    async def find_group_instance(self, group_id: str) -> GroupInstance:
        raise self._failure


@pytest.mark.parametrize(
    "failure",
    [
        PersistenceBusyError("Internal lookup diagnostic"),
        PersistenceDecodingError(
            "groups", "instance_id", ValueError("Internal decoding diagnostic")
        ),
    ],
    ids=["busy", "invalid_group_record"],
)
async def test_verification_denies_when_group_lookup_reports_a_persistence_failure(
    service: AgentCredentialService,
    groups: MutableGroups,
    issued: IssuedAgentCredential,
    failure: PersistenceBusyError | PersistenceDecodingError,
) -> None:
    groups.lookup = FailingGroupLookup(failure)
    with pytest.raises(
        InvalidAgentCredential, match=r"^Invalid agent credential$"
    ) as denied:
        await service.verify_for_public_mcp(issued.token)
    assert denied.value.__suppress_context__


async def test_unexpected_group_lookup_failure_reaches_the_authentication_boundary(
    service: AgentCredentialService,
    groups: MutableGroups,
    issued: IssuedAgentCredential,
) -> None:
    failure = RuntimeError("Unexpected group lookup failure")
    groups.lookup = FailingGroupLookup(failure)
    with pytest.raises(RuntimeError) as raised:
        await service.verify_for_public_mcp(issued.token)
    assert raised.value is failure
