import json
from time import monotonic

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt import PyJWK
from jwt.exceptions import InvalidKeyError, PyJWKError, PyJWTError

from umbod.rest.users.id_token import OidcProfileJwtVerifier
from umbod.rest.users.jwks import CachedSigningKeyResolver, JwksProfileJwtVerifier


class ProfileKeySource:
    def __init__(self, key: PyJWK) -> None:
        self.key = key

    def fetch_keys(self) -> tuple[PyJWK, ...]:
        return (self.key,)


@pytest.fixture
def profile_verifier(signing_key: rsa.RSAPrivateKey) -> OidcProfileJwtVerifier:
    key = PyJWK(json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key())))
    resolver = CachedSigningKeyResolver(ProfileKeySource(key), monotonic, 300.0, 5.0)
    return OidcProfileJwtVerifier(
        JwksProfileJwtVerifier(resolver, "https://issuer.test/", "web"), "web"
    )


@pytest.fixture(
    params=[InvalidKeyError, PyJWKError, ValueError, json.JSONDecodeError],
)
def malformed_resolver(request: pytest.FixtureRequest) -> CachedSigningKeyResolver:
    error_type: type[PyJWTError | ValueError] = request.param

    class MalformedSource:
        def fetch_keys(self) -> tuple[PyJWK, ...]:
            if error_type is json.JSONDecodeError:
                raise json.JSONDecodeError("provider-key-secret", "provider-secret-document", 0)
            raise error_type("provider-key-secret")

    return CachedSigningKeyResolver(MalformedSource(), monotonic, 300.0, 5.0)
