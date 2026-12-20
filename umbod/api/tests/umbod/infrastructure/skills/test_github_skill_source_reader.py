from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from hashlib import sha1
from json import loads
from typing import Literal
from urllib.parse import quote

import httpx2
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import JsonValue, SecretStr

from umbod.core.skills.configuration import (
    GitHubAppRepositoryAccess,
    GitHubSourceConfig,
    PublicRepositoryAccess,
)
from umbod.core.skills.github_app_connections import (
    GitHubAppConnectionDefinition,
    GitHubAppConnectionFailure,
    GitHubAppCredentials,
)
from umbod.core.skills.ports import SkillSourceAccessChecker, SkillSourceReader
from umbod.core.skills.sources import (
    GitSkillSource,
    SkillSourceReadFailure,
    SkillSourceSnapshot,
)
from umbod.infrastructure.http.httpx_client import HttpxClientProxy
from umbod.infrastructure.skills import GitHubSkillSourceReader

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
_CONNECTION_ID = "private-repo"
_REPOSITORY_ID = 101
_APP_ID = 202
_INSTALLATION_ID = 303
_TOKEN_URL = (
    f"https://api.github.com/app/installations/{_INSTALLATION_ID}/access_tokens"
)
_INSTALLATION_TOKEN = "synthetic-installation-token"


def _source(directory: str = "skills") -> GitHubSourceConfig:
    return GitHubSourceConfig(
        repository_url=f"https://github.com/{_REPO}",
        ref=_REF,
        directory=directory,
        access=PublicRepositoryAccess(type="public"),
    )


def _repo_commit() -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "sha": _COMMIT,
            "url": _UNTRUSTED_URL,
            "commit": {"tree": {"sha": _TREE, "url": _UNTRUSTED_URL}},
        },
    )


def _tree(*entries: dict[str, JsonValue], truncated: bool = False) -> httpx2.Response:
    return httpx2.Response(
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
        self.connections: dict[str, GitHubAppCredentials] = {}
        self.requests: list[httpx2.Request] = []
        self.routes: dict[
            str, httpx2.Response | Callable[[httpx2.Request], httpx2.Response]
        ] = {
            _RESOLVE: _repo_commit(),
        }

    async def credentials(
        self, connection_id: str
    ) -> GitHubAppCredentials | GitHubAppConnectionFailure:
        return self.connections.get(connection_id, GitHubAppConnectionFailure.NOT_FOUND)

    def send(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        result = self.routes[str(request.url)]
        return result(request) if callable(result) else result

    def raw(self, path: str, content: bytes) -> None:
        self.routes[f"{_RAW}/{quote(path, safe='/')}"] = httpx2.Response(
            200, content=content
        )

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=httpx2.MockTransport(self.send),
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
            reader: SkillSourceReader = GitHubSkillSourceReader(
                HttpxClientProxy(client), self
            )
            return await reader.read_snapshot(source)

    async def verify_access(
        self, config: GitHubSourceConfig
    ) -> Literal[True] | SkillSourceReadFailure:
        async with self.client() as client:
            checker: SkillSourceAccessChecker = GitHubSkillSourceReader(
                HttpxClientProxy(client), self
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
    github_api.routes[_RESOLVE] = httpx2.Response(404)
    github_api.routes[_API] = httpx2.Response(repo_status, json=repo_payload)

    assert await github_api.read(_source()) is expected
    assert [str(request.url) for request in github_api.requests] == [_RESOLVE, _API]


@pytest.mark.asyncio
async def test_github_missing_slash_ref_is_recognized_from_its_422_response() -> None:
    github_api = FakeGitHub()
    github_api.routes[_RESOLVE] = httpx2.Response(
        422, json={"message": f"No commit found for SHA: {_REF}"}
    )
    github_api.routes[_API] = httpx2.Response(200, json={"private": False})

    assert await github_api.read(_source()) is SkillSourceReadFailure.REF_NOT_FOUND
    assert [str(request.url) for request in github_api.requests] == [_RESOLVE, _API]


@pytest.mark.asyncio
async def test_other_422_response_does_not_claim_ref_is_missing() -> None:
    github_api = FakeGitHub()
    github_api.routes[_RESOLVE] = httpx2.Response(
        422, json={"message": "Validation Failed"}
    )

    assert await github_api.read(_source()) is SkillSourceReadFailure.SOURCE_UNAVAILABLE
    assert len(github_api.requests) == 1


def _private_source(
    connection_id: str = _CONNECTION_ID, repository: str = _REPO
) -> GitHubSourceConfig:
    return GitHubSourceConfig(
        repository_url=f"https://github.com/{repository}",
        ref=_REF,
        directory="skills",
        access=GitHubAppRepositoryAccess(
            type="github_app", connection_id=connection_id
        ),
    )


def _installation_token_response(**fields: JsonValue) -> httpx2.Response:
    return httpx2.Response(
        201,
        json={
            "token": _INSTALLATION_TOKEN,
            "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            "permissions": {"contents": "read", "metadata": "read"},
            **fields,
        },
    )


@pytest.fixture(scope="module")
def app_signing_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def private_github(app_signing_key: rsa.RSAPrivateKey) -> FakeGitHub:
    github = FakeGitHub()
    private_key = app_signing_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    github.connections[_CONNECTION_ID] = GitHubAppCredentials(
        GitHubAppConnectionDefinition(
            name="Internal skills",
            repository_url=f"https://github.com/{_REPO}",
            repository_id=_REPOSITORY_ID,
            app_id=_APP_ID,
            installation_id=_INSTALLATION_ID,
        ),
        SecretStr(private_key.decode()),
    )
    github.routes[_TOKEN_URL] = _installation_token_response()
    github.routes[_API] = httpx2.Response(
        200, json={"id": _REPOSITORY_ID, "private": True}
    )
    return github


@pytest.mark.asyncio
async def test_github_app_verifies_private_directory_without_fetching_blobs(
    private_github: FakeGitHub,
) -> None:
    private_github.routes[_TOKEN_URL] = _installation_token_response(
        permissions={"contents": "read"}, repositories=[{"id": _REPOSITORY_ID}]
    )
    private_github.routes[_LIST] = _tree(
        _directory("skills"), _blob("skills/SKILL.md", _SKILL_MD)
    )

    assert await private_github.verify_access(_private_source()) is True
    assert [str(request.url) for request in private_github.requests] == [
        _TOKEN_URL,
        _API,
        _RESOLVE,
        _LIST,
    ]


@pytest.mark.asyncio
async def test_github_app_reads_private_snapshot_with_scoped_installation_token(
    private_github: FakeGitHub, app_signing_key: rsa.RSAPrivateKey
) -> None:
    entrypoint = _blob("skills/SKILL.md", _SKILL_MD)
    supporting_content = b"\x00\xff"
    supporting_file = _blob("skills/data.bin", supporting_content)
    private_github.routes[_LIST] = _tree(
        _directory("skills"), entrypoint, supporting_file
    )
    entrypoint_url = f"{_API}/git/blobs/{entrypoint['sha']}"
    supporting_url = f"{_API}/git/blobs/{supporting_file['sha']}"
    private_github.routes[entrypoint_url] = httpx2.Response(200, content=_SKILL_MD)
    private_github.routes[supporting_url] = httpx2.Response(
        200, content=supporting_content
    )

    snapshot = await private_github.read(_private_source())

    assert isinstance(snapshot, SkillSourceSnapshot)
    assert snapshot.commit_id == _COMMIT
    (skill,) = snapshot.skills
    assert (skill.name, skill.skill_md) == ("build", _SKILL_MD)
    (file,) = skill.files
    assert (file.path, file.content) == ("data.bin", supporting_content)
    assert [
        (request.method, str(request.url)) for request in private_github.requests
    ] == [
        ("POST", _TOKEN_URL),
        ("GET", _API),
        ("GET", _RESOLVE),
        ("GET", _LIST),
        ("GET", entrypoint_url),
        ("GET", supporting_url),
    ]
    token_request, *api_requests = private_github.requests
    assert loads(token_request.content) == {
        "repository_ids": [_REPOSITORY_ID],
        "permissions": {"contents": "read"},
    }
    scheme, app_jwt = token_request.headers["authorization"].split(" ", 1)
    assert scheme == "Bearer"
    claims = jwt.decode(
        app_jwt,
        app_signing_key.public_key(),
        algorithms=["RS256"],
        issuer=str(_APP_ID),
        options={"require": ["iss", "iat", "exp"]},
    )
    assert 0 < claims["exp"] - claims["iat"] <= 600
    for request in api_requests:
        assert request.headers["authorization"] == f"Bearer {_INSTALLATION_TOKEN}"
    for request in api_requests[-2:]:
        assert request.headers["accept"] == "application/vnd.github.raw+json"
    for request in private_github.requests:
        assert not {"cookie", "proxy-authorization"} & request.headers.keys()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "config,expected",
    [
        (
            _private_source(connection_id="unknown"),
            SkillSourceReadFailure.CONNECTION_NOT_CONFIGURED,
        ),
        (
            _private_source(repository="Owner/other"),
            SkillSourceReadFailure.ACCESS_DENIED,
        ),
    ],
    ids=["unknown-alias", "repository-mismatch"],
)
async def test_github_app_rejects_unbound_sources_without_a_request(
    private_github: FakeGitHub,
    config: GitHubSourceConfig,
    expected: SkillSourceReadFailure,
) -> None:
    assert await private_github.verify_access(config) is expected
    assert await private_github.read(config) is expected
    assert not private_github.requests


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 404, 422])
async def test_github_app_installation_denial_stops_before_repository_access(
    private_github: FakeGitHub, status: int
) -> None:
    private_github.routes[_TOKEN_URL] = httpx2.Response(status)

    assert (
        await private_github.verify_access(_private_source())
        is SkillSourceReadFailure.ACCESS_DENIED
    )
    assert [str(request.url) for request in private_github.requests] == [_TOKEN_URL]


@pytest.mark.asyncio
async def test_github_app_wrong_repository_id_blocks_ref_lookup(
    private_github: FakeGitHub,
) -> None:
    private_github.routes[_API] = httpx2.Response(
        200, json={"id": _REPOSITORY_ID + 1, "private": True}
    )

    assert (
        await private_github.read(_private_source())
        is SkillSourceReadFailure.ACCESS_DENIED
    )
    assert [str(request.url) for request in private_github.requests] == [
        _TOKEN_URL,
        _API,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [_TOKEN_URL, _API], ids=["token", "repository"])
async def test_github_app_never_follows_credentialed_redirects(
    private_github: FakeGitHub, stage: str
) -> None:
    private_github.routes[stage] = httpx2.Response(
        307, headers={"Location": _UNTRUSTED_URL}
    )

    assert (
        await private_github.read(_private_source())
        is SkillSourceReadFailure.SOURCE_UNAVAILABLE
    )
    expected_requests = [_TOKEN_URL] if stage == _TOKEN_URL else [_TOKEN_URL, _API]
    assert [
        str(request.url) for request in private_github.requests
    ] == expected_requests


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields,expected",
    [
        ({"token": "invalid token"}, SkillSourceReadFailure.SOURCE_UNAVAILABLE),
        (
            {"expires_at": "2099-01-01T00:00:00"},
            SkillSourceReadFailure.SOURCE_UNAVAILABLE,
        ),
        ({"expires_at": "2000-01-01T00:00:00Z"}, SkillSourceReadFailure.ACCESS_DENIED),
        ({"permissions": {"metadata": "read"}}, SkillSourceReadFailure.ACCESS_DENIED),
        ({"permissions": {"contents": "write"}}, SkillSourceReadFailure.ACCESS_DENIED),
        (
            {"permissions": {"contents": "read", "issues": "read"}},
            SkillSourceReadFailure.ACCESS_DENIED,
        ),
        (
            {"repositories": [{"id": _REPOSITORY_ID + 1}]},
            SkillSourceReadFailure.ACCESS_DENIED,
        ),
        (
            {"repositories": [{"id": _REPOSITORY_ID}, {"id": _REPOSITORY_ID + 1}]},
            SkillSourceReadFailure.ACCESS_DENIED,
        ),
    ],
    ids=[
        "malformed-token",
        "naive-expiry",
        "expired",
        "no-contents",
        "write",
        "extra-permission",
        "wrong-repository",
        "extra-repository",
    ],
)
async def test_github_app_rejects_unusable_tokens_before_repository_access(
    private_github: FakeGitHub,
    fields: dict[str, JsonValue],
    expected: SkillSourceReadFailure,
) -> None:
    private_github.routes[_TOKEN_URL] = _installation_token_response(**fields)

    assert await private_github.read(_private_source()) is expected
    assert [str(request.url) for request in private_github.requests] == [_TOKEN_URL]


@pytest.mark.asyncio
async def test_github_app_missing_ref_is_not_an_access_denial(
    private_github: FakeGitHub,
) -> None:
    private_github.routes[_RESOLVE] = httpx2.Response(404)

    assert (
        await private_github.read(_private_source())
        is SkillSourceReadFailure.REF_NOT_FOUND
    )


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
    github_api.routes[_RESOLVE] = httpx2.Response(status, headers=headers)

    assert await github_api.read(_source()) is expected
    assert len(github_api.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [_RESOLVE, _LIST])
async def test_malformed_dependency_json_is_unavailable(stage: str) -> None:
    github_api = FakeGitHub()
    github_api.routes[stage] = httpx2.Response(200, content=b"{invalid]")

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
    github_api.routes[_LIST] = httpx2.Response(
        200,
        content=f'{{"sha":"{_TREE}","truncated":true,"truncated":false,"tree":[]}}'.encode(),
    )

    assert (
        await github_api.read(_source(".")) is SkillSourceReadFailure.SOURCE_UNAVAILABLE
    )


@pytest.mark.asyncio
async def test_tree_must_match_resolved_tree_sha() -> None:
    github_api = FakeGitHub()
    github_api.routes[_LIST] = httpx2.Response(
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
    github_api.routes[f"{_RAW}/{path}"] = httpx2.Response(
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


class OversizedStream(httpx2.AsyncByteStream):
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
    github_api.routes[stage] = httpx2.Response(200, stream=stream)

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
    github_api.routes[f"{_RAW}/{path}"] = httpx2.Response(200, stream=stream)

    assert (
        await github_api.read(_source()) is SkillSourceReadFailure.SOURCE_LIMIT_EXCEEDED
    )
    assert stream.closed


@pytest.mark.asyncio
async def test_dependency_timeout_is_typed() -> None:
    github_api = FakeGitHub()

    def timeout(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("upstream timeout", request=request)

    github_api.routes[_RESOLVE] = timeout

    assert await github_api.read(_source()) is SkillSourceReadFailure.UPSTREAM_TIMED_OUT
