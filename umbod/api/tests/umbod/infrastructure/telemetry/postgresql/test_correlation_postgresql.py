import asyncio

import pytest

from tests.umbod.infrastructure.telemetry.correlation_contract import FACTS, LINKS, ORDERS, append_and_claim, assert_correlated, assert_late_alias_usage, assert_owned_projection, publish
from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.processing import Claim
from umbod.infrastructure.telemetry.postgresql.database import PostgreSQLAnalyticsRuntime
from umbod.infrastructure.telemetry.postgresql.projection_store import PostgreSQLProjectionStore
from umbod.infrastructure.telemetry.postgresql.schema import ensure_schema
from umbod.infrastructure.telemetry.projection import project_receipt

pytestmark = pytest.mark.asyncio


async def _assert_persisted(runtime: PostgreSQLAnalyticsRuntime, claims: list[Claim]) -> None:
    async with runtime.connection() as connection:
        facts = await (await connection.execute(FACTS)).fetchall()
        links = await (await connection.execute(LINKS)).fetchall()
    assert_correlated(claims, facts, links)


async def test_usage_resolves_late_bridges_without_destroying_sources(pg_runtime: PostgreSQLAnalyticsRuntime) -> None:
    await assert_late_alias_usage(
        pg_runtime.create_writer(), PostgreSQLProjectionStore(pg_runtime), pg_runtime.create_reader(),
    )


async def test_owned_projection_is_stable_across_ingestion(pg_runtime: PostgreSQLAnalyticsRuntime) -> None:
    await assert_owned_projection(
        pg_runtime.create_writer(), PostgreSQLProjectionStore(pg_runtime), pg_runtime.create_reader(),
    )


@pytest.mark.parametrize("order", ORDERS)
async def test_tool_result_and_span_share_one_activity(
    pg_runtime: PostgreSQLAnalyticsRuntime, order: tuple[TelemetrySignal, ...],
) -> None:
    claims = await publish(pg_runtime.create_writer(), PostgreSQLProjectionStore(pg_runtime), order)
    await _assert_persisted(pg_runtime, claims)


async def test_upgrade_from_v1_preserves_completed_activity(pg_runtime: PostgreSQLAnalyticsRuntime) -> None:
    claims = await publish(pg_runtime.create_writer(), PostgreSQLProjectionStore(pg_runtime), ORDERS[0])
    async with pg_runtime.connection() as connection:
        await connection.execute("DROP TABLE analytics_metric_points")
        await connection.execute("UPDATE analytics_schema SET version = 1")
        await ensure_schema(connection)
        assert not await (await connection.execute("SELECT * FROM analytics_metric_points")).fetchall()
    await _assert_persisted(pg_runtime, claims)


async def test_concurrent_completions_preserve_both_signals(pg_runtime: PostgreSQLAnalyticsRuntime) -> None:
    writer = pg_runtime.create_writer()
    store = PostgreSQLProjectionStore(pg_runtime)
    claims = [await append_and_claim(writer, store, signal) for signal in (TelemetrySignal.LOGS, TelemetrySignal.TRACES)]
    results = await asyncio.gather(*(store.complete(claim, project_receipt(claim.receipt)) for claim in claims))
    assert results == [True, True]
    await _assert_persisted(pg_runtime, claims)
