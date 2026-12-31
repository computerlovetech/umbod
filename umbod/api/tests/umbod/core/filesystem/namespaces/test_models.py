import pytest
from pydantic import ValidationError

from umbod.core.filesystem.namespaces import CreateSharedNamespace, SaveSharedNamespace, SaveSharedNamespaceDescription


_CHANGE = {"group_id": " ops +/ ", "instance_id": "a" * 32, "access": "read"}


@pytest.mark.parametrize("body", [
    {"name": "Shared"},
    {"name": "Shared", "access_changes": []},
    {"name": "Shared", "access_changes": [_CHANGE]},
])
def test_create_accepts_valid_namespace_definition(body: dict[str, object]) -> None:
    assert CreateSharedNamespace.model_validate(body).model_dump(exclude_unset=True) == body


@pytest.mark.parametrize("body,errors", [
    ({}, {("name",): "missing"}),
    ({"name": "Shared", "groups": []}, {("groups",): "extra_forbidden"}),
    ({"name": " "}, {("name",): "value_error"}),
    ({"name": "../unsafe"}, {("name",): "value_error"}),
    ({"name": "x" * 256}, {("name",): "string_too_long"}),
    ({"name": "Shared", "issuer": "client"}, {("issuer",): "extra_forbidden"}),
    ({"name": "Shared", "owner": "admin"}, {("owner",): "extra_forbidden"}),
    ({"name": "Shared", "access_changes": None}, {("access_changes",): "list_type"}),
    ({"name": "Shared", "access_changes": [{**_CHANGE, "access": "write"}]}, {("access_changes", 0, "access"): "literal_error"}),
    ({"name": "Shared", "access_changes": [{**_CHANGE, "group_id": " "}]}, {("access_changes", 0, "group_id"): "value_error"}),
    ({"name": "Shared", "access_changes": [{**_CHANGE, "extra": True}]}, {("access_changes", 0, "extra"): "extra_forbidden"}),
    ({"name": "Shared", "access_changes": [{**_CHANGE, "instance_id": "A" * 32}]}, {("access_changes", 0, "instance_id"): "string_pattern_mismatch"}),
    ({"name": "Shared", "access_changes": [{"group_id": "ops", "access": "read"}]}, {("access_changes", 0, "instance_id"): "missing"}),
    ({"name": "Shared", "access_changes": [_CHANGE, {**_CHANGE, "instance_id": "b" * 32}]}, {(): "value_error"}),
])
def test_create_rejects_invalid_namespace_definition(
    body: dict[str, object], errors: dict[tuple[str | int, ...], str],
) -> None:
    with pytest.raises(ValidationError) as rejected:
        CreateSharedNamespace.model_validate(body)

    assert {error["loc"]: error["type"] for error in rejected.value.errors()} == errors


@pytest.mark.parametrize("revision", [True, "1", 1.0, 0])
def test_namespace_edits_require_strict_positive_revisions(revision: object) -> None:
    with pytest.raises(ValidationError) as policy:
        SaveSharedNamespace.model_validate({"name": "Shared", "expected_revision": revision})
    assert policy.value.errors()[0]["loc"] == ("expected_revision",)
    with pytest.raises(ValidationError) as root:
        SaveSharedNamespaceDescription.model_validate({
            "name": "Shared", "expected_revision": 1, "description": "", "expected_root_revision": revision,
        })
    assert root.value.errors()[0]["loc"] == ("expected_root_revision",)
