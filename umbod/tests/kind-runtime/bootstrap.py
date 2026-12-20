import json
import os
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def send_json(
    url: str, payload: bytes, method: str, *, expected_status: int = 200, **headers: str
) -> None:
    request = Request(
        url, data=payload, method=method, headers={"Content-Type": "application/json", **headers}
    )
    with urlopen(request, timeout=15) as response:
        if response.status != expected_status:
            raise RuntimeError(f"Bootstrap request failed: {url} ({response.status})")


def put_json(url: str, payload: bytes) -> None:
    send_json(url, payload, "PUT")


def register_admin_group(api_base_url: str) -> None:
    send_json(f"{api_base_url}/api/admin/groups", b'{"group_id":"admin"}', "POST", expected_status=204)


def seed_signed_group_mappings(api_base_url: str) -> None:
    register_admin_group(api_base_url)
    url = f"{api_base_url}/api/admin/system-settings/provider-group-mappings"
    with urlopen(url, timeout=15) as response:
        snapshot = json.load(response)
    pair = {"external_value": "admin", "group_id": "admin"}
    if pair not in snapshot["mappings"]:
        change = {"operation": "edit", "expected_revision": snapshot["revision"], "add": [pair]}
        send_json(url, json.dumps(change).encode(), "PATCH")


def main() -> None:
    api_base_url = os.environ["UMBOD_TEST_API_BASE_URL"]
    connector_url = f"{api_base_url}/api/admin/connectors/native/test"
    put_json(f"{connector_url}/configuration", b'{"configuration":{"instance_name":"Kind"}}')
    send_json(f"{api_base_url}/api/admin/connectors/native/test/publish", b"", "POST")
    send_json(
        f"{api_base_url}/api/admin/connectors/native/test/capabilities?include=tools",
        b'{"operations":[{"operation":"set_capability_activation","capability_kind":"tool",'
        b'"capability_key":"echo","activation_status":"enabled"}]}',
        "PATCH",
    )
    register_admin_group(api_base_url)
    query = urlencode({"group_id": "admin"})
    grants_url = f"{api_base_url}/api/admin/permissions/group-grants?{query}"
    with urlopen(grants_url, timeout=15) as response:
        instance = response.headers["Group-Instance"]
        if response.status != 200 or not instance:
            raise RuntimeError(f"Bootstrap could not read the registered group: {grants_url}")
    send_json(
        grants_url,
        b'{"operation":"patch_connectors","capabilities":[{"connector_id":"test",'
        b'"capability_kind":"tool","capability_key":"echo","permission_status":"enabled"}]}',
        "PATCH",
        expected_status=204,
        **{"Group-Instance": instance},
    )


if __name__ == "__main__":
    main()
