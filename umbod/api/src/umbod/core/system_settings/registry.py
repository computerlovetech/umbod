import hashlib
import json
from dataclasses import dataclass
from typing import Final

from .errors import InvalidSettingsOperation, SettingsRevisionConflict
from .models import (
    NamespaceSnapshot,
    ResetSetting,
    SetSetting,
    SettingSnapshot,
    SettingsNamespace,
    SettingsSource,
    SystemSettings,
)


@dataclass(frozen=True)
class _Binding:
    field: str
    actions: tuple[str, ...]

    def resolve(
        self, key: str, defaults: SystemSettings, overrides: SystemSettings
    ) -> tuple[SettingSnapshot, dict[str, object]]:
        fallback = defaults.model_dump(include={self.field})[self.field]
        present = self.field in overrides.model_fields_set
        explicit = overrides.model_dump(include={self.field}, exclude_unset=True)
        source = (
            SettingsSource.DEPLOYMENT_DEFAULT
            if self.field in defaults.model_fields_set
            else SettingsSource.BUILT_IN_DEFAULT
        )
        setting = SettingSnapshot(
            key=key,
            value=explicit.get(self.field, fallback),
            source=SettingsSource.ADMIN_OVERRIDE if present else source,
            available_actions=self.actions,
        )
        return setting, {
            "fallback": fallback,
            "source": source,
            "present": present,
            "override": explicit.get(self.field),
        }


_APPROVAL: Final = "require_mcp_file_deletion_approval"
_REGISTRY: Final = {
    SettingsNamespace.FILESYSTEM: {
        _APPROVAL: _Binding(_APPROVAL, ("set", "reset")),
    },
    SettingsNamespace.FILESYSTEM_MCP: {
        "enabled": _Binding("mcp_filesystem_enabled", ("set",)),
    },
    SettingsNamespace.PORTABLE_CONNECTORS: {
        "enabled": _Binding("portable_connectors_enabled", ("set",)),
    },
}


def validate_operations(
    namespace: SettingsNamespace,
    expected_revision: str,
    operations: tuple[SetSetting | ResetSetting, ...],
) -> None:
    if not isinstance(expected_revision, str) or not expected_revision or not operations:
        raise InvalidSettingsOperation()
    seen: set[str] = set()
    for operation in operations:
        if not isinstance(operation, (SetSetting, ResetSetting)):
            raise InvalidSettingsOperation()
        if operation.key in seen or operation.key not in _REGISTRY[namespace]:
            raise InvalidSettingsOperation()
        action = "set" if isinstance(operation, SetSetting) else "reset"
        if action not in _REGISTRY[namespace][operation.key].actions:
            raise InvalidSettingsOperation()
        seen.add(operation.key)


def namespace_snapshot(
    namespace: SettingsNamespace, defaults: SystemSettings, overrides: SystemSettings
) -> NamespaceSnapshot:
    settings: list[SettingSnapshot] = []
    state: dict[str, object] = {}
    for key, binding in _REGISTRY[namespace].items():
        setting, state[key] = binding.resolve(key, defaults, overrides)
        settings.append(setting)
    canonical = json.dumps(
        {"version": 1, "namespace": namespace, "settings": state},
        sort_keys=True,
        separators=(",", ":"),
    )
    return NamespaceSnapshot(
        namespace=namespace,
        revision=hashlib.sha256(canonical.encode()).hexdigest(),
        settings=tuple(settings),
    )


@dataclass(frozen=True)
class NamespacePatch:
    namespace: SettingsNamespace
    defaults: SystemSettings
    expected_revision: str
    operations: tuple[SetSetting | ResetSetting, ...]

    def snapshot(self, overrides: SystemSettings) -> NamespaceSnapshot:
        return namespace_snapshot(self.namespace, self.defaults, overrides)

    def apply(self, current: SystemSettings) -> dict[str, object]:
        if self.snapshot(current).revision != self.expected_revision:
            raise SettingsRevisionConflict()
        overrides = current.model_dump(exclude_unset=True)
        for operation in self.operations:
            field = _REGISTRY[self.namespace][operation.key].field
            if isinstance(operation, SetSetting):
                overrides[field] = operation.value
            else:
                overrides.pop(field, None)
        return overrides
