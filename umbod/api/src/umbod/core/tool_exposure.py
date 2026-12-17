from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, StringConstraints

from umbod.proxies import Model


type InternalProvider = Literal["filesystem", "agent-behaviour"]


type ExposureMode = Literal["direct", "deferred", "code_mode"]
_MODE_PRECEDENCE: tuple[ExposureMode, ...] = ("direct", "deferred", "code_mode")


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

    def effective(self, granting_groups: frozenset[str]) -> Exposure:
        if not granting_groups or not self.groups:
            return self
        modes = (self.groups.get(group, self).mode for group in granting_groups)
        return Exposure(mode=min(modes, key=_MODE_PRECEDENCE.index))


class ExposureState(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    revision: int = Field(ge=0)
    policy: ProviderExposure

    @classmethod
    def direct(cls) -> "ExposureState":
        return cls(revision=0, policy=ProviderExposure())


ProviderKey = Annotated[str, StringConstraints(pattern=r"^(connector:[^\s*]+|internal:(filesystem|agent-behaviour))$")]
ProviderExposureMap = dict[ProviderKey, ProviderExposure]


def exposure_options(policies: Mapping[str, ProviderExposure]) -> tuple[Exposure, ...]:
    return tuple(option for policy in policies.values() for option in policy.options)


def gateway_enabled(policies: Mapping[str, ProviderExposure]) -> bool:
    return any(option.searchable for option in exposure_options(policies))
