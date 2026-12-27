from __future__ import annotations

import json
import os
from typing import Any
from urllib.request import Request, urlopen
from uuid import UUID


_ECHO = {"capability_kind": "tool", "capability_key": "echo"}
_SETTINGS = {"instance_name": "Kind"}


def read_json(url: str) -> dict[str, Any]:
    with urlopen(url, timeout=15) as response:
        return json.load(response)


def send_json(
    url: str, payload: dict[str, object], method: str, *, expected_status: int = 200, **headers: str
) -> dict[str, Any]:
    request = Request(
        url, data=json.dumps(payload).encode() if payload else b"", method=method,
        headers={"Content-Type": "application/json", **headers},
    )
    with urlopen(request, timeout=15) as response:
        if response.status != expected_status:
            raise RuntimeError(f"Bootstrap request failed: {url} ({response.status})")
        return {} if expected_status == 204 else json.load(response)


def register_admin_group(api_base_url: str) -> None:
    send_json(f"{api_base_url}/api/admin/groups", {"group_id": "admin"}, "POST", expected_status=204)


def seed_signed_group_mappings(api_base_url: str) -> None:
    register_admin_group(api_base_url)
    url = f"{api_base_url}/api/admin/system-settings/provider-group-mappings"
    snapshot = read_json(url)
    pair = {"external_value": "admin", "group_id": "admin"}
    if pair not in snapshot["mappings"]:
        change = {"operation": "edit", "expected_revision": snapshot["revision"], "add": [pair]}
        send_json(url, change, "PATCH")


def installed_echo(api_base_url: str) -> str:
    inventory = read_json(f"{api_base_url}/api/admin/connectors/inventory?kind=sdk")
    installed = [row for group in inventory["items"] for row in group["connectors"] if row.get("installation")]
    if len(installed) != 1:
        raise RuntimeError("Expected exactly one installed connector")
    row, = installed
    origin = row["installation"]
    if (origin["distribution"], origin["directory"], origin["delivery_status"]) != ("kind-echo", "echo", "current"):
        raise RuntimeError("Expected a current installed echo delivery")
    return str(UUID(row["id"]))


def review_configuration(api_base_url: str, identifier: str, form: dict[str, Any]) -> None:
    headers = {
        "Origin": os.environ.get("UMBOD_TEST_PUBLIC_SITE_ORIGIN", "https://umbod.example.invalid"),
        "Sec-Fetch-Site": "same-origin", "X-Umbod-Web-Request": "1",
    }
    active = form["http_authentication"]["active_revision_id"]
    proposal = {"connector_id": identifier, "changes": {
        "expected_revision": form["revision"], "expected_active_revision_id": active,
        "configuration": _SETTINGS, "http_targets": {}, "expected_http_versions": {},
    }}
    reviews = f"{api_base_url}/api/admin/action-reviews"
    pending = send_json(f"{reviews}/sdk-bindings", {
        "operation": "save_sdk_bindings", **proposal,
    }, "POST", **headers)
    target = {
        "connector_id": identifier, "active_revision_id": active, "settings": "replace", "updated": [], "removed": [],
    }
    if pending["status"] != "pending" or pending["mutation"] != "not_started" or pending["target"] != target:
        raise RuntimeError("Unexpected echo configuration review")
    decision = send_json(f"{reviews}/{pending['interaction_id']}/sdk-bindings", {
        "decision": "approve", **proposal,
    }, "POST", **headers)
    if not (decision["status"] == decision["mutation"] == "completed" and decision["receipt"] == {**target, "saved": True}):
        raise RuntimeError("Echo configuration was not saved")


def configure_echo(api_base_url: str, identifier: str) -> None:
    url = f"{api_base_url}/api/admin/connectors/sdk/{identifier}"
    form = read_json(f"{url}/configuration")
    if not form["configured"]:
        runtime = read_json(f"{url}/runtime")
        if runtime["published"] or runtime["ready"] or [tool["enabled"] for tool in runtime["tools"]] != [False]:
            raise RuntimeError("Installed echo must start inactive")
    if not form["configured"] or form["values"] != _SETTINGS:
        review_configuration(api_base_url, identifier, form)
        form = read_json(f"{url}/configuration")
        if not form["configured"] or form["values"] != _SETTINGS:
            raise RuntimeError("Echo settings did not persist")
    if not form["published"]:
        send_json(f"{url}/publish", {}, "POST")
    send_json(f"{url}/capabilities?include=tools", {"operations": [{
        "operation": "set_capability_activation", **_ECHO, "activation_status": "enabled",
    }]}, "PATCH")
    runtime = read_json(f"{url}/runtime")
    if not runtime["published"] or not runtime["ready"] or [tool["enabled"] for tool in runtime["tools"]] != [True]:
        raise RuntimeError("Installed echo did not become ready")


def main() -> None:
    api_base_url = os.environ["UMBOD_TEST_API_BASE_URL"]
    identifier = installed_echo(api_base_url)
    configure_echo(api_base_url, identifier)
    register_admin_group(api_base_url)
    grants_url = f"{api_base_url}/api/admin/permissions/group-grants?group_id=admin"
    with urlopen(grants_url, timeout=15) as response:
        instance = response.headers["Group-Instance"]
        if response.status != 200 or not instance:
            raise RuntimeError(f"Bootstrap could not read the registered group: {grants_url}")
    grant = {"connector_id": f"sdk:{identifier}", **_ECHO}
    send_json(
        grants_url, {"operation": "patch_connectors", "capabilities": [{**grant, "permission_status": "enabled"}]},
        "PATCH", expected_status=204, **{"Group-Instance": instance},
    )
    if {"resource": {"kind": "connector_capability", **grant}, "action": "use"} not in read_json(grants_url)["grants"]:
        raise RuntimeError("Missing individual echo grant")


if __name__ == "__main__":
    main()
