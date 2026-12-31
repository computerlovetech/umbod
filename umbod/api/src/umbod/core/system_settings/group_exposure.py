from dataclasses import dataclass
from typing import Literal

from pydantic import ConfigDict, Field

from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal
from umbod.core.administrator.grants.target_groups import resolve_group
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import GrantTargetNotFound, GrantTargetRegistry
from umbod.core.groups.models import GroupInstance
from umbod.core.persistence import (
    Database, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, TransactionMode,
)
from umbod.core.tool_exposure import (
    CONFIGURABLE_INTERNAL_PROVIDERS, ExposureMode, ExposureState, ProviderDefinition,
)
from umbod.proxies import Model

from .provider_exposure import ExposureRejection, revise_exposure, save_provider_state
from .store import read_settings_in_session


type GroupMode = ExposureMode | Literal["inherit"]
_PROVIDERS = {item.key: item for item in CONFIGURABLE_INTERNAL_PROVIDERS.values()}


class GroupProviderChange(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    provider_key: str
    expected_revision: int = Field(ge=0)
    mode: GroupMode


class GroupProviderView(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    name: str
    key: str
    display_name: str
    modes: tuple[ExposureMode, ...]
    group_overrides: bool
    default_mode: ExposureMode
    mode: GroupMode
    revision: int

    @classmethod
    def project(
        cls, provider: ProviderDefinition, state: ExposureState, default_mode: ExposureMode, group_id: str,
    ) -> "GroupProviderView":
        groups = state.policy.groups
        return cls(
            name=provider.name, key=provider.key, display_name=provider.display_name, modes=provider.modes,
            group_overrides=provider.group_overrides, default_mode=default_mode,
            mode=groups[group_id].mode if group_id in groups else "inherit", revision=state.revision,
        )


class GroupConnectorOverride(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    provider_key: str
    mode: ExposureMode


@dataclass(frozen=True, slots=True)
class GroupExposureSnapshot:
    group: GroupInstance
    providers: tuple[GroupProviderView, ...]
    overrides: tuple[GroupConnectorOverride, ...]


class GroupExposureService:
    def __init__(
        self, database: Database, access: AdministratorAccess, default_mode: ExposureMode, *, registry: GrantTargetRegistry,
    ) -> None:
        self._database = database
        self._access = access
        self._default_mode = default_mode
        self._registry = registry

    async def read(
        self, principal: AdministratorPrincipal, target: GrantTarget, *, include_providers: bool,
    ) -> GroupExposureSnapshot:
        self._access.require(principal)
        async with self._database.read_session() as session:
            group = await resolve_group(session, target, "tool_exposure", registry=self._registry)
            states = (await read_settings_in_session(session)).provider_exposure
        providers = tuple(
            GroupProviderView.project(provider, states.get(key, ExposureState.direct()), self._default_mode, group.group_id)
            for key, provider in _PROVIDERS.items()
        ) if include_providers else ()
        overrides = tuple(
            GroupConnectorOverride(provider_key=key, mode=state.policy.groups[group.group_id].mode)
            for key, state in sorted(states.items())
            if key.startswith("connector:") and group.group_id in state.policy.groups
        )
        return GroupExposureSnapshot(group, providers, overrides)

    async def patch(
        self, principal: AdministratorPrincipal, target: GrantTarget | GroupInstance, change: GroupProviderChange,
    ) -> Literal["applied"] | ExposureRejection:
        self._access.require(principal)
        registration = GrantTarget(kind="group", target_id=target.instance_id) if isinstance(target, GroupInstance) else target
        if self._registry.require(registration, "tool_exposure").administration != "group_instance":
            raise GrantTargetNotFound
        if change.provider_key not in _PROVIDERS:
            return ExposureRejection("invalid_provider_key", "Unknown internal provider")
        provider = _PROVIDERS[change.provider_key]
        if not provider.group_overrides or (change.mode != "inherit" and change.mode not in provider.modes):
            return ExposureRejection("unsupported_exposure", "Provider does not support this exposure policy")
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                group = await resolve_group(session, registration, "tool_exposure", registry=self._registry)
                if isinstance(target, GroupInstance) and group != target:
                    raise GrantTargetNotFound
                settings = await read_settings_in_session(session)
                stored = settings.provider_exposure.get(provider.key, ExposureState.direct())
                current = stored.for_deployment(self._default_mode, direct_only=False)
                policy = current.policy.with_group_override(group.group_id, change.mode)
                updated = revise_exposure(current, change.expected_revision, policy)
                if isinstance(updated, ExposureRejection):
                    return updated
                if updated != current:
                    await save_provider_state(session, settings, provider.key, updated)
        except GrantTargetNotFound:
            return ExposureRejection("group_instance_changed", "The selected group has changed")
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            return ExposureRejection("storage_unavailable", "Tool exposure storage is unavailable")
        return "applied"
