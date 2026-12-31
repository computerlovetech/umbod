from typing import TYPE_CHECKING

from pydantic import SecretStr

from umbod.core.group_grants.contracts import (
    BearerBinding, BearerVerifier, GrantSources, GrantTargetNotFound, GrantTargetRegistry,
    IdentityRegistration, ManagedCredential, TargetDirectory, TargetPolicy, TargetRegistration, VerifiedCredential,
)
from umbod.core.group_grants.models import AgentGrantTarget, GrantTarget
from umbod.core.persistence import Database, ReadSession

if TYPE_CHECKING:
    from umbod.core.agent_tokens.models import AgentCredentialMetadata


def _directory(session: ReadSession) -> TargetDirectory:
    from umbod.core.agent_tokens.directory import AgentDirectory

    return AgentDirectory(session)


async def _metadata(session: ReadSession, target: GrantTarget) -> AgentCredentialMetadata:
    from umbod.core.agent_tokens.store import read_agent_in_session

    credential = await read_agent_in_session(session, target.target_id)
    if credential is None or credential.removed or credential.metadata.agent_id != target.target_id:
        raise GrantTargetNotFound
    return credential.metadata


async def _resolve(session: ReadSession, target: GrantTarget) -> GrantSources:
    from umbod.core.agent_tokens.directory import AgentDirectory

    return GrantSources(target, await AgentDirectory(session).memberships(target.target_id))


async def _verify(session: ReadSession, credential: ManagedCredential) -> VerifiedCredential:
    from umbod.core.agent_tokens.models import AgentCredentialStatus

    metadata = await _metadata(session, credential.target)
    if (
        credential.audience != "umbod:mcp"
        or metadata.credential_id != credential.credential_id
        or metadata.status is not AgentCredentialStatus.ACTIVE
    ):
        raise GrantTargetNotFound
    return VerifiedCredential(GrantSources(credential.target, metadata.memberships), metadata.expires_at)


AGENT_BEARER_PREFIX = "umbod_agent_v1_"


def _recognizes(token: str) -> bool:
    return token.startswith(AGENT_BEARER_PREFIX)


def _bearer_verifier(database: Database, registry: GrantTargetRegistry) -> BearerVerifier:
    from umbod.core.agent_tokens import InvalidAgentCredential, create_agent_credential_verifier

    verifier = create_agent_credential_verifier(database, registry=registry)

    async def verify(token: SecretStr) -> ManagedCredential | None:
        try:
            identity = await verifier.verify_for_public_mcp(token)
        except InvalidAgentCredential:
            return None
        target = AgentGrantTarget(kind="agent", agent_id=identity.agent_id)
        return ManagedCredential(target, identity.credential_id, identity.audience)

    return verify


AGENT_IDENTITY = IdentityRegistration(
    target=TargetRegistration(
        kind="agent",
        policy=TargetPolicy(
            administration="replacement",
            domains=frozenset({"connectors", "skills", "filesystem", "tool_exposure"}),
            opt_in=frozenset({"skills", "filesystem", "tool_exposure"}),
        ),
        resolve=_resolve,
        verify=_verify,
        directory=_directory,
    ),
    bearer=BearerBinding("umbod-public-agent", _recognizes, _bearer_verifier, legacy_client_id=True),
)
