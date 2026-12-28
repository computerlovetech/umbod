from datetime import datetime, timedelta, timezone

import pytest

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.usage.models import OwnedUsageWindow, UsageBatch, UsageKind, UsageOutcome
from umbod.core.usage.ports import UsageWindowReader
from umbod.core.usage.store import DatabaseUsageStore

from .test_store import AS_OF, OTHER_OWNER, OWNER, record, tool_record


@pytest.mark.asyncio
async def test_exact_window_counts_only_owned_requests_and_ranks_matching_tools_across_partial_days() -> None:
    start = AS_OF - timedelta(days=2)
    end = AS_OF + timedelta(microseconds=1)
    first = tool_record(OWNER, 2, "files", "Files")
    last = tool_record(OWNER, 0, "files", "Files")
    first_nano = first.occurred_at_unix_nano
    last_nano = last.occurred_at_unix_nano
    records = (
        first.model_copy(update={"occurred_at_unix_nano": first_nano - 1}),
        tool_record(OWNER, 2, "files", "Files"),
        record(OWNER, AS_OF - timedelta(days=1), UsageKind.RESOURCE, UsageOutcome.FAILURE),
        last.model_copy(update={"occurred_at_unix_nano": last_nano + 999}),
        tool_record(OWNER, 0, "other", "Other").model_copy(update={"occurred_at_unix_nano": last_nano + 1000}),
        tool_record(OTHER_OWNER, 0, "private", "Private"),
    )
    runtime = await prepared_inmemory_runtime()
    try:
        store = DatabaseUsageStore(runtime.database)
        await store.append_usage(UsageBatch(records=records))
        reader: UsageWindowReader = store
        summary = await reader.count_window(OwnedUsageWindow(owner_id=OWNER, start=start, end=end, as_of=end))
    finally:
        await runtime.shutdown()

    assert summary.totals.tool.success == 2
    assert summary.totals.resource.failure == 1
    assert [(tool.tool_name, tool.count) for tool in summary.top_tools] == [("Files", 2)]
    assert [day.counts.total for day in summary.daily] == [1, 1, 1]


@pytest.mark.asyncio
async def test_ninety_day_window_spanning_ninety_one_dates_includes_empty_partial_dates() -> None:
    end = datetime(2026, 5, 10, 14, tzinfo=timezone(timedelta(hours=2)))
    query = OwnedUsageWindow(owner_id=OWNER, start=end - timedelta(days=90), end=end, as_of=end)
    runtime = await prepared_inmemory_runtime()
    try:
        summary = await DatabaseUsageStore(runtime.database).count_window(query)
    finally:
        await runtime.shutdown()

    assert summary.as_of == AS_OF
    assert len(summary.daily) == 91
    assert summary.daily[-1].date == AS_OF.date()
    assert summary.totals.total == 0
    assert summary.top_tools == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(("start_hour", "expected"), [(0, 3), (11, 2)], ids=["daily-rollup", "partial-day"])
async def test_admin_window_combines_the_same_tool_across_owners(start_hour: int, expected: int) -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        store = DatabaseUsageStore(runtime.database)
        await store.append_usage(UsageBatch(records=(
            record(OWNER, AS_OF, UsageKind.TOOL, UsageOutcome.SUCCESS),
            record(OTHER_OWNER, AS_OF, UsageKind.TOOL, UsageOutcome.SUCCESS),
            record(OTHER_OWNER, AS_OF - timedelta(hours=2), UsageKind.TOOL, UsageOutcome.SUCCESS),
        )))
        summary = await store.count_window(OwnedUsageWindow(
            owner_id=OWNER, all_owned=True, start=AS_OF.replace(hour=start_hour),
            end=AS_OF.replace(hour=0) + timedelta(days=1), as_of=AS_OF,
        ))
    finally:
        await runtime.shutdown()

    assert summary.totals.tool.success == expected
    assert [day.counts.total for day in summary.daily] == [expected]
    assert [(tool.tool_name, tool.count) for tool in summary.top_tools] == [("Files", expected)]
