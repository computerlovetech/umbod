import pytest
from pydantic import ValidationError

from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthSettings


@pytest.mark.parametrize("scopes", [
    [""], ["read write"], ["read", "read"], ["read\twrite"], ['quote"'], ["back\\slash"], ["é"],
    ["x" * 257], [f"scope{index}" for index in range(65)], [f"scope{index}" + "x" * 230 for index in range(32)],
])
def test_invalid_scope_policies_are_rejected(scopes: list[str]) -> None:
    with pytest.raises(ValidationError) as error:
        PersonalOAuthSettings.model_validate({"requested_scopes": scopes, "client": {"kind": "dynamic_public"}})
    assert error.value.errors()[0]["loc"][0] == "requested_scopes"
