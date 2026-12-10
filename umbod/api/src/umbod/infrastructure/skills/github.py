import asyncio
from hashlib import sha1
from http import HTTPStatus
from typing import Literal

from pydantic import ValidationError

from umbod.core.skills.github_app_connections import GitHubAppCredentials
from umbod.core.skills.github_app_ports import GitHubAppCredentialsReader
from umbod.core.network.http import AsyncHttpClient
from umbod.core.skills.configuration import GitHubSourceConfig, PublicRepositoryAccess
from umbod.core.skills.frontmatter import read_skill_frontmatter
from umbod.core.skills.models import Skill, SkillFile
from umbod.core.skills.sources import (
    GitSkillSource,
    SkillSourceReadFailure,
    SkillSourceSnapshot,
)

from .extension_format import to_extension_skill
from .github_app import authenticate_github_app, open_github_repository
from .github_http import GitHubHttp
from .github_tree import (
    BlobEntry,
    RecursiveTree,
    ResolvedCommit,
    SkillTree,
    plan_skills,
    verify_directory,
)

_SNAPSHOT_TIMEOUT_SECONDS = 30.0
type ReadResult = SkillSourceSnapshot | SkillSourceReadFailure


def _github_config(
    source: GitSkillSource,
) -> GitHubSourceConfig | SkillSourceReadFailure:
    if isinstance(source, GitHubSourceConfig):
        return source
    try:
        return GitHubSourceConfig(
            repository_url=source.repository_url,
            ref=source.ref,
            directory=source.directory,
            access=PublicRepositoryAccess(type="public"),
        )
    except ValidationError:
        return SkillSourceReadFailure.SOURCE_UNAVAILABLE


def _skill(
    entrypoint: bytes, files: tuple[SkillFile, ...]
) -> Skill | SkillSourceReadFailure:
    try:
        name, description = read_skill_frontmatter(entrypoint)
        skill = Skill(
            name=name, description=description, skill_md=entrypoint, files=files
        )
        to_extension_skill(skill)
        return skill
    except ValueError:
        return SkillSourceReadFailure.INVALID_SKILL


class GitHubSkillSourceReader:
    def __init__(
        self, client: AsyncHttpClient, connections: GitHubAppCredentialsReader
    ) -> None:
        self._client = client
        self._connections = connections

    async def verify_connection(
        self, credentials: GitHubAppCredentials
    ) -> Literal[True] | SkillSourceReadFailure:
        try:
            async with asyncio.timeout(_SNAPSHOT_TIMEOUT_SECONDS):
                result = await authenticate_github_app(self._client, credentials)
        except TimeoutError:
            return SkillSourceReadFailure.UPSTREAM_TIMED_OUT
        return result if isinstance(result, SkillSourceReadFailure) else True

    async def verify_access(
        self, config: GitHubSourceConfig
    ) -> Literal[True] | SkillSourceReadFailure:
        try:
            async with asyncio.timeout(_SNAPSHOT_TIMEOUT_SECONDS):
                reader = await self._repository(config)
                if isinstance(reader, SkillSourceReadFailure):
                    return reader
                location = await reader.read_location(config.ref)
        except TimeoutError:
            return SkillSourceReadFailure.UPSTREAM_TIMED_OUT
        except UnicodeEncodeError:
            return SkillSourceReadFailure.SOURCE_UNAVAILABLE
        if isinstance(location, SkillSourceReadFailure):
            return location
        _, tree = location
        return verify_directory(tree, config.directory)

    async def read_snapshot(self, source: GitSkillSource) -> ReadResult:
        config = _github_config(source)
        if isinstance(config, SkillSourceReadFailure):
            return config
        try:
            async with asyncio.timeout(_SNAPSHOT_TIMEOUT_SECONDS):
                reader = await self._repository(config)
                if isinstance(reader, SkillSourceReadFailure):
                    return reader
                return await reader.read(config.ref, config.directory)
        except TimeoutError:
            return SkillSourceReadFailure.UPSTREAM_TIMED_OUT
        except UnicodeEncodeError:
            return SkillSourceReadFailure.SOURCE_UNAVAILABLE

    async def _repository(
        self, config: GitHubSourceConfig
    ) -> _GitHubRepositoryReader | SkillSourceReadFailure:
        http = await open_github_repository(self._client, self._connections, config)
        if isinstance(http, SkillSourceReadFailure):
            return http
        return _GitHubRepositoryReader(
            http, config.repository_url.removeprefix("https://github.com/")
        )


class _GitHubRepositoryReader:
    def __init__(self, http: GitHubHttp, repository: str) -> None:
        self._http = http
        self._repository = repository

    async def read(self, ref: str, directory: str) -> ReadResult:
        location = await self.read_location(ref)
        if isinstance(location, SkillSourceReadFailure):
            return location
        commit, tree = location
        plan = plan_skills(tree, directory)
        if isinstance(plan, SkillSourceReadFailure):
            return plan
        return await self._snapshot(commit.sha, plan)

    async def read_location(
        self, ref: str
    ) -> tuple[ResolvedCommit, RecursiveTree] | SkillSourceReadFailure:
        commit = await self._resolve(ref)
        if isinstance(commit, SkillSourceReadFailure):
            return commit
        tree = await self._http.recursive_tree(self._repository, commit.commit.tree.sha)
        if isinstance(tree, SkillSourceReadFailure):
            return tree
        if tree.sha != commit.commit.tree.sha:
            return SkillSourceReadFailure.SOURCE_UNAVAILABLE
        return commit, tree

    async def _resolve(self, ref: str) -> ResolvedCommit | SkillSourceReadFailure:
        result = await self._http.resolve_commit(self._repository, ref)
        if result is not HTTPStatus.NOT_FOUND:
            return result
        repo = await self._http.repository(self._repository)
        if repo is HTTPStatus.NOT_FOUND:
            return SkillSourceReadFailure.ACCESS_DENIED
        if isinstance(repo, SkillSourceReadFailure):
            return repo
        if repo.private and not self._http.authenticated:
            return SkillSourceReadFailure.ACCESS_DENIED
        return SkillSourceReadFailure.REF_NOT_FOUND

    async def _snapshot(
        self, commit_id: str, plan: tuple[SkillTree, ...]
    ) -> ReadResult:
        skills: dict[str, Skill] = {}
        for skill_tree in plan:
            skill = await self._read_skill(commit_id, skill_tree)
            if isinstance(skill, SkillSourceReadFailure):
                return skill
            if skill.name in skills:
                return SkillSourceReadFailure.DUPLICATE_SKILL_NAME
            skills[skill.name] = skill
        return SkillSourceSnapshot(commit_id=commit_id, skills=tuple(skills.values()))

    async def _read_blob(
        self, commit_id: str, blob: BlobEntry
    ) -> bytes | SkillSourceReadFailure:
        body = await self._http.blob(
            self._repository, commit_id, blob.path, blob.sha, blob.size
        )
        if isinstance(body, SkillSourceReadFailure):
            return body
        if len(body) != blob.size:
            return SkillSourceReadFailure.SOURCE_UNAVAILABLE
        digest = sha1(f"blob {blob.size}\0".encode(), usedforsecurity=False)
        digest.update(body)
        if digest.hexdigest() != blob.sha:
            return SkillSourceReadFailure.SOURCE_UNAVAILABLE
        return body

    async def _read_skill(
        self, commit_id: str, tree: SkillTree
    ) -> Skill | SkillSourceReadFailure:
        entrypoint = await self._read_blob(commit_id, tree.entrypoint)
        if isinstance(entrypoint, SkillSourceReadFailure):
            return entrypoint
        files: list[SkillFile] = []
        prefix = f"{tree.root}/" if tree.root else ""
        for blob in tree.support:
            body = await self._read_blob(commit_id, blob)
            if isinstance(body, SkillSourceReadFailure):
                return body
            try:
                files.append(
                    SkillFile(path=blob.path.removeprefix(prefix), content=body)
                )
            except ValidationError:
                return SkillSourceReadFailure.INVALID_SKILL
        return _skill(entrypoint, tuple(files))
