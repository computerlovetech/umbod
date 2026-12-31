from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from re import escape
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, StringConstraints

from umbod.proxies import Model


type ExposureMode = Literal["direct", "deferred", "code_mode"]
type ActiveExposure = ExposureMode | None
_MODE_PRECEDENCE: tuple[ExposureMode, ...] = ("direct", "deferred", "code_mode")


@dataclass(frozen=True)
class ProviderDefinition:
    name: str
    display_name: str
    modes: tuple[ExposureMode, ...]
    group_overrides: bool

    @property
    def configurable(self) -> bool:
        return len(self.modes) > 1 or self.group_overrides

    def supports(self, policy: "ProviderExposure") -> bool:
        return (self.group_overrides or not policy.groups) and all(
            option.mode in self.modes for option in policy.options
        )

    @property
    def key(self) -> str:
        return f"internal:{self.name}"


class BuiltinProvider(Enum):
    FILESYSTEM = ProviderDefinition("filesystem", "Filesystem", _MODE_PRECEDENCE, True)
    AGENT_BEHAVIOUR = ProviderDefinition("agent-behaviour", "Agent diagnostics", _MODE_PRECEDENCE, True)
    ADMINISTRATOR = ProviderDefinition("administrator", "Administration", _MODE_PRECEDENCE, True)
    SDK_AUTHORING = ProviderDefinition("sdk-authoring", "SDK connector authoring", _MODE_PRECEDENCE, True)


CONFIGURABLE_INTERNAL_PROVIDERS = MappingProxyType({
    provider.value.name: provider.value for provider in BuiltinProvider if provider.value.configurable
})
_INTERNAL_PATTERN = "|".join(map(escape, CONFIGURABLE_INTERNAL_PROVIDERS))
InternalProvider = Annotated[
    str, StringConstraints(pattern=rf"^({_INTERNAL_PATTERN})$"), Field(json_schema_extra={"enum": list(CONFIGURABLE_INTERNAL_PROVIDERS)}),
]
CONFIGURABLE_INTERNAL_KEYS = frozenset(provider.key for provider in CONFIGURABLE_INTERNAL_PROVIDERS.values())


class Exposure(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    mode: ExposureMode = "direct"

    @property
    def executors(self) -> tuple[str, ...]:
        match self.mode:
            case "direct":
                return ()
            case "deferred":
                return ("execute_tool",)
            case "code_mode":
                return ("execute_code",)

    @property
    def searchable(self) -> bool:
        return self.mode != "direct"


class ProviderExposure(Exposure):
    groups: dict[Annotated[str, StringConstraints(min_length=1)], Exposure] = Field(default_factory=dict)

    @property
    def options(self) -> tuple[Exposure, ...]:
        return self, *self.groups.values()

    @property
    def direct_only(self) -> bool:
        return all(option.mode == "direct" for option in self.options)

    def with_group_override(self, group_id: str, mode: ExposureMode | Literal["inherit"]) -> "ProviderExposure":
        groups = self.groups.copy()
        if mode == "inherit":
            groups.pop(group_id, None)
        else:
            groups[group_id] = Exposure(mode=mode)
        return ProviderExposure(mode=self.mode, groups=groups)

    def effective(self, granting_groups: frozenset[str]) -> Exposure:
        if not granting_groups or not self.groups:
            return self
        modes = (self.groups.get(group, self).mode for group in granting_groups)
        return Exposure(mode=min(modes, key=_MODE_PRECEDENCE.index))


@dataclass(frozen=True, slots=True)
class ExposureDecision:
    mode: ExposureMode
    source: Literal["enforced_direct", "target", "groups", "default"]


def resolve_exposure(
    policy: ProviderExposure,
    granting_groups: frozenset[str],
    *,
    direct_only: bool,
    override: ActiveExposure,
) -> ExposureDecision:
    if direct_only:
        return ExposureDecision("direct", "enforced_direct")
    if override is not None:
        return ExposureDecision(override, "target")
    explicit = not granting_groups.isdisjoint(policy.groups)
    return ExposureDecision(
        policy.effective(granting_groups).mode, "groups" if explicit else "default"
    )


def deployment_policy(
    policy: ProviderExposure, default_mode: ExposureMode, *, direct_only: bool,
) -> ProviderExposure:
    if direct_only:
        return ProviderExposure(groups={group: rule for group, rule in policy.groups.items() if rule.mode == "direct"})
    return ProviderExposure(mode=default_mode, groups=policy.groups)


@dataclass(frozen=True)
class ExposureDefaults:
    mode: ExposureMode = "direct"
    direct_only: frozenset[str] = frozenset()

    def for_key(self, key: str) -> ExposureMode:
        if key.startswith("connector:") and key.removeprefix("connector:") in self.direct_only:
            return "direct"
        return self.mode


class ExposureState(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    revision: int = Field(ge=0)
    policy: ProviderExposure

    def for_deployment(self, default_mode: ExposureMode, *, direct_only: bool) -> "ExposureState":
        return ExposureState(
            revision=self.revision,
            policy=deployment_policy(self.policy, default_mode, direct_only=direct_only),
        )

    @classmethod
    def direct(cls) -> "ExposureState":
        return cls(revision=0, policy=ProviderExposure())


ProviderKey = Annotated[str, StringConstraints(pattern=rf"^(connector:[^\s*]+|internal:({_INTERNAL_PATTERN}))$")]
ProviderExposureMap = dict[ProviderKey, ProviderExposure]


def exposure_options(policies: Mapping[str, ProviderExposure]) -> tuple[Exposure, ...]:
    return tuple(option for policy in policies.values() for option in policy.options)


def gateway_enabled(policies: Mapping[str, ProviderExposure]) -> bool:
    return any(option.searchable for option in exposure_options(policies))
