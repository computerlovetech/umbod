import pytest
from pydantic import ValidationError

from umbod.rest.personal_access_tokens.models import (
    CreatePersonalAccessToken,
    CreatedPersonalAccessToken,
)


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", ""),
        ("name", " "),
        ("name", "x" * 257),
        ("expires_at", "2030-01-01T00:00:00"),
        ("expires_at", "never"),
    ],
    ids=["empty", "blank", "oversized", "naive", "malformed"],
)
def test_creation_rejects_invalid_name_or_expiration(field: str, value: str) -> None:
    payload = {"name": "collector", "expires_at": None, "permissions": {"telemetry": "write"}}
    with pytest.raises(ValidationError) as error:
        CreatePersonalAccessToken.model_validate(payload | {field: value})
    assert {issue["loc"][0] for issue in error.value.errors()} == {field}


@pytest.mark.parametrize(
    "permissions",
    [
        {},
        None,
        [],
        {"unknown": "write"},
        {"telemetry": "read"},
        {"telemetry": "admin"},
        {"telemetry": "unknown"},
        {"telemetry": "*"},
        {"telemetry": ["write"]},
        {"*": "write"},
        {"/api/telemetry/v1/traces": "write"},
        {"https://example.test/api": "write"},
        {"telemetry": "write", "admin": "write"},
    ],
)
def test_creation_rejects_unsupported_permissions(permissions: object) -> None:
    with pytest.raises(ValidationError) as error:
        CreatePersonalAccessToken.model_validate(
            {"name": "collector", "expires_at": None, "permissions": permissions}
        )
    assert {issue["loc"][0] for issue in error.value.errors()} == {"permissions"}


def test_created_token_masks_secret_in_repr() -> None:
    created = CreatedPersonalAccessToken.model_validate({
        "metadata": {
            "token_id": "a" * 32,
            "owner": {"issuer": "issuer", "subject": "alice"},
            "name": "collector",
            "audience": "telemetry",
            "scopes": ["telemetry:write"],
            "created_at": "2026-01-01T00:00:00Z",
            "expires_at": None,
            "status": "active",
        },
        "token": "issued-secret",
    })
    assert created.token == "issued-secret"
    assert created.token not in repr(created)
