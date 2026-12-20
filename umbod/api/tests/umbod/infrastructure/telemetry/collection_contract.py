from datetime import datetime, timedelta

from umbod.core.activity.collection import CollectionQuery, CollectionWindow, ReceiptBucket
from umbod.core.activity.ports import CollectionReader
from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.reporting import OwnerScope
from umbod.infrastructure.telemetry.values import to_microseconds

INSERT = """
    INSERT INTO analytics_raw_batches
        (raw_payload, encoding, payload_sha256, received_at_us, owner_id, signal, projection_state)
    VALUES (?, 'json', 'private digest', ?, ?, ?, ?)
"""


def receipt_rows(now: datetime) -> list[tuple[bytes, int, str | None, str, str]]:
    return [
        (b"secret", to_microseconds(now - timedelta(days=age)), owner, signal, state)
        for age, owner, signal, state in (
            (30, "alice", "logs", "pending"),
            (3, "alice", "logs", "pending"),
            (2, "alice", "logs", "pending"),
            (2, "alice", "logs", "completed"),
            (2, "alice", "metrics", "processing"),
            (2, "Alice", "logs", "failed"),
            (2, None, "logs", "failed"),
            (2, "unowned", "logs", "failed"),
            (2, " ", "logs", "failed"),
            (1, "alice", "traces", "failed"),
            (0, "alice", "logs", "failed"),
            (-1, "alice", "logs", "failed"),
        )
    ]


async def assert_retained_collection(reader: CollectionReader, now: datetime) -> None:
    start = now - timedelta(days=3)
    middle = now - timedelta(days=2)
    end = now - timedelta(days=1)
    query = CollectionQuery(
        owner=OwnerScope(owner_id="alice"), window=CollectionWindow(start=start, end=end),
        as_of=now, signals=tuple(TelemetrySignal),
    )
    pending = ReceiptBucket(
        signal=TelemetrySignal.LOGS, state="pending", count=2, first_receipt_at=start, last_receipt_at=middle,
    )
    assert await reader.read_collection(query) == (
        ReceiptBucket(
            signal=TelemetrySignal.LOGS, state="completed", count=1, first_receipt_at=middle, last_receipt_at=middle,
        ),
        pending,
        ReceiptBucket(
            signal=TelemetrySignal.METRICS, state="processing", count=1, first_receipt_at=middle, last_receipt_at=middle,
        ),
    )
    admin = query.model_copy(update={"owner": OwnerScope(owner_id="alice", all_owned=True)})
    assert [(row.signal.value, row.state, row.count) for row in await reader.read_collection(admin)] == [
        ("logs", "completed", 1), ("logs", "failed", 1), ("logs", "pending", 2), ("metrics", "processing", 1),
    ]
    retained = query.model_copy(update={
        "window": CollectionWindow(start=now - timedelta(days=31), end=now + timedelta(days=2)),
        "signals": (TelemetrySignal.LOGS,),
    })
    rows = await reader.read_collection(retained)
    assert [(row.state, row.count) for row in rows] == [("completed", 1), ("failed", 1), ("pending", 2)]
    assert rows[-1] == pending
