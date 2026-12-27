import hmac
import json
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import ConfigDict, Field, SecretStr, model_validator

from umbod.core.connectors.configuration_submission import ConfigurationUnavailable
from umbod.core.persistence import DatabaseSession, ReadSession
from umbod.proxies import Model

from ..settings import SettingValue
from .catalog_models import StaleConfiguration
from .catalog_store import KeepSettings
from .configuration import (
    CheckedCandidate, CommitGuard, PreparedConfiguration, SettingsCheck, apply_reviewed_configuration_in_session,
    prepare_configuration_in_session, validate_candidate,
)
from .http_authentication import SdkHttpAuthentication
from .http_authentication_store import DatabaseSdkHttpAuthenticationStore
from .http_inventory import MAX_HTTP_TARGETS
from .target_binding_store import RemoveBinding
from .target_readiness import TargetReadiness


class BindingBatchMismatch(Exception):
    pass


class BindingBatchUnavailable(Exception):
    pass


@dataclass(frozen=True, slots=True)
class BindingBatch:
    connector_id: UUID
    expected_active_revision_id: UUID
    expected_revision: str = field(repr=False)
    configuration: dict[str, SettingValue] | KeepSettings = field(repr=False)
    http_targets: dict[str, SdkHttpAuthentication | RemoveBinding] = field(repr=False)
    expected_http_versions: dict[str, UUID] = field(repr=False)
    supplied: frozenset[str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "configuration", deepcopy(self.configuration))
        object.__setattr__(self, "http_targets", deepcopy(self.http_targets))
        object.__setattr__(self, "expected_http_versions", self.expected_http_versions.copy())

    @property
    def removed(self) -> tuple[str, ...]:
        return tuple(sorted(name for name, edit in self.http_targets.items() if edit is RemoveBinding.REMOVE))

    @property
    def settings(self) -> Literal["unchanged", "replace"]:
        return "unchanged" if self.configuration is KeepSettings.UNCHANGED else "replace"


class PreparedBindingBatch(Model):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    connector_id: UUID = Field(strict=False)
    active_revision_id: UUID = Field(strict=False)
    removed: tuple[str, ...] = Field(strict=False)
    updated: tuple[str, ...] = Field(strict=False)
    settings: Literal["unchanged", "replace"]
    generations: dict[
        Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")], Annotated[str, Field(min_length=1)],
    ] = Field(max_length=MAX_HTTP_TARGETS, repr=False)
    digest: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)

    @model_validator(mode="after")
    def coherent_targets(self) -> Self:
        if (
            (not self.generations and self.settings == "unchanged")
            or self.removed != tuple(sorted(set(self.removed))) or self.updated != tuple(sorted(set(self.updated)))
            or not set(self.removed).isdisjoint(self.updated)
            or self.generations.keys() != set(self.removed).union(self.updated)
        ):
            raise ValueError("Invalid binding review targets")
        return self


def _encode_secret(value: object) -> str:
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    raise BindingBatchUnavailable()


class BindingBatchService:
    def __init__(
        self, authentication: DatabaseSdkHttpAuthenticationStore, approval_key: str, targets: TargetReadiness,
    ) -> None:
        self._targets = targets
        self._authentication = authentication
        self._approval_key = approval_key

    def _digest(
        self, command: BindingBatch, generations: dict[str, str], interaction_id: UUID, issuer: str, subject: str,
    ) -> str:
        if not self._approval_key.strip():
            raise BindingBatchUnavailable()
        message = json.dumps({
            "domain": "umbod:sdk-binding-review:v2",
            "interaction_id": str(interaction_id), "issuer": issuer, "subject": subject,
            "connector_id": str(command.connector_id), "active_revision_id": str(command.expected_active_revision_id),
            "expected_revision": command.expected_revision, "supplied": sorted(command.supplied),
            "configuration": None if command.configuration is KeepSettings.UNCHANGED else command.configuration,
            "expected_http_versions": {name: str(version) for name, version in command.expected_http_versions.items()},
            "http_targets": {
                name: None if edit is RemoveBinding.REMOVE else {"fields": sorted(edit.model_fields_set), "values": edit.model_dump(mode="python")}
                for name, edit in command.http_targets.items()
            },
            "generations": generations,
        }, default=_encode_secret, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hmac.new(self._approval_key.encode(), message.encode(), "sha256").hexdigest()

    async def _prepare(self, session: ReadSession, command: BindingBatch) -> PreparedConfiguration:
        changes = self._authentication.reviewed_changes(command.http_targets, command.expected_http_versions)
        return await prepare_configuration_in_session(
            session, command.connector_id, command.configuration, expected_revision=command.expected_revision,
            expected_active_revision_id=command.expected_active_revision_id, changes=(changes,), targets=self._targets,
        )

    async def prepare_in_session(
        self, session: ReadSession, command: BindingBatch, *, interaction_id: UUID, issuer: str, subject: str,
    ) -> PreparedBindingBatch:
        command = deepcopy(command)
        prepared = await self._prepare(session, command)
        generations = prepared.generations
        removed = command.removed
        return PreparedBindingBatch(
            connector_id=command.connector_id, active_revision_id=command.expected_active_revision_id,
            removed=removed, updated=tuple(sorted(command.http_targets.keys() - removed)), settings=command.settings,
            generations=generations, digest=self._digest(command, generations, interaction_id, issuer, subject),
        )

    def require_match(
        self, target: PreparedBindingBatch, command: BindingBatch, *, interaction_id: UUID, issuer: str, subject: str,
    ) -> None:
        digest = self._digest(command, target.generations, interaction_id, issuer, subject)
        if (
            not hmac.compare_digest(target.digest, digest) or target.connector_id != command.connector_id
            or target.active_revision_id != command.expected_active_revision_id or target.settings != command.settings
            or target.removed != command.removed or target.generations.keys() != command.http_targets.keys()
        ):
            raise BindingBatchMismatch()

    async def stage_in_session(
        self, session: ReadSession, target: PreparedBindingBatch, command: BindingBatch,
    ) -> PreparedConfiguration:
        prepared = await self._prepare(session, command)
        if prepared.generations != target.generations:
            raise StaleConfiguration()
        return prepared

    async def validate(self, prepared: PreparedConfiguration, check: SettingsCheck) -> CheckedCandidate:
        try:
            return await validate_candidate(prepared, check)
        except TimeoutError:
            raise ConfigurationUnavailable() from None

    async def apply_in_session(
        self, session: DatabaseSession, prepared: PreparedConfiguration, checked: CheckedCandidate, *, guard: CommitGuard,
    ) -> None:
        await apply_reviewed_configuration_in_session(session, prepared, checked, guard=guard)
