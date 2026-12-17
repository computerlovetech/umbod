import asyncio
from dataclasses import replace
from hashlib import sha256

import pytest
from psycopg import sql

from umbod.core.telemetry.analytics import OwnedLog, TelemetryAnalyticsUnavailable
from umbod.core.telemetry.genai import Activity, Disposition, Evidence, Harness, Span, map_span
from umbod.core.telemetry.processing import Claim, Idle, Projection
from umbod.infrastructure.telemetry.postgresql.database import PostgreSQLAnalyticsRuntime
from umbod.infrastructure.telemetry.postgresql.projection_store import PostgreSQLProjectionStore

pytestmark = pytest.mark.asyncio


async def _append(runtime: PostgreSQLAnalyticsRuntime, owner: str | None) -> int:
    payload = b'{"private":"secret"}'
    async with runtime.connection() as connection:
        cursor = await connection.execute(
            """
            INSERT INTO analytics_raw_batches(raw_payload, encoding, received_at_us, owner_id, signal, payload_sha256)
            VALUES (%s, 'json', (extract(epoch FROM clock_timestamp()) * 1000000)::bigint, %s, 'traces', %s)
            RETURNING id
            """,
            (payload, owner, sha256(payload).hexdigest()),
        )
        row, = await cursor.fetchall()
        return row["id"]


def _projection(claim: Claim) -> Projection:
    owner = claim.receipt.owner
    evidence = Evidence(
        owner=owner.owner_id if isinstance(owner, OwnedLog) else "unowned",
        instance="host", harness=Harness("test", "Test", "", ""),
        receipt_id=str(claim.receipt.id), position=0, receipt_ns=123,
        resource_schema_url="", scope_schema_url="",
    )
    span = Span("a" * 32, "b" * 16, "", 100, 110, "ok", {"gen_ai.operation.name": "chat"})
    activity = map_span(evidence, span, {})
    assert isinstance(activity, Activity)
    return Projection(0, 1, 2, 3, 4, activity)


async def _expire_lease(runtime: PostgreSQLAnalyticsRuntime) -> None:
    async with runtime.connection() as connection:
        await connection.execute("UPDATE analytics_projection_leases SET available_at_us = 0")


async def test_claim_skips_locked_head_of_queue(pg_runtime: PostgreSQLAnalyticsRuntime) -> None:
    store = PostgreSQLProjectionStore(pg_runtime)
    first = await _append(pg_runtime, "first")
    second = await _append(pg_runtime, "second")
    async with pg_runtime.connection() as connection:
        await connection.execute("SELECT id FROM analytics_raw_batches WHERE id = %s FOR UPDATE", (first,))
        async with asyncio.timeout(5):
            claim = await store.claim()
        assert isinstance(claim, Claim)
        assert claim.receipt.id == second


async def test_competing_workers_fence_expired_and_replaced_claims(pg_runtime: PostgreSQLAnalyticsRuntime) -> None:
    store = PostgreSQLProjectionStore(pg_runtime)
    await _append(pg_runtime, None)
    results = await asyncio.gather(store.claim(), store.claim())
    assert results.count(Idle()) == 1
    original, = (result for result in results if isinstance(result, Claim))
    await _expire_lease(pg_runtime)
    assert not await store.complete(original, ())
    replacement = await store.claim()
    assert isinstance(replacement, Claim)
    assert replacement.attempt == 2 and replacement.token != original.token
    for stale in (replace(replacement, token=original.token), replace(replacement, attempt=1)):
        assert not await store.complete(stale, ())
        assert not await store.fail(stale)
    assert await store.complete(replacement, ())
    assert not await store.complete(replacement, ())


@pytest.mark.parametrize("abandoned", [False, True])
async def test_attempt_budget_requires_manual_retry(pg_runtime: PostgreSQLAnalyticsRuntime, abandoned: bool) -> None:
    store = PostgreSQLProjectionStore(pg_runtime)
    receipt_id = await _append(pg_runtime, "owner")
    for attempt in range(1, 6):
        claim = await store.claim()
        assert isinstance(claim, Claim)
        assert claim.attempt == attempt
        assert not await store.retry(receipt_id)
        if not abandoned:
            assert await store.fail(claim)
        assert await store.claim() == Idle()
        await _expire_lease(pg_runtime)
    assert await store.claim() == Idle()
    assert await store.retry(receipt_id)
    assert not await store.retry(receipt_id)
    reset = await store.claim()
    assert isinstance(reset, Claim)
    assert reset.attempt == 1


async def test_bad_digest_does_not_block_queue_and_expired_receipt_cannot_retry(
    pg_runtime: PostgreSQLAnalyticsRuntime,
) -> None:
    store = PostgreSQLProjectionStore(pg_runtime)
    invalid = await _append(pg_runtime, "owner")
    async with pg_runtime.connection() as connection:
        await connection.execute("UPDATE analytics_raw_batches SET payload_sha256 = 'wrong'")
    valid = await _append(pg_runtime, "owner")
    claim = await store.claim()
    assert isinstance(claim, Claim) and claim.receipt.id == valid
    async with pg_runtime.connection() as connection:
        await connection.execute("UPDATE analytics_raw_batches SET received_at_us = 0")
    assert not await store.retry(invalid)
    assert not await store.fail(claim)
    assert not await store.complete(claim, ())


@pytest.mark.parametrize("expiry", ["lease", "retention"])
async def test_expiry_during_publication_rolls_back_all_writes(
    pg_runtime: PostgreSQLAnalyticsRuntime, expiry: str,
) -> None:
    store = PostgreSQLProjectionStore(pg_runtime)
    await _append(pg_runtime, "owner")
    claim = await store.claim()
    assert isinstance(claim, Claim)
    async with pg_runtime.connection() as connection:
        await connection.execute("""
            CREATE FUNCTION expire_during_publication() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF TG_ARGV[0] = 'lease' THEN
                    UPDATE analytics_projection_leases SET available_at_us = 0;
                ELSE
                    UPDATE analytics_raw_batches SET received_at_us = 0;
                END IF;
                RETURN NEW;
            END $$;
        """)
        await connection.execute(
            sql.SQL(
                "CREATE TRIGGER expire AFTER INSERT ON analytics_projection_evidence "
                "FOR EACH ROW EXECUTE FUNCTION expire_during_publication({})"
            ).format(sql.Literal(expiry))
        )
    assert not await store.complete(claim, (_projection(claim),))
    async with pg_runtime.connection() as connection:
        assert not await (await connection.execute("SELECT * FROM analytics_activity_facts")).fetchall()
        assert not await (await connection.execute("SELECT * FROM analytics_projection_evidence")).fetchall()
    assert await store.complete(claim, ())


async def test_deduplication_is_owner_scoped_and_preserves_every_evidence_row(
    pg_runtime: PostgreSQLAnalyticsRuntime,
) -> None:
    store = PostgreSQLProjectionStore(pg_runtime)
    for owner in ("first", "first", "second", None):
        await _append(pg_runtime, owner)
        claim = await store.claim()
        assert isinstance(claim, Claim)
        unmapped = Projection(1, 1, 2, 5, 0, Disposition.UNMAPPED)
        assert await store.complete(claim, (_projection(claim), unmapped))
    async with pg_runtime.connection() as connection:
        await connection.execute("DELETE FROM analytics_raw_batches")
        facts = await (await connection.execute("SELECT * FROM analytics_activity_facts")).fetchall()
        cursor = await connection.execute("SELECT * FROM analytics_projection_evidence ORDER BY receipt_id, position")
        links = await cursor.fetchall()
    assert len(facts) == 3
    assert len(links) == 8
    assert links[0]["activity_id"] == links[2]["activity_id"] != links[4]["activity_id"]
    assert [row["owner_id"] for row in links[::2]] == ["first", "first", "second", None]
    assert [row["disposition"] for row in links[1::2]] == ["unmapped"] * 4
    assert all("secret" not in str(row) for row in [*facts, *links])


async def test_cannot_publish_another_owners_claim_evidence_or_fact(pg_runtime: PostgreSQLAnalyticsRuntime) -> None:
    store = PostgreSQLProjectionStore(pg_runtime)
    await _append(pg_runtime, "first")
    first = await store.claim()
    assert isinstance(first, Claim)
    original = _projection(first)
    assert isinstance(original.result, Activity)
    assert await store.complete(first, (original,))
    await _append(pg_runtime, "second")
    second = await store.claim()
    assert isinstance(second, Claim)
    forged = replace(second, receipt=second.receipt.model_copy(update={"owner": first.receipt.owner}))
    assert not await store.complete(forged, ())
    assert not await store.fail(forged)
    item = _projection(second)
    assert isinstance(item.result, Activity)
    collision = replace(item, result=replace(item.result, id=original.result.id))
    for invalid in (original, collision):
        with pytest.raises(TelemetryAnalyticsUnavailable):
            await store.complete(second, (invalid,))
    assert await store.complete(second, (item,))
