from unittest.mock import Mock

import pytest
from fastmcp import Context, FastMCP
from fastmcp.server.dependencies import bind_request_context
from mcp.server.connection import Connection
from mcp.server.context import ServerRequestContext
from mcp.server.session import ServerSession
from mcp.shared.dispatcher import DispatchContext
from mcp.types import ClientCapabilities, Implementation, InitializeRequestParams

from umbod.mcp.administrator.human_interaction import native_eligibility
from umbod.mcp.elicitation.protocol import ConfirmationCall


LEGACY = "2025-11-25"
MODERN = "2026-07-28"
FORM = {"elicitation": {"form": {}}}
URL_ONLY = {"elicitation": {"url": {}}}


@pytest.mark.asyncio
@pytest.mark.parametrize(("version", "capabilities", "backchannel", "eligible"), [
    (LEGACY, {}, True, False),
    (LEGACY, URL_ONLY, True, False),
    (LEGACY, {"elicitation": {}}, True, True),
    (LEGACY, {"elicitation": {}}, False, False),
    (LEGACY, FORM, True, True),
    (LEGACY, FORM, False, False),
    (MODERN, None, False, False),
    (MODERN, {}, False, False),
    (MODERN, URL_ONLY, False, False),
    (MODERN, {"elicitation": {}}, False, False),
    (MODERN, FORM, False, True),
])
async def test_form_confirmation_requires_negotiated_support_and_a_usable_transport(
    version: str, capabilities: dict[str, object] | None, backchannel: bool, eligible: bool,
) -> None:
    outbound = Mock(spec=DispatchContext, can_send_request=backchannel)
    if version == LEGACY:
        connection = Connection(outbound, protocol_version=version, client_params=InitializeRequestParams(
            protocol_version=version, client_info=Implementation(name="test", version="1"),
            capabilities=ClientCapabilities.model_validate(capabilities),
        ))
    else:
        connection = Connection.from_envelope(version, client_info=None, client_capabilities=capabilities)
    request = ServerRequestContext[None, None](
        session=ServerSession(outbound, connection), lifespan_context=None, protocol_version=version,
        method="tools/call", request_id=1, params={"name": "admin_apply"},
    )
    server = FastMCP("eligibility")
    with bind_request_context(request):
        async with Context(server):
            assert native_eligibility(ConfirmationCall.current()).form_confirmation is eligible
