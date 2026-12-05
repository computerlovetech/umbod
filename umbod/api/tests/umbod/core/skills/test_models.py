import pytest
from pydantic import ValidationError

from umbod.core.skills import Skill, SkillFile


_SKILL_MD = b"---\nname: triage\ndescription: Triage issues.\n---\n"


@pytest.mark.parametrize(
    "name", ["", "Triage", "-triage", "triage-", "issue--triage", "x" * 65]
)
def test_skill_rejects_noncanonical_names(name: str) -> None:
    with pytest.raises(ValidationError, match="name"):
        Skill(name=name, description="Triage issues.", skill_md=_SKILL_MD, files=())


@pytest.mark.parametrize("description", [" \n", "x" * 1025])
def test_skill_rejects_invalid_descriptions(description: str) -> None:
    with pytest.raises(ValidationError, match="description"):
        Skill(name="triage", description=description, skill_md=_SKILL_MD, files=())


@pytest.mark.parametrize(
    ("document", "reason"), [(b"\xff", "UTF-8"), ("# Triage", "must be bytes")]
)
def test_skill_requires_utf8_document_bytes(document: object, reason: str) -> None:
    with pytest.raises(ValidationError, match=reason):
        Skill.model_validate(
            {
                "name": "triage",
                "description": "Triage issues.",
                "skill_md": document,
                "files": (),
            }
        )


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/guide.md",
        "refs/../guide.md",
        "./guide.md",
        "refs//guide.md",
        "refs/",
        "refs\\guide.md",
        "C:/guide.md",
        "refs/guide\x00.md",
    ],
)
def test_skill_file_rejects_nonportable_paths(path: str) -> None:
    with pytest.raises(ValidationError, match="relative path"):
        SkillFile(path=path, content=b"")


@pytest.mark.parametrize(
    "paths",
    [("SKILL.md",), ("SKILL.md/file",), ("asset", "asset"), ("asset", "asset/file")],
)
def test_skill_rejects_conflicting_file_paths(paths: tuple[str, ...]) -> None:
    files = tuple(SkillFile(path=path, content=b"") for path in paths)

    with pytest.raises(ValidationError, match="files"):
        Skill(
            name="triage",
            description="Triage issues.",
            skill_md=_SKILL_MD,
            files=files,
        )


def test_skill_revalidates_attachment_instances() -> None:
    attachment = SkillFile(path="guide.md", content=b"")
    unchecked = attachment.model_copy(update={"path": "../guide.md"})

    with pytest.raises(ValidationError, match="relative path"):
        Skill(
            name="triage",
            description="Triage issues.",
            skill_md=_SKILL_MD,
            files=(unchecked,),
        )


def test_skill_rejects_json_text_as_document_bytes() -> None:
    with pytest.raises(ValidationError, match="skill_md"):
        Skill.model_validate_json(
            '{"name":"triage","description":"Triage issues.","skill_md":"# Triage","files":[]}'
        )


def test_skill_file_rejects_json_text_as_attachment_bytes() -> None:
    with pytest.raises(ValidationError, match="content"):
        SkillFile.model_validate_json('{"path":"guide.md","content":"# Guide"}')


def test_skill_detaches_from_mutable_input_collection() -> None:
    attachment = SkillFile(path="assets/labels.bin", content=b"\x00\xff")
    files = [attachment]
    skill = Skill.model_validate(
        {
            "name": "triage",
            "description": "Triage issues.",
            "skill_md": _SKILL_MD,
            "files": files,
        }
    )
    files.clear()

    assert skill.files == (attachment,)
