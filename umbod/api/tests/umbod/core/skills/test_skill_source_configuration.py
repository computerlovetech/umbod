import pytest
from pydantic import TypeAdapter, ValidationError

from umbod.core.skills.configuration import ConfigurationVersion, SkillSourceDefinition

DEFINITION = TypeAdapter(SkillSourceDefinition)
VERSION = TypeAdapter(ConfigurationVersion)
GITHUB = ("github",)
CONFIG = (*GITHUB, "config")
ACCESS = (*CONFIG, "access")
CONNECTION_ID = (*ACCESS, "github_app", "connection_id")


def _source(**config: object) -> dict[str, object]:
    return {
        "name": "  Team Skills  ",
        "type": "github",
        "config": {
            "repository_url": "HTTPS://GitHub.COM/TeamName/SkillRepo/",
            "ref": "main",
            "directory": ".",
            "access": {"type": "public"},
            **config,
        },
    }


@pytest.mark.parametrize(
    "access,ref,directory",
    [
        pytest.param({"type": "public"}, "a", ".", id="public-root-minimum"),
        pytest.param(
            {"type": "github_app", "connection_id": "A"},
            "release/Stable",
            "team/Skills",
            id="app-minimum-id-nested",
        ),
        pytest.param(
            {"type": "github_app", "connection_id": "A" * 62 + "_-"},
            "r" * 255,
            "d" * 1024,
            id="app-maximum-lengths",
        ),
    ],
)
def test_definition_normalizes_only_name_and_repository_url(
    access: dict[str, str], ref: str, directory: str
) -> None:
    source = _source(access=access, ref=ref, directory=directory)

    definition = DEFINITION.validate_python(source)

    assert definition.name == "Team Skills"
    assert definition.config.repository_url == "https://github.com/TeamName/SkillRepo"
    assert definition.config.access.model_dump() == access
    assert definition.config.ref == ref
    assert definition.config.directory == directory


@pytest.mark.parametrize(
    "source,location,code",
    [
        pytest.param(
            _source() | {"type": "unknown"}, (), "union_tag_invalid", id="source-type"
        ),
        pytest.param(
            _source(access={"type": "unknown"}), ACCESS, "union_tag_invalid", id="access-type"
        ),
        pytest.param(
            _source(repository_url="https://private-probe@github.com/owner/repo"),
            (*CONFIG, "repository_url"), "value_error", id="credentials",
        ),
        pytest.param(
            _source(repository_url="https://github.com@outside.invalid/team/private-value"),
            (*CONFIG, "repository_url"), "value_error", id="misleading-host",
        ),
        pytest.param(
            _source(repository_url="https://github.com/owner/repo.git"),
            (*CONFIG, "repository_url"), "value_error", id="git-suffix",
        ),
        pytest.param(
            _source(directory="../private-value"),
            (*CONFIG, "directory"), "value_error", id="parent-directory",
        ),
        pytest.param(
            _source(ref="private-value..main"), (*CONFIG, "ref"), "value_error", id="ref-range"
        ),
        pytest.param(
            _source() | {"supported_operations": ["private-value"]},
            (*GITHUB, "supported_operations"), "extra_forbidden", id="operations",
        ),
        pytest.param(
            _source() | {"skills": [{"content": "private-value"}]},
            (*GITHUB, "skills"), "extra_forbidden", id="inline-skills",
        ),
        pytest.param(
            _source(configuration_schema="private-value"),
            (*CONFIG, "configuration_schema"), "extra_forbidden", id="schema",
        ),
        pytest.param(
            _source(token="private-probe"), (*CONFIG, "token"), "extra_forbidden", id="token"
        ),
        pytest.param(
            _source(ref=""), (*CONFIG, "ref"), "string_too_short", id="empty-ref"
        ),
        pytest.param(
            _source(ref="r" * 256), (*CONFIG, "ref"), "string_too_long", id="long-ref"
        ),
        pytest.param(
            _source(directory=""), (*CONFIG, "directory"), "string_too_short", id="empty-directory"
        ),
        pytest.param(
            _source(directory="d" * 1025), (*CONFIG, "directory"), "string_too_long", id="long-directory"
        ),
        pytest.param(
            _source(access={"type": "github_app"}), CONNECTION_ID, "missing", id="missing-id"
        ),
        pytest.param(
            _source(access={"type": "github_app", "connection_id": "-app"}),
            CONNECTION_ID, "string_pattern_mismatch", id="leading-punctuation",
        ),
        pytest.param(
            _source(access={"type": "github_app", "connection_id": "a" * 65}),
            CONNECTION_ID, "string_pattern_mismatch", id="long-id",
        ),
    ],
)
def test_invalid_definition_reports_only_the_offending_field(
    source: dict[str, object], location: tuple[str, ...], code: str
) -> None:
    with pytest.raises(ValidationError) as error:
        DEFINITION.validate_python(source)

    assert [(e["loc"], e["type"]) for e in error.value.errors()] == [(location, code)]


@pytest.mark.parametrize(
    "access",
    [
        pytest.param({"type": "public"}, id="public"),
        pytest.param({"type": "github_app", "connection_id": "app"}, id="github-app"),
    ],
)
@pytest.mark.parametrize("key", ["private-key", "private_key"])
def test_access_rejects_embedded_private_keys(access: dict[str, str], key: str) -> None:
    source = _source(access={**access, key: "private-value"})

    with pytest.raises(ValidationError) as error:
        DEFINITION.validate_python(source)

    assert [(e["loc"], e["type"]) for e in error.value.errors()] == [
        ((*ACCESS, access["type"], key), "extra_forbidden")
    ]


@pytest.mark.parametrize("version", [1, 2**63 - 1], ids=["minimum", "maximum"])
def test_configuration_version_preserves_integer_bounds(version: int) -> None:
    validated = VERSION.validate_python(version)

    assert type(validated) is int
    assert validated == version


@pytest.mark.parametrize(
    "version,code",
    [
        pytest.param(True, "int_type", id="boolean"),
        pytest.param("1", "int_type", id="string"),
        pytest.param(1.0, "int_type", id="float"),
        pytest.param(0, "greater_than_equal", id="zero"),
        pytest.param(2**63, "less_than_equal", id="overflow"),
    ],
)
def test_configuration_version_rejects_invalid_values(version: object, code: str) -> None:
    with pytest.raises(ValidationError) as error:
        VERSION.validate_python(version)

    assert [(e["loc"], e["type"]) for e in error.value.errors()] == [((), code)]
