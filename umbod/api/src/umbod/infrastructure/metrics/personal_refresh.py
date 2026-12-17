from collections.abc import Iterator

from prometheus_client.core import CounterMetricFamily

from umbod.core.connectors.downstream_mcp.personal.oauth.refresh import refresh_metrics


class PersonalRefreshCollector:
    def collect(self) -> Iterator[CounterMetricFamily]:
        counter = CounterMetricFamily(
            "umbod_personal_oauth_refresh_total",
            "Personal OAuth direct uses, renewal attempts and outcomes",
            labels=["outcome"],
        )
        for outcome, count in refresh_metrics.snapshot().items():
            counter.add_metric([outcome], count)
        yield counter
