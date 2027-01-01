from collections.abc import Iterator
from typing import Literal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.downstream_mcp_aggregates import AggregateHarness, command, database_harness
from tests.umbod.rest.connectors.deletion_review_http import DeletionReviewHttp, REVIEWS as _PREFIX
from tests.umbod.rest.connectors.review_workspace import WorkspaceVerifier, browser_html
from tests.umbod.rest.groups.deletion_review_http import REVIEWS as _ACTIONS
from umbod.config import AppConfig
from umbod.core.administrator.connectors.deletion import ConnectorDeletion, DeletableKind, DeletionRejected, PreparedConnectorDeletion
from umbod.core.administrator.action_reviews import ActionReview, Review, ReviewActor, ReviewDecision, create_action_reviews
from umbod.core.administrator.human_interaction import Mechanism
from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery, CredentialFound, CredentialMissing
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import Database, PersistenceOperationError, PersistenceRuntime
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.hosting import review_host
from umbod.rest.action_reviews import get_reviews
from umbod.rest.connectors.deletion_reviews import PrepareReview
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories


_ORIGIN = "https://workspace.example"
_TARGET = {"connector_kind": "downstream_mcp", "connector_id": "alpha"}
_SDK_UUID = "abcdef01-2345-4678-8910-abcdef012345"
_SDK_ID = "sdk:" + _SDK_UUID
_WEB = {"Origin": _ORIGIN, "X-Umbod-Web-Request": "1"}
_APPROVE = {"decision": "approve"}
_ADMIN = {"Authorization": "Bearer reviewer"}
_EXTERNAL = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}


@pytest.fixture
def runtime() -> PersistenceRuntime:
    return create_inmemory_runtime()


@pytest.fixture
def client(
    runtime: PersistenceRuntime, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest,
) -> Iterator[TestClient]:
    local = getattr(request, "param", "production") == "local"
    config = AppConfig(
        runtime={"profile": "local", "auth": "simulation"} if local else {"profile": "production", "auth": "auth0"},
        rest={"metrics_enabled": False}, endpoints={"site_base_url": _ORIGIN},
        cors={"origins": ["https://other.example"]},
        admin_authentication={"mode": "simulation", "simulated_admin": True} if local else {
            "mode": "jwt", "environment": "production", "jwks_url": "https://identity.example/jwks",
        },
        oidc={"issuer_url": "https://identity.example/", "audience": "umbod-api"},
    )
    factories = ConnectorApiDependencyFactories.from_settings(config, runtime)
    app = create_app_with_dependency_factories(factories, admin_verifier=None if local else WorkspaceVerifier())
    monkeypatch.setattr(review_host, "browser_html", browser_html)
    with TestClient(app, base_url=_ORIGIN, headers={} if local else _ADMIN) as transport:
        yield transport


async def _seed(database: Database, mechanism: Mechanism) -> tuple[UUID, AggregateHarness]:
    harness = await database_harness(database, lambda phase: None)
    await harness.unit_of_work.create(command())
    target = await ConnectorDeletion(database).prepare("downstream_mcp", "alpha")
    assert isinstance(target, PreparedConnectorDeletion)
    reservation = await create_action_reviews(database, registry=DEFAULT_TARGET_REGISTRY).reserve(
        target, ReviewActor(subject="initiator", issuer="https://identity.example/"), "private-client", mechanism, "",
    )
    return reservation.attempt.interaction_id, harness


@pytest.fixture
def pending(client: TestClient, runtime: PersistenceRuntime, request: pytest.FixtureRequest) -> tuple[str, AggregateHarness]:
    mechanism = getattr(request, "param", Mechanism.BROWSER_REVIEW)
    identifier, harness = client.portal.call(_seed, runtime.database, mechanism)
    return f"{_PREFIX}/{identifier}", harness


@pytest.mark.parametrize("client", ["local", "production"], indirect=True)
def test_external_navigation_opens_inert_private_shell_before_explicit_workspace_approval(
    client: TestClient, pending: tuple[str, AggregateHarness],
) -> None:
    path, harness = pending
    shell = client.get(path + "/review", headers=_EXTERNAL)
    assert shell.status_code == 200 and shell.text == "<html>Review</html>"
    assert shell.headers["content-type"].startswith("text/html")
    assert "frame-ancestors 'none'" in shell.headers["content-security-policy"]
    assert client.get(path + "/decision").status_code == 405
    read = client.get(path, headers={"Sec-Fetch-Site": "same-origin"})
    assert read.json()["status"] == "pending"
    assert read.json()["target"]["display_name"] == "Alpha"
    credential = ConnectorIdQuery(connector_id="alpha")
    assert isinstance(client.portal.call(harness.credentials.get, credential), CredentialFound)
    client.cookies.set("session", "private-cookie")
    approved = client.post(path + "/decision", json=_APPROVE, headers=_WEB)
    assert approved.json()["receipt"] == {
        "connector": _TARGET, "deleted": True,
    }
    assert approved.json()["status"] == "completed"
    assert isinstance(client.portal.call(harness.credentials.get, credential), CredentialMissing)
    assert client.get(path).json() == approved.json()
    assert client.post(path + "/decision", json={"decision": "cancel"}, headers=_WEB).json() == approved.json()
    for response in (shell, read, approved):
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
        for private in ("secret-token", "example.test", "initiator", "reviewer", "revision", "private-client"):
            assert private not in response.text


@pytest.mark.parametrize("pending", [Mechanism.EMBEDDED_REVIEW], indirect=True)
def test_embedded_review_only_cancels_once_without_browser_fallback(
    client: TestClient, pending: tuple[str, AggregateHarness],
) -> None:
    path, harness = pending
    assert client.get(path + "/review").status_code == 404
    assert client.get(path).json()["mechanism"] == "embedded_review"
    cancel = client.post(path + "/decision", json={"decision": "cancel"}, headers=_WEB)
    assert cancel.json()["status"] == "cancelled"
    assert client.post(path + "/decision", json=_APPROVE, headers=_WEB).json() == cancel.json()
    credential = ConnectorIdQuery(connector_id="alpha")
    assert isinstance(client.portal.call(harness.credentials.get, credential), CredentialFound)


def test_unconfirmed_decision_uses_current_administrator_and_reconciles_by_read_only(
    client: TestClient, runtime: PersistenceRuntime, pending: tuple[str, AggregateHarness],
) -> None:
    path, _ = pending
    reviews = create_action_reviews(runtime.database, registry=DEFAULT_TARGET_REGISTRY)
    actors: list[ReviewActor] = []

    class LostAcknowledgement:
        async def decide_gui(
            self, identifier: UUID, actor: ReviewActor, decision: ReviewDecision, *, operation: Literal["delete_connector"],
        ) -> Review:
            actors.append(actor)
            await reviews.decide_gui(identifier, actor, decision, operation=operation)
            raise PersistenceOperationError("private-storage-information")

        async def inspect(self, identifier: UUID) -> ActionReview | None:
            return await reviews.inspect(identifier)

    admin = next(route.app for route in client.app.routes if isinstance(route, Mount) and route.path == "/api/admin")
    admin.dependency_overrides[get_reviews] = LostAcknowledgement
    result = client.post(path + "/decision", json=_APPROVE, headers=_WEB)
    assert result.status_code == 503
    assert result.json() == {"detail": {"code": "connector_setup_write_unconfirmed"}}
    assert result.headers["cache-control"] == "no-store"
    assert client.get(path).json()["status"] == "completed"
    assert actors == [ReviewActor(subject="reviewer", issuer="https://identity.example/")]


def test_only_the_authorized_action_route_can_open_or_decide_a_review(
    client: TestClient, pending: tuple[str, AggregateHarness],
) -> None:
    connector, _ = pending
    client.post("/api/admin/groups", json={"group_id": "alpha"}).raise_for_status()
    target = {"operation": "delete_group", "group_id": "alpha", "expected_revision": 1}
    machine = {**_WEB, "Authorization": "Bearer machine@clients"}
    assert client.post(_ACTIONS, headers=machine, json=target).status_code == 404
    group = client.post(_ACTIONS, headers=_WEB, json=target).raise_for_status().json()
    path = f"{_ACTIONS}/{group['interaction_id']}"
    shell = client.get(path + "/review", headers=_EXTERNAL)
    assert shell.text == "<html>Action review</html>"
    assert "frame-ancestors 'none'" in shell.headers["content-security-policy"]
    for wrong in (path.replace(_ACTIONS, _PREFIX), connector.replace(_PREFIX, _ACTIONS)):
        assert client.get(wrong).status_code == 404
        assert client.get(wrong + "/review").status_code == 404
        assert client.post(wrong + "/decision", headers=_WEB, json=_APPROVE).status_code == 404
    for headers in (machine, {**_WEB, "Origin": "https://other.example"}):
        assert client.post(path + "/decision", headers=headers, json=_APPROVE).status_code == 404
    assert client.post(path + "/decision?x=1", headers=_WEB, json=_APPROVE).status_code == 404
    assert client.get(connector).json()["status"] == "pending"
    assert client.get(path).json() == group
    result = client.post(path + "/decision", headers=_WEB, json=_APPROVE).raise_for_status().json()
    assert result["receipt"] == {"group_id": "alpha", "deleted": True}
    assert client.get(path).json() == result


def test_changed_publication_requires_new_intent(client: TestClient, pending: tuple[str, AggregateHarness]) -> None:
    path, harness = pending
    client.portal.call(harness.publishing.publish_connector, "alpha")
    result = client.post(path + "/decision", json=_APPROVE, headers=_WEB)
    assert result.json()["status"] == "stale"
    assert result.json()["mutation"] == "not_started"
    assert client.get(path).json() == result.json()


@pytest.mark.parametrize("pending", [Mechanism.FORM_CONFIRMATION], indirect=True)
def test_native_attempt_and_foreign_reference_are_indistinguishable_and_cannot_be_approved(
    client: TestClient, runtime: PersistenceRuntime, pending: tuple[str, AggregateHarness],
) -> None:
    native, _ = pending
    for path in (native, f"{_PREFIX}/{uuid4()}", f"{_PREFIX}/unknown"):
        for response in (
            client.get(path), client.get(path + "/review"), client.post(path + "/decision", json=_APPROVE, headers=_WEB),
        ):
            assert response.status_code == 404
            assert response.json() == {"detail": {"code": "not_found"}}
    review = client.portal.call(create_action_reviews(runtime.database, registry=DEFAULT_TARGET_REGISTRY).inspect, UUID(native.split("/")[-1]))
    assert review is not None and review.status == "pending"


@pytest.mark.parametrize("client", ["production", "local"], indirect=True)
def test_rejected_credentials_cannot_prepare_open_inspect_or_decide(
    client: TestClient, pending: tuple[str, AggregateHarness],
) -> None:
    path, _ = pending
    local = "authorization" not in client.headers
    invalid = ["umbod_agent_v1_private", "umbod_pat_v1_private", "revoked", "anonymous", "machine@clients"]
    if local:
        invalid.append("reviewer")
    else:
        invalid.append("")
    for credential in invalid:
        auth = {"Authorization": f"Bearer {credential}"}
        for response in (
            client.post(_PREFIX, headers={**auth, **_WEB}, json=_TARGET),
            client.get(path + "/review", headers=auth), client.get(path, headers=auth),
            client.post(path + "/decision", headers={**auth, **_WEB}, json=_APPROVE),
        ):
            assert response.status_code == 404
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["referrer-policy"] == "no-referrer"
            assert "Alpha" not in response.text
    assert client.get(path).json()["status"] == "pending"


def test_invalid_origin_csrf_redirect_and_query_do_not_disclose_or_mutate(
    client: TestClient, pending: tuple[str, AggregateHarness],
) -> None:
    path, _ = pending
    for headers in (
        {}, {"Origin": _ORIGIN}, {"X-Umbod-Web-Request": "1"}, {**_WEB, "Origin": "https://other.example"},
        {**_WEB, "Sec-Fetch-Site": "same-site"}, {**_WEB, "Origin": "null"},
    ):
        assert client.post(_PREFIX, headers=headers, json=_TARGET).status_code == 404
        assert client.post(path + "/decision", headers=headers, json=_APPROVE).status_code == 404
    for response in (
        client.get(path, headers=_EXTERNAL), client.get(path + "/review", headers={"Origin": "https://other.example"}),
        client.get(path + "/review?decision=approve"), client.get(path + "?private=value"),
        client.get(path + "/review/", follow_redirects=False),
        client.post(_PREFIX + "?private=value", headers=_WEB, json=_TARGET),
        client.post(_PREFIX + "/", headers=_WEB, json=_TARGET, follow_redirects=False),
        client.post(path + "/decision?private=value", headers=_WEB, json=_APPROVE),
    ):
        assert response.status_code == 404
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert "location" not in response.headers
    assert client.get(path).json()["status"] == "pending"


def test_workspace_review_is_private_and_cancelled_intent_cannot_be_replayed(
    client: TestClient, pending: tuple[str, AggregateHarness],
) -> None:
    mcp_path, harness = pending
    review = DeletionReviewHttp(client, "downstream_mcp", "alpha", {})
    assert client.get(_PREFIX).status_code == 405
    path = review.pending_path()
    assert path != mcp_path
    read = client.get(path)
    assert read.json()["target"] == {**_TARGET, "display_name": "Alpha", "personal": False, "published": False}
    assert read.json()["consequences"]
    assert review.prepare().json() == read.json()
    cancelled = client.post(path + "/decision", headers=_WEB, json={"decision": "cancel"}).raise_for_status().json()
    assert cancelled["status"] == "cancelled" and cancelled["receipt"] is None
    assert review.approve(path).json() == cancelled
    assert client.get(mcp_path).json()["status"] == "pending"
    credential = ConnectorIdQuery(connector_id="alpha")
    assert isinstance(client.portal.call(harness.credentials.get, credential), CredentialFound)
    review.complete()
    assert isinstance(client.portal.call(harness.credentials.get, credential), CredentialMissing)


def test_workspace_preparation_uses_verified_actor_and_returns_private_conflict(client: TestClient) -> None:
    class Changed:
        async def prepare_workspace(self, kind: DeletableKind, connector_id: str, actor: ReviewActor) -> DeletionRejected:
            assert (kind, connector_id) == ("downstream_mcp", "alpha")
            assert actor == ReviewActor(subject="reviewer", issuer="https://identity.example/")
            return DeletionRejected.CHANGED

    admin = next(route.app for route in client.app.routes if isinstance(route, Mount) and route.path == "/api/admin")
    admin.dependency_overrides[get_reviews] = Changed
    response = client.post(_PREFIX, headers=_WEB, json=_TARGET)
    assert response.status_code == 409
    assert response.json() == {"detail": {"code": "connector_changed"}}
    assert response.headers["cache-control"] == "no-store"


def test_workspace_preparation_hides_readiness_failure(
    client: TestClient, runtime: PersistenceRuntime, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unavailable() -> None:
        raise PersistenceStartupError("private persistence startup diagnostics")

    monkeypatch.setattr(runtime.readiness, "ensure_ready", unavailable)
    response = client.post(_PREFIX, headers=_WEB, json=_TARGET)
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "connector_setup_unavailable"}}
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"


@pytest.mark.parametrize("target", [_TARGET, {"connector_kind": "sdk", "connector_id": _SDK_ID}])
def test_prepare_review_preserves_canonical_identity(target: dict[str, str]) -> None:
    assert PrepareReview.model_validate(target).model_dump() == target


@pytest.mark.parametrize(("kind", "connector_id", "error_type"), [
    ("mcp", "alpha", "literal_error"),
    ("downstream_mcp", "", "string_too_short"),
    ("downstream_mcp", " alpha", "value_error"),
    ("downstream_mcp", "a\nb", "value_error"),
    ("downstream_mcp", _SDK_ID, "value_error"),
    ("downstream_mcp", "SDK:invalid", "value_error"),
    ("sdk", _SDK_UUID, "value_error"),
    ("sdk", "sdk:" + _SDK_UUID.upper(), "value_error"),
    ("sdk", _SDK_ID.replace("-", ""), "value_error"),
    ("sdk", "sdk:invalid", "value_error"),
])
def test_prepare_review_rejects_noncanonical_identity(kind: str, connector_id: str, error_type: str) -> None:
    with pytest.raises(ValidationError) as rejected:
        PrepareReview.model_validate({"connector_kind": kind, "connector_id": connector_id})
    error, = rejected.value.errors()
    assert error["type"] == error_type


def test_preparation_requires_strict_json_and_canonical_identity(client: TestClient) -> None:
    for content in (
        'not-json', '[]', '{}', '{"connector_id":"alpha"}', '{"connector_kind":"sdk"}',
        '{"connector_kind":"downstream_mcp","connector_id":"alpha","connector_id":"alpha"}',
        '{"connector_kind":"downstream_mcp","connector_id":"alpha","decision":"approve"}',
        '{"connector_kind":"downstream_mcp","connector_id":true}',
        '{"connector_kind":"downstream_mcp","connector_id":" alpha"}',
        '{"connector_kind":"downstream_mcp","connector_id":"alpha","secret":"private-value"}',
    ):
        response = client.post(_PREFIX, headers={**_WEB, "Content-Type": "application/json"}, content=content)
        assert response.status_code == 422
        assert response.json() == {"detail": {"code": "invalid_connector_setup_request"}}
        assert response.headers["cache-control"] == "no-store"
    assert client.post(_PREFIX, headers=_WEB, data=_TARGET).status_code == 422


def test_only_a_strict_json_decision_is_accepted(client: TestClient, pending: tuple[str, AggregateHarness]) -> None:
    path, _ = pending
    for content in (
        '{"decision":true}', '{"decision":"decline"}', '{"decision":"cancel","decision":"approve"}',
        '{"decision":"approve","secret":"private-value"}', 'not-json', '[]',
    ):
        response = client.post(path + "/decision", headers={**_WEB, "Content-Type": "application/json"}, content=content)
        assert response.status_code == 422
        assert "private-value" not in response.text
    assert client.post(path + "/decision", headers=_WEB, data=_APPROVE).status_code == 422
    assert client.get(path).json()["status"] == "pending"
