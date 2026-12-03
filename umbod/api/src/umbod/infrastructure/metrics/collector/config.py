from pydantic import Field

from umbod.config import defaults
from umbod.config.base import ConfigModel


class OtlpReceiverConfig(ConfigModel):
    host: str = "0.0.0.0"
    port: int = Field(default=4318, gt=0, le=65535)
    enabled: bool = False
    bearer_token: str = Field(default="", repr=False)
    allow_unauthenticated: bool = False
    max_request_bytes: int = Field(default=defaults.OTLP_MAX_REQUEST_BYTES, gt=0)
