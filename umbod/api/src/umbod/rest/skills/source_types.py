from typing import Literal

from pydantic import ConfigDict, Field, PositiveInt

from umbod.proxies import Model


class Descriptor(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")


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


class GitHubSourceType(Descriptor):
    type: Literal["github"]
    supported_operations: tuple[Literal["validate", "create", "replace", "delete", "sync"], ...]
    configuration_schema: ObjectSchema[GitHubConfigProperties]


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
SKILL_SOURCE_TYPES = SkillSourceTypeList(
    items=(
        GitHubSourceType(
            type="github",
            supported_operations=("validate", "create", "replace", "delete", "sync"),
            configuration_schema=_GITHUB_CONFIG,
        ),
    )
)
