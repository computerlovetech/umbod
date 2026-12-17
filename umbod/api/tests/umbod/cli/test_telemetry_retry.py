import pytest
from typer.testing import CliRunner

from umbod.cli import telemetry
from umbod.cli.main import app
from umbod.config import AppConfig
from umbod.core.telemetry.analytics import TelemetryAnalyticsUnavailable


@pytest.mark.parametrize("batch_id,code,message", [
    (1, 0, "Queued batch_id=1"),
    (2, 1, "No retained failed batch matched"),
    (3, 1, "Telemetry projection retry is unavailable"),
])
def test_retry_reports_only_safe_outcomes(
    monkeypatch: pytest.MonkeyPatch, batch_id: int, code: int, message: str,
) -> None:
    def load_config(path: str) -> AppConfig:
        assert path == ".env"
        return AppConfig()

    async def retry(config: AppConfig, receipt_id: int) -> bool:
        assert receipt_id == batch_id
        if receipt_id == 3:
            raise TelemetryAnalyticsUnavailable("private database details")
        return receipt_id == 1

    monkeypatch.setattr(telemetry, "load_server_app_config", load_config)
    monkeypatch.setattr(telemetry, "retry_telemetry_projection", retry)
    result = CliRunner().invoke(app, ["telemetry", "retry", "--batch-id", str(batch_id)])
    assert result.exit_code == code
    assert message in result.output
    assert "private" not in result.output
