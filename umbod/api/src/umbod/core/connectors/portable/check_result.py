from collections.abc import Collection, Mapping
from json import dumps
from urllib.parse import unquote_plus

from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from .ports import PortableExecutionError


def checked_configuration_result(
    value: object, fields: Collection[str], configuration: Mapping[str, object],
) -> ConnectorConfigurationCheckResult:
    if not isinstance(value, dict) or set(value) != {"valid", "message", "field_messages"}:
        raise PortableExecutionError("Invalid portable configuration check result")
    valid, message, field_messages = value["valid"], value["message"], value["field_messages"]
    if not isinstance(valid, bool) or (message is not None and not isinstance(message, str)):
        raise PortableExecutionError("Invalid portable configuration check result")
    if not isinstance(field_messages, dict) or not all(
        isinstance(field, str) and isinstance(text, str) for field, text in field_messages.items()
    ):
        raise PortableExecutionError("Invalid portable configuration check result")
    if valid:
        return ConnectorConfigurationCheckResult(valid=True)
    submitted = {text for text in configuration.values() if isinstance(text, str) and text}
    reflected = submitted | {
        dumps(text, ensure_ascii=escape_unicode)[1:-1]
        for text in submitted
        for escape_unicode in (True, False)
    }
    safe_fields = {
        field: _safe_message(text, reflected)
        for field, text in field_messages.items()
        if field in fields
    }
    safe_message = _safe_message(message, reflected) if isinstance(message, str) else ""
    return ConnectorConfigurationCheckResult(
        valid=False, message=safe_message or None,
        field_messages={field: text for field, text in safe_fields.items() if text},
    )


def _safe_message(text: str, reflected: Collection[str]) -> str:
    if not text or len(text) > 512 or not text.isprintable():
        return ""
    decoded = unquote_plus(text)
    if any(value in text or value in decoded for value in reflected):
        return ""
    return text.strip()
