import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Annotated, Literal, Never
from urllib.parse import quote

from pydantic import (
    AwareDatetime,
    Field,
    SecretStr,
    StrictInt,
    StrictStr,
    field_validator,
)

from umbod.core.network.http import (
    AsyncHttpClient,
    AsyncHttpStreamResponse,
    HttpRedirectPolicy,
    HttpRequest,
    HttpTimeoutError,
    HttpTransportError,
    JsonHttpBody,
    NoHttpBody,
)
from umbod.core.skills.sources import SkillSourceReadFailure
from umbod.proxies import Model

from .github_tree import RecursiveTree, Repository, RepositoryIdentity, ResolvedCommit

_METADATA_BYTES = 1024 * 1024
_TREE_BYTES = 4 * 1024 * 1024
_REQUEST_TIMEOUT_SECONDS = 10.0
_HEADERS = {
    "Accept-Encoding": "identity",
    "User-Agent": "Umbod",
}
_API_HEADERS = {
    **_HEADERS,
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}
type Missing = Literal[HTTPStatus.NOT_FOUND]


@dataclass(frozen=True)
class AnonymousGitHubAccess:
    pass


class InstallationRepository(Model):
    id: Annotated[StrictInt, Field(gt=0)]


class InstallationToken(Model):
    token: Annotated[SecretStr, Field(min_length=1, max_length=2048, repr=False)]
    expires_at: AwareDatetime
    permissions: dict[str, str]
    repositories: tuple[InstallationRepository, ...] = ()

    def usable(self, repository_id: int) -> bool:
        if "repositories" in self.model_fields_set and tuple(
            repo.id for repo in self.repositories
        ) != (repository_id,):
            return False
        return (
            self.expires_at > datetime.now(UTC) + timedelta(seconds=30)
            and self.permissions.get("contents") == "read"
            and all(
                name in {"contents", "metadata"} and level == "read"
                for name, level in self.permissions.items()
            )
        )

    @field_validator("token")
    @classmethod
    def validate_token(cls, value: SecretStr) -> SecretStr:
        if re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", value.get_secret_value()) is None:
            raise ValueError("Invalid installation token")
        return value

    def authorization(self) -> str:
        return f"Bearer {self.token.get_secret_value()}"


class _GitHubError(Model):
    message: StrictStr


@dataclass(frozen=True)
class _ResponseBody:
    status: int
    content: bytes


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return result


def _invalid_json_constant(value: str) -> Never:
    raise ValueError(f"Invalid JSON constant: {value}")


def _parse_json[T: Model](body: bytes, model: type[T]) -> T | SkillSourceReadFailure:
    try:
        payload = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_invalid_json_constant,
        )
        return model.model_validate(payload)
    except ValueError, RecursionError:
        return SkillSourceReadFailure.SOURCE_UNAVAILABLE


def _failure(response: AsyncHttpStreamResponse) -> SkillSourceReadFailure | Missing:
    if response.status_code == HTTPStatus.NOT_FOUND:
        return HTTPStatus.NOT_FOUND
    if response.status_code == HTTPStatus.TOO_MANY_REQUESTS or (
        response.status_code == HTTPStatus.FORBIDDEN
        and (
            response.headers.get("x-ratelimit-remaining") == "0"
            or "retry-after" in response.headers
        )
    ):
        return SkillSourceReadFailure.UPSTREAM_RATE_LIMITED
    if response.status_code in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN}:
        return SkillSourceReadFailure.ACCESS_DENIED
    return SkillSourceReadFailure.SOURCE_UNAVAILABLE


def _byte_limit(
    response: AsyncHttpStreamResponse, max_bytes: int
) -> int | SkillSourceReadFailure:
    if (
        "content-range" in response.headers
        or response.headers.get("content-encoding", "identity").lower() != "identity"
    ):
        return SkillSourceReadFailure.SOURCE_UNAVAILABLE
    if "content-length" not in response.headers:
        return max_bytes
    length = response.headers["content-length"]
    if re.fullmatch(r"[0-9]{1,20}", length) is None:
        return SkillSourceReadFailure.SOURCE_UNAVAILABLE
    declared_bytes = int(length)
    if declared_bytes > max_bytes:
        return SkillSourceReadFailure.SOURCE_LIMIT_EXCEEDED
    return declared_bytes


async def _body(
    response: AsyncHttpStreamResponse, max_bytes: int
) -> bytes | SkillSourceReadFailure:
    limit = _byte_limit(response, max_bytes)
    if isinstance(limit, SkillSourceReadFailure):
        return limit
    has_length = "content-length" in response.headers
    buffer = bytearray()
    async for chunk in response.aiter_bytes():
        if len(buffer) + len(chunk) > limit:
            if has_length:
                return SkillSourceReadFailure.SOURCE_UNAVAILABLE
            return SkillSourceReadFailure.SOURCE_LIMIT_EXCEEDED
        buffer.extend(chunk)
    if has_length and len(buffer) != limit:
        return SkillSourceReadFailure.SOURCE_UNAVAILABLE
    return bytes(buffer)


class GitHubHttp:
    def __init__(
        self, client: AsyncHttpClient, access: AnonymousGitHubAccess | InstallationToken
    ) -> None:
        self._client = client
        self._access = access

    @property
    def authenticated(self) -> bool:
        return isinstance(self._access, InstallationToken)

    def _api_headers(self) -> dict[str, str]:
        if isinstance(self._access, InstallationToken):
            return {**_API_HEADERS, "Authorization": self._access.authorization()}
        return _API_HEADERS

    async def resolve_commit(
        self, repository: str, ref: str
    ) -> ResolvedCommit | SkillSourceReadFailure | Missing:
        result = await self._get(
            f"https://api.github.com/repos/{repository}/commits/{quote(ref, safe='')}?per_page=1",
            self._api_headers(),
            _METADATA_BYTES,
            (HTTPStatus.OK, HTTPStatus.UNPROCESSABLE_ENTITY),
        )
        if not isinstance(result, _ResponseBody):
            return result
        if result.status == HTTPStatus.OK:
            return _parse_json(result.content, ResolvedCommit)
        error = _parse_json(result.content, _GitHubError)
        if (
            isinstance(error, _GitHubError)
            and error.message == f"No commit found for SHA: {ref}"
        ):
            return HTTPStatus.NOT_FOUND
        return SkillSourceReadFailure.SOURCE_UNAVAILABLE

    async def repository(
        self, repository: str
    ) -> Repository | SkillSourceReadFailure | Missing:
        return await self._api_json(f"repos/{repository}", Repository, _METADATA_BYTES)

    async def repository_identity(
        self, repository: str
    ) -> RepositoryIdentity | SkillSourceReadFailure | Missing:
        return await self._api_json(
            f"repos/{repository}", RepositoryIdentity, _METADATA_BYTES
        )

    async def recursive_tree(
        self, repository: str, tree_sha: str
    ) -> RecursiveTree | SkillSourceReadFailure:
        result = await self._api_json(
            f"repos/{repository}/git/trees/{tree_sha}?recursive=1",
            RecursiveTree,
            _TREE_BYTES,
        )
        if result is HTTPStatus.NOT_FOUND:
            return SkillSourceReadFailure.SOURCE_UNAVAILABLE
        return result

    async def blob(
        self, repository: str, commit_sha: str, path: str, blob_sha: str, max_bytes: int
    ) -> bytes | SkillSourceReadFailure:
        if self.authenticated:
            url = f"https://api.github.com/repos/{repository}/git/blobs/{blob_sha}"
            headers = {
                **self._api_headers(),
                "Accept": "application/vnd.github.raw+json",
            }
        else:
            url = f"https://raw.githubusercontent.com/{repository}/{commit_sha}/{quote(path, safe='/')}"
            headers = _HEADERS
        result = await self._get(url, headers, max_bytes, (HTTPStatus.OK,))
        if isinstance(result, _ResponseBody):
            return result.content
        if result is HTTPStatus.NOT_FOUND:
            return SkillSourceReadFailure.SOURCE_UNAVAILABLE
        return result

    async def _api_json[T: Model](
        self, path: str, model: type[T], max_bytes: int
    ) -> T | SkillSourceReadFailure | Missing:
        result = await self._get(
            f"https://api.github.com/{path}",
            self._api_headers(),
            max_bytes,
            (HTTPStatus.OK,),
        )
        if not isinstance(result, _ResponseBody):
            return result
        return _parse_json(result.content, model)

    async def _get(
        self,
        url: str,
        headers: dict[str, str],
        max_bytes: int,
        accepted_statuses: tuple[HTTPStatus, ...],
    ) -> _ResponseBody | SkillSourceReadFailure | Missing:
        request = HttpRequest(
            method="GET",
            url=url,
            headers=headers,
            query={},
            body=NoHttpBody(),
            timeout=_REQUEST_TIMEOUT_SECONDS,
            redirects=HttpRedirectPolicy.DENY,
        )
        return await _request(self._client, request, max_bytes, accepted_statuses)


async def create_installation_token(
    client: AsyncHttpClient, installation_id: int, app_jwt: str, repository_id: int
) -> InstallationToken | SkillSourceReadFailure:
    request = HttpRequest(
        method="POST",
        url=f"https://api.github.com/app/installations/{installation_id}/access_tokens",
        headers={**_API_HEADERS, "Authorization": f"Bearer {app_jwt}"},
        query={},
        body=JsonHttpBody(
            {"repository_ids": [repository_id], "permissions": {"contents": "read"}}
        ),
        timeout=_REQUEST_TIMEOUT_SECONDS,
        redirects=HttpRedirectPolicy.DENY,
    )
    response = await _request(
        client,
        request,
        _METADATA_BYTES,
        (HTTPStatus.CREATED, HTTPStatus.UNPROCESSABLE_ENTITY),
    )
    if response is HTTPStatus.NOT_FOUND:
        return SkillSourceReadFailure.ACCESS_DENIED
    if isinstance(response, SkillSourceReadFailure):
        return response
    if response.status == HTTPStatus.UNPROCESSABLE_ENTITY:
        return SkillSourceReadFailure.ACCESS_DENIED
    token = _parse_json(response.content, InstallationToken)
    if isinstance(token, InstallationToken) and not token.usable(repository_id):
        return SkillSourceReadFailure.ACCESS_DENIED
    return token


async def _request(
    client: AsyncHttpClient,
    request: HttpRequest,
    max_bytes: int,
    accepted_statuses: tuple[HTTPStatus, ...],
) -> _ResponseBody | SkillSourceReadFailure | Missing:
    try:
        async with client.stream(request) as response:
            if response.status_code not in accepted_statuses:
                return _failure(response)
            body = await _body(response, max_bytes)
            if isinstance(body, SkillSourceReadFailure):
                return body
            return _ResponseBody(status=response.status_code, content=body)
    except HttpTimeoutError:
        return SkillSourceReadFailure.UPSTREAM_TIMED_OUT
    except HttpTransportError:
        return SkillSourceReadFailure.SOURCE_UNAVAILABLE
