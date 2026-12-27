import pytest

from umbod.core.connectors.downstream_mcp.personal.oauth.proposal import ManualHint
from umbod.core.connectors.downstream_mcp.setup_identity import SetupActor, SetupOwner

OWNER = SetupOwner(
    actor=SetupActor(workspace_origin="https://workspace.example", issuer="issuer", subject="author"),
    client_id="client",
)
ADMIN = OWNER.actor.model_copy(update={"subject": "approver"})


async def unexpected(_: str) -> ManualHint:
    pytest.fail("Unexpected discovery")
