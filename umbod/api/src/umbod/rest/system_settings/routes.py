from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request

from umbod.config import AppConfig
from umbod.core.system_settings import InvalidSettingsOperation, SettingsNamespace
from umbod.rest.connectors.portable.request_body import decode_json_object
from umbod.rest.instance_configuration.dependencies import get_app_config

from .dependencies import SystemSettingsAccess, require_settings_administrator
from .exposure import router as exposure_router
from .models import (
    InvalidSettingsRequest,
    NamespaceItem,
    NamespaceList,
    NamespaceResponse,
    SettingsAuthError,
    SettingsConflict,
    SettingsPatch,
    SettingsStorageError,
    UnknownNamespace,
)
from .provider_group_mappings import router as provider_group_mappings_router
from .route_policy import SettingsNamespaceRoute

router = APIRouter(
    prefix="/system-settings", tags=["system-settings"], route_class=SettingsNamespaceRoute
)
router.include_router(exposure_router)
router.include_router(provider_group_mappings_router)

_AUTH_ERRORS = {401: {"model": SettingsAuthError}, 403: {"model": SettingsAuthError}}
_NAMESPACE_ERRORS = {
    **_AUTH_ERRORS,
    404: {"model": UnknownNamespace},
    409: {"model": SettingsConflict},
    422: {"model": InvalidSettingsRequest},
    503: {"model": SettingsStorageError},
}
SettingsConfig = Annotated[AppConfig, Depends(get_app_config)]


def _available(namespace: SettingsNamespace, config: AppConfig) -> bool:
    return namespace != SettingsNamespace.FILESYSTEM_MCP or config.connector_store.is_durable


def _resolve_namespace(
    namespace: Annotated[str, Path(description=(
        "Registered namespace: filesystem, filesystem-mcp (durable storage only), "
        "or portable-connectors."
    ))],
    config: SettingsConfig,
) -> SettingsNamespace:
    if namespace not in SettingsNamespace:
        raise HTTPException(404, detail="Unknown settings namespace")
    registered = SettingsNamespace(namespace)
    if not _available(registered, config):
        raise HTTPException(409, detail="MCP filesystem settings require a shared persistent store.")
    return registered


RegisteredNamespace = Annotated[SettingsNamespace, Depends(_resolve_namespace)]


@router.get("", dependencies=[Depends(require_settings_administrator)], responses=_AUTH_ERRORS)
async def list_settings_namespaces(config: SettingsConfig) -> NamespaceList:
    return NamespaceList(items=[
        NamespaceItem(namespace=namespace)
        for namespace in SettingsNamespace
        if _available(namespace, config)
    ])


@router.get("/{namespace}", responses=_NAMESPACE_ERRORS)
async def get_settings_namespace(
    access: SystemSettingsAccess, namespace: RegisteredNamespace,
) -> NamespaceResponse:
    await access.ensure_ready()
    snapshot = await access.service.get_namespace(access.actor, namespace)
    return NamespaceResponse.from_snapshot(snapshot)


@router.patch("/{namespace}", responses=_NAMESPACE_ERRORS)
async def patch_settings_namespace(
    request: Request,
    body: SettingsPatch,
    access: SystemSettingsAccess,
    namespace: RegisteredNamespace,
) -> NamespaceResponse:
    try:
        decode_json_object(await request.body())
    except ValueError:
        raise InvalidSettingsOperation() from None
    await access.ensure_ready()
    snapshot = await access.service.patch_namespace(
        access.actor, namespace, body.expected_revision,
        tuple(operation.command() for operation in body.operations),
    )
    return NamespaceResponse.from_snapshot(snapshot)
