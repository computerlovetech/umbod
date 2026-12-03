from pydantic import Field

from umbod.config.base import ConfigModel


class CleanupConfig(ConfigModel):
    job_timeout_seconds: float = Field(default=5.0, gt=0, le=3600, allow_inf_nan=False)
