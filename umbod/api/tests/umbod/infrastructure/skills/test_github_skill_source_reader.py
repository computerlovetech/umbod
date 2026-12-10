from collections.abc import AsyncIterator, Callable
from hashlib import sha1
from typing import Literal
from urllib.parse import quote

import httpx
import pytest
from pydantic import JsonValue

from umbod.core.skills.configuration import (
    GitHubAppRepositoryAccess,
    GitHubSourceConfig,
    PublicRepositoryAccess,
)
from umbod.core.skills.ports import SkillSourceAccessChecker, SkillSourceReader
from umbod.core.skills.sources import (
    GitSkillSource,
    SkillSourceReadFailure,
    SkillSourceSnapshot,
)
from umbod.infrastructure.http.httpx_client import HttpxClientProxy
from umbod.infrastructure.skills import PublicGitHubSkillSourceReader

_REPO = "Owner/repo"
_REF = "release/v1#canary"
_COMMIT = "a" * 40
_TREE = "b" * 40
_API = f"https://api.github.com/repos/{_REPO}"
_RESOLVE = f"{_API}/commits/release%2Fv1%23canary?per_page=1"
_LIST = f"{_API}/git/trees/{_TREE}?recursive=1"
_RAW = f"https://raw.githubusercontent.com/{_REPO}/{_COMMIT}"
_SKILL_MD = (
    b"\xef\xbb\xbf---\r\nname: build\r\ndescription: Build things\r\n---\r\nbody\r\n"
)
_UNTRUSTED_URL = "https://untrusted.invalid/ignored"


def _source(directory: str = "skills") -> GitHubSourceConfig:
    return GitHubSourceConfig(
        repository_url=f"https://github.com/{_REPO}",
        ref=_REF,
        directory=directory,
        access=PublicRepositoryAccess(type="public"),
    )


def _repo_commit() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "sha": _COMMIT,
            "url": _UNTRUSTED_URL,
            "commit": {"tree": {"sha": _TREE, "url": _UNTRUSTED_URL}},
        },
    )


def _tree(*entries: dict[str, JsonValue], truncated: bool = False) -> httpx.Response:
    return httpx.Response(
        200, json={"sha": _TREE, "tree": entries, "truncated": truncated}
    )


def _directory(path: str) -> dict[str, JsonValue]:
    return {"path": path, "type": "tree", "mode": "040000", "sha": _TREE}


def _blob(path: str, content: bytes, mode: str = "100644") -> dict[str, JsonValue]:
    digest = sha1(f"blob {len(content)}\0".encode() + content, usedforsecurity=False)
    return {
        "path": path,
        "type": "blob",
        "mode": mode,
        "size": len(content),
        "sha": digest.hexdigest(),
        "url": _UNTRUSTED_URL,
    }


class FakeGitHub:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.routes: dict[
            str, httpx.Response | Callable[[httpx.Request], httpx.Response]
        ] = {
            _RESOLVE: _repo_commit(),
        }

    def send(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        result = self.routes[str(request.url)]
        return result(request) if callable(result) else result

    def raw(self, path: str, content: bytes) -> None:
        self.routes[f"{_RAW}/{quote(path, safe='/')}"] = httpx.Response(
            200, content=content
        )

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(self.send),
            auth=("do-not-use", "secret"),
            cookies={"session": "do-not-use"},
            headers={"Proxy-Authorization": "do-not-use"},
            trust_env=False,
            follow_redirects=True,
        )

    async def read(
        self, source: GitSkillSource
    ) -> SkillSourceSnapshot | SkillSourceReadFailure:
        async with self.client() as client:
            reader: SkillSourceReader = PublicGitHubSkillSourceReader(
                HttpxClientProxy(client)
            )
            return await reader.read_snapshot(source)

    async def verify_access(
        self, config: GitHubSourceConfig
    ) -> Literal[True] | SkillSourceReadFailure:
        async with self.client() as client:
            checker: SkillSourceAccessChecker = PublicGitHubSkillSourceReader(
                HttpxClientProxy(client)
            )
            return await checker.verify_access(config)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "directory,expected",
    [
        ("skills", True),
        (".", True),
        ("missing", SkillSourceReadFailure.DIRECTORY_NOT_FOUND),
    ],
)
async def test_verifies_directory_at_the_resolved_ref_without_fetching_blobs(
    directory: str, expected: Literal[True] | SkillSourceReadFailure
) -> None:
    github = FakeGitHub()
    github.routes[_LIST] = _tree(
        _directory("skills"), _blob("skills/SKILL.md", b"not imported")
    )

    assert await github.verify_access(_source(directory)) is expected
    assert [str(request.url) for request in github.requests] == [_RESOLVE, _LIST]


@pytest.mark.asyncio
async def test_verification_rejects_an_incomplete_tree_even_if_the_directory_is_listed() -> (
    None
):
    github = FakeGitHub()
    github.routes[_LIST] = _tree(_directory("skills"), truncated=True)

    assert (
        await github.verify_access(_source())
        is SkillSourceReadFailure.SOURCE_LIMIT_EXCEEDED
    )


@pytest.mark.asyncio
async def test_nested_skill_loads_only_relevant_pinned_files_without_credentials() -> (
    None
):
    github_api = FakeGitHub()
    entrypoint = "skills/category/build/SKILL.md"
    supporting = "skills/category/build/assets/file #%é.bin"
    content = b"\x00\xff\x99\x80"
    github_api.routes[_LIST] = _tree(
        _directory("skills"),
        _directory("skills/category"),
        _directory("skills/category/build"),
        _directory("skills/category/build/assets"),
        _blob(entrypoint, _SKILL_MD),
        _blob(supporting, content, mode="100755"),
        _blob("skills/category/README.md", b"ignore"),
        _blob("README.md", b"ignore"),
    )
    github_api.raw(entrypoint, _SKILL_MD)
    github_api.raw(supporting, content)

    snapshot = await github_api.read(_source())

    assert isinstance(snapshot, SkillSourceSnapshot)
    assert snapshot.commit_id == _COMMIT
    (skill,) = snapshot.skills
    assert (skill.name, skill.description, skill.skill_md) == (
        "build",
        "Build things",
        _SKILL_MD,
    )
    (supporting_file,) = skill.files
    assert (supporting_file.path, supporting_file.content) == (
        "assets/file #%é.bin",
        content,
    )
    assert [str(request.url) for request in github_api.requests] == [
        _RESOLVE,
        _LIST,
        f"{_RAW}/{entrypoint}",
        f"{_RAW}/skills/category/build/assets/file%20%23%25%C3%A9.bin",
    ]
    for request in github_api.requests:
        assert request.method == "GET"
        assert (
            not {"authorization", "cookie", "proxy-authorization"}
            & request.headers.keys()
        )
        assert request.headers["accept-encoding"] == "identity"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "directory,entrypoint", [(".", "SKILL.md"), ("skills", "skills/SKILL.md")]
)
async def test_configured_directory_can_be_the_skill(
    directory: str, entrypoint: str
) -> None:
    github_api = FakeGitHub()
    directories = [_directory(directory)] if directory != "." else []
    github_api.routes[_LIST] = _tree(*directories, _blob(entrypoint, _SKILL_MD))
    github_api.raw(entrypoint, _SKILL_MD)

    snapshot = await github_api.read(_source(directory))

    assert isinstance(snapshot, SkillSourceSnapshot)
    assert [skill.name for skill in snapshot.skills] == ["build"]


@pytest.mark.asyncio
async def test_public_directory_without_entrypoints_returns_empty_snapshot() -> None:
    github_api = FakeGitHub()
    github_api.routes[_LIST] = _tree(
        _directory("skills"), _blob("skills/README.md", b"ignored")
    )

    assert await github_api.read(_source()) == SkillSourceSnapshot(
        commit_id=_COMMIT, skills=()
    )


@pytest.mark.asyncio
async def test_missing_directory_is_not_an_empty_snapshot() -> None:
    github_api = FakeGitHub()
    github_api.routes[_LIST] = _tree(_directory("skills-extra"))

    assert (
        await github_api.read(_source()) is SkillSourceReadFailure.DIRECTORY_NOT_FOUND
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "repo_status,repo_payload,expected",
    [
        (200, {"private": False}, SkillSourceReadFailure.REF_NOT_FOUND),
        (200, {"private": True}, SkillSourceReadFailure.ACCESS_DENIED),
        (404, {}, SkillSourceReadFailure.ACCESS_DENIED),
        (200, {"private": "false"}, SkillSourceReadFailure.SOURCE_UNAVAILABLE),
    ],
)
async def test_commit_not_found_checks_repository_access(
    repo_status: int,
    repo_payload: dict[str, JsonValue],
    expected: SkillSourceReadFailure,
) -> None:
    github_api = FakeGitHub()
    github_api.routes[_RESOLVE] = httpx.Response(404)
    github_api.routes[_API] = httpx.Response(repo_status, json=repo_payload)

    assert await github_api.read(_source()) is expected
    assert [str(request.url) for request in github_api.requests] == [_RESOLVE, _API]


@pytest.mark.asyncio
async def test_github_missing_slash_ref_is_recognized_from_its_422_response() -> None:
    github_api = FakeGitHub()
    github_api.routes[_RESOLVE] = httpx.Response(
        422, json={"message": f"No commit found for SHA: {_REF}"}
    )
    github_api.routes[_API] = httpx.Response(200, json={"private": False})

    assert await github_api.read(_source()) is SkillSourceReadFailure.REF_NOT_FOUND
    assert [str(request.url) for request in github_api.requests] == [_RESOLVE, _API]


@pytest.mark.asyncio
async def test_other_422_response_does_not_claim_ref_is_missing() -> None:
    github_api = FakeGitHub()
    github_api.routes[_RESOLVE] = httpx.Response(
        422, json={"message": "Validation Failed"}
    )

    assert await github_api.read(_source()) is SkillSourceReadFailure.SOURCE_UNAVAILABLE
    assert len(github_api.requests) == 1


@pytest.mark.asyncio
async def test_github_app_access_is_rejected_without_a_request() -> None:
    github_api = FakeGitHub()
    config = _source().model_copy(
        update={
            "access": GitHubAppRepositoryAccess(
                type="github_app", connection_id="example"
            )
        }
    )

    assert await github_api.read(config) is SkillSourceReadFailure.UNSUPPORTED_ACCESS
    assert not github_api.requests


@pytest.mark.asyncio
async def test_unvalidated_repository_target_is_rejected_without_a_request() -> None:
    github_api = FakeGitHub()
    source = GitSkillSource(repository_url=_UNTRUSTED_URL, ref=_REF, directory="skills")

    assert await github_api.read(source) is SkillSourceReadFailure.SOURCE_UNAVAILABLE
    assert not github_api.requests


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,headers,expected",
    [
        (302, {"Location": _UNTRUSTED_URL}, SkillSourceReadFailure.SOURCE_UNAVAILABLE),
        (403, {}, SkillSourceReadFailure.ACCESS_DENIED),
        (429, {}, SkillSourceReadFailure.UPSTREAM_RATE_LIMITED),
        (
            403,
            {"X-RateLimit-Remaining": "0"},
            SkillSourceReadFailure.UPSTREAM_RATE_LIMITED,
        ),
        (403, {"Retry-After": "12"}, SkillSourceReadFailure.UPSTREAM_RATE_LIMITED),
        (502, {}, SkillSourceReadFailure.SOURCE_UNAVAILABLE),
    ],
)
async def test_unsuccessful_response_never_follows_upstream_location(
    status: int, headers: dict[str, str], expected: SkillSourceReadFailure
) -> None:
    github_api = FakeGitHub()
    github_api.routes[_RESOLVE] = httpx.Response(status, headers=headers)

    assert await github_api.read(_source()) is expected
    assert len(github_api.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [_RESOLVE, _LIST])
async def test_malformed_dependency_json_is_unavailable(stage: str) -> None:
    github_api = FakeGitHub()
    github_api.routes[stage] = httpx.Response(200, content=b"{invalid]")

    assert await github_api.read(_source()) is SkillSourceReadFailure.SOURCE_UNAVAILABLE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_entries",
    [
        [_directory("skills")],
        [_blob("skills/../outside", b"invalid")],
        [_blob("skills/missing-parent/child", b"invalid")],
        [_blob("skills/parent", b"file"), _blob("skills/parent/child", b"invalid")],
        [_blob("skills/file", b"invalid", mode="160000")],
        [{**_blob("skills/file", b"invalid"), "size": -1}],
    ],
)
async def test_inconsistent_tree_paths_and_modes_fail_closed(
    bad_entries: list[dict[str, JsonValue]],
) -> None:
    github_api = FakeGitHub()
    github_api.routes[_LIST] = _tree(_directory("skills"), *bad_entries)

    assert await github_api.read(_source()) is SkillSourceReadFailure.SOURCE_UNAVAILABLE
    assert len(github_api.requests) == 2


@pytest.mark.asyncio
async def test_duplicate_truncation_field_cannot_mask_incomplete_tree() -> None:
    github_api = FakeGitHub()
    github_api.routes[_LIST] = httpx.Response(
        200,
        content=f'{{"sha":"{_TREE}","truncated":true,"truncated":false,"tree":[]}}'.encode(),
    )

    assert (
        await github_api.read(_source(".")) is SkillSourceReadFailure.SOURCE_UNAVAILABLE
    )


@pytest.mark.asyncio
async def test_tree_must_match_resolved_tree_sha() -> None:
    github_api = FakeGitHub()
    github_api.routes[_LIST] = httpx.Response(
        200,
        json={
            "sha": "c" * 40,
            "truncated": False,
            "tree": [_directory("skills")],
        },
    )

    assert await github_api.read(_source()) is SkillSourceReadFailure.SOURCE_UNAVAILABLE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unsafe_entries",
    [
        [_blob("skills/link", b"../README.md", mode="120000")],
        [
            {
                "path": "skills/submodule",
                "type": "commit",
                "mode": "160000",
                "sha": _COMMIT,
            }
        ],
        [_directory("skills/nested"), _blob("skills/nested/SKILL.md", _SKILL_MD)],
    ],
)
async def test_symlinks_submodules_and_overlapping_roots_fail_before_any_download(
    unsafe_entries: list[dict[str, JsonValue]],
) -> None:
    github_api = FakeGitHub()
    github_api.routes[_LIST] = _tree(
        _directory("skills"), _blob("skills/SKILL.md", _SKILL_MD), *unsafe_entries
    )

    assert await github_api.read(_source()) is SkillSourceReadFailure.INVALID_SKILL
    assert len(github_api.requests) == 2


@pytest.mark.asyncio
async def test_directory_named_skill_entrypoint_is_invalid_not_empty() -> None:
    github_api = FakeGitHub()
    github_api.routes[_LIST] = _tree(
        _directory("skills"), _directory("skills/SKILL.md")
    )

    assert await github_api.read(_source()) is SkillSourceReadFailure.INVALID_SKILL
    assert len(github_api.requests) == 2


@pytest.mark.asyncio
async def test_duplicate_valid_skill_names_have_a_distinct_failure() -> None:
    github_api = FakeGitHub()
    github_api.routes[_LIST] = _tree(
        _directory("skills"),
        _directory("skills/one"),
        _directory("skills/two"),
        _blob("skills/one/SKILL.md", _SKILL_MD),
        _blob("skills/two/SKILL.md", _SKILL_MD),
    )
    github_api.raw("skills/one/SKILL.md", _SKILL_MD)
    github_api.raw("skills/two/SKILL.md", _SKILL_MD)

    assert (
        await github_api.read(_source()) is SkillSourceReadFailure.DUPLICATE_SKILL_NAME
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content",
    [
        b"---\nname: not valid\ndescription: Build\n---\n",
        b"---\nname: build\ndescription: Build\ncompatibility: 123\n---\n",
    ],
)
async def test_invalid_frontmatter_creates_no_skill_snapshot(content: bytes) -> None:
    github_api = FakeGitHub()
    path = "skills/SKILL.md"
    github_api.routes[_LIST] = _tree(_directory("skills"), _blob(path, content))
    github_api.raw(path, content)

    assert await github_api.read(_source()) is SkillSourceReadFailure.INVALID_SKILL


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,headers", [(206, {}), (200, {"Content-Range": "bytes 0-5/10"})]
)
async def test_raw_partial_content_fails_closed(
    status: int, headers: dict[str, str]
) -> None:
    github_api = FakeGitHub()
    path = "skills/SKILL.md"
    github_api.routes[_LIST] = _tree(_directory("skills"), _blob(path, _SKILL_MD))
    github_api.routes[f"{_RAW}/{path}"] = httpx.Response(
        status, headers=headers, content=_SKILL_MD
    )

    assert await github_api.read(_source()) is SkillSourceReadFailure.SOURCE_UNAVAILABLE


@pytest.mark.asyncio
async def test_pinned_raw_content_must_match_blob_hash_even_when_size_matches() -> None:
    github_api = FakeGitHub()
    path = "skills/SKILL.md"
    github_api.routes[_LIST] = _tree(_directory("skills"), _blob(path, _SKILL_MD))
    github_api.raw(path, _SKILL_MD.replace(b"body", b"text"))

    assert await github_api.read(_source()) is SkillSourceReadFailure.SOURCE_UNAVAILABLE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "files,file_bytes", [(128, 0), (1, 512 * 1024 + 1), (10, 512 * 1024)]
)
async def test_file_count_individual_and_aggregate_limits_reject_before_download(
    files: int,
    file_bytes: int,
) -> None:
    github_api = FakeGitHub()
    github_api.routes[_LIST] = _tree(
        _directory("skills"),
        _blob("skills/SKILL.md", _SKILL_MD),
        *(
            {**_blob(f"skills/{number}.bin", b""), "size": file_bytes}
            for number in range(files)
        ),
    )

    assert (
        await github_api.read(_source()) is SkillSourceReadFailure.SOURCE_LIMIT_EXCEEDED
    )
    assert len(github_api.requests) == 2


@pytest.mark.asyncio
async def test_truncated_recursive_tree_is_not_an_empty_snapshot() -> None:
    github_api = FakeGitHub()
    github_api.routes[_LIST] = _tree(truncated=True)

    assert (
        await github_api.read(_source("."))
        is SkillSourceReadFailure.SOURCE_LIMIT_EXCEEDED
    )


@pytest.mark.asyncio
async def test_tree_entry_count_is_bounded_even_without_skills() -> None:
    github_api = FakeGitHub()
    github_api.routes[_LIST] = _tree(
        *(_directory(f"directory-{i}") for i in range(20_001))
    )

    assert (
        await github_api.read(_source("."))
        is SkillSourceReadFailure.SOURCE_LIMIT_EXCEEDED
    )
    assert len(github_api.requests) == 2


class OversizedStream(httpx.AsyncByteStream):
    def __init__(self, chunks: tuple[bytes, ...]) -> None:
        self.chunks = chunks
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            yield chunk
        pytest.fail("reader continued streaming after crossing the limit")

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stage,limit", [(_RESOLVE, 1024 * 1024), (_LIST, 4 * 1024 * 1024)]
)
async def test_unbounded_dependency_json_stream_is_stopped_and_closed(
    stage: str, limit: int
) -> None:
    github_api = FakeGitHub()
    stream = OversizedStream((b" " * limit, b" "))
    github_api.routes[stage] = httpx.Response(200, stream=stream)

    assert (
        await github_api.read(_source()) is SkillSourceReadFailure.SOURCE_LIMIT_EXCEEDED
    )
    assert stream.closed


@pytest.mark.asyncio
async def test_raw_stream_cannot_exceed_declared_blob_size() -> None:
    github_api = FakeGitHub()
    path = "skills/SKILL.md"
    github_api.routes[_LIST] = _tree(_directory("skills"), _blob(path, _SKILL_MD))
    stream = OversizedStream((_SKILL_MD, b"more"))
    github_api.routes[f"{_RAW}/{path}"] = httpx.Response(200, stream=stream)

    assert (
        await github_api.read(_source()) is SkillSourceReadFailure.SOURCE_LIMIT_EXCEEDED
    )
    assert stream.closed


@pytest.mark.asyncio
async def test_dependency_timeout_is_typed() -> None:
    github_api = FakeGitHub()

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("upstream timeout", request=request)

    github_api.routes[_RESOLVE] = timeout

    assert await github_api.read(_source()) is SkillSourceReadFailure.UPSTREAM_TIMED_OUT
