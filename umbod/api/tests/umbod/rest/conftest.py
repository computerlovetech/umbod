import os

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa


@pytest.fixture(scope="module")
def signing_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def reuse_admin_routes() -> bool:
    return os.environ.get("UMBOD_TEST_DISABLE_ROUTE_REUSE") != "1"
