from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request

from umbod.core.administrator.connector_configuration.models import SetToolExposure
from umbod.rest.system_settings.exposure import ExposureResponse, ExposureSettings, SettingsSection, update_exposure

from umbod.config import AppConfig
from umbod.rest.instance_configuration.dependencies import get_app_config
from pydantic import ConfigDict, Field, StrictBool

from umbod.proxies import Model
from umbod.core.system_settings import (
    EffectiveFilesystemSettings,
    SettingsSource,
    UpdateMcpFilesystemSettings,
    UpdateSystemSettings,
)

from .dependencies import SystemSettingsAccess
from .route_policy import SystemSettingsRoute

router = APIRouter(prefix="/filesystem", route_class=SystemSettingsRoute)


class McpFilesystemSettingsPatch(Model):
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool


class McpFilesystemSettingsResponse(Model):
    enabled: bool


def require_shared_settings_store(config: Annotated[AppConfig, Depends(get_app_config)]) -> None:
    if not config.connector_store.is_durable:
        raise HTTPException(status_code=409, detail="MCP filesystem settings require a shared persistent store.")


@router.get("/mcp", dependencies=[Depends(require_shared_settings_store)])
async def get_mcp_filesystem_settings(access: SystemSettingsAccess) -> McpFilesystemSettingsResponse:
    await access.ensure_ready()
    enabled = await access.service.get_mcp_filesystem_enabled(access.actor)
    return McpFilesystemSettingsResponse(enabled=enabled)


@router.patch("/mcp", dependencies=[Depends(require_shared_settings_store)])
async def patch_mcp_filesystem_settings(
    body: McpFilesystemSettingsPatch, access: SystemSettingsAccess,
) -> McpFilesystemSettingsResponse:
    await access.ensure_ready()
    enabled = await access.service.set_mcp_filesystem_enabled(
        access.actor, UpdateMcpFilesystemSettings(mcp_filesystem_enabled=body.enabled),
    )
    return McpFilesystemSettingsResponse(enabled=enabled)


class SetDeletionApproval(Model):
    model_config = ConfigDict(extra="forbid")

    operation: Literal["set"]
    value: StrictBool


class ResetDeletionApproval(Model):
    model_config = ConfigDict(extra="forbid")

    operation: Literal["reset"]


class FilesystemSettingsPatch(Model):
    model_config = ConfigDict(extra="forbid")

    require_mcp_file_deletion_approval: Annotated[
        SetDeletionApproval | ResetDeletionApproval, Field(discriminator="operation")
    ]


class DeletionApprovalSetting(Model):
    value: bool
    source: SettingsSource


class FilesystemSettingsResponse(Model):
    require_mcp_file_deletion_approval: DeletionApprovalSetting


def _filesystem_response(
    effective: EffectiveFilesystemSettings,
) -> FilesystemSettingsResponse:
    return FilesystemSettingsResponse(
        require_mcp_file_deletion_approval=DeletionApprovalSetting(
            value=effective.settings.require_mcp_file_deletion_approval,
            source=effective.source,
        )
    )


@router.get("")
async def get_filesystem_settings(
    access: SystemSettingsAccess, exposure: ExposureSettings, include: SettingsSection,
) -> FilesystemSettingsResponse | ExposureResponse:
    await access.ensure_ready()
    if include == "exposure":
        return ExposureResponse(exposure=await exposure.read("filesystem"))
    return _filesystem_response(
        await access.service.get_effective_settings(access.actor)
    )


@router.patch("")
async def patch_filesystem_settings(
    body: FilesystemSettingsPatch | SetToolExposure, request: Request,
    access: SystemSettingsAccess, exposure: ExposureSettings,
) -> FilesystemSettingsResponse | ExposureResponse:
    await access.ensure_ready()
    if isinstance(body, SetToolExposure):
        return await update_exposure(request, exposure, "filesystem", body)
    operation = body.require_mcp_file_deletion_approval
    if isinstance(operation, SetDeletionApproval):
        effective = await access.service.set_settings(
            access.actor,
            UpdateSystemSettings(require_mcp_file_deletion_approval=operation.value),
        )
    else:
        effective = await access.service.reset_mcp_file_deletion_approval(access.actor)
    return _filesystem_response(effective)
