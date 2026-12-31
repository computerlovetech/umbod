from uuid import uuid4

import pytest
from pydantic import ValidationError

from umbod.core.filesystem.authorization import PermissionDenied
from umbod.core.filesystem.authorization.binding import ManagedBinding, TransferAuthority
from umbod.core.filesystem.authorization.managed import ManagedFilesystemCaller
from umbod.core.filesystem.content.grants import DownloadGrants
from umbod.core.group_grants.registry import GrantTargetRegistry, ManagedCredential
from umbod.core.group_grants.models import GrantTarget


def _caller() -> ManagedFilesystemCaller:
    target = GrantTarget(kind="service", target_id=uuid4().hex)
    credential = ManagedCredential(target, uuid4().hex, "umbod:mcp")
    return ManagedFilesystemCaller(credential, GrantTargetRegistry(()), "issuer")


def test_download_recovers_only_issuance_with_redeeming_workers_authority() -> None:
    caller = _caller()
    node = uuid4()
    grant = DownloadGrants.production("key").issue(caller, node, 2)
    verified = DownloadGrants.production("key").verify(grant.token, node)
    registry = GrantTargetRegistry(())
    recovered = verified.resolve(TransferAuthority(registry, caller.issuer))
    assert isinstance(recovered, ManagedFilesystemCaller)
    assert recovered.credential == caller.credential
    assert recovered.registry is registry
    assert recovered.issuer == caller.issuer
    assert verified.revision == 2
    assert caller.credential.credential_id not in repr(verified)
    with pytest.raises(PermissionDenied):
        verified.resolve(TransferAuthority(registry, "another"))


@pytest.mark.parametrize("invalid", [
    {"issuer": " "}, {"audience": ""}, {"credential_id": "invalid"}, {"registry": {}},
    {"target": {"kind": "service", "target_id": "invalid"}},
])
def test_binding_only_accepts_validated_issuance(invalid: dict[str, object]) -> None:
    binding = ManagedBinding.capture(_caller())
    assert ManagedBinding.model_validate_json(binding.model_dump_json()) == binding
    with pytest.raises(ValidationError):
        ManagedBinding.model_validate(binding.model_dump() | invalid)
