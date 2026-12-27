from uuid import uuid4

import pytest
from pydantic import ValidationError

from umbod.core.connectors.sdk.setup.schema import SetupRecord
from umbod.core.persistence import PydanticJsonCodec


@pytest.mark.parametrize("state", [
    {"kind": "pending", "targets": [], "configuration_generation": "initial", "configuration": {}},
    {"kind": "saved", "version": str(uuid4())},
])
def test_setup_records_without_complete_review_evidence_are_rejected(state: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        PydanticJsonCodec(SetupRecord).decode({
            "connector_id": str(uuid4()), "revision_id": str(uuid4()),
            "fingerprint": "original", "expires_at": 1234, "state": state,
        })
