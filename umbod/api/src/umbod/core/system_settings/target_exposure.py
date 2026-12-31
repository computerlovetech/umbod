from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from umbod.core.group_grants.gates import domain_enabled, set_domain_enabled
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.group_grants.sources import resolve_grant_sources
from umbod.core.persistence import DatabaseSession, ReadSession
from umbod.core.tool_exposure import ActiveExposure, ExposureMode

from .models import SystemSettings, TargetExposureMap
from .provider_exposure import emit_exposure_change
from .store import read_settings_in_session, save_settings_in_session


@dataclass(frozen=True, slots=True)
class TargetExposure:
    enabled: bool
    overrides: Mapping[str, ExposureMode]

    def __post_init__(self) -> None:
        object.__setattr__(self, "overrides", MappingProxyType(dict(self.overrides)))

    def active(self, key: str) -> ActiveExposure:
        return self.overrides.get(key) if self.enabled else None


NO_TARGET_EXPOSURE: Final = TargetExposure(False, {})
_DOMAIN: Final = "tool_exposure"


async def read_target_exposure(
    session: ReadSession, target: GrantTarget, *, registry: GrantTargetRegistry
) -> TargetExposure:
    policy = registry.adapter(target).policy
    if policy.administration != "replacement" or _DOMAIN not in policy.domains:
        return NO_TARGET_EXPOSURE
    enabled = await domain_enabled(session, target, _DOMAIN, registry=registry)
    settings = await read_settings_in_session(session)
    choices = settings.target_exposure.get(target.kind, {}).get(target.target_id, {})
    return TargetExposure(enabled, choices)


def _with_choices(
    settings: SystemSettings, choices: TargetExposureMap
) -> SystemSettings:
    fields = settings.model_dump(exclude_unset=True, exclude={"target_exposure"})
    if any(any(targets.values()) for targets in choices.values()):
        fields["target_exposure"] = choices
    return SystemSettings.model_validate(fields)


def _replace_choices(
    settings: SystemSettings, target: GrantTarget, overrides: Mapping[str, ExposureMode]
) -> SystemSettings:
    choices = settings.target_exposure.copy()
    targets = choices.get(target.kind, {}).copy()
    targets[target.target_id] = dict(overrides)
    choices[target.kind] = targets
    return _with_choices(settings, choices)


async def replace_target_exposure_in_session(
    session: DatabaseSession,
    target: GrantTarget,
    *,
    enabled: bool,
    overrides: Mapping[str, ExposureMode],
    registry: GrantTargetRegistry,
) -> None:
    policy = registry.require_recipient(target, _DOMAIN)
    if not isinstance(enabled, bool) or (not enabled and _DOMAIN not in policy.opt_in):
        raise ValueError("Invalid exposure opt-in")
    await resolve_grant_sources(session, target, registry=registry)
    settings = await read_settings_in_session(session)
    updated = _replace_choices(settings, target, overrides)
    current = await domain_enabled(session, target, _DOMAIN, registry=registry)
    if current == enabled and updated == settings:
        return
    if current != enabled:
        await set_domain_enabled(session, target, _DOMAIN, enabled, registry=registry)
    if updated != settings:
        await save_settings_in_session(session, updated)
    await emit_exposure_change(session)


async def remove_target_exposure(
    session: DatabaseSession, target: GrantTarget, *, registry: GrantTargetRegistry
) -> None:
    policy = registry.adapter(target).policy
    settings = await read_settings_in_session(session)
    if target.target_id in settings.target_exposure.get(target.kind, {}):
        await save_settings_in_session(session, _replace_choices(settings, target, {}))
    elif _DOMAIN not in policy.opt_in or not await domain_enabled(
        session, target, _DOMAIN, registry=registry
    ):
        return
    await emit_exposure_change(session)


async def remove_connector_target_exposures(
    session: DatabaseSession, connector_id: str
) -> None:
    settings = await read_settings_in_session(session)
    choices = settings.target_exposure
    key = f"connector:{connector_id}"
    if not any(key in row for targets in choices.values() for row in targets.values()):
        return
    remaining = {
        kind: {
            target_id: {k: mode for k, mode in row.items() if k != key}
            for target_id, row in targets.items()
        }
        for kind, targets in choices.items()
    }
    await save_settings_in_session(session, _with_choices(settings, remaining))
    await emit_exposure_change(session)
