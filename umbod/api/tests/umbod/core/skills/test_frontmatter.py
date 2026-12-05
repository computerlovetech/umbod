import pytest
from pydantic import ValidationError

from umbod.core.skills import Skill


@pytest.mark.parametrize(
    "document",
    [
        b"---\nname: triage\ndescription: Triage issues.\n---",
        b"---\nname: triage\ndescription: Triage issues.\non: support\n---",
        b"\xef\xbb\xbf---\r\ndescription: >-\r\n  Triage\r\n  issues.\r\n"
        b"name: 'triage'\r\nmetadata:\r\n  audience: support\r\n--- \r\n"
        b"# Triage\r\n---\r\nname: not-frontmatter\r\n",
    ],
)
def test_matching_frontmatter_preserves_the_document(document: bytes) -> None:
    skill = Skill(
        name="triage", description="Triage issues.", skill_md=document, files=()
    )

    assert skill.skill_md == document


def test_indented_delimiter_is_part_of_a_multiline_description() -> None:
    skill = Skill(
        name="triage",
        description="Triage\n---\nissues.",
        skill_md=b"---\nname: triage\ndescription: |-\n  Triage\n  ---\n  issues.\n---\n",
        files=(),
    )

    assert skill.description == "Triage\n---\nissues."


def test_matching_frontmatter_accepts_name_and_description_at_the_length_limits() -> (
    None
):
    name = "n" * 64
    description = "d" * 1024
    document = f"---\nname: {name}\ndescription: {description}\n---\n".encode()

    assert (
        Skill(name=name, description=description, skill_md=document, files=()).skill_md
        == document
    )


@pytest.mark.parametrize(
    ("document", "reason"),
    [
        (b"", "must start"),
        (b"# Triage\n---\nname: triage\n---", "must start"),
        (b"---\nname: triage\n", "must end"),
        (b"---\nname: [triage\n---", "SKILL.md frontmatter must be valid YAML"),
        (
            b'---\nname: triage\ndescription: "\\U00110000"\n---',
            "SKILL.md frontmatter must be valid YAML",
        ),
        (b"---\rname: triage\rdescription: Triage issues.\r---", "must start"),
        (b"---\n---", "YAML mapping"),
        (b"---\n- name: triage\n---", "YAML mapping"),
        (b"---\nmetadata:\n  name: triage\n---", "name must be a nonblank string"),
        (b"---\nname: triage\n---", "description must be a nonblank string"),
        (b"---\nname: triage\nname: triage\n---", "keys must be unique"),
        (
            b"---\n<<: {name: triage, description: Triage issues.}\n---",
            "must not use YAML merge keys",
        ),
        (b"---\nname: true\n---", "name must be a nonblank string"),
        (
            b"---\nname: triage\ndescription: 42\n---",
            "description must be a nonblank string",
        ),
        (
            b"---\nname: triage\ndescription: ' '\n---",
            "description must be a nonblank string",
        ),
        (
            b"---\nname: !!python/object/name triage\n---",
            "must not contain Python-specific YAML tags",
        ),
        (
            b"---\nname: triage\ndescription: Triage issues.\nmetadata:\n  custom: !!python/object/name triage\n---",
            "must not contain Python-specific YAML tags",
        ),
        (b"---\nname: another\ndescription: Triage issues.\n---", "name must match"),
        (
            b"---\nname: triage\ndescription: 'Triage issues. '\n---",
            "description must match",
        ),
    ],
)
def test_invalid_frontmatter_is_rejected(document: bytes, reason: str) -> None:
    with pytest.raises(ValidationError, match=reason):
        Skill(name="triage", description="Triage issues.", skill_md=document, files=())
