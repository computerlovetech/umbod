import pytest
from uuid import uuid4

import httpx2

from live_runtime_tests.support.deletion import delete_downstream
from live_runtime_tests.support.endpoints import RuntimeEndpoints


@pytest.mark.live_signed_identity
def test_personal_setup_rejects_private_provider_before_publication(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers) as client:
        created = client.post("/api/admin/connectors/mcp/personal-oauth", json={
            "metadata": {
                "display_name": "Personal authorization runtime",
                "capability_description": "Personal authorization safety verification",
                "public_path": f"/mcp/proxies/personal-auth-{uuid4().hex[:24]}",
            },
            "configuration": {"endpoint_url": "https://127.0.0.1/mcp"},
        })
        assert created.status_code == 201
        overview = created.json()
        connector_id = overview["connector"]["connector_id"]
        admin_url = f"/api/admin/connectors/mcp/{connector_id}"
        check_url = admin_url + "/personal-oauth/check"
        personal_url = f"/api/me/connectors/mcp/{connector_id}"
        try:
            setup = overview["setup"]
            assert setup["state"]["status"] == "failed"
            assert "127.0.0.1" not in repr(setup)
            assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").status_code == 409
            blocked = client.post(check_url, headers={
                "Cookie": "session=runtime", "Origin": "https://untrusted.invalid",
            }, json={"expected_revision": setup["revision"]})
            assert blocked.status_code == 403
            failed = client.post(check_url, json={"expected_revision": setup["revision"]})
            assert failed.status_code == 200
            assert failed.json()["setup"]["state"]["status"] == "failed"
            assert "127.0.0.1" not in repr(failed.json()["setup"])
            assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").status_code == 409
            assert client.get(personal_url).status_code == 404
            assert client.post(personal_url + "/oauth/attempts", json={}).status_code == 404
            assert client.get(f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}").json()["publication_status"] == "unpublished"
        finally:
            delete_downstream(client, connector_id)


@pytest.mark.live_development
def test_personal_authorization_callback_is_public_but_state_bound_and_secret_free(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    secret = "runtime-code-must-not-be-reflected"
    with httpx2.Client(base_url=runtime_endpoints.api_base_url) as client:
        callback = client.get("/api/oauth/downstream-mcp/callback", params={
            "state": "0" * 32 + ".runtime-state-must-not-be-logged", "code": secret,
            "iss": "https://runtime-issuer-must-not-be-logged.invalid",
        })
        assert callback.status_code == 400
        assert "no-store" in callback.headers["cache-control"]
        assert callback.headers["referrer-policy"] == "no-referrer"
        assert secret not in callback.text
        assert "runtime-issuer-must-not-be-logged" not in callback.text
