from fastapi import FastAPI
from pydantic import SecretStr

from umbod.core.personal_access_tokens import TokenOwner
from umbod.rest.authentication.access_tokens import (
    AccessTokenVerifier,
    InvalidAccessToken,
    get_access_token_verifier,
)


TELEMETRY_OWNER = TokenOwner(issuer="https://issuer.example.test", subject="alice")


class TelemetryTokenVerifier:
    def __init__(self, credential: str) -> None:
        self.credential = credential

    async def verify(self, token: SecretStr, audience: str, scope: str) -> TokenOwner:
        if token.get_secret_value() != self.credential or audience != "umbod:telemetry" or scope != "telemetry:write":
            raise InvalidAccessToken()
        return TELEMETRY_OWNER


def authorize_telemetry_token(app: FastAPI, credential: str) -> None:
    def verifier() -> AccessTokenVerifier:
        return TelemetryTokenVerifier(credential)

    app.dependency_overrides[get_access_token_verifier] = verifier
