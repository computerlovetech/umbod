from typing import Annotated, Literal

from pydantic import ConfigDict, Field, StrictBool

from umbod.core.system_settings import (
    NamespaceSnapshot,
    ResetSetting,
    SetSetting,
    SettingsNamespace,
    SettingsSource,
)
from umbod.proxies import Model


class SetSettingRequest(Model):
    model_config = ConfigDict(extra="forbid")

    operation: Literal["set"]
    key: str
    value: StrictBool

    def command(self) -> SetSetting:
        return SetSetting(key=self.key, value=self.value)


class ResetSettingRequest(Model):
    model_config = ConfigDict(extra="forbid")

    operation: Literal["reset"]
    key: str

    def command(self) -> ResetSetting:
        return ResetSetting(key=self.key)


SettingOperation = Annotated[
    SetSettingRequest | ResetSettingRequest, Field(discriminator="operation")
]


class SettingsPatch(Model):
    model_config = ConfigDict(extra="forbid")

    expected_revision: str = Field(min_length=1, description="Opaque revision of this namespace.")
    operations: list[SettingOperation] = Field(
        min_length=1,
        description=(
            "One operation per distinct registered key, limited to its available_actions. "
            "filesystem: require_mcp_file_deletion_approval (set or reset). "
            "filesystem-mcp and portable-connectors: enabled (set only)."
        ),
    )


class NamespaceItem(Model):
    namespace: SettingsNamespace


class NamespaceList(Model):
    items: list[NamespaceItem]


class BooleanSchema(Model):
    type: Literal["boolean"]


class SettingResponse(Model):
    key: str
    value_schema: BooleanSchema = Field(alias="schema")
    value: bool
    source: SettingsSource
    available_actions: list[str]


class NamespaceResponse(Model):
    namespace: SettingsNamespace
    revision: str = Field(min_length=1)
    settings: list[SettingResponse]

    @classmethod
    def from_snapshot(cls, snapshot: NamespaceSnapshot) -> "NamespaceResponse":
        return cls(
            namespace=snapshot.namespace,
            revision=snapshot.revision,
            settings=[
                SettingResponse(
                    key=setting.key,
                    schema=BooleanSchema(type="boolean"),
                    value=setting.value,
                    source=setting.source,
                    available_actions=list(setting.available_actions),
                )
                for setting in snapshot.settings
            ],
        )


class SettingsAuthError(Model):
    detail: Literal["Unauthorized", "Forbidden"]


class UnknownNamespace(Model):
    detail: Literal["Unknown settings namespace"]


class RevisionConflict(Model):
    code: Literal["revision_conflict"]


class SettingsConflict(Model):
    detail: RevisionConflict | Literal["MCP filesystem settings require a shared persistent store."]


class SettingsUnavailable(Model):
    code: Literal["system_settings_unavailable"]


class SettingsStorageError(Model):
    detail: SettingsUnavailable


class SettingsValidationIssue(Model):
    loc: list[str | int]
    type: str
    msg: str


class SettingsIssue(SettingsValidationIssue):
    msg: Literal["Invalid settings request"]


class InvalidSettingsRequest(Model):
    detail: list[SettingsIssue]
