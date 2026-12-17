import pytest

from umbod.core.connectors.downstream_mcp.personal.oauth.refresh import refresh_metrics
from umbod.infrastructure.metrics.mcp.prometheus import PrometheusMcpMetricsRecorder
from umbod.infrastructure.metrics.rest.prometheus import PrometheusRestMetricsRecorder


@pytest.mark.parametrize("recorder", [PrometheusMcpMetricsRecorder, PrometheusRestMetricsRecorder])
def test_refresh_metrics_have_only_aggregate_outcomes(recorder: type[PrometheusMcpMetricsRecorder | PrometheusRestMetricsRecorder]) -> None:
    metrics = recorder()
    lines = [line for line in metrics.prometheus_text().decode().splitlines() if line.startswith("umbod_personal_oauth_refresh_total{")]
    assert set(lines) == {
        f'umbod_personal_oauth_refresh_total{{outcome="{outcome}"}} {float(count)}'
        for outcome, count in refresh_metrics.snapshot().items()
    }
    assert "direct_use" in refresh_metrics.snapshot()
