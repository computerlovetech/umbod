import asyncio
from hashlib import sha1
from http import HTTPStatus
from typing import Literal
from urllib.parse import quote

from pydantic import ValidationError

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


def _public_config(
    source: GitSkillSource,
) -> GitHubSourceConfig | SkillSourceReadFailure:
    if isinstance(source, GitHubSourceConfig):
        if not isinstance(source.access, PublicRepositoryAccess):
            return SkillSourceReadFailure.UNSUPPORTED_ACCESS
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


class PublicGitHubSkillSourceReader:
    def __init__(self, client: AsyncHttpClient) -> None:
        self._http = GitHubHttp(client)

    async def verify_access(
        self, config: GitHubSourceConfig
    ) -> Literal[True] | SkillSourceReadFailure:
        if not isinstance(config.access, PublicRepositoryAccess):
            return SkillSourceReadFailure.UNSUPPORTED_ACCESS
        try:
            async with asyncio.timeout(_SNAPSHOT_TIMEOUT_SECONDS):
                repository = config.repository_url.removeprefix("https://github.com/")
                location = await self._read_location(repository, config.ref)
        except TimeoutError:
            return SkillSourceReadFailure.UPSTREAM_TIMED_OUT
        except UnicodeEncodeError:
            return SkillSourceReadFailure.SOURCE_UNAVAILABLE
        if isinstance(location, SkillSourceReadFailure):
            return location
        _, tree = location
        return verify_directory(tree, config.directory)

    async def read_snapshot(self, source: GitSkillSource) -> ReadResult:
        config = _public_config(source)
        if isinstance(config, SkillSourceReadFailure):
            return config
        try:
            async with asyncio.timeout(_SNAPSHOT_TIMEOUT_SECONDS):
                return await self._read(config)
        except TimeoutError:
            return SkillSourceReadFailure.UPSTREAM_TIMED_OUT
        except UnicodeEncodeError:
            return SkillSourceReadFailure.SOURCE_UNAVAILABLE

    async def _read(self, config: GitHubSourceConfig) -> ReadResult:
        repository = config.repository_url.removeprefix("https://github.com/")
        location = await self._read_location(repository, config.ref)
        if isinstance(location, SkillSourceReadFailure):
            return location
        commit, tree = location
        plan = plan_skills(tree, config.directory)
        if isinstance(plan, SkillSourceReadFailure):
            return plan
        return await self._snapshot(f"{repository}/{commit.sha}", commit.sha, plan)

    async def _read_location(
        self, repository: str, ref: str
    ) -> tuple[ResolvedCommit, RecursiveTree] | SkillSourceReadFailure:
        commit = await self._resolve(repository, ref)
        if isinstance(commit, SkillSourceReadFailure):
            return commit
        tree = await self._http.recursive_tree(repository, commit.commit.tree.sha)
        if isinstance(tree, SkillSourceReadFailure):
            return tree
        if tree.sha != commit.commit.tree.sha:
            return SkillSourceReadFailure.SOURCE_UNAVAILABLE
        return commit, tree

    async def _resolve(
        self, repository: str, ref: str
    ) -> ResolvedCommit | SkillSourceReadFailure:
        result = await self._http.resolve_commit(repository, ref)
        if result is not HTTPStatus.NOT_FOUND:
            return result
        repo = await self._http.repository(repository)
        if repo is HTTPStatus.NOT_FOUND:
            return SkillSourceReadFailure.ACCESS_DENIED
        if isinstance(repo, SkillSourceReadFailure):
            return repo
        if repo.private:
            return SkillSourceReadFailure.ACCESS_DENIED
        return SkillSourceReadFailure.REF_NOT_FOUND

    async def _snapshot(
        self, pinned_repository: str, commit_id: str, plan: tuple[SkillTree, ...]
    ) -> ReadResult:
        skills: dict[str, Skill] = {}
        for skill_tree in plan:
            skill = await self._read_skill(pinned_repository, skill_tree)
            if isinstance(skill, SkillSourceReadFailure):
                return skill
            if skill.name in skills:
                return SkillSourceReadFailure.DUPLICATE_SKILL_NAME
            skills[skill.name] = skill
        return SkillSourceSnapshot(commit_id=commit_id, skills=tuple(skills.values()))

    async def _read_blob(
        self, pinned_repository: str, blob: BlobEntry
    ) -> bytes | SkillSourceReadFailure:
        body = await self._http.raw(
            f"{pinned_repository}/{quote(blob.path, safe='/')}", blob.size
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
        self, pinned_repository: str, tree: SkillTree
    ) -> Skill | SkillSourceReadFailure:
        entrypoint = await self._read_blob(pinned_repository, tree.entrypoint)
        if isinstance(entrypoint, SkillSourceReadFailure):
            return entrypoint
        files: list[SkillFile] = []
        prefix = f"{tree.root}/" if tree.root else ""
        for blob in tree.support:
            body = await self._read_blob(pinned_repository, blob)
            if isinstance(body, SkillSourceReadFailure):
                return body
            try:
                files.append(
                    SkillFile(path=blob.path.removeprefix(prefix), content=body)
                )
            except ValidationError:
                return SkillSourceReadFailure.INVALID_SKILL
        return _skill(entrypoint, tuple(files))
