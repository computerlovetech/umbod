import json

import pytest
from pydantic import ValidationError

from umbod.core.administrator.grants.patches import SkillGrantPatch

_SKILL = {"kind": "skill", "source_id": "25ca891d-879f-41a6-a101-00f0d42768b1", "name": "triage"}
_GRANT = {"operation": "grant", "resource": _SKILL, "action": "use"}


def test_skill_grant_patch_accepts_a_skill_grant() -> None:
    patch = SkillGrantPatch.model_validate_json(json.dumps(_GRANT))

    assert patch.model_dump(mode="json") == _GRANT


@pytest.mark.parametrize(
    ("override", "location", "error_type"),
    [
        pytest.param({"operation": "replace"}, ("operation",), "literal_error", id="replace-operation"),
        pytest.param({"action": "read"}, ("action",), "literal_error", id="read-action"),
        pytest.param(
            {"resource": {"kind": "connector", "connector_id": "connect"}},
            ("resource", "kind"), "literal_error", id="connector-resource",
        ),
        pytest.param(
            {"resource": {**_SKILL, "source_id": "private-value"}},
            ("resource", "source_id"), "uuid_parsing", id="invalid-source-uuid",
        ),
        pytest.param(
            {"resource": {**_SKILL, "name": 42}},
            ("resource", "name"), "string_type", id="numeric-skill-name",
        ),
        pytest.param(
            {"resource": {**_SKILL, "private-field": True}},
            ("resource", "private-field"), "extra_forbidden", id="extra-resource-field",
        ),
        pytest.param(
            {"private-field": "private-value"}, ("private-field",), "extra_forbidden", id="extra-command-field",
        ),
    ],
)
def test_skill_grant_patch_rejects_invalid_commands(
    override: dict[str, object], location: tuple[str, ...], error_type: str,
) -> None:
    with pytest.raises(ValidationError) as rejected:
        SkillGrantPatch.model_validate_json(json.dumps({**_GRANT, **override}))

    assert (location, error_type) in {(error["loc"], error["type"]) for error in rejected.value.errors()}
