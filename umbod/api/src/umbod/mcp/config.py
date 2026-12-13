from typing import Literal

from pydantic import Field

from umbod.config import defaults
from umbod.config.base import ConfigModel


class McpConfig(ConfigModel):
    metrics_enabled: bool = True
    port: int = defaults.MCP_PORT
    messaging_transport: Literal["http", "sql"] = "http"
    metrics_port: int = Field(default=defaults.MCP_METRICS_PORT, gt=0)
    connector_tool_exposure_mode: Literal["direct", "deferred", "codemode"] = (
        defaults.MCP_TOOL_EXPOSURE_MODE
    )
    connector_code_execution_timeout_seconds: float = Field(
        default=defaults.MCP_CODE_EXECUTION_TIMEOUT_SECONDS,
        gt=0,
    )
    maximum_uploaded_file_bytes: int = Field(
        default=defaults.MCP_MAXIMUM_UPLOADED_FILE_BYTES,
        gt=0,
    )
    require_public_ip: bool = defaults.MCP_REQUIRE_PUBLIC_IP
    downstream_oauth_enabled: bool = False
    downstream_discovery_enabled: bool = defaults.MCP_DOWNSTREAM_DISCOVERY_ENABLED
    downstream_discovery_timeout_seconds: float = Field(
        default=defaults.MCP_DOWNSTREAM_DISCOVERY_TIMEOUT_SECONDS, gt=0
    )
    downstream_refresh_interval_seconds: float = Field(
        default=defaults.MCP_DOWNSTREAM_REFRESH_INTERVAL_SECONDS, gt=0
    )
    downstream_discovery_concurrency: int = Field(
        default=defaults.MCP_DOWNSTREAM_DISCOVERY_CONCURRENCY, gt=0
    )
    downstream_discovery_jitter_ratio: float = Field(
        default=defaults.MCP_DOWNSTREAM_DISCOVERY_JITTER_RATIO, ge=0, le=1
    )
    downstream_discovery_maximum_backoff_seconds: float = Field(
        default=defaults.MCP_DOWNSTREAM_DISCOVERY_MAXIMUM_BACKOFF_SECONDS, gt=0
    )
    packaged_local_mode: bool = False
    auth_mode: Literal["none", "oidc", "single_test_user"] = "single_test_user"
    test_user_email: str = defaults.MCP_TEST_USER_EMAIL
    test_bearer_token: str = defaults.MCP_TEST_BEARER_TOKEN
    test_user_group: str = defaults.MCP_TEST_USER_GROUP
    permission_group_claim: str = defaults.PERMISSION_GROUP_CLAIM
    auth_debug_enabled: bool = False
    stateless_http: bool = False
