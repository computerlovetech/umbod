from umbod.core.system_settings import SettingsNotConfigured, SystemSettings

from .app import AppConfig


class ConfiguredSystemSettingsDefaults:
    def __init__(self, config: AppConfig) -> None:
        values: dict[str, bool] = {}
        approval = config.filesystem.require_mcp_file_deletion_approval
        if approval is not None:
            values["require_mcp_file_deletion_approval"] = approval
        if config.mcp.packaged_local_mode:
            values["portable_connectors_enabled"] = True
        self._defaults = SystemSettings.model_validate(values) if values else SettingsNotConfigured.UNSET

    async def read(self) -> SystemSettings | SettingsNotConfigured:
        return self._defaults
