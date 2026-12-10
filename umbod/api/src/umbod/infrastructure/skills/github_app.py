from datetime import UTC, datetime
from http import HTTPStatus

import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from umbod.core.skills.github_app_connections import (
    GitHubAppConnectionFailure,
    GitHubAppCredentials,
)
from umbod.core.skills.github_app_ports import GitHubAppCredentialsReader
from umbod.core.network.http import AsyncHttpClient
from umbod.core.skills.configuration import (
    GitHubAppRepositoryAccess,
    GitHubSourceConfig,
)
from umbod.core.skills.sources import SkillSourceReadFailure

from .github_http import AnonymousGitHubAccess, GitHubHttp, create_installation_token


async def open_github_repository(
    client: AsyncHttpClient,
    connections: GitHubAppCredentialsReader,
    config: GitHubSourceConfig,
) -> GitHubHttp | SkillSourceReadFailure:
    if not isinstance(config.access, GitHubAppRepositoryAccess):
        return GitHubHttp(client, AnonymousGitHubAccess())
    credentials = await connections.credentials(config.access.connection_id)
    if credentials is GitHubAppConnectionFailure.NOT_FOUND:
        return SkillSourceReadFailure.CONNECTION_NOT_CONFIGURED
    if credentials is GitHubAppConnectionFailure.STORAGE_UNAVAILABLE:
        return SkillSourceReadFailure.SOURCE_UNAVAILABLE
    if credentials.connection.repository_url.lower() != config.repository_url.lower():
        return SkillSourceReadFailure.ACCESS_DENIED
    return await authenticate_github_app(client, credentials)


async def authenticate_github_app(
    client: AsyncHttpClient, credentials: GitHubAppCredentials
) -> GitHubHttp | SkillSourceReadFailure:
    connection = credentials.connection
    app_jwt = _sign(credentials)
    if isinstance(app_jwt, SkillSourceReadFailure):
        return app_jwt
    token = await create_installation_token(
        client, connection.installation_id, app_jwt, connection.repository_id
    )
    if isinstance(token, SkillSourceReadFailure):
        return token
    http = GitHubHttp(client, token)
    repository = connection.repository_url.removeprefix("https://github.com/")
    identity = await http.repository_identity(repository)
    if isinstance(identity, SkillSourceReadFailure):
        return identity
    if identity is HTTPStatus.NOT_FOUND or identity.id != connection.repository_id:
        return SkillSourceReadFailure.ACCESS_DENIED
    return http


def _sign(credentials: GitHubAppCredentials) -> str | SkillSourceReadFailure:
    now = int(datetime.now(UTC).timestamp())
    try:
        key = load_pem_private_key(
            credentials.private_key.get_secret_value().encode(), password=None
        )
        if not isinstance(key, RSAPrivateKey):
            return SkillSourceReadFailure.ACCESS_DENIED
        return jwt.encode(
            {
                "iss": str(credentials.connection.app_id),
                "iat": now - 60,
                "exp": now + 300,
            },
            key,
            algorithm="RS256",
        )
    except jwt.PyJWTError, TypeError, ValueError, UnsupportedAlgorithm:
        return SkillSourceReadFailure.ACCESS_DENIED
