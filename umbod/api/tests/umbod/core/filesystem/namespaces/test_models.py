import pytest
from pydantic import ValidationError

from umbod.core.filesystem.namespaces import CreateSharedNamespace


@pytest.mark.parametrize("groups", [
    pytest.param([], id="independent"),
    pytest.param([{"group_id": "unknown", "access": "read"}], id="group-existence-is-policy"),
])
def test_create_accepts_valid_namespace_definition(groups: list[dict[str, str]]) -> None:
    body = {"name": "Shared", "groups": groups}
    assert CreateSharedNamespace.model_validate(body).model_dump(exclude_unset=True) == body


@pytest.mark.parametrize("body,errors", [
    pytest.param({}, {("name",): "missing", ("groups",): "missing"}, id="empty"),
    pytest.param({"name": "Shared"}, {("groups",): "missing"}, id="missing-groups"),
    pytest.param({"groups": []}, {("name",): "missing"}, id="missing-name"),
    pytest.param({"name": " ", "groups": []}, {("name",): "value_error"}, id="blank"),
    pytest.param({"name": "../unsafe", "groups": []}, {("name",): "value_error"}, id="unsafe"),
    pytest.param({"name": "x" * 256, "groups": []}, {("name",): "string_too_long"}, id="too-long"),
    pytest.param({"name": "Shared", "groups": [], "issuer": "client"}, {("issuer",): "extra_forbidden"}, id="issuer"),
    pytest.param({"name": "Shared", "groups": [], "owner": "admin"}, {("owner",): "extra_forbidden"}, id="owner"),
    pytest.param(
        {"name": "Shared", "groups": [{"group_id": "unknown", "access": "write"}]},
        {("groups", 0, "access"): "literal_error"}, id="unsupported-access",
    ),
    pytest.param(
        {"name": "Shared", "groups": [{"group_id": "unknown", "access": "read"}, {"group_id": "unknown", "access": "read_write"}]},
        {(): "value_error"}, id="duplicate-group",
    ),
])
def test_create_rejects_invalid_namespace_definition(
    body: dict[str, object], errors: dict[tuple[str | int, ...], str],
) -> None:
    with pytest.raises(ValidationError) as rejected:
        CreateSharedNamespace.model_validate(body)

    assert {error["loc"]: error["type"] for error in rejected.value.errors()} == errors
