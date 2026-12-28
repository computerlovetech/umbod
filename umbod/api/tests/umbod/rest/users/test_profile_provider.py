from time import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from tests.support.user_profiles import InMemoryUserProfileProvider

from umbod.rest.authentication import JwtClaims, JwtVerifier
from umbod.rest.users import (
    UserProfile,
    UserProfileInput,
    UserProfileProvider,
)
from umbod.rest.users.id_token import OidcIdTokenUserProfileProvider, OidcProfileJwtVerifier
from umbod.rest.users.jwks import CachedSigningKeyResolver, JwksProfileJwtVerifier
from umbod.rest.users.mapping import AccessClaimsUserProfileProvider, ClaimProfileMapper


def _profile_after_verification(
    verifier: OidcProfileJwtVerifier, signing_key: rsa.RSAPrivateKey, changes: dict[str, object]
) -> tuple[UserProfile, str]:
    issuer = "https://issuer.test/"
    mapper = ClaimProfileMapper("name", "email", "picture")
    provider = OidcIdTokenUserProfileProvider(verifier, mapper, AccessClaimsUserProfileProvider(mapper))
    token = jwt.encode(
        {
            "iss": issuer, "aud": "web", "sub": "admin", "exp": int(time()) + 600,
            "name": "SecretProfile", "email": "private@test", **changes,
        },
        signing_key,
        algorithm="RS256",
    )
    access = JwtClaims(claims={"iss": issuer, "sub": "admin", "name": "Access", "email": "access@test"})
    return provider.get_profile(
        UserProfileInput(access_claims=access, token=token, header_present=True)
    ), token


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"exp": int(time()) - 60}, "expired"),
        ({"aud": "api"}, "audience"),
        ({"iss": "https://wrong.test/"}, "issuer"),
        ({"azp": "wrong"}, "authorized_party"),
        ({"aud": ["web", "other"]}, "authorized_party"),
        ({"sub": "other"}, "subject_binding"),
        ({"sub": None}, "invalid_token"),
    ],
)
def test_rejected_profile_falls_back_without_sensitive_logs(
    profile_verifier: OidcProfileJwtVerifier, signing_key: rsa.RSAPrivateKey,
    changes: dict[str, object], reason: str, caplog: pytest.LogCaptureFixture,
) -> None:
    profile, token = _profile_after_verification(profile_verifier, signing_key, changes)

    assert profile == UserProfile(name="Access", email="access@test", picture="")
    records = [record for record in caplog.records if record.name.endswith("users.id_token")]
    assert [record.reason_category for record in records] == [reason]
    logs = repr([record.__dict__ for record in caplog.records])
    assert token not in logs
    assert "private@test" not in logs
    assert "SecretProfile" not in logs


def test_malformed_provider_keys_fall_back_without_secret_logs(
    malformed_resolver: CachedSigningKeyResolver, signing_key: rsa.RSAPrivateKey,
    caplog: pytest.LogCaptureFixture,
) -> None:
    verifier = OidcProfileJwtVerifier(
        JwksProfileJwtVerifier(malformed_resolver, "https://issuer.test/", "web"), "web"
    )
    profile, token = _profile_after_verification(verifier, signing_key, {})

    assert profile == UserProfile(name="Access", email="access@test", picture="")
    records = [record for record in caplog.records if record.name.endswith("users.id_token")]
    assert [record.reason_category for record in records] == ["invalid_token"]
    logs = repr([record.__dict__ for record in caplog.records])
    assert token not in logs
    assert "provider-key-secret" not in logs
    assert "provider-secret-document" not in logs


class InMemoryClaimsVerifier:
    def __init__(self, claims: JwtClaims) -> None:
        self.claims = claims

    def verify(self, token: str) -> JwtClaims:
        return self.claims


def test_in_memory_profile_port_returns_validated_profile() -> None:
    profile = UserProfile(name="Display", email="", picture="")
    provider: UserProfileProvider = InMemoryUserProfileProvider(profile)
    assert (
        provider.get_profile(
            UserProfileInput(
                access_claims=JwtClaims(claims={"sub": "user"}),
                token="",
                header_present=False,
            )
        )
        == profile
    )


@pytest.mark.parametrize("issuer", ["different", None, 123])
def test_profile_port_binds_issuer_to_access(
    issuer: object, caplog: pytest.LogCaptureFixture
) -> None:
    fallback = UserProfile(name="Fallback", email="", picture="")
    verifier: JwtVerifier = InMemoryClaimsVerifier(
        JwtClaims(claims={"iss": issuer, "sub": "user", "name": "Untrusted"})
    )
    provider: UserProfileProvider = OidcIdTokenUserProfileProvider(
        verifier,
        ClaimProfileMapper("name", "email", "picture"),
        InMemoryUserProfileProvider(fallback),
    )
    result = provider.get_profile(
        UserProfileInput(
            access_claims=JwtClaims(claims={"iss": "trusted", "sub": "user"}),
            token="secret",
            header_present=True,
        )
    )
    assert result == fallback
    assert caplog.records[-1].reason_category == "issuer_binding"
    assert "secret" not in caplog.text
