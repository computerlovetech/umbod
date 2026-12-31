import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import ConfigDict, Field, PositiveInt, field_validator

from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.proxies import Model


@dataclass(frozen=True)
class GrantTable:
    name: str
    key: tuple[str, ...]
    values: tuple[str, ...]

    @property
    def columns(self) -> tuple[str, ...]:
        return self.key + self.values


_TARGET = ("target_kind", "target_id")
_RESOURCE = ("resource_kind", "resource_key", "action")
_CAPABILITY = ("connector_id", "capability_kind", "capability_key")
EXPLICIT = GrantTable("explicit_grants", _TARGET + _RESOURCE, ())
CAPABILITIES = GrantTable("mcp_capability_grants", _TARGET + _CAPABILITY, ("grant_id",))
REVISIONS = GrantTable("mcp_capability_grant_revisions", _TARGET, ("revision",))
GRANT_TABLES = (EXPLICIT, CAPABILITIES, REVISIONS)
LEGACY_KEYS = {
    "explicit_group_grants": ("group_instance_id", *_RESOURCE),
    "mcp_group_capability_permissions": ("group_id", *_CAPABILITY),
    "agent_connector_grants": ("agent_id",),
}

type GrantRows = list[tuple[str | int, ...]]
type StoredRows = Iterable[Mapping[str, object]]
type HexId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
type Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$", max_length=64)]


def _unique_fields(fields: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(fields)
    if len(result) != len(fields):
        raise ValueError("Duplicate field")
    return result


def validate_resource_identity(kind: str, key: str) -> None:
    resource = json.loads(key, object_pairs_hook=_unique_fields)
    canonical = json.dumps(resource, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if not isinstance(resource, dict) or resource.get("kind") != kind or canonical != key:
        raise ValueError("Invalid resource identity")


class _Legacy(Model):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")


class _Explicit(_Legacy):
    group_instance_id: HexId
    resource_kind: Name
    resource_key: Annotated[str, Field(max_length=2048)]
    action: Name

    def row(self) -> tuple[str, ...]:
        validate_resource_identity(self.resource_kind, self.resource_key)
        return "group", self.group_instance_id, self.resource_kind, self.resource_key, self.action


class _Capability(_Legacy):
    connector_id: str
    capability_kind: Literal["tool", "resource", "resource_template", "prompt"]
    capability_key: str

    @field_validator("connector_id", "capability_key")
    @classmethod
    def _nonblank(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("Invalid capability identity")
        return value

    def identity(self) -> tuple[str, str, str]:
        return self.connector_id, self.capability_kind, self.capability_key


class _GroupCapability(_Capability):
    group_id: str
    grant_id: HexId


class _Direct(_Legacy):
    capabilities: list[_Capability]

    @field_validator("capabilities")
    @classmethod
    def _exact(cls, refs: list[_Capability]) -> list[_Capability]:
        if len(set(refs)) != len(refs):
            raise ValueError("Duplicate capability")
        if any("*" in ref.connector_id or "*" in ref.capability_key for ref in refs):
            raise ValueError("Wildcard capability")
        return refs


class _Agent(_Legacy):
    agent_id: HexId
    revision: PositiveInt
    direct: str
    removed: Literal[0, 1, False, True]


def upgraded_grants(
    explicit: StoredRows, groups: StoredRows, agents: StoredRows
) -> dict[GrantTable, GrantRows]:
    try:
        resources: GrantRows = [_Explicit.model_validate(row).row() for row in explicit]
        capabilities: GrantRows = []
        revisions: GrantRows = []
        for record in groups:
            group = _GroupCapability.model_validate(record)
            capabilities.append(("group", group.group_id, *group.identity(), group.grant_id))
        for record in agents:
            agent = _Agent.model_validate(record)
            if agent.removed:
                continue
            document = json.loads(agent.direct, object_pairs_hook=_unique_fields)
            direct = _Direct.model_validate(document)
            revisions.append(("agent", agent.agent_id, agent.revision))
            capabilities.extend(
                ("agent", agent.agent_id, *ref.identity(), uuid4().hex)
                for ref in direct.capabilities
            )
        if len({row[-1] for row in capabilities}) != len(capabilities):
            raise ValueError("Duplicate grant ID")
        return {EXPLICIT: resources, CAPABILITIES: capabilities, REVISIONS: revisions}
    except (ValueError, TypeError, RecursionError):
        raise PersistenceStartupError("Invalid legacy grant identity or assignment") from None


def verify_grants(expected: GrantRows, actual: GrantRows) -> None:
    if len(expected) != len(actual) or set(expected) != set(actual):
        raise PersistenceStartupError("Incomplete grant target migration")
