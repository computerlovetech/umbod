from pydantic import Field

from umbod.config import defaults
from umbod.config.base import ConfigModel


class OpenApiConnectorConfig(ConfigModel):
    json_import_max_bytes: int = Field(
        default=defaults.OPENAPI_JSON_IMPORT_MAX_BYTES, gt=0
    )
    url_retrieval_timeout_seconds: float = Field(
        default=defaults.OPENAPI_URL_RETRIEVAL_TIMEOUT_SECONDS, gt=0
    )
    execution_connect_timeout_seconds: float = Field(
        default=defaults.OPENAPI_EXECUTION_CONNECT_TIMEOUT_SECONDS, gt=0
    )
    execution_read_timeout_seconds: float = Field(
        default=defaults.OPENAPI_EXECUTION_READ_TIMEOUT_SECONDS, gt=0
    )
    execution_write_timeout_seconds: float = Field(
        default=defaults.OPENAPI_EXECUTION_WRITE_TIMEOUT_SECONDS, gt=0
    )
    execution_pool_timeout_seconds: float = Field(
        default=defaults.OPENAPI_EXECUTION_POOL_TIMEOUT_SECONDS, gt=0
    )
