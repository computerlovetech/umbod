import json
import re
from dataclasses import dataclass
from http import HTTPStatus
from typing import Literal, Never
from urllib.parse import quote

from pydantic import StrictStr

from umbod.core.network.http import (
    AsyncHttpClient,
    AsyncHttpStreamResponse,
    HttpRedirectPolicy,
    HttpRequest,
    HttpTimeoutError,
    HttpTransportError,
    NoHttpBody,
)
from umbod.core.skills.sources import SkillSourceReadFailure
from umbod.proxies import Model

from .github_tree import RecursiveTree, Repository, ResolvedCommit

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
    def __init__(self, client: AsyncHttpClient) -> None:
        self._client = client

    async def resolve_commit(
        self, repository: str, ref: str
    ) -> ResolvedCommit | SkillSourceReadFailure | Missing:
        result = await self._get(
            f"https://api.github.com/repos/{repository}/commits/{quote(ref, safe='')}?per_page=1",
            _API_HEADERS,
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

    async def raw(self, path: str, max_bytes: int) -> bytes | SkillSourceReadFailure:
        result = await self._get(
            f"https://raw.githubusercontent.com/{path}",
            _HEADERS,
            max_bytes,
            (HTTPStatus.OK,),
        )
        if isinstance(result, _ResponseBody):
            return result.content
        if result is HTTPStatus.NOT_FOUND:
            return SkillSourceReadFailure.SOURCE_UNAVAILABLE
        return result

    async def _api_json[T: Model](
        self, path: str, model: type[T], max_bytes: int
    ) -> T | SkillSourceReadFailure | Missing:
        result = await self._get(
            f"https://api.github.com/{path}", _API_HEADERS, max_bytes, (HTTPStatus.OK,)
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
        try:
            async with self._client.stream(request) as response:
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
