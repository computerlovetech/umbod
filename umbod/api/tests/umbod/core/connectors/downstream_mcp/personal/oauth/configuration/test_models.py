import pytest
from pydantic import ValidationError

from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import (
    PersonalOAuthSettings,
    parse_oauth_scopes,
)


_SCOPES_AT_JOINED_LIMIT = tuple(str(index).zfill(240) for index in range(17))
_FIRST_TOKEN = ("requested_scopes", 0)
_POLICY = ("requested_scopes",)


@pytest.mark.parametrize(
    ("scopes", "location", "error_type"),
    [
        pytest.param([""], _FIRST_TOKEN, "string_too_short", id="empty-token"),
        pytest.param(["read write"], _FIRST_TOKEN, "value_error", id="embedded-space"),
        pytest.param(["read\twrite"], _FIRST_TOKEN, "value_error", id="embedded-tab"),
        pytest.param(['quote"'], _FIRST_TOKEN, "value_error", id="double-quote"),
        pytest.param(["back\\slash"], _FIRST_TOKEN, "value_error", id="backslash"),
        pytest.param(["é"], _FIRST_TOKEN, "value_error", id="non-ascii"),
        pytest.param(["x" * 257], _FIRST_TOKEN, "string_too_long", id="257-characters"),
        pytest.param(["read", "read"], _POLICY, "value_error", id="duplicate-token"),
        pytest.param([str(index) for index in range(65)], _POLICY, "too_long", id="65-tokens"),
        pytest.param(
            [*_SCOPES_AT_JOINED_LIMIT[:-1], _SCOPES_AT_JOINED_LIMIT[-1] + "x"],
            _POLICY,
            "value_error",
            id="4097-joined-characters",
        ),
    ],
)
def test_invalid_scope_policies_are_rejected(
    scopes: list[str], location: tuple[str | int, ...], error_type: str
) -> None:
    with pytest.raises(ValidationError) as error:
        PersonalOAuthSettings.model_validate({"requested_scopes": scopes, "client": {"kind": "dynamic_public"}})

    assert [(item["loc"], item["type"]) for item in error.value.errors()] == [(location, error_type)]


@pytest.mark.parametrize(
    "scopes",
    [
        pytest.param([], id="empty-policy"),
        pytest.param(["write", "read", "Read"], id="case-sensitive-order"),
        pytest.param(["x" * 256], id="256-characters"),
        pytest.param([str(index) for index in range(64)], id="64-tokens"),
        pytest.param(list(_SCOPES_AT_JOINED_LIMIT), id="4096-joined-characters"),
    ],
)
def test_settings_sort_scopes_without_mutating_input(scopes: list[str]) -> None:
    original = scopes.copy()

    settings = PersonalOAuthSettings.model_validate({"requested_scopes": scopes, "client": {"kind": "dynamic_public"}})

    assert settings.requested_scopes == tuple(sorted(original))
    assert scopes == original


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("", (), id="empty-text"),
        pytest.param("write read", ("read", "write"), id="single-space"),
    ],
)
def test_parse_oauth_scopes_returns_sorted_tokens(value: str, expected: tuple[str, ...]) -> None:
    assert parse_oauth_scopes(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("write  read", id="repeated-spaces"),
        pytest.param("write\tread", id="tab-separator"),
        pytest.param("read read", id="duplicate-token"),
    ],
)
def test_parse_oauth_scopes_rejects_invalid_text(value: str) -> None:
    with pytest.raises(ValidationError):
        parse_oauth_scopes(value)
