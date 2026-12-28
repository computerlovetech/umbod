import pytest
from pydantic import ValidationError

from umbod.rest.connectors.downstream_mcp.personal_tools import ActivatePersonalToolsRequest


@pytest.mark.parametrize(("field", "invalid"), [
    ("capability_key", ""), ("fingerprint", "not-a-fingerprint"), ("activation_status", "unknown"),
    ("client_secret", "invalid-tool-secret-never-reflected"),
])
def test_activation_rejects_invalid_operation_fields(field: str, invalid: str) -> None:
    operation = {"capability_key": "lookup", "fingerprint": "a" * 64, "activation_status": "enabled"}
    with pytest.raises(ValidationError) as error:
        ActivatePersonalToolsRequest.model_validate({
            "expected_revision": "unconfigured", "operations": [{**operation, field: invalid}],
        })
    assert error.value.errors()[0]["loc"] == ("operations", 0, field)
