from collections.abc import Mapping

from umbod.core.callers import LOCAL_DEVELOPMENT_ISSUER

from ..personal.connections import (
    AbsentIssuer,
    DeclaredIssuer,
    MalformedIssuer,
    ObservedIdentityString,
    PersonalIdentityFacts,
    UnavailableIdentityString,
)
from ..personal.connections.development_identity_models import SimulatedUserIdentity


def observed_identity_string(value: object) -> ObservedIdentityString | UnavailableIdentityString:
    if isinstance(value, str) and value.strip():
        return ObservedIdentityString(value=value)
    return UnavailableIdentityString(kind="unavailable")


def machine_identity(claims: Mapping[str, object]) -> bool:
    subject = claims.get("sub")
    email = claims.get("email")
    return (
        claims.get("idtyp") == "app"
        or claims.get("gty") in ("client-credentials", "client_credentials")
        or claims.get("grant_type") == "client_credentials"
        or isinstance(subject, str) and subject.endswith("@clients")
        or isinstance(email, str) and email.endswith(".gserviceaccount.com")
    )


def personal_identity_facts(claims: Mapping[str, object]) -> PersonalIdentityFacts:
    issuer = (
        AbsentIssuer(kind="absent") if "iss" not in claims
        else DeclaredIssuer(value=claims["iss"]) if isinstance(claims["iss"], str)
        else MalformedIssuer(kind="malformed")
    )
    return PersonalIdentityFacts(
        issuer=issuer,
        subject=observed_identity_string(claims.get("sub")),
        tenant_id=observed_identity_string(claims.get("tid")),
        object_id=observed_identity_string(claims.get("oid")),
        delegated_scope=isinstance(observed_identity_string(claims.get("scp")), ObservedIdentityString),
        machine=machine_identity(claims),
    )


def simulated_user_claims(identity: SimulatedUserIdentity) -> dict[str, object]:
    claims: dict[str, object] = {
        "iss": LOCAL_DEVELOPMENT_ISSUER,
        "sub": identity.user_id, "email": identity.email, "name": identity.name,
    }
    if identity.simulated_admin:
        claims[identity.membership_claim] = [identity.required_membership]
    return claims
