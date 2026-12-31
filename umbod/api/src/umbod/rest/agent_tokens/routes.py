from typing import Annotated

from fastapi import APIRouter, Depends, Response

from umbod.core.identity import UuidHex
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import (
    AgentCredentialService,
    AgentNotFound,
    DeleteAgentCredential,
    RotateAgentCredential,
)
from umbod.core.agent_tokens.models import UpdateAgent
from umbod.core.groups.ports import GroupCatalogueReader
from umbod.rest.authentication.deps import get_verified_administrator
from umbod.rest.groups.deps import get_group_catalogue

from .dependencies import get_agent_token_service
from .models import (
    AgentTokenMetadataResponse,
    CreateAgentTokenRequest,
    IssuedAgentTokenResponse,
    RotateAgentTokenRequest,
    UpdateAgentRequest,
)
from .route_policy import AgentTokenRoute


router = APIRouter(
    prefix="/tokens/agents", tags=["agent-tokens"], route_class=AgentTokenRoute
)
AgentTokenServiceDependency = Annotated[
    AgentCredentialService, Depends(get_agent_token_service)
]
AgentTokenAdministratorDependency = Annotated[
    AdministratorPrincipal, Depends(get_verified_administrator)
]


@router.post("", status_code=201)
async def create_agent(
    request: CreateAgentTokenRequest,
    administrator: AgentTokenAdministratorDependency,
    service: AgentTokenServiceDependency,
) -> IssuedAgentTokenResponse:
    issued = await service.create(administrator, request)
    return IssuedAgentTokenResponse.from_issued(issued)


@router.get("")
async def list_agents(
    administrator: AgentTokenAdministratorDependency,
    service: AgentTokenServiceDependency,
    catalogue: Annotated[GroupCatalogueReader, Depends(get_group_catalogue)],
) -> tuple[AgentTokenMetadataResponse, ...]:
    agents = await service.list_agents(administrator)
    groups = await catalogue.list_catalogue() if any(agent.memberships for agent in agents) else ()
    current = {(group.group_id, group.instance_id) for group in groups}
    return tuple(
        AgentTokenMetadataResponse.from_metadata(
            agent,
            tuple(
                group for group in agent.memberships
                if (group.group_id, group.instance_id) not in current
            ),
        )
        for agent in agents
    )


@router.put("/{agent_id}")
async def update_agent(
    agent_id: UuidHex,
    request: UpdateAgentRequest,
    administrator: AgentTokenAdministratorDependency,
    service: AgentTokenServiceDependency,
) -> AgentTokenMetadataResponse:
    metadata = await service.update(
        administrator, UpdateAgent(agent_id=agent_id, **dict(request))
    )
    return AgentTokenMetadataResponse.from_metadata(metadata, ())


@router.post("/{agent_id}/rotate")
async def rotate_agent(
    agent_id: UuidHex,
    request: RotateAgentTokenRequest,
    administrator: AgentTokenAdministratorDependency,
    service: AgentTokenServiceDependency,
) -> IssuedAgentTokenResponse:
    issued = await service.rotate(
        administrator,
        RotateAgentCredential(agent_id=agent_id, expires_at=request.expires_at),
    )
    return IssuedAgentTokenResponse.from_issued(issued)


@router.delete("/{agent_id}", status_code=204)
async def revoke_agent(
    agent_id: UuidHex,
    administrator: AgentTokenAdministratorDependency,
    service: AgentTokenServiceDependency,
) -> Response:
    if not await service.revoke(administrator, agent_id):
        raise AgentNotFound("Agent credential not found")
    return Response(status_code=204)


@router.delete("/{agent_id}/credentials/{credential_id}", status_code=204)
async def delete_revoked_agent_credential(
    agent_id: UuidHex,
    credential_id: UuidHex,
    administrator: AgentTokenAdministratorDependency,
    service: AgentTokenServiceDependency,
) -> Response:
    await service.delete_revoked(
        administrator,
        DeleteAgentCredential(agent_id=agent_id, credential_id=credential_id),
    )
    return Response(status_code=204)
