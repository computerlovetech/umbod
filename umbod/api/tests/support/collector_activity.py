from datetime import UTC, datetime, timedelta
from time import time_ns
from uuid import uuid4


def activity_window() -> dict[str, str]:
    now = datetime.now(UTC)
    return {
        "from": (now - timedelta(minutes=5)).isoformat(),
        "to": (now + timedelta(minutes=1)).isoformat(),
    }


def tool_export(tool: str) -> dict[str, object]:
    return {"resourceLogs": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "codex_exec"}}]},
        "scopeLogs": [{"logRecords": [{
            "timeUnixNano": str(time_ns()),
            "severityText": "INFO",
            "attributes": [
                {"key": "event.name", "value": {"stringValue": "codex.tool_result"}},
                {"key": "tool_name", "value": {"stringValue": tool}},
                {"key": "call_id", "value": {"stringValue": uuid4().hex}},
                {"key": "success", "value": {"stringValue": "true"}},
                {"key": "enduser.id", "value": {"stringValue": "claimed-owner"}},
            ],
        }]}],
    }]}
