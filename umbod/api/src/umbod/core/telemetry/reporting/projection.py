from dataclasses import dataclass, replace

from umbod.core.telemetry.genai import Activity
from umbod.core.telemetry.genai.metrics import MetricPoint

from .selection import OwnerScope


@dataclass(frozen=True, slots=True)
class ReportProjection:
    activities: tuple[Activity, ...]
    points: tuple[MetricPoint, ...]
    watermark: int
    generation: str

    def for_scope(self, scope: OwnerScope) -> "ReportProjection":
        activities = tuple(
            replace(item, id=item.evidence.scoped_id("operation", item.id))
            if scope.all_owned else item
            for item in self.activities
            if scope.includes(item.evidence.owner)
        )
        points = tuple(
            point for point in self.points if scope.includes(point.evidence.owner)
        )
        return replace(self, activities=activities, points=points)


LATEST = 2**63 - 1
