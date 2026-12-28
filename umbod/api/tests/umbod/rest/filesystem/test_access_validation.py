import pytest
from pydantic import ValidationError

from umbod.rest.filesystem.sharing import ReplaceNodeAccessRequest


@pytest.mark.parametrize("principal_type", ["user", "group"])
def test_access_rejects_obsolete_user_or_group_grants(principal_type: str) -> None:
    with pytest.raises(ValidationError) as rejected:
        ReplaceNodeAccessRequest.model_validate({"grants": [{
            "principal": {"type": principal_type, "issuer": "issuer", "id": "recipient"},
            "permissions": ["discover", "read"],
        }]})
    errors = {(error["loc"], error["type"]) for error in rejected.value.errors()}
    assert (("grants", 0, "principal"), "extra_forbidden") in errors
    assert (("grants", 0, "recipient"), "missing") in errors


@pytest.mark.parametrize("field,value,error_type", [
    ("inherited", True, "extra_forbidden"),
    ("owner", "mallory", "extra_forbidden"),
    ("recursive", "true", "bool_type"),
])
def test_access_design_rejects_uncontracted_authority_fields(field: str, value: object, error_type: str) -> None:
    with pytest.raises(ValidationError) as rejected:
        ReplaceNodeAccessRequest.model_validate({"grants": [{
            "recipient": {"type": "group", "group_id": "team"},
            "permissions": ["read"], field: value,
        }]})
    (error,) = rejected.value.errors()
    assert error["loc"] == ("grants", 0, field)
    assert error["type"] == error_type


def test_recursive_scope_is_not_a_request_field() -> None:
    grant = {"recipient": {"type": "group", "group_id": "team"}, "permissions": ["read"]}
    with pytest.raises(ValidationError) as rejected:
        ReplaceNodeAccessRequest.model_validate({"grants": [grant], "recursive": True})
    (error,) = rejected.value.errors()
    assert error["loc"] == ("recursive",)
    assert error["type"] == "extra_forbidden"


def test_recursive_scope_is_not_a_recipient_field() -> None:
    with pytest.raises(ValidationError) as rejected:
        ReplaceNodeAccessRequest.model_validate({"grants": [{
            "recipient": {"type": "group", "group_id": "team", "recursive": True},
            "permissions": ["read"],
        }]})
    (error,) = rejected.value.errors()
    assert error["loc"][:3] == ("grants", 0, "recipient")
    assert error["loc"][-1] == "recursive"
    assert error["type"] == "extra_forbidden"
