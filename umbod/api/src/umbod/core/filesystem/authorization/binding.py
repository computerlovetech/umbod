from dataclasses import dataclass
from typing import Self

from pydantic import ConfigDict, Field

from umbod.core.group_grants.contracts import GrantTargetRegistry, ManagedCredential
from umbod.core.group_grants.models import GrantTarget
from umbod.core.identity import UuidHex
from umbod.proxies import Model

from .errors import PermissionDenied
from .managed import ManagedFilesystemCaller


@dataclass(frozen=True, slots=True)
class TransferAuthority:
    registry: GrantTargetRegistry
    issuer: str


class ManagedBinding(Model):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)

    target: GrantTarget
    credential_id: UuidHex
    audience: str = Field(pattern=r"\S")
    issuer: str = Field(pattern=r"\S")

    @classmethod
    def capture(cls, caller: ManagedFilesystemCaller) -> Self:
        credential = caller.credential
        return cls(
            target=credential.target, credential_id=credential.credential_id,
            audience=credential.audience, issuer=caller.issuer,
        )

    def resolve(self, registry: GrantTargetRegistry, issuer: str) -> ManagedFilesystemCaller:
        if issuer != self.issuer:
            raise PermissionDenied()
        credential = ManagedCredential(self.target, self.credential_id, self.audience)
        return ManagedFilesystemCaller(credential=credential, registry=registry, issuer=issuer)
