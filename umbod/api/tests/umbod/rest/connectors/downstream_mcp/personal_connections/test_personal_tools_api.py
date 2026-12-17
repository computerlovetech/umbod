import pytest

from umbod.core.connectors.downstream_mcp.personal.tools import PersonalRenewalTemporary, PersonalRuntimeAuthorizationQuery
from umbod.rest.connectors.downstream_mcp.personal_connections.tools import get_personal_tool_discovery

from .test_personal_connection_routes import PersonalApi, personal_api as personal_api


def tool(connector_id: str) -> dict[str, object]:
    return {"identity": {"connector_id": connector_id, "downstream_name": "lookup"}, "title": "Lookup", "description": "Approved lookup", "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}}, "output_schema_status": "absent"}


def test_admin_cannot_activate_an_invented_revision_or_submit_a_contract(personal_api: PersonalApi) -> None:
    client, headers = personal_api.client, personal_api.admin_headers
    url = f"/api/admin/connectors/mcp/{personal_api.connector_id}/personal-tools"
    initial = client.get(url, headers=headers).json()
    assert initial["tools"] == initial["candidates"] == []
    request = {"expected_revision": initial["revision"], "tools": [tool(personal_api.connector_id)]}
    assert client.put(url, headers=headers, json=request).status_code == 422
    operation = {"capability_key": "lookup", "fingerprint": "a" * 64, "activation_status": "enabled"}
    body = {"expected_revision": initial["revision"], "operations": [operation]}
    assert client.put(url, headers=headers, json=body).status_code == 409
    assert client.put(url, headers=headers, json={**body, "operations": [operation, operation]}).status_code == 422
    user = {"X-Access": '{"signature":"trusted","claims":{"sub":"alice","groups":["team"]}}'}
    assert client.put(url, headers=user, json=body).status_code == 403
    assert client.get(url, headers=headers).json() == initial


def test_admin_rejects_invalid_tool_contracts_without_reflecting_documents(
    personal_api: PersonalApi, subtests: pytest.Subtests,
) -> None:
    url = f"/api/admin/connectors/mcp/{personal_api.connector_id}/personal-tools"
    initial = personal_api.client.get(url, headers=personal_api.admin_headers).json()
    for invalidity in ("foreign", "duplicate", "bad_schema", "secret_extra", "remote_ref"):
        with subtests.test(invalidity=invalidity):
            request = _invalid_contract(personal_api.connector_id, initial["revision"], invalidity)
            response = personal_api.client.put(url, headers=personal_api.admin_headers, json=request)
            assert response.status_code == 422
            assert "invalid-tool-secret-never-reflected" not in response.text
            assert personal_api.client.get(url, headers=personal_api.admin_headers).json() == initial


def _invalid_contract(connector_id: str, revision: str, invalidity: str) -> dict[str, object]:
    item = tool(connector_id)
    request: dict[str, object] = {"expected_revision": revision, "tools": [item]}
    if invalidity == "foreign":
        item["identity"] = {"connector_id": "other", "downstream_name": "lookup"}
    elif invalidity == "duplicate":
        request["tools"] = [item, item]
    elif invalidity == "bad_schema":
        item["input_schema"] = {"type": "not-a-json-type"}
    elif invalidity == "remote_ref":
        item["input_schema"] = {"$ref": "https://private.example/schema"}
    else:
        request["client_secret"] = "invalid-tool-secret-never-reflected"
    return request


class CaptureDiscovery:
    def __init__(self) -> None:
        self.calls: list[PersonalRuntimeAuthorizationQuery] = []

    async def discover(self, query: PersonalRuntimeAuthorizationQuery) -> None:
        self.calls.append(query)


@pytest.fixture
def discovery_capture(personal_api: PersonalApi) -> CaptureDiscovery:
    capture = CaptureDiscovery()

    def provide() -> CaptureDiscovery:
        return capture

    personal_api.personal_app.dependency_overrides[get_personal_tool_discovery] = provide
    return capture


def test_discovery_identity_and_groups_come_only_from_verified_request(personal_api: PersonalApi, discovery_capture: CaptureDiscovery) -> None:
    for subject in ("alice", "bob"):
        response = personal_api.client.post(personal_api.url + "/tools/discovery", headers=personal_api.headers(subject), json={})
        assert response.status_code == 204
        assert response.headers["cache-control"] == "no-store"
    assert [query.key.principal.subject for query in discovery_capture.calls] == ["alice", "bob"]
    assert all(query.group_ids == ("team",) for query in discovery_capture.calls)
    assert all(query.key.connector_id == personal_api.connector_id for query in discovery_capture.calls)


def test_discovery_temporary_renewal_failure_is_retryable_and_sanitized(personal_api: PersonalApi) -> None:
    class TemporaryDiscovery:
        async def discover(self, query: PersonalRuntimeAuthorizationQuery) -> None:
            raise PersonalRenewalTemporary("never-reflect-provider-details")

    personal_api.personal_app.dependency_overrides[get_personal_tool_discovery] = TemporaryDiscovery
    response = personal_api.client.post(personal_api.url + "/tools/discovery", headers=personal_api.headers("alice"), json={})
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": {"code": "personal_refresh_unavailable"}}


def test_discovery_rejects_overrides_without_io_or_secret_reflection(
    personal_api: PersonalApi, discovery_capture: CaptureDiscovery, subtests: pytest.Subtests,
) -> None:
    for field, value in (
        ("owner", "bob"), ("scopes", ["admin"]), ("authorization", "never-reflect-discovery-secret"), ("padding", "x" * 4097),
    ):
        with subtests.test(field=field):
            response = personal_api.client.post(
                personal_api.url + "/tools/discovery", headers=personal_api.headers("alice"), json={field: value},
            )
            assert response.status_code == 422
            assert "never-reflect-discovery-secret" not in response.text
            assert discovery_capture.calls == []


def test_discovery_authentication_and_administrator_separation(personal_api: PersonalApi, discovery_capture: CaptureDiscovery) -> None:
    assert personal_api.client.post(personal_api.url + "/tools/discovery", json={}).status_code == 401
    assert personal_api.client.post(personal_api.url + "/tools/discovery", headers=personal_api.headers("unmapped"), json={}).status_code == 403
    admin_url = f"/api/admin/connectors/mcp/{personal_api.connector_id}/personal-tools"
    assert personal_api.client.get(admin_url, headers={"X-Access": '{"signature":"trusted","claims":{"sub":"alice","groups":["team"]}}'}).status_code == 403
    assert discovery_capture.calls == []
