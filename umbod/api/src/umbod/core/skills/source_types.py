from collections.abc import Awaitable, Callable, Hashable
from dataclasses import dataclass
from typing import Literal, Protocol, TypeGuard, get_args

from pydantic import ConfigDict, Field, PositiveInt

from umbod.proxies import Model

from .configuration import GitHubSourceDefinition
from .ports import SkillSourceAccessChecker, SourceDefinition
from .sources import SkillSourceReadFailure


class Descriptor(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", serialize_by_alias=True)


class ObjectSchema[Properties: Descriptor](Descriptor):
    type: Literal["object"]
    additional_properties: Literal[False] = Field(serialization_alias="additionalProperties")
    required: tuple[str, ...]
    properties: Properties


class RepositoryUrlSchema(Descriptor):
    type: Literal["string"]
    format: Literal["uri"]
    max_length: PositiveInt = Field(serialization_alias="maxLength")
    description: str


class BoundedStringSchema(Descriptor):
    type: Literal["string"]
    min_length: PositiveInt = Field(serialization_alias="minLength")
    max_length: PositiveInt = Field(serialization_alias="maxLength")


class ConnectionIdSchema(Descriptor):
    type: Literal["string"]
    pattern: str


class AccessTypeSchema(Descriptor):
    type: Literal["string"]
    const: Literal["public", "github_app"]


class PublicAccessProperties(Descriptor):
    type: AccessTypeSchema


class GitHubAppAccessProperties(Descriptor):
    type: AccessTypeSchema
    connection_id: ConnectionIdSchema


class RepositoryAccessSchema(Descriptor):
    one_of: tuple[
        ObjectSchema[PublicAccessProperties], ObjectSchema[GitHubAppAccessProperties]
    ] = Field(serialization_alias="oneOf")


class GitHubConfigProperties(Descriptor):
    repository_url: RepositoryUrlSchema
    ref: BoundedStringSchema
    directory: BoundedStringSchema
    access: RepositoryAccessSchema


class SourceType[Properties: Descriptor](Descriptor):
    type: str
    supported_operations: tuple[Literal["validate", "create", "replace", "delete", "sync"], ...]
    configuration_schema: ObjectSchema[Properties]


class GitHubSourceType(SourceType[GitHubConfigProperties]):
    type: Literal["github"]


class SkillSourceTypeList(Descriptor):
    items: tuple[GitHubSourceType, ...]


_PUBLIC_ACCESS = ObjectSchema[PublicAccessProperties](
    type="object",
    additional_properties=False,
    required=("type",),
    properties=PublicAccessProperties(type=AccessTypeSchema(type="string", const="public")),
)
_APP_ACCESS = ObjectSchema[GitHubAppAccessProperties](
    type="object",
    additional_properties=False,
    required=("type", "connection_id"),
    properties=GitHubAppAccessProperties(
        type=AccessTypeSchema(type="string", const="github_app"),
        connection_id=ConnectionIdSchema(type="string", pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"),
    ),
)
_GITHUB_CONFIG = ObjectSchema[GitHubConfigProperties](
    type="object",
    additional_properties=False,
    required=("repository_url", "ref", "directory", "access"),
    properties=GitHubConfigProperties(
        repository_url=RepositoryUrlSchema(
            type="string",
            format="uri",
            max_length=256,
            description="HTTPS github.com repository URL, without a .git suffix.",
        ),
        ref=BoundedStringSchema(type="string", min_length=1, max_length=255),
        directory=BoundedStringSchema(type="string", min_length=1, max_length=1024),
        access=RepositoryAccessSchema(one_of=(_PUBLIC_ACCESS, _APP_ACCESS)),
    ),
)


type AccessResult = Literal[True] | SkillSourceReadFailure


class SourceStrategy[Checker, Kind: SourceType](Protocol):
    @property
    def descriptor(self) -> Kind: ...

    async def verify_access(self, source: SourceDefinition, checker: Checker) -> AccessResult: ...

    def selector(self, source: SourceDefinition) -> Hashable: ...


@dataclass(frozen=True, slots=True)
class SourceRegistration[Definition: Model, Checker, Kind: SourceType]:
    descriptor: Kind
    definition: type[Definition]
    verify: Callable[[Definition, Checker], Awaitable[AccessResult]]
    grant_selector: Callable[[Definition], Hashable]

    def __post_init__(self) -> None:
        fields = self.definition.model_fields
        if get_args(fields["type"].annotation) != (self.descriptor.type,):
            raise ValueError("Source descriptor does not match definition type")
        config = fields["config"].annotation
        properties = self.descriptor.configuration_schema.properties
        if not isinstance(config, type) or not issubclass(config, Model):
            raise ValueError("Source configuration must be a typed model")
        if config.model_fields.keys() != type(properties).model_fields.keys():
            raise ValueError("Source descriptor does not match configuration fields")

    def _matches(self, source: SourceDefinition) -> TypeGuard[Definition]:
        return (
            type(source) is self.definition
            and source.type == self.descriptor.type
            and type(source.config) is self.definition.model_fields["config"].annotation
        )

    async def verify_access(
        self, source: SourceDefinition, checker: Checker
    ) -> AccessResult:
        if not self._matches(source):
            return SkillSourceReadFailure.UNSUPPORTED_ACCESS
        return await self.verify(source, checker)

    def selector(self, source: SourceDefinition) -> Hashable:
        if not self._matches(source):
            raise ValueError("Source definition does not match registration")
        return self.grant_selector(source)


@dataclass(frozen=True, slots=True)
class SourceRegistry[Checker, Kind: SourceType]:
    registrations: tuple[SourceStrategy[Checker, Kind], ...]

    def __post_init__(self) -> None:
        if not isinstance(self.registrations, tuple):
            raise TypeError("Source registrations must be immutable")
        if len({item.type for item in self.descriptors}) != len(self.registrations):
            raise ValueError("Duplicate skill source type")

    @property
    def descriptors(self) -> tuple[Kind, ...]:
        return tuple(entry.descriptor for entry in self.registrations)

    async def verify_access(
        self, source: SourceDefinition, checker: Checker
    ) -> AccessResult:
        for entry in self.registrations:
            if source.type == entry.descriptor.type:
                return await entry.verify_access(source, checker)
        return SkillSourceReadFailure.UNSUPPORTED_ACCESS

    def invalidates_grants(
        self, previous: SourceDefinition, replacement: SourceDefinition
    ) -> bool:
        for entry in self.registrations:
            if previous.type == replacement.type == entry.descriptor.type:
                return entry.selector(previous) != entry.selector(replacement)
        raise ValueError("Unregistered or changed source type")


async def _verify_github(
    source: GitHubSourceDefinition, checker: SkillSourceAccessChecker
) -> AccessResult:
    return await checker.verify_access(source.config)


def _github_selector(source: GitHubSourceDefinition) -> tuple[str, str, str]:
    config = source.config
    return config.repository_url, config.ref, config.directory


GITHUB_SOURCE = SourceRegistration(
    descriptor=GitHubSourceType(
        type="github",
        supported_operations=("validate", "create", "replace", "delete", "sync"),
        configuration_schema=_GITHUB_CONFIG,
    ),
    definition=GitHubSourceDefinition,
    verify=_verify_github,
    grant_selector=_github_selector,
)
SOURCE_REGISTRY: SourceRegistry[SkillSourceAccessChecker, GitHubSourceType] = SourceRegistry(
    registrations=(GITHUB_SOURCE,)
)
SKILL_SOURCE_TYPES = SkillSourceTypeList(items=SOURCE_REGISTRY.descriptors)
