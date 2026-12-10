from typing import Annotated, Never
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import ConfigDict, Field, SecretStr

from umbod.core.skills.github_app_connections import (
    GitHubAppConnection,
    GitHubAppConnectionDefinition,
    GitHubAppConnectionFailure,
    GitHubAppCredentials,
)
from umbod.core.skills.github_app_ports import (
    GitHubAppConnectionStore,
    GitHubAppConnectionVerifier,
)
from umbod.core.skills.sources import SkillSourceReadFailure
from umbod.proxies import Model

from .dependencies import get_github_app_connection_verifier, get_github_app_connections
from .models import (
    RepositoryAccessFailureResponse,
    SourceFailureResponse,
    ValidationFailureResponse,
)
from .route_policy import SkillSourceRoute, raise_read_failure

router = APIRouter(
    prefix="/skill-source-github-app-connections",
    tags=["skill-sources"],
    route_class=SkillSourceRoute,
    responses={
        401: {"description": "Administrator authentication required"},
        403: {"description": "Request forbidden"},
        500: {"model": SourceFailureResponse},
        503: {"model": SourceFailureResponse | RepositoryAccessFailureResponse},
    },
)
Store = Annotated[GitHubAppConnectionStore, Depends(get_github_app_connections)]
Verifier = Annotated[
    GitHubAppConnectionVerifier, Depends(get_github_app_connection_verifier)
]
PrivateKey = Annotated[
    SecretStr, Field(min_length=1, max_length=16_384, repr=False, exclude=True)
]
_WRITE_FAILURES = {
    422: {"model": ValidationFailureResponse | RepositoryAccessFailureResponse},
    502: {"model": RepositoryAccessFailureResponse},
    504: {"model": RepositoryAccessFailureResponse},
}


class GitHubAppConnectionCreate(GitHubAppConnectionDefinition):
    private_key: PrivateKey

    def definition(self) -> GitHubAppConnectionDefinition:
        return GitHubAppConnectionDefinition.model_validate(self.model_dump())


class GitHubAppKeyReplacement(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    private_key: PrivateKey


class GitHubAppConnectionList(Model):
    items: tuple[GitHubAppConnection, ...]


def _raise_store_failure(failure: GitHubAppConnectionFailure) -> Never:
    status = 404 if failure is GitHubAppConnectionFailure.NOT_FOUND else 503
    raise HTTPException(status_code=status, detail={"code": failure.value})


async def _verify(
    credentials: GitHubAppCredentials, verifier: GitHubAppConnectionVerifier
) -> None:
    verification = await verifier.verify_connection(credentials)
    if isinstance(verification, SkillSourceReadFailure):
        raise_read_failure(verification)


@router.get("")
async def list_github_app_connections(store: Store) -> GitHubAppConnectionList:
    connections = await store.list_connections()
    if isinstance(connections, GitHubAppConnectionFailure):
        _raise_store_failure(connections)
    return GitHubAppConnectionList(items=connections)


@router.post("", status_code=201, responses=_WRITE_FAILURES)
async def create_github_app_connection(
    command: GitHubAppConnectionCreate,
    store: Store,
    verifier: Verifier,
) -> GitHubAppConnection:
    definition = command.definition()
    await _verify(GitHubAppCredentials(definition, command.private_key), verifier)
    created = await store.create(definition, command.private_key)
    if isinstance(created, GitHubAppConnectionFailure):
        _raise_store_failure(created)
    return created


@router.put(
    "/{connection_id}/key",
    status_code=204,
    responses={404: {"model": SourceFailureResponse}, **_WRITE_FAILURES},
)
async def replace_github_app_private_key(
    connection_id: UUID,
    command: GitHubAppKeyReplacement,
    store: Store,
    verifier: Verifier,
) -> Response:
    connection = await store.get_connection(str(connection_id))
    if isinstance(connection, GitHubAppConnectionFailure):
        _raise_store_failure(connection)
    await _verify(GitHubAppCredentials(connection, command.private_key), verifier)
    stored = await store.replace_key(str(connection_id), command.private_key)
    if isinstance(stored, GitHubAppConnectionFailure):
        _raise_store_failure(stored)
    return Response(status_code=204)
