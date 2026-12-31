from dataclasses import dataclass
from datetime import datetime

from pydantic import ValidationError

from umbod.core.credential_expiry import CredentialExpiry, NeverExpires, SystemCredentialClock, is_expired
from umbod.core.persistence import ReadSession

from .models import GrantTarget
from .registry import (
    GrantSources, GrantTargetNotFound, ManagedCredential,
    GrantTargetRegistry, StaleGrantSources, VerifiedCredential,
)
from .sources import validate_sources


class InvalidManagedCredential(Exception):
    pass


@dataclass(frozen=True, slots=True)
class GrantAuthorizationContext:
    credential: ManagedCredential
    sources: GrantSources
    expires_at: CredentialExpiry


def ensure_unexpired(context: GrantAuthorizationContext) -> None:
    expiry = context.expires_at
    if expiry is NeverExpires.NEVER:
        return
    if (
        not isinstance(expiry, datetime)
        or expiry.utcoffset() is None
        or is_expired(expiry, SystemCredentialClock().now())
    ):
        raise InvalidManagedCredential


async def authorize_in_session(
    session: ReadSession,
    credential: ManagedCredential,
    *, registry: GrantTargetRegistry,
) -> GrantAuthorizationContext:
    if (
        type(credential) is not ManagedCredential
        or type(credential.target) is not GrantTarget
        or type(credential.credential_id) is not str
        or type(credential.audience) is not str
    ):
        raise InvalidManagedCredential
    target = credential.target
    try:
        adapter = registry.adapter(target)
        if adapter.verify is None:
            raise InvalidManagedCredential
        verified = await adapter.verify(session, credential)
        if (
            not isinstance(verified, VerifiedCredential)
            or not isinstance(verified.sources, GrantSources)
            or verified.sources.direct_group is not None
        ):
            raise InvalidManagedCredential
        await validate_sources(session, target, verified.sources)
    except GrantTargetNotFound, StaleGrantSources, ValidationError:
        raise InvalidManagedCredential from None
    context = GrantAuthorizationContext(credential, verified.sources, verified.expires_at)
    ensure_unexpired(context)
    return context
