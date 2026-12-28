import json

import pytest

from tests.support.connector_grant_http import patch_connector_grants
from umbod.rest.connectors.downstream_mcp.dependencies import get_downstream_stores
from .connection_http import (
    PersonalApi,
    publish_personal_connector,
    seed_team_connector,
    personal_api as personal_api,
    unseeded_personal_api as unseeded_personal_api,
)


def test_non_admin_catalogue_contains_only_safe_eligible_projection(personal_api: PersonalApi) -> None:
    response = personal_api.client.get("/api/me/connectors/mcp", headers=personal_api.headers("alice"))
    assert response.status_code == 200
    assert response.json() == {"connectors": [{
        "connector_id": personal_api.connector_id,
        "display_name": "Personal",
        "capability_description": "Personal account capabilities",
        "enabled": False, "has_authorization": False,
        "runtime_available": False, "runtime_unavailable_reason": "personal_oauth_not_supported",
    }]}
    fallback = personal_api.client.get("/api/me/connectors/mcp", headers={"Authorization": "Bearer alice"})
    assert "X-Access" not in fallback.request.headers
    assert "Cookie" not in fallback.request.headers
    assert fallback.status_code == 200
    assert len(fallback.json()["connectors"]) == 1
    assert fallback.json() == response.json()
    non_admin_claims = {"X-Access": json.dumps({
        "signature": "trusted", "claims": {"sub": "alice", "groups": ["team"]},
    })}
    assert personal_api.client.get("/api/admin/connectors/inventory?kind=downstream_mcp", headers=non_admin_claims).status_code == 403
    assert personal_api.client.get("/api/me/connectors/mcp", headers=personal_api.headers("administrator")).json() == {"connectors": []}


def test_enablement_is_explicit_idempotent_and_isolated_between_users(personal_api: PersonalApi) -> None:
    alice = personal_api.headers("alice")
    bob = personal_api.headers("bob")
    enabled = personal_api.client.put(personal_api.url + "/enablement", headers=alice, json={"enabled": True})
    assert enabled.status_code == 200
    assert enabled.json()["enabled"] is True
    assert enabled.json()["has_authorization"] is False
    assert enabled.json()["runtime_available"] is False
    repeated = personal_api.client.put(personal_api.url + "/enablement", headers=alice, json={"enabled": True})
    assert repeated.json() == enabled.json()
    assert personal_api.client.get(personal_api.url, headers=bob).json()["enabled"] is False
    assert personal_api.client.delete(personal_api.url + "/authorization", headers=alice).status_code == 204
    assert personal_api.client.get(personal_api.url, headers=alice).json()["enabled"] is False


@pytest.mark.parametrize("withdrawal", ["publication", "grant"])
def test_withdrawn_eligibility_hides_connection_but_preserves_owner_cleanup(
    personal_api: PersonalApi, withdrawal: str,
) -> None:
    alice = personal_api.headers("alice")
    personal_api.client.put(personal_api.url + "/enablement", headers=alice, json={"enabled": True}).raise_for_status()
    if withdrawal == "publication":
        personal_api.client.post(
            f"/api/admin/connectors/downstream_mcp/{personal_api.connector_id}/unpublish",
            headers=personal_api.admin_headers,
        ).raise_for_status()
    else:
        patch_connector_grants(personal_api.client, "team", {"connectors": [{"connector_id": personal_api.connector_id, "permission_status": "disabled"}]}, headers=personal_api.admin_headers)
    assert personal_api.client.get("/api/me/connectors/mcp", headers=alice).json() == {"connectors": []}
    assert personal_api.client.get(personal_api.url, headers=alice).status_code == 404
    assert personal_api.client.put(personal_api.url + "/enablement", headers=alice, json={"enabled": True}).status_code == 404
    assert personal_api.client.put(personal_api.url + "/enablement", headers=alice, json={"enabled": False}).status_code == 200
    assert personal_api.client.delete(personal_api.url + "/authorization", headers=alice).status_code == 204
    assert personal_api.client.delete(personal_api.url + "/authorization", headers=alice).status_code == 204
    assert personal_api.client.delete(personal_api.url + "/authorization", headers=personal_api.headers("bob")).status_code == 404


def test_authentication_rejects_before_inventory_access(
    unseeded_personal_api: PersonalApi, subtests: pytest.Subtests,
) -> None:
    def forbidden_stores() -> None:
        raise AssertionError("Rejected identity must not access personal state")

    unseeded_personal_api.personal_app.dependency_overrides[get_downstream_stores] = forbidden_stores
    for case, headers, expected in (
        ("missing", {}, 401),
        ("invalid", {"X-Access": "invalid"}, 401),
        ("unmapped", {"X-Access": "unmapped"}, 403),
        ("empty_with_bearer", {"X-Access": "", "Authorization": "Bearer alice"}, 401),
        ("invalid_with_bearer", {"X-Access": "invalid", "Authorization": "Bearer alice"}, 401),
    ):
        with subtests.test(case=case):
            response = unseeded_personal_api.client.get("/api/me/connectors/mcp", headers=headers)
            assert response.status_code == expected


def test_enablement_rejects_non_boolean_and_owner_or_credential_fields(
    personal_api: PersonalApi, subtests: pytest.Subtests,
) -> None:
    headers = personal_api.headers("alice")
    for body in (
        {"enabled": "true"}, {"enabled": 1}, {"enabled": None},
        {"enabled": True, "owner_id": "bob"},
        {"enabled": True, "authorization": "secret-canary"},
    ):
        with subtests.test(body=body):
            response = personal_api.client.put(personal_api.url + "/enablement", headers=headers, json=body)
            assert response.status_code == 422
            assert personal_api.client.get(personal_api.url, headers=headers).json()["enabled"] is False


def test_cookie_mutations_require_trusted_origin_and_marker(personal_api: PersonalApi) -> None:
    headers = {**personal_api.headers("alice"), "Cookie": "session=fixture"}
    url = personal_api.url + "/enablement"
    assert personal_api.client.put(url, headers=headers, json={"enabled": True}).status_code == 403
    trusted = {**headers, "Origin": personal_api.settings.endpoints.site_base_url, "X-Umbod-Web-Request": "1"}
    assert personal_api.client.put(url, headers=trusted, json={"enabled": True}).status_code == 200
    assert personal_api.client.delete(personal_api.url + "/authorization", headers=headers).status_code == 403
    assert personal_api.client.delete(personal_api.url + "/authorization", headers=trusted).status_code == 204


def test_unpublished_and_ungranted_definitions_are_not_visible(personal_api: PersonalApi) -> None:
    call = personal_api.client.portal.call
    factories = personal_api.factories
    unpublished = call(seed_team_connector, factories, "unpublished")
    publishing = call(factories.connector_publishing_store.create)
    call(publishing.unpublish_connector, unpublished)
    ungranted = call(publish_personal_connector, factories, "ungranted")
    permissions = call(factories.group_permission_store.create)
    grants = call(permissions.list_group_permissions, "team")
    assert set(grants.connector_ids) == {personal_api.connector_id, unpublished}
    assert not call(publishing.is_published, unpublished)
    assert call(publishing.is_published, ungranted)

    headers = personal_api.headers("alice")
    response = personal_api.client.get("/api/me/connectors/mcp", headers=headers)
    assert response.status_code == 200
    items = response.json()["connectors"]
    assert [item["connector_id"] for item in items] == [personal_api.connector_id]
    eligible = personal_api.client.get(personal_api.url, headers=headers)
    assert eligible.status_code == 200
    assert eligible.json() == items[0]
    for connector_id in (unpublished, ungranted):
        assert personal_api.client.get("/api/me/connectors/mcp/" + connector_id, headers=headers).status_code == 404


def test_personal_openapi_is_authenticated_and_documents_only_personal_surface(unseeded_personal_api: PersonalApi) -> None:
    assert unseeded_personal_api.client.get("/api/me/openapi.json").status_code == 401
    schema = unseeded_personal_api.client.get("/api/me/openapi.json", headers=unseeded_personal_api.headers("alice")).json()
    assert schema["servers"] == [{"url": "/api/me"}]
    assert "/connectors/mcp/{connector_id}/enablement" in schema["paths"]
    assert "/connectors/mcp/personal-oauth" not in schema["paths"]
