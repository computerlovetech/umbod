import httpx2
import pytest

from live_runtime_tests.support.group_target import GroupTarget
from live_runtime_tests.support.policy import CLIENT_SECRET, ROTATED_CLIENT_SECRET, confidential_settings

pytestmark = pytest.mark.live_signed_identity


def test_personal_oauth_policy_rotation_is_revision_bound_and_secret_free(
    personal_policy_client: tuple[httpx2.Client, str, GroupTarget],
) -> None:
    client, connector_id, _ = personal_policy_client
    policy_url = f"/api/admin/connectors/mcp/{connector_id}/personal-oauth"
    personal_url = f"/api/me/connectors/mcp/{connector_id}"
    initial = client.get(policy_url)
    assert initial.status_code == 200
    policy = initial.json()["policy"]
    assert policy["requested_scopes"] == ["documents.read"]
    assert policy["client"]["client_secret_configured"] is True
    assert "client_secret" not in policy["client"]
    assert CLIENT_SECRET not in initial.text
    assert client.put(personal_url + "/enablement", json={"enabled": True}).status_code == 200
    rotated = client.put(policy_url, json={
        "expected_revision": policy["revision"],
        "settings": confidential_settings(ROTATED_CLIENT_SECRET),
    })
    assert rotated.status_code == 200
    updated = rotated.json()
    assert updated["outcome"] == "ready"
    assert updated["policy"]["revision"] != policy["revision"]
    assert updated["setup"]["policy_revision"] == updated["policy"]["revision"]
    assert CLIENT_SECRET not in rotated.text
    assert ROTATED_CLIENT_SECRET not in rotated.text
    stale = client.put(policy_url, json={
        "expected_revision": policy["revision"],
        "settings": {"requested_scopes": [], "client": {"kind": "dynamic_public"}},
    })
    assert stale.status_code == 409
    selection = client.get(personal_url)
    assert selection.status_code == 404
    assert client.get(f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}").json()["publication_status"] == "unpublished"
    public = client.put(policy_url, json={
        "expected_revision": updated["policy"]["revision"],
        "settings": {"requested_scopes": [], "client": {"kind": "dynamic_public"}},
    })
    assert public.status_code == 200
    assert public.json()["policy"]["client"] == {"kind": "dynamic_public"}


def test_personal_oauth_policy_validation_and_cookie_checks_do_not_reflect_secrets(
    personal_policy_client: tuple[httpx2.Client, str, GroupTarget],
) -> None:
    client, connector_id, _ = personal_policy_client
    policy_url = f"/api/admin/connectors/mcp/{connector_id}/personal-oauth"
    initial = client.get(policy_url)
    assert initial.status_code == 200
    revision = initial.json()["policy"]["revision"]
    settings = confidential_settings(ROTATED_CLIENT_SECRET)
    settings["unapproved_field"] = CLIENT_SECRET
    invalid = client.put(policy_url, json={
        "expected_revision": revision, "settings": settings,
    })
    assert invalid.status_code == 422
    assert CLIENT_SECRET not in invalid.text
    assert ROTATED_CLIENT_SECRET not in invalid.text
    blocked = client.put(policy_url, headers={
        "Cookie": "session=runtime", "Origin": "https://untrusted.invalid",
    }, json={
        "expected_revision": revision,
        "settings": confidential_settings(ROTATED_CLIENT_SECRET),
    })
    assert blocked.status_code == 403
    assert ROTATED_CLIENT_SECRET not in blocked.text
    unchanged = client.get(policy_url)
    assert unchanged.status_code == 200
    assert unchanged.json() == initial.json()
    with httpx2.Client(base_url=str(client.base_url)) as anonymous:
        assert anonymous.get(f"/api/me/connectors/mcp/{connector_id}").status_code == 401


def test_scoped_configured_client_validation_does_not_authorize_an_account_or_accept_user_overrides(
    personal_policy_client: tuple[httpx2.Client, str, GroupTarget],
) -> None:
    client, connector_id, _ = personal_policy_client
    personal_url = f"/api/me/connectors/mcp/{connector_id}"
    assert client.put(personal_url + "/enablement", json={"enabled": True}).status_code == 200
    overrides = client.post(personal_url + "/oauth/attempts", json={
        "client_secret": CLIENT_SECRET, "scope": "documents.write",
    })
    assert overrides.status_code == 422
    assert CLIENT_SECRET not in overrides.text
    policy_url = f"/api/admin/connectors/mcp/{connector_id}/personal-oauth"
    overview = client.get(policy_url).raise_for_status().json()
    validated = client.post(policy_url + "/check", json={"expected_revision": overview["setup"]["revision"]})
    assert validated.status_code == 200
    result = validated.json()
    assert result["outcome"] == "ready"
    assert result["policy"] == overview["policy"]
    assert result["setup"]["revision"] != overview["setup"]["revision"]
    assert result["setup"]["state"]["status"] == "validated"
    assert result["setup"]["state"]["result"]["scope_source"] == "not_checked"
    assert CLIENT_SECRET not in validated.text
    selection = client.get(personal_url)
    assert selection.status_code == 200
    assert selection.json()["has_authorization"] is False
    assert selection.json()["runtime_available"] is False
