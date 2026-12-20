import asyncio
from collections import Counter, defaultdict
from collections.abc import Sequence
from hashlib import sha256
from json import dumps, loads
from typing import Protocol

from pydantic import TypeAdapter

from umbod.core.telemetry.analytics import TelemetryAnalyticsUnavailable
from umbod.core.telemetry.genai import Activity
from umbod.core.telemetry.genai.aliases import resolve_aliases
from umbod.core.telemetry.genai.metrics import MetricPoint
from umbod.core.telemetry.genai.reconciliation import reconcile
from umbod.core.telemetry.reporting import OwnerScope
from umbod.core.telemetry.reporting.projection import ReportProjection

from .normalized_activity import normalized_activity

_ACTIVITY = TypeAdapter(Activity)
_POINT = TypeAdapter(MetricPoint)
SQLITE_USAGE = """
    WITH owned AS (
        SELECT owner_id, activity_id, receipt_id, evidence_json,
               ROW_NUMBER() OVER (PARTITION BY owner_id, activity_id ORDER BY receipt_id, position) AS ordinal
        FROM analytics_projection_evidence
        WHERE (owner_id = ? OR (? = 1 AND owner_id <> 'unowned' AND trim(owner_id) <> ''))
          AND activity_id IS NOT NULL AND receipt_id <= ?
    )
    SELECT activity_json AS payload, evidence_json, receipt_id, 'activity' AS category, owner_id
    FROM owned JOIN analytics_activity_facts USING (activity_id)
    WHERE ordinal = 1
    UNION ALL
    SELECT point_json, NULL, receipt_id, 'metric', owner_id FROM analytics_metric_points
    WHERE (owner_id = ? OR (? = 1 AND owner_id <> 'unowned' AND trim(owner_id) <> ''))
      AND receipt_id <= ?
    UNION ALL
    SELECT normalization_json, NULL, COALESCE(raw_batch_id, 0), 'log', owner_id FROM analytics_logs AS log
    WHERE (owner_id = ? OR (? = 1 AND owner_id <> 'unowned' AND trim(owner_id) <> ''))
      AND normalization_json IS NOT NULL AND COALESCE(raw_batch_id, 0) <= ?
      AND NOT EXISTS (
        SELECT 1 FROM analytics_projection_evidence AS e
        WHERE e.receipt_id = log.raw_batch_id AND e.position = log.raw_record_index AND e.owner_id = log.owner_id
      )
"""
POSTGRESQL_USAGE = SQLITE_USAGE.replace("?", "%s")


class ReportRow(Protocol):
    def __getitem__(self, key: str, /) -> str | int | None: ...


def projection_parameters(owner: OwnerScope, watermark: int) -> tuple[str | int, ...]:
    validated = OwnerScope.model_validate(owner.model_dump())
    return (validated.owner_id, int(validated.all_owned), watermark) * 3


class ProjectionCursor(Protocol):
    async def fetchmany(self, size: int, /) -> Sequence[ReportRow]: ...


class _Projection:
    def __init__(self, owner: OwnerScope) -> None:
        self.owner = owner
        self.activities: dict[str, dict[str, Activity]] = defaultdict(dict)
        self.points: list[MetricPoint] = []
        self.duplicates: Counter[tuple[str, bytes]] = Counter()
        self.hashes: list[bytes] = []
        self.watermark = 0

    def append(self, rows: Sequence[ReportRow]) -> None:
        for row in rows:
            payload, evidence = row["payload"], row["evidence_json"]
            receipt, category = row["receipt_id"], row["category"]
            if not isinstance(payload, str) or not isinstance(receipt, int):
                raise TelemetryAnalyticsUnavailable("Invalid projection")
            owner_id = row["owner_id"]
            if not isinstance(owner_id, str) or not self.owner.includes(owner_id):
                raise TelemetryAnalyticsUnavailable("Invalid projection scope")
            self.watermark = max(self.watermark, receipt)
            if category == "metric":
                point = _POINT.validate_json(payload)
                if point.evidence.owner != owner_id:
                    raise TelemetryAnalyticsUnavailable("Invalid projection scope")
                self.points.append(point)
            elif not self._add_activity(owner_id, payload, row):
                continue
            self.hashes.append(sha256(dumps((owner_id, category, receipt, payload, evidence)).encode()).digest())

    def _add_activity(self, owner_id: str, payload: str, row: ReportRow) -> bool:
        if row["category"] == "log":
            key = owner_id, sha256(payload.encode()).digest()
            activity = normalized_activity(owner_id, payload, self.duplicates[key])
            if not isinstance(activity, Activity):
                return False
            self.duplicates[key] += 1
        elif isinstance(evidence := row["evidence_json"], str):
            activity = _ACTIVITY.validate_python({**loads(payload), "evidence": loads(evidence)})
        else:
            raise TelemetryAnalyticsUnavailable("Missing projection evidence")
        if activity.evidence.owner != owner_id:
            raise TelemetryAnalyticsUnavailable("Invalid projection scope")
        activities = self.activities[owner_id]
        previous = activities.get(activity.id)
        activities[activity.id] = activity if previous is None else reconcile(previous, activity)
        return True

    def finish(self) -> ReportProjection:
        generation = sha256(b"".join(sorted(self.hashes))).hexdigest()
        activities = tuple(
            activity
            for owner in sorted(self.activities)
            for activity in resolve_aliases(self.activities[owner].values())
        )
        return ReportProjection(activities, tuple(self.points), self.watermark, generation)


async def read_projection(owner: OwnerScope, cursor: ProjectionCursor) -> ReportProjection:
    projection = _Projection(owner)
    while rows := await cursor.fetchmany(256):
        await asyncio.to_thread(projection.append, rows)
    return await asyncio.to_thread(projection.finish)
