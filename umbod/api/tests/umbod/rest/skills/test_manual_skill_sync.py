from collections.abc import Iterator
from typing import Literal
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.routing import Mount

from umbod.config import AdminAuthConfig, AppConfig
from umbod.config.defaults import PUBLIC_SITE_ORIGIN
from umbod.core.skills.configuration import GitHubSourceConfig
from umbod.core.skills.models import Skill, SkillFile
from umbod.core.skills.ports import SkillSourceAccessChecker, SkillSourceReader
from umbod.core.skills.sources import (
    GitSkillSource,
    SkillSourceReadFailure,
    SkillSourceSnapshot,
)
from umbod.rest.main import create_app
from umbod.rest.skills.dependencies import (
    get_skill_source_access_checker,
    get_skill_source_reader,
)

_SOURCES = "/api/admin/skill-sources"
_COMMIT = "a" * 40
_VERSION = {"expected_configuration_version": 1}


def _skill_snapshot() -> SkillSourceSnapshot:
    return SkillSourceSnapshot(
        commit_id=_COMMIT,
        skills=(
            Skill(
                name="triage",
                description="Triage incoming work",
                skill_md=b"---\nname: triage\ndescription: Triage incoming work\n---\n",
                files=(SkillFile(path="assets/data.bin", content=b"\x00\xff"),),
            ),
        ),
    )


class RecordedSkillReader:
    def __init__(self) -> None:
        self.outcome: SkillSourceSnapshot | SkillSourceReadFailure = _skill_snapshot()
        self.reads: list[GitSkillSource] = []
        self.access_outcome: Literal[True] | SkillSourceReadFailure = True

    async def verify_access(
        self, config: GitHubSourceConfig
    ) -> Literal[True] | SkillSourceReadFailure:
        return self.access_outcome

    async def read_snapshot(
        self, source: GitSkillSource
    ) -> SkillSourceSnapshot | SkillSourceReadFailure:
        self.reads.append(source)
        return self.outcome


def _source(ref: str) -> dict[str, object]:
    return {
        "name": "Team skill source",
        "type": "github",
        "config": {
            "repository_url": "https://github.com/acme/agent-skills",
            "ref": ref,
            "directory": "skills",
            "access": {"type": "public"},
        },
    }


def _configure(client: TestClient) -> str:
    response = client.post(_SOURCES, json=_source("main"))
    assert response.status_code == 201
    return response.headers["Location"]


def _app(settings: AppConfig, reader: RecordedSkillReader) -> FastAPI:
    app = create_app(settings)
    admin = next(
        route.app
        for route in app.routes
        if isinstance(route, Mount) and route.path == "/api/admin"
    )
    assert isinstance(admin, FastAPI)

    def reader_provider() -> SkillSourceReader:
        return reader

    def checker_provider() -> SkillSourceAccessChecker:
        return reader

    admin.dependency_overrides[get_skill_source_reader] = reader_provider
    admin.dependency_overrides[get_skill_source_access_checker] = checker_provider
    return app


@pytest.fixture
def settings() -> AppConfig:
    return AppConfig(
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "simulation", "simulated_admin": True},
    )


@pytest.fixture
def reader() -> RecordedSkillReader:
    return RecordedSkillReader()


@pytest.fixture
def client(settings: AppConfig, reader: RecordedSkillReader) -> Iterator[TestClient]:
    with TestClient(_app(settings, reader)) as client:
        yield client


def test_publish_promotes_the_reviewed_commit_without_rereading_github(
    client: TestClient, reader: RecordedSkillReader
) -> None:
    sync = f"{_configure(client)}/sync"
    assert client.get(sync).json() == {
        "configuration_version": 1,
        "published": {"kind": "unpublished"},
    }
    assert not reader.reads

    preview = client.post(f"{sync}/previews", json=_VERSION)
    assert preview.status_code == 200
    assert preview.headers["Cache-Control"] == "no-store"
    result = preview.json()
    assert result["commit_id"] == _COMMIT
    assert result["configuration_version"] == 1
    assert result["publication_version"] == 0
    assert result["skill_count"] == 1
    assert result["diff"] == {"added": ["triage"], "changed": [], "removed": []}
    assert result["checked_at"].endswith("Z")
    assert client.get(sync).json()["published"] == {"kind": "unpublished"}

    reader.outcome = SkillSourceReadFailure.SOURCE_UNAVAILABLE
    publication = client.post(f"{sync}/previews/{result['candidate_id']}/publish")

    assert publication.status_code == 200
    assert publication.headers["Cache-Control"] == "no-store"
    assert publication.json() == {
        "kind": "published",
        "configuration_version": 1,
        "publication_version": 1,
        "commit_id": _COMMIT,
        "skill_count": 1,
    }
    assert client.get(sync).json()["published"] == publication.json()
    assert len(reader.reads) == 1
    replay = client.post(f"{sync}/previews/{result['candidate_id']}/publish")
    assert replay.status_code == 409
    assert replay.json() == {"detail": {"code": "candidate_not_pending"}}


def test_changed_settings_invalidate_a_preview_and_reject_the_old_editor_before_egress(
    client: TestClient, reader: RecordedSkillReader
) -> None:
    location = _configure(client)
    preview = client.post(f"{location}/sync/previews", json=_VERSION)
    assert preview.status_code == 200
    candidate = preview.json()["candidate_id"]
    assert (
        client.put(location, json={**_source("release"), **_VERSION}).status_code == 200
    )

    stale = client.post(f"{location}/sync/previews", json=_VERSION)
    publication = client.post(f"{location}/sync/previews/{candidate}/publish")

    assert stale.status_code == publication.status_code == 409
    assert stale.json() == {"detail": {"code": "stale_preview"}}
    assert len(reader.reads) == 1
    assert client.get(f"{location}/sync").json() == {
        "configuration_version": 2,
        "published": {"kind": "unpublished"},
    }


def test_failed_access_check_does_not_discard_a_pending_preview(
    client: TestClient, reader: RecordedSkillReader
) -> None:
    location = _configure(client)
    previews = f"{location}/sync/previews"
    preview = client.post(previews, json=_VERSION)
    assert preview.status_code == 200
    reader.access_outcome = SkillSourceReadFailure.DIRECTORY_NOT_FOUND

    rejected = client.put(location, json={**_source("release"), **_VERSION})

    assert rejected.status_code == 422
    assert rejected.json() == {"detail": {"code": "directory_not_found"}}
    assert (
        client.post(f"{previews}/{preview.json()['candidate_id']}/publish").status_code
        == 200
    )


def test_preview_exposes_safe_typed_failures(
    client: TestClient, reader: RecordedSkillReader, subtests: pytest.Subtests
) -> None:
    previews = f"{_configure(client)}/sync/previews"
    for failure, status in (
        (SkillSourceReadFailure.ACCESS_DENIED, 422),
        (SkillSourceReadFailure.REF_NOT_FOUND, 422),
        (SkillSourceReadFailure.DIRECTORY_NOT_FOUND, 422),
        (SkillSourceReadFailure.INVALID_SKILL, 422),
        (SkillSourceReadFailure.SOURCE_UNAVAILABLE, 502),
        (SkillSourceReadFailure.UPSTREAM_RATE_LIMITED, 503),
        (SkillSourceReadFailure.UPSTREAM_TIMED_OUT, 504),
    ):
        with subtests.test(failure=failure.value):
            reader.outcome = failure

            response = client.post(previews, json=_VERSION)

            assert response.status_code == status
            assert response.json() == {"detail": {"code": failure.value}}


@pytest.mark.parametrize(
    ("authentication", "status"),
    [
        (AdminAuthConfig(mode="jwt"), 401),
        (AdminAuthConfig(mode="simulation", simulated_admin=False), 403),
    ],
)
def test_sync_routes_require_administrator_access_before_reading_sources(
    settings: AppConfig,
    reader: RecordedSkillReader,
    authentication: AdminAuthConfig,
    status: int,
) -> None:
    settings = settings.model_copy(update={"admin_authentication": authentication})
    sync = f"{_SOURCES}/{uuid4()}/sync"
    with TestClient(_app(settings, reader)) as denied:
        assert denied.get(sync).status_code == status
        assert denied.post(f"{sync}/previews", json=_VERSION).status_code == status
        assert denied.post(f"{sync}/previews/{uuid4()}/publish").status_code == status
    assert not reader.reads


def test_browser_mutations_require_the_web_request_header(
    client: TestClient, reader: RecordedSkillReader
) -> None:
    sync = f"{_configure(client)}/sync"
    previews = f"{sync}/previews"
    cookie = {"Cookie": "gateway=yes"}
    trusted = {**cookie, "Origin": PUBLIC_SITE_ORIGIN}
    web = {**trusted, "X-Umbod-Web-Request": "1"}
    initial = client.get(sync).raise_for_status().json()

    assert client.post(previews, json=_VERSION, headers=cookie).status_code == 403
    assert client.post(previews, json=_VERSION, headers=trusted).status_code == 403
    assert not reader.reads
    assert client.get(sync).json() == initial

    preview = client.post(previews, json=_VERSION, headers=web)
    assert preview.status_code == 200
    assert len(reader.reads) == 1
    publish = f"{previews}/{preview.json()['candidate_id']}/publish"

    assert client.post(publish, headers=cookie).status_code == 403
    assert client.post(publish, headers=trusted).status_code == 403
    assert client.get(sync).json() == initial

    publication = client.post(publish, headers=web)
    assert publication.status_code == 200
    assert publication.json()["commit_id"] == _COMMIT
    assert client.get(sync).json()["published"] == publication.json()
    assert len(reader.reads) == 1
