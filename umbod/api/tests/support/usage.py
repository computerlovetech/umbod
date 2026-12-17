from datetime import UTC, datetime, time, timedelta

from umbod.core.usage.models import OwnedUsageWindow


def usage_window(*, owner_id: str, days: int, as_of: datetime) -> OwnedUsageWindow:
    end = datetime.combine(as_of.astimezone(UTC).date() + timedelta(days=1), time.min, UTC)
    return OwnedUsageWindow(owner_id=owner_id, start=end - timedelta(days=days), end=end, as_of=as_of)
