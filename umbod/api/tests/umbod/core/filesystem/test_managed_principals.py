from uuid import uuid4

import pytest
from pydantic import ValidationError

from umbod.core.filesystem.group_policy import canonical_grants
from umbod.core.filesystem.models import AccessGrant, Ownership, Permission, Principal, PrincipalType, managed_principal, managed_target
from umbod.core.filesystem.stores.schema import GRANT_PAYLOAD
from umbod.core.group_grants.models import GrantTarget


def test_managed_identity_round_trips_exactly_as_typed_owner() -> None:
    target = GrantTarget(kind="worker_1", target_id="a" * 32)
    principal = managed_principal(target, " Exact Issuer ")
    assert principal == Principal(type=PrincipalType.MANAGED, issuer=" Exact Issuer ", id=f"worker_1:{target.target_id}")
    assert managed_target(principal) == target
    ownership = Ownership(node_id=uuid4(), owner=principal)
    assert Ownership.model_validate_json(ownership.model_dump_json()).owner == principal
    with pytest.raises(ValueError, match="Invalid managed principal"):
        managed_target(Principal(type=PrincipalType.USER, issuer=principal.issuer, id=principal.id))


@pytest.mark.parametrize("identifier", [
    "worker", "worker:" + "A" * 32, "Worker:" + "a" * 32, "worker:" + "a" * 32 + ":",
    "worker:aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
])
def test_managed_identity_never_normalizes_malformed_ids(identifier: str) -> None:
    principal = Principal(type=PrincipalType.MANAGED, issuer="local", id=identifier)
    with pytest.raises(ValueError, match="Invalid managed principal"):
        managed_target(principal)
    with pytest.raises(ValidationError, match="Invalid managed principal"):
        Ownership(node_id=uuid4(), owner=principal)


@pytest.mark.parametrize("recursive", [1, "yes"])
def test_managed_grant_never_coerces_a_malformed_recursive_flag(recursive: int | str) -> None:
    principal = managed_principal(GrantTarget(kind="worker", target_id="a" * 32), "issuer")
    with pytest.raises(ValidationError, match="recursive"):
        AccessGrant.model_validate({
            "node_id": str(uuid4()), "principal": principal.model_dump(mode="json"),
            "permissions": ["discover"], "recursive": recursive,
        })


def _managed_grant(rights: set[Permission]) -> AccessGrant:
    return AccessGrant(
        node_id=uuid4(), principal=managed_principal(GrantTarget(kind="worker", target_id="a" * 32), "issuer"),
        permissions=rights, recursive=True,
    )


@pytest.mark.parametrize("rights", [set(Permission), {Permission.DELETE}, {Permission.SHARE}, {Permission.READ}])
def test_native_version_survives_round_trip_and_affects_revision_evidence(rights: set[Permission]) -> None:
    grant = _managed_grant(rights)
    encoded = GRANT_PAYLOAD.codec.encode(grant)
    assert isinstance(encoded, dict) and encoded["rights_version"] == "v2"
    assert GRANT_PAYLOAD.codec.decode(encoded) == grant
    assert grant.supported
    del encoded["rights_version"]
    historical = GRANT_PAYLOAD.codec.decode(encoded)
    assert historical.supported == rights.isdisjoint({Permission.DELETE, Permission.SHARE})
    assert AccessGrant.model_validate_json(historical.model_dump_json()) == historical
    restored = GRANT_PAYLOAD.codec.encode(historical)
    assert isinstance(restored, dict) and "rights_version" not in restored
    assert GRANT_PAYLOAD.codec.decode(restored) == historical
    assert canonical_grants([historical]) != canonical_grants([grant])


@pytest.mark.parametrize("invalid", ["issuer", "id", "permissions"])
def test_invalid_managed_grant_is_never_promoted_to_current_rights(invalid: str) -> None:
    payload = _managed_grant({Permission.DISCOVER}).model_dump(mode="json")
    if invalid == "permissions":
        payload["permissions"] = []
    else:
        payload["principal"][invalid] = ""
    with pytest.raises(ValidationError, match="Invalid versioned managed grant"):
        GRANT_PAYLOAD.codec.decode(payload)
    del payload["rights_version"]
    assert not GRANT_PAYLOAD.codec.decode(payload).supported


@pytest.mark.parametrize("recipient", [PrincipalType.USER, PrincipalType.GROUP])
def test_native_user_and_group_grants_remain_unversioned(recipient: PrincipalType) -> None:
    principal = Principal(type=recipient, issuer="issuer", id="recipient")
    grant = AccessGrant(node_id=uuid4(), principal=principal, permissions=set(Permission), recursive=True)
    payload = GRANT_PAYLOAD.codec.encode(grant)
    assert isinstance(payload, dict) and "rights_version" not in payload
    assert GRANT_PAYLOAD.codec.decode(payload) == grant
    with pytest.raises(ValidationError, match="Invalid versioned managed grant"):
        GRANT_PAYLOAD.codec.decode({**payload, "rights_version": "v2"})


@pytest.mark.parametrize("field,value", [
    ("rights_version", 2), ("rights_version", None), ("rights_version", "v3"),
    ("recursive", 1), ("recursive", "true"), ("extra", True),
])
def test_malformed_stored_grants_fail_closed(field: str, value: object) -> None:
    payload = _managed_grant(set(Permission)).model_dump(mode="json")
    with pytest.raises(ValidationError, match=field):
        GRANT_PAYLOAD.codec.decode({**payload, field: value})
