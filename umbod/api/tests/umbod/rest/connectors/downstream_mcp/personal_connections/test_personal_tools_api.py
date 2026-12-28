import pytest

from umbod.core.connectors.downstream_mcp.personal.tools import PersonalRenewalTemporary, PersonalRuntimeAuthorizationQuery
from umbod.rest.connectors.downstream_mcp.personal_connections.tools import get_personal_tool_discovery

from .connection_http import PersonalApi, create_connector, unseeded_personal_api as unseeded_personal_api


def test_admin_cannot_activate_an_invented_revision(unseeded_personal_api: PersonalApi) -> None:
    client, headers = unseeded_personal_api.client, unseeded_personal_api.admin_headers
    connector_id = create_connector(client, headers, "personal")
    url = f"/api/admin/connectors/mcp/{connector_id}/personal-tools"
    initial = client.get(url, headers=headers).json()
    assert initial["tools"] == initial["candidates"] == []
    operation = {"capability_key": "lookup", "fingerprint": "a" * 64, "activation_status": "enabled"}
    body = {"expected_revision": initial["revision"], "operations": [operation]}
    assert client.put(url, headers=headers, json=body).status_code == 409
    assert client.put(url, headers=headers, json={**body, "operations": [operation, operation]}).status_code == 422
    user = {"X-Access": '{"signature":"trusted","claims":{"sub":"alice","groups":["team"]}}'}
    assert client.put(url, headers=user, json=body).status_code == 403
    assert client.get(url, headers=headers).json() == initial


class CaptureDiscovery:
    def __init__(self) -> None:
        self.calls: list[PersonalRuntimeAuthorizationQuery] = []

    async def discover(self, query: PersonalRuntimeAuthorizationQuery) -> None:
        self.calls.append(query)


@pytest.fixture
def discovery_capture(unseeded_personal_api: PersonalApi) -> CaptureDiscovery:
    capture = CaptureDiscovery()

    def provide() -> CaptureDiscovery:
        return capture

    unseeded_personal_api.personal_app.dependency_overrides[get_personal_tool_discovery] = provide
    return capture


def test_discovery_identity_and_groups_come_only_from_verified_request(unseeded_personal_api: PersonalApi, discovery_capture: CaptureDiscovery) -> None:
    for subject in ("alice", "bob"):
        response = unseeded_personal_api.client.post(unseeded_personal_api.url + "/tools/discovery", headers=unseeded_personal_api.headers(subject), json={})
        assert response.status_code == 204
        assert response.headers["cache-control"] == "no-store"
    assert [query.key.principal.subject for query in discovery_capture.calls] == ["alice", "bob"]
    assert all(query.group_ids == ("team",) for query in discovery_capture.calls)
    assert all(query.key.connector_id == unseeded_personal_api.connector_id for query in discovery_capture.calls)


def test_discovery_temporary_renewal_failure_is_retryable_and_sanitized(unseeded_personal_api: PersonalApi) -> None:
    class TemporaryDiscovery:
        async def discover(self, query: PersonalRuntimeAuthorizationQuery) -> None:
            raise PersonalRenewalTemporary("never-reflect-provider-details")

    unseeded_personal_api.personal_app.dependency_overrides[get_personal_tool_discovery] = TemporaryDiscovery
    response = unseeded_personal_api.client.post(unseeded_personal_api.url + "/tools/discovery", headers=unseeded_personal_api.headers("alice"), json={})
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": {"code": "personal_refresh_unavailable"}}


def test_discovery_rejects_overrides_without_io_or_secret_reflection(
    unseeded_personal_api: PersonalApi, discovery_capture: CaptureDiscovery, subtests: pytest.Subtests,
) -> None:
    url = unseeded_personal_api.url + "/tools/discovery"
    headers = unseeded_personal_api.headers("alice")
    for field, value in (("owner", "bob"), ("scopes", ["admin"]), ("authorization", "never-reflect-discovery-secret")):
        with subtests.test(field=field):
            response = unseeded_personal_api.client.post(url, headers=headers, json={field: value})
            assert response.status_code == 422
            assert "never-reflect-discovery-secret" not in response.text
            assert discovery_capture.calls == []
    with subtests.test(size=4097):
        response = unseeded_personal_api.client.post(url, headers=headers, content=b"{}".ljust(4097))
        assert response.status_code == 422
        assert response.json() == {"detail": {"code": "invalid_personal_tools_request"}}
        assert discovery_capture.calls == []


def test_discovery_authentication_and_administrator_separation(unseeded_personal_api: PersonalApi, discovery_capture: CaptureDiscovery) -> None:
    assert unseeded_personal_api.client.post(unseeded_personal_api.url + "/tools/discovery", json={}).status_code == 401
    assert unseeded_personal_api.client.post(unseeded_personal_api.url + "/tools/discovery", headers=unseeded_personal_api.headers("unmapped"), json={}).status_code == 403
    admin_url = f"/api/admin/connectors/mcp/{unseeded_personal_api.connector_id}/personal-tools"
    assert unseeded_personal_api.client.get(admin_url, headers={"X-Access": '{"signature":"trusted","claims":{"sub":"alice","groups":["team"]}}'}).status_code == 403
    assert discovery_capture.calls == []
