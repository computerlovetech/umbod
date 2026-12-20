import json
from hashlib import sha256
from typing import Literal

from umbod.core.callers import CallerContext, DeclaredIssuer, SubjectIdentity


def setup_owner(caller: CallerContext) -> str | Literal[False]:
    identity = caller.subject
    if not caller.is_verified or not isinstance(identity, SubjectIdentity):
        return False
    issuer = identity.issuer
    if not isinstance(issuer, DeclaredIssuer) or not issuer.value.strip() or not identity.subject.strip():
        return False
    principal = json.dumps([issuer.value, identity.subject], separators=(",", ":"))
    return sha256(principal.encode()).hexdigest()
