from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response, status

from umbod.core.connectors.portable.managed.http_authentication import PortableHttpAuthenticationKey
from umbod.core.connectors.portable.managed.pinned_source import PinnedPortableSourceUnavailable
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable

from .dependencies import PortableHttpAuthenticationAccess, managed_id_from_path
from .http_models import (
    PORTABLE_HTTP_AUTHENTICATION_INPUT,
    PortableHttpAuthenticationResponse,
    PutBearerPortableHttpInput,
    PutHeaderTokenPortableHttpInput,
    PutOAuth2PortableHttpInput,
    PutUnauthenticatedPortableHttpInput,
    http_authentication_response,
)
from .request_body import MAX_AUTHENTICATION_BYTES, json_object


_HTTP_AUTHENTICATION_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {"oneOf": [
                    PutUnauthenticatedPortableHttpInput.model_json_schema(),
                    PutBearerPortableHttpInput.model_json_schema(),
                    PutHeaderTokenPortableHttpInput.model_json_schema(),
                    PutOAuth2PortableHttpInput.model_json_schema(),
                ]},
            },
        },
    },
}


def register(router: APIRouter) -> None:
    router.add_api_route("/{connector_id}/http-authentication", read_portable_http_authentication, methods=["GET"])
    router.add_api_route(
        "/{connector_id}/http-authentication/{target_id}", put_portable_http_authentication,
        methods=["PUT"], status_code=status.HTTP_204_NO_CONTENT, openapi_extra=_HTTP_AUTHENTICATION_BODY,
    )
    router.add_api_route(
        "/{connector_id}/http-authentication/{target_id}", delete_portable_http_authentication,
        methods=["DELETE"], status_code=status.HTTP_204_NO_CONTENT,
    )


async def read_portable_http_authentication(
    connector_id: str, authentication: PortableHttpAuthenticationAccess,
) -> PortableHttpAuthenticationResponse:
    try:
        snapshot = await authentication.read(managed_id_from_path(connector_id))
    except PinnedPortableSourceUnavailable:
        raise ManagedCatalogUnavailable() from None
    return http_authentication_response(snapshot)


async def put_portable_http_authentication(
    connector_id: str, target_id: str, request: Request,
    authentication: PortableHttpAuthenticationAccess,
) -> Response:
    managed_id = managed_id_from_path(connector_id)
    try:
        body = PORTABLE_HTTP_AUTHENTICATION_INPUT.validate_python(
            await json_object(
                request, MAX_AUTHENTICATION_BYTES,
                too_large_code="invalid_portable_request",
            ),
        )
    except (ValueError, RecursionError):
        raise HTTPException(422, detail={"code": "invalid_portable_request"}) from None
    await authentication.put(
        PortableHttpAuthenticationKey(managed_id, body.expected_active_revision_id, target_id), body,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def delete_portable_http_authentication(
    connector_id: str, target_id: str, expected_active_revision_id: UUID,
    authentication: PortableHttpAuthenticationAccess,
) -> Response:
    await authentication.delete(
        PortableHttpAuthenticationKey(managed_id_from_path(connector_id), expected_active_revision_id, target_id),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
