from collections import Counter

from fastapi.routing import iter_route_contexts

from tests.umbod.rest.mcp_permissions.assignable_support import AdminPermissionHttp


def test_permission_domains_share_one_mounted_route_per_operation(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, admin, _, _ = admin_permission_http
    response = client.get("/api/admin/openapi.json")
    assert response.status_code == 200
    assert "group-instance" not in response.text.lower()
    schema = response.json()["paths"]
    domains = {
        f"/permissions/targets/{{kind}}/{{id}}/{domain}": {"get", "put", "patch"}
        for domain in ("connector-grants", "skill-grants", "filesystem-grants", "tool-exposure")
    }
    expected = {
        "/permissions/targets": {"get"},
        "/permissions/assignable-targets": {"get"},
        **domains,
    }
    assert {path: set(ops) for path, ops in schema.items() if path.startswith("/permissions/")} == expected
    inventory = schema["/permissions/assignable-targets"]["get"]
    assert not any(param["in"] == "query" for param in inventory.get("parameters", []))
    assert set(schema["/identity-directory/users"]) == {"get"}
    assert set(schema["/identity-directory/users/{user_id}"]) == {"get"}
    assert set(schema["/groups"]) == {"get", "post", "put"}
    assert set(schema["/action-reviews"]) == {"post"}
    for path in domains:
        for operation in schema[path].values():
            assert {(param["in"], param["name"]) for param in operation["parameters"]} == {
                ("path", "kind"), ("path", "id"),
            }
        read = schema[path]["get"]["responses"]["200"]["content"]["application/json"]
        assert len(read["schema"]["anyOf"]) == 2
        patch = schema[path]["patch"]["responses"]
        assert "200" not in patch and "content" not in patch["204"]

    mounted = Counter(
        (route.path, method.lower())
        for route in iter_route_contexts(admin.routes)
        for method in route.methods or ()
    )
    assert Counter({key: count for key, count in mounted.items() if key[0].startswith("/permissions/")}) == Counter(
        (path, method) for path, methods in expected.items() for method in methods
    )
    for retired in (
        "/tokens/agents/group-options",
        "/system-settings/internal-providers",
        "/system-settings/internal-providers/{name}/exposure",
        "/permissions/group-grants",
        "/permissions/skill-grants",
        "/permissions/targets/users",
    ):
        assert retired not in schema
        assert all(path != retired for path, _ in mounted)
