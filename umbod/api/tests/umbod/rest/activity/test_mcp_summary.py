from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity
from umbod.core.persistence import PersistenceRuntime
from umbod.core.usage import UsageBatch, UsageKind, UsageOutcome, UsageOwner, UsageRecord, UsageTool, resolve_usage_owner
from umbod.core.usage.models import BuiltinUsageToolTarget, UnavailableUsageTool
from umbod.core.usage.store import DatabaseUsageStore
from umbod.rest.activity.mcp import McpSummary

from .conftest import ADMIN, BASE, ISSUER, NOW, ActivityApi


def _usage_record(subject: str, kind: UsageKind, outcome: UsageOutcome, occurred_at: datetime) -> UsageRecord:
    owner = resolve_usage_owner(CallerContext(
        authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
        subject=SubjectIdentity(issuer=DeclaredIssuer(value=ISSUER), subject=subject),
    ))
    assert isinstance(owner, UsageOwner)
    unix_nanos = int(occurred_at.timestamp()) * 1_000_000_000
    return UsageRecord(
        event_id=uuid4(), owner_id=owner.owner_id, occurred_at_unix_nano=unix_nanos,
        observed_at_unix_nano=unix_nanos, kind=kind, outcome=outcome,
        duration_ms=1.0, service_name="umbod-mcp", trace_id="", span_id="",
        tool=UsageTool(
            target=BuiltinUsageToolTarget(kind="builtin", registered_name="files"),
            tool_name="Files", connector_name="Umbod",
        ) if kind == UsageKind.TOOL else UnavailableUsageTool(kind="unavailable"),
    )


async def _seed_usage(persistence: PersistenceRuntime) -> None:
    await DatabaseUsageStore(persistence.database).append_usage(UsageBatch(records=(
        _usage_record("alice", UsageKind.TOOL, UsageOutcome.SUCCESS, NOW),
        _usage_record("alice", UsageKind.TOOL, UsageOutcome.SUCCESS, NOW - timedelta(days=10)),
        _usage_record("alice", UsageKind.RESOURCE, UsageOutcome.FAILURE, NOW),
        _usage_record("alice", UsageKind.PROMPT, UsageOutcome.CANCELLED, NOW),
        _usage_record("bob", UsageKind.TOOL, UsageOutcome.FAILURE, NOW),
    )))


@pytest.mark.parametrize("partial", [False, True])
def test_admin_counts_shared_tools_across_owners_without_expanding_personal_scope(
    disabled_harness_api: ActivityApi, partial: bool,
) -> None:
    api = disabled_harness_api
    assert api.client.portal is not None
    store = DatabaseUsageStore(api.persistence.database)
    api.client.portal.call(store.append_usage, UsageBatch(records=(
        _usage_record("alice", UsageKind.TOOL, UsageOutcome.SUCCESS, NOW),
        _usage_record("bob", UsageKind.TOOL, UsageOutcome.SUCCESS, NOW),
        _usage_record("bob", UsageKind.TOOL, UsageOutcome.SUCCESS, NOW - timedelta(hours=2)),
    )))
    start = NOW.replace(hour=11 if partial else 0)
    end = NOW.replace(hour=0) + timedelta(days=1)
    for path, count in ((ADMIN, 2 if partial else 3), (BASE, 1)):
        response = api.client.get(
            path + "/mcp/summary", headers=api.admin_headers(), params={"from": start.isoformat(), "to": end.isoformat()},
        )
        assert response.status_code == 200
        summary = McpSummary.model_validate(response.json()).summary
        assert summary.totals.tool.success == count
        assert summary.daily[0].counts.total == count
        assert [tool.count for tool in summary.top_tools] == [count]


@pytest.mark.parametrize(("days", "tool_successes"), [(7, 1), (30, 2)])
def test_mcp_summary_reports_owner_counts_and_ranked_tools_without_telemetry(
    disabled_harness_api: ActivityApi, days: int, tool_successes: int,
) -> None:
    api = disabled_harness_api
    assert api.client.portal is not None
    api.client.portal.call(_seed_usage, api.persistence)
    end = NOW.replace(hour=0) + timedelta(days=1)
    start = end - timedelta(days=days)
    response = api.client.get(
        BASE + "/mcp/summary", params={"from": start.isoformat(), "to": end.isoformat()}, headers=api.headers("alice"),
    )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    summary = McpSummary.model_validate(response.json()).summary
    assert summary.as_of == NOW
    assert summary.range.timezone == "UTC"
    assert (summary.range.start, summary.range.end) == (start.date(), end.date())
    assert [day.date for day in summary.daily] == [start.date() + timedelta(days=offset) for offset in range(days)]
    assert summary.totals.tool.success == tool_successes
    assert summary.totals.resource.failure == 1
    assert summary.totals.prompt.cancelled == 1
    assert summary.totals.total == tool_successes + 2
    expected_daily_totals = {NOW.date(): 3, NOW.date() - timedelta(days=10): 1}
    assert [day.counts.total for day in summary.daily] == [
        expected_daily_totals.get(day.date, 0) for day in summary.daily
    ]
    assert len(summary.top_tools) == 1
    tool = summary.top_tools[0]
    assert (tool.count, tool.tool_name, tool.connector_name) == (tool_successes, "Files", "Umbod")
