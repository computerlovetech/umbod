from dataclasses import dataclass

from umbod.core.telemetry.genai import Activity
from umbod.core.telemetry.genai.metrics import MetricPoint


@dataclass(frozen=True, slots=True)
class ReportProjection:
    activities: tuple[Activity, ...]
    points: tuple[MetricPoint, ...]
    watermark: int
    generation: str


LATEST = 2**63 - 1
