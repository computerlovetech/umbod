import pytest

from tests.deployment.compose import authentication_compose_configuration


@pytest.mark.parametrize(
    ("configured", "expected"),
    [("", "direct"), ("direct", "direct"), ("deferred", "deferred"), ("code_mode", "code_mode")],
)
def test_compose_shares_default_tool_exposure_mode_between_backends(configured: str, expected: str) -> None:
    key = "UMBOD_TOOL_EXPOSURE_DEFAULT_MODE"
    services = authentication_compose_configuration({key: configured})["services"]

    for service in ("api", "mcp"):
        assert services[service]["environment"][key] == expected
    assert key not in services["frontend"]["environment"]
