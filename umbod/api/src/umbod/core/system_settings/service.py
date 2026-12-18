from .errors import InvalidSettingsOperation, SettingsPermissionDenied, SettingsStorageUnavailable
from .models import (
    DEFAULT_REQUIRE_MCP_FILE_DELETION_APPROVAL,
    EffectiveFilesystemSettings,
    FilesystemSettings,
    NamespaceSnapshot,
    ResetSetting,
    SetSetting,
    SettingsNamespace,
    SettingsSource,
    SystemSettings,
    UpdateMcpFilesystemSettings,
    UpdatePortableConnectorSettings,
    UpdateSystemSettings,
)
from .ports import SettingsNotConfigured, SystemSettingsReader, SystemSettingsWriter
from .registry import NamespacePatch, namespace_snapshot, validate_operations


async def _read_sparse(reader: SystemSettingsReader) -> SystemSettings:
    settings = await reader.read()
    return SystemSettings() if settings is SettingsNotConfigured.UNSET else settings


def require_administrator(actor_role: str) -> None:
    if actor_role != "administrator":
        raise SettingsPermissionDenied()


def _require_namespace_access(actor_role: str, namespace: SettingsNamespace) -> None:
    require_administrator(actor_role)
    if not isinstance(namespace, SettingsNamespace):
        raise InvalidSettingsOperation()


def _filesystem_result(
    settings: FilesystemSettings, source: SettingsSource
) -> EffectiveFilesystemSettings:
    return EffectiveFilesystemSettings(
        settings=FilesystemSettings(
            require_mcp_file_deletion_approval=settings.require_mcp_file_deletion_approval
        ),
        source=source,
    )


class SystemSettingsService:
    def __init__(
        self,
        overrides: SystemSettingsReader,
        writer: SystemSettingsWriter,
        defaults: SystemSettingsReader,
    ) -> None:
        self._overrides = overrides
        self._writer = writer
        self._defaults = defaults

    async def _namespace_defaults(self, namespace: SettingsNamespace) -> SystemSettings:
        if namespace is SettingsNamespace.FILESYSTEM_MCP:
            return SystemSettings()
        return await _read_sparse(self._defaults)

    async def get_namespace(
        self, actor_role: str, namespace: SettingsNamespace
    ) -> NamespaceSnapshot:
        _require_namespace_access(actor_role, namespace)
        defaults = await self._namespace_defaults(namespace)
        return namespace_snapshot(namespace, defaults, await _read_sparse(self._overrides))

    async def patch_namespace(
        self,
        actor_role: str,
        namespace: SettingsNamespace,
        expected_revision: str,
        operations: tuple[SetSetting | ResetSetting, ...],
    ) -> NamespaceSnapshot:
        _require_namespace_access(actor_role, namespace)
        validate_operations(namespace, expected_revision, operations)
        return await self._writer.patch(
            NamespacePatch(
                namespace=namespace,
                defaults=await self._namespace_defaults(namespace),
                expected_revision=expected_revision,
                operations=operations,
            )
        )

    async def _fallback(self) -> EffectiveFilesystemSettings:
        defaults = await self._defaults.read()
        if defaults is SettingsNotConfigured.UNSET or "require_mcp_file_deletion_approval" not in defaults.model_fields_set:
            return EffectiveFilesystemSettings(
                settings=FilesystemSettings(), source=SettingsSource.BUILT_IN_DEFAULT
            )
        return _filesystem_result(defaults, SettingsSource.DEPLOYMENT_DEFAULT)

    async def _effective_filesystem_settings(self) -> EffectiveFilesystemSettings:
        overrides = await self._overrides.read()
        if (
            overrides is SettingsNotConfigured.UNSET
            or "require_mcp_file_deletion_approval" not in overrides.model_fields_set
        ):
            return await self._fallback()
        return _filesystem_result(overrides, SettingsSource.ADMIN_OVERRIDE)

    async def get_effective_settings(
        self, actor_role: str
    ) -> EffectiveFilesystemSettings:
        require_administrator(actor_role)
        return await self._effective_filesystem_settings()

    async def get_settings(self, actor_role: str) -> FilesystemSettings:
        return (await self.get_effective_settings(actor_role)).settings

    async def update_settings(
        self, actor_role: str, command: UpdateSystemSettings
    ) -> FilesystemSettings:
        return (await self.set_settings(actor_role, command)).settings

    async def set_settings(
        self, actor_role: str, command: UpdateSystemSettings
    ) -> EffectiveFilesystemSettings:
        require_administrator(actor_role)
        updated = await self._writer.update(command)
        return _filesystem_result(updated, SettingsSource.ADMIN_OVERRIDE)

    async def reset_mcp_file_deletion_approval(
        self, actor_role: str
    ) -> EffectiveFilesystemSettings:
        require_administrator(actor_role)
        fallback = await self._fallback()
        await self._writer.reset_mcp_file_deletion_approval()
        return fallback

    async def read_portable_connectors_enabled(self) -> bool:
        overrides = await self._overrides.read()
        if overrides is not SettingsNotConfigured.UNSET and "portable_connectors_enabled" in overrides.model_fields_set:
            return overrides.portable_connectors_enabled
        defaults = await self._defaults.read()
        return defaults is not SettingsNotConfigured.UNSET and defaults.portable_connectors_enabled

    async def get_portable_connectors_enabled(self, actor_role: str) -> bool:
        require_administrator(actor_role)
        return await self.read_portable_connectors_enabled()

    async def set_portable_connectors_enabled(
        self, actor_role: str, command: UpdatePortableConnectorSettings
    ) -> bool:
        require_administrator(actor_role)
        updated = await self._writer.update(command)
        return updated.portable_connectors_enabled

    async def read_mcp_filesystem_enabled(self) -> bool:
        overrides = await self._overrides.read()
        return overrides is SettingsNotConfigured.UNSET or overrides.mcp_filesystem_enabled

    async def set_mcp_filesystem_enabled(
        self, actor_role: str, command: UpdateMcpFilesystemSettings,
    ) -> bool:
        require_administrator(actor_role)
        return (await self._writer.update(command)).mcp_filesystem_enabled

    async def requires_mcp_file_deletion_approval(self) -> bool:
        try:
            settings = await self._effective_filesystem_settings()
        except SettingsStorageUnavailable:
            return DEFAULT_REQUIRE_MCP_FILE_DELETION_APPROVAL
        return settings.settings.require_mcp_file_deletion_approval
