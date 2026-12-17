from pathlib import Path
from typing import Self

from pydantic import Field, field_validator, model_validator

from umbod.config import defaults
from umbod.config.base import ConfigModel


def validate_telemetry_analytics_sqlite_path(value: str) -> str:
    if (
        not value.strip()
        or ":memory:" in value.lower()
        or value.strip().lower().startswith("file:")
        or "\x00" in value
    ):
        raise ValueError("Telemetry analytics requires a nonblank on-disk SQLite path")
    return value


class TelemetryAnalyticsConfig(ConfigModel):
    enabled: bool = False
    sqlite_path: str = defaults.TELEMETRY_ANALYTICS_SQLITE_PATH
    raw_archive_enabled: bool = False
    raw_archive_all_signals: bool = False
    raw_archive_retention_days: int = Field(default=defaults.TELEMETRY_ANALYTICS_RAW_ARCHIVE_RETENTION_DAYS, gt=0)

    @model_validator(mode="after")
    def validate_archive_settings(self) -> Self:
        if self.raw_archive_enabled and not self.enabled:
            raise ValueError("Telemetry raw archive requires telemetry analytics to be enabled")
        if self.raw_archive_all_signals and not self.raw_archive_enabled:
            raise ValueError("Archiving all telemetry signals requires the raw archive to be enabled")
        return self

    @field_validator("sqlite_path")
    @classmethod
    def validate_sqlite_path(cls, value: str) -> str:
        return validate_telemetry_analytics_sqlite_path(value)

    def validate_application_file_separation(self, application_sqlite_path: str) -> None:
        try:
            analytics_path = Path(self.sqlite_path).resolve()
            application_path = Path(application_sqlite_path)
            resolved_application_path = application_path.resolve()
            protected_paths = [application_path, resolved_application_path]
            protected_paths.extend(
                Path(f"{path}{suffix}")
                for path in (application_path, resolved_application_path)
                for suffix in ("-wal", "-shm", "-journal")
            )
            for protected_path in protected_paths:
                if analytics_path == protected_path.resolve() or (
                    analytics_path.exists()
                    and protected_path.exists()
                    and analytics_path.samefile(protected_path)
                ):
                    raise ValueError(
                        "Telemetry analytics must use a separate SQLite file from application storage and its sidecars"
                    )
        except (OSError, RuntimeError) as error:
            raise ValueError("Cannot verify telemetry analytics SQLite file separation") from error
