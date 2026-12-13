from dataclasses import dataclass, field


@dataclass(frozen=True)
class RuntimeEndpoints:
    api_base_url: str
    otlp_base_url: str
    mcp_url: str
    admin_mcp_url: str
    bearer_token: str = field(repr=False)
