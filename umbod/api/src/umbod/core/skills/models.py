from pathlib import PurePosixPath
from typing import Annotated, Self

from pydantic import (
    BeforeValidator,
    ConfigDict,
    StrictBytes,
    StrictStr,
    StringConstraints,
    field_validator,
    model_validator,
)

from umbod.proxies import Model

from .frontmatter import read_skill_frontmatter


SkillName = Annotated[
    str,
    StringConstraints(strict=True, max_length=64, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$"),
]
SkillDescription = Annotated[
    str, StringConstraints(strict=True, max_length=1024, pattern=r"\S")
]


def require_file_bytes(value: object) -> bytes:
    if not isinstance(value, bytes):
        raise ValueError("Skill content must be bytes")
    return value


SkillContent = Annotated[StrictBytes, BeforeValidator(require_file_bytes)]


class SkillFile(Model):
    model_config = ConfigDict(
        frozen=True, extra="forbid", revalidate_instances="always"
    )

    path: StrictStr
    content: SkillContent

    @field_validator("path")
    @classmethod
    def validate_relative_path(cls, path: str) -> str:
        parts = path.split("/")
        if any(part in {"", ".", ".."} for part in parts) or any(
            character in path for character in ("\\", ":", "\x00")
        ):
            raise ValueError("Skill files require a relative path within the skill")
        return path


class Skill(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: SkillName
    description: SkillDescription
    skill_md: SkillContent
    files: tuple[SkillFile, ...]

    @model_validator(mode="after")
    def validate_entrypoint_metadata(self) -> Self:
        name, description = read_skill_frontmatter(self.skill_md)
        if name != self.name:
            raise ValueError("SKILL.md frontmatter name must match the skill name")
        if description != self.description:
            raise ValueError(
                "SKILL.md frontmatter description must match the skill description"
            )
        return self

    @field_validator("files")
    @classmethod
    def validate_file_paths(cls, files: tuple[SkillFile, ...]) -> tuple[SkillFile, ...]:
        paths = {PurePosixPath(file.path) for file in files}
        entrypoint = PurePosixPath("SKILL.md")
        if len(paths) != len(files) or entrypoint in paths:
            raise ValueError(
                "Skill file paths must be unique and cannot replace SKILL.md"
            )

        paths.add(entrypoint)
        if any(parent in paths for path in paths for parent in path.parents):
            raise ValueError(
                "A skill file cannot be a directory for another skill file"
            )
        return files
