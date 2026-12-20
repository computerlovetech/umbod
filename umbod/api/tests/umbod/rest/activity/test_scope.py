import pytest
from fastapi import HTTPException

from umbod.core.callers import (
    LOCAL_DEVELOPMENT_ISSUER,
    AuthenticationProvenance,
    CallerContext,
    DeclaredIssuer,
    SubjectIdentity,
)
from umbod.core.personal_access_tokens.ownership import (
    LocalDevelopmentPersonalAccessTokenOwnerResolver,
    VerifiedPersonalAccessTokenOwnerResolver,
)
from umbod.core.telemetry.analytics import analytics_owner_id
from umbod.core.telemetry.reporting import OwnerScope
from umbod.rest.activity.deps import get_activity_scope


def test_personal_scope_distinguishes_identical_subjects_from_different_issuers() -> None:
    resolver = VerifiedPersonalAccessTokenOwnerResolver()
    scopes = [get_activity_scope(
        CallerContext(
            authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
            subject=SubjectIdentity(issuer=DeclaredIssuer(value=issuer), subject="alice"),
        ),
        resolver,
        False,
    ) for issuer in ("https://a.example.test", "https://b.example.test")]
    assert scopes[0].owner_id != scopes[1].owner_id


@pytest.mark.parametrize("all_owned", [False, True])
def test_upstream_verified_caller_cannot_impersonate_local_reader(all_owned: bool) -> None:
    caller = CallerContext(
        authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
        subject=SubjectIdentity(issuer=DeclaredIssuer(value=LOCAL_DEVELOPMENT_ISSUER), subject="alice"),
    )
    with pytest.raises(HTTPException) as forbidden:
        get_activity_scope(caller, VerifiedPersonalAccessTokenOwnerResolver(), all_owned)
    assert forbidden.value.status_code == 403


def test_simulated_caller_can_read_own_activity_under_local_policy() -> None:
    caller = CallerContext(
        authentication=AuthenticationProvenance.LOCAL_SIMULATION,
        subject=SubjectIdentity(issuer=DeclaredIssuer(value=LOCAL_DEVELOPMENT_ISSUER), subject="alice"),
    )
    scope = get_activity_scope(caller, LocalDevelopmentPersonalAccessTokenOwnerResolver("alice"), False)
    assert scope == OwnerScope(owner_id=analytics_owner_id(LOCAL_DEVELOPMENT_ISSUER, "alice"))
