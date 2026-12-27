from typing import Annotated

from fastapi import Depends, HTTPException, Request
from pydantic import ConfigDict, Field

from umbod.core.connectors.sdk.connection_test import ConnectionTestResult
from umbod.core.connectors.sdk.managed.administration import SdkRuntimeUnavailable
from umbod.core.connectors.sdk.managed.connection_probe import ManagedConnectionProbe
from umbod.core.connectors.sdk.managed.pinned_source import DatabasePinnedSdkSourceReader
from umbod.infrastructure import SdkHttpBindingFactory, create_bound_sdk_https_transport, oauth_token_provider
from umbod.sdk_runtime import AdminSdkRuntime
from umbod.proxies import Model

from .dependencies import SdkCatalogDatabase, SdkHttpAuthenticationAccess, canonical_managed_id
from .request_body import json_object
from .setup_dependencies import ManagedAuthority, require_managed_human, require_setup_access


class ConnectionProbeInput(Model):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    expected_revision: str = Field(pattern="^[0-9a-f]{64}$")


class ConnectionProbeResponse(Model):
    status: ConnectionTestResult


def get_connection_probe(
    request: Request,
    database: SdkCatalogDatabase,
    authentication: SdkHttpAuthenticationAccess,
    authority: ManagedAuthority,
) -> ManagedConnectionProbe:
    runtime = getattr(request.state, "admin_sdk_runtime", None)
    if not isinstance(runtime, AdminSdkRuntime):
        raise SdkRuntimeUnavailable()
    bind = SdkHttpBindingFactory(authentication, oauth_token_provider(), create_bound_sdk_https_transport)
    return ManagedConnectionProbe(
        database, DatabasePinnedSdkSourceReader(database), authentication, runtime, bind, authority.current,
    )


async def probe_saved_connection(
    connector_id: str, request: Request,
    probe: Annotated[ManagedConnectionProbe, Depends(get_connection_probe)],
) -> ConnectionProbeResponse:
    try:
        raw = await json_object(request, 1024, too_large_code="invalid_sdk_request")
        body = ConnectionProbeInput.model_validate(raw)
    except ValueError, RecursionError:
        raise HTTPException(422, detail={"code": "invalid_sdk_request"}) from None
    status = await probe.run(canonical_managed_id(connector_id), body.expected_revision)
    return ConnectionProbeResponse(status=status)


PROBE_DEPENDENCIES = [Depends(require_setup_access), Depends(require_managed_human)]
PROBE_BODY = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": ConnectionProbeInput.model_json_schema()}},
    },
}
