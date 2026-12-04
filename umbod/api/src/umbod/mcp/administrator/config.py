from typing import Literal
from urllib.parse import urlsplit

from umbod.config.base import ConfigModel
from umbod.hosting.config import validate_collector_base_url


class McpAdministratorConfig(ConfigModel):
    hosting: Literal["shared", "separate"] = "separate"
    host: str = "127.0.0.1"
    port: int = 8013
    base_url: str = "http://localhost:8013"

    def validate_dedicated_settings(self) -> None:
        if not self.host.strip():
            raise ValueError("MCP administrator host must not be blank")
        if not 1 <= self.port <= 65535:
            raise ValueError("MCP administrator port must be between 1 and 65535")
        try:
            origin = validate_collector_base_url(self.base_url)
            if not origin or urlsplit(self.base_url).path not in ("", "/"):
                raise ValueError("Invalid origin")
        except ValueError as error:
            raise ValueError(
                "MCP administrator base URL must be an absolute HTTP(S) origin without credentials, path, query, or fragment; HTTP requires loopback"
            ) from error

    def validate_reserved_ports(self, reserved_ports: set[int]) -> None:
        if self.port in reserved_ports:
            raise ValueError(
                "MCP administrator port must be distinct from REST, MCP, metrics, and enabled collector ports"
            )
