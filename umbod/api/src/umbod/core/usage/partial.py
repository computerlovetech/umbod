from collections import Counter
from datetime import datetime, timedelta, timezone

from pydantic import AliasPath, Field, NonNegativeInt

from umbod.core.persistence import PersistenceDecodingError
from umbod.proxies import Model

from .models import OwnedUsageWindow, UsageKind, UsageOutcome
from .schema import UsageEventRow, UsageToolDailyRow


class _Attribute(Model):
    key: str
    value: dict[str, str | float]


class _UsageLog(Model):
    timeUnixNano: NonNegativeInt
    attributes: tuple[_Attribute, ...]


class _Envelope(Model):
    log: _UsageLog = Field(validation_alias=AliasPath('resourceLogs', 0, 'scopeLogs', 0, 'logRecords', 0))


def _unix_nanos(value: datetime) -> int:
    return (value - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(microseconds=1) * 1000


class PartialDayCounts:
    def __init__(self, query: OwnedUsageWindow) -> None:
        self._start = _unix_nanos(query.start)
        self._end = _unix_nanos(query.end)
        self._excluded_days: set[tuple[str, int]] = set()
        self._tools: Counter[tuple[str, int, str]] = Counter()
        self.values: Counter[tuple[int, str, str]] = Counter()

    def include(self, row: UsageEventRow) -> None:
        try:
            log = _Envelope.model_validate_json(row.otel_json).log
            if not self._start <= log.timeUnixNano < self._end:
                self._excluded_days.add((row.owner_id, row.day))
                return
            attributes = {
                item.key: item.value['stringValue']
                for item in log.attributes if 'stringValue' in item.value
            }
            kind = UsageKind(attributes['mcp.usage.kind'])
            outcome = UsageOutcome(attributes['mcp.usage.outcome'])
            self.values[row.day, kind.value, outcome.value] += 1
            if kind == UsageKind.TOOL and 'mcp.usage.tool_id' in attributes:
                self._tools[row.owner_id, row.day, str(attributes['mcp.usage.tool_id'])] += 1
        except (ValueError, KeyError) as error:
            raise PersistenceDecodingError('personal_usage_events', 'otel_json', error) from None

    def restrict_tools(self, rows: tuple[UsageToolDailyRow, ...]) -> tuple[UsageToolDailyRow, ...]:
        matched: list[UsageToolDailyRow] = []
        for row in rows:
            if (row.owner_id, row.day) not in self._excluded_days:
                matched.append(row)
            elif count := self._tools[row.owner_id, row.day, row.tool_id]:
                matched.append(row.model_copy(update={'count': count}))
        return tuple(matched)
