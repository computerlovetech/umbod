from uuid import UUID

import pytest
from pydantic import TypeAdapter, ValidationError

from umbod.core.administrator.models import SdkConnectorId
from umbod.core.identity.sdk import managed_id_from_permission_id, sdk_permission_id


_ID = UUID("1a82cf18-420a-47b6-bf5d-4cdeb9e0db74")


def test_sdk_permission_identity_round_trips_through_administration_and_domain() -> None:
    identity = sdk_permission_id(_ID)
    assert identity == f"sdk:{_ID}"
    assert TypeAdapter(SdkConnectorId).validate_python(identity) == identity
    assert managed_id_from_permission_id(identity) == _ID


@pytest.mark.parametrize("identity", (
    str(_ID), f"sdk:{_ID.hex}", f"sdk:{str(_ID).upper()}", f"sdk:{{{_ID}}}",
    f"sdk:{_ID}\n", f"SDK:{_ID}", "sdk:", "sdk:not-a-uuid",
))
def test_noncanonical_sdk_permission_identities_are_rejected(identity: str) -> None:
    with pytest.raises(ValueError, match="canonical SDK permission identity"):
        managed_id_from_permission_id(identity)
    with pytest.raises(ValidationError):
        TypeAdapter(SdkConnectorId).validate_python(identity)
