import pytest

from tests.deployment.test_proxy_compose import authentication_compose_configuration


@pytest.mark.parametrize(("configured", "expected"), [("", "false"), ("true", "true")])
def test_compose_shares_mcp_ip_policy_between_backend_services(configured: str, expected: str) -> None:
    key = "UMBOD_MCP_REQUIRE_PUBLIC_IP"
    services = authentication_compose_configuration({key: configured})["services"]

    for service in ("api", "mcp"):
        assert services[service]["environment"][key] == expected
    assert key not in services["frontend"]["environment"]
