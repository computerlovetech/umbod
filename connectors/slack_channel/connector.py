from typing import Any

from umbod_sdk.connectors import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.http import HttpContext


_PAGE_LIMIT = 200
_TEXT_LIMIT = 4000
_CHANNEL = {"type": "string", "minLength": 2, "maxLength": 64}
_CURSOR = {"type": "string", "maxLength": 320}
_MEMBER_IDS = {
    "type": "array",
    "items": {"type": "string", "minLength": 1},
    "maxItems": _PAGE_LIMIT,
}
_TIMESTAMP = {"type": "string", "minLength": 3, "maxLength": 64}
_REPORTABLE_SLACK_ERRORS = (
    "channel_not_found", "invalid_auth", "invalid_cursor", "is_archived", "missing_scope",
    "not_in_channel", "ratelimited", "restricted_action", "token_revoked",
)
_ERROR_PROPERTIES = {
    "error": {"type": "string"},
    "slack_error": {"type": "string"},
    "status": {"type": "integer"},
}


def _closed_object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def _slack_envelope(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "if": {"properties": {"ok": {"const": True}}},
        "then": {"properties": properties, "required": required},
        "else": {"properties": {"error": {"type": "string", "minLength": 1}}, "required": ["error"]},
    }


_MEMBERS_RESPONSE = _slack_envelope(
    {"members": _MEMBER_IDS, "response_metadata": {"type": "object", "properties": {"next_cursor": _CURSOR}}},
    ["members"],
)
_MESSAGE_RESPONSE = _slack_envelope({"channel": _CHANNEL, "ts": _TIMESTAMP}, ["channel", "ts"])
_MESSAGE_REQUEST = _closed_object(
    {
        "channel": _CHANNEL,
        "text": {"type": "string", "minLength": 1, "maxLength": _TEXT_LIMIT * 5},
        "mrkdwn": {"const": False},
        "parse": {"const": "none"},
        "unfurl_links": {"const": False},
        "unfurl_media": {"const": False},
    },
    ["channel", "text", "mrkdwn", "parse", "unfurl_links", "unfurl_media"],
)

connector = Connector(
    id="slack_channel",
    name="Slack channel",
    description="List member IDs and send plain-text messages in the configured Slack channel.",
    capability_description="Reads Slack channel membership and writes messages to the configured channel. "
    "The channel setting selects a destination; it does not restrict the Slack app's permissions.",
    configuration=_closed_object({"channel": {**_CHANNEL, "title": "Slack channel ID"}}, ["channel"]),
    http_targets={"slack": "Read channel membership and post messages through the Slack Web API."},
)


def _is_channel_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and 2 <= len(value) <= 64
        and value[0] in "CG"
        and all(character in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" for character in value[1:])
    )


def _is_timestamp(value: str) -> bool:
    parts = value.split(".")
    return len(parts) == 2 and all(part and all(digit in "0123456789" for digit in part) for part in parts)


def _configured_channel(configuration: dict[str, Any]) -> str:
    channel = configuration.get("channel")
    if len(configuration) != 1 or not _is_channel_id(channel):
        return ""
    return channel


@connector.configuration_check
async def check_configuration(*, configuration: dict[str, Any], context: HttpContext) -> ConfigurationCheckResult:
    if _configured_channel(configuration):
        return ConfigurationCheckResult.valid()
    return ConfigurationCheckResult.invalid(field_messages={
        "channel": "Enter a Slack channel ID starting with C or G, followed by capital letters or digits.",
    })


def _slack_result(response: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    if "error" in response:
        return False, {"error": response["error"]}
    status = response["status"]
    if not 200 <= status < 300:
        return False, {"error": "slack_http_error", "status": status}
    body = response["body"]
    if body["kind"] != "json":
        return False, {"error": "invalid_response"}
    envelope = body["value"]
    if envelope["ok"]:
        return True, envelope
    code = envelope["error"]
    if code in _REPORTABLE_SLACK_ERRORS:
        return False, {"error": "slack_rejected", "slack_error": code}
    return False, {"error": "slack_error"}


@connector.tool(
    name="list_users",
    description="List one page of up to 200 member IDs in the configured channel. "
    "Pass next_cursor as cursor for the next page; an empty next_cursor means there are no more pages.",
    input_schema=_closed_object(
        {"cursor": {**_CURSOR, "minLength": 1, "description": "Cursor from the previous page."}}, [],
    ),
    output_schema=_closed_object({"members": _MEMBER_IDS, "next_cursor": _CURSOR, **_ERROR_PROPERTIES}, []),
)
async def list_users(
    *, configuration: dict[str, Any], context: HttpContext, cursor: str = "",
) -> dict[str, Any]:
    channel = _configured_channel(configuration)
    if not channel:
        return {"error": "invalid_configuration"}
    query = [["channel", channel], ["limit", str(_PAGE_LIMIT)]]
    if cursor:
        query.append(["cursor", cursor])
    success, result = _slack_result(await context.request(
        "slack", path=["api", "conversations.members"], query=query, response_schema=_MEMBERS_RESPONSE,
    ))
    if not success:
        return result
    return {"members": result["members"], "next_cursor": result.get("response_metadata", {}).get("next_cursor", "")}


@connector.tool(
    name="send_message",
    description="Post a plain-text message in the configured channel without link or media previews. "
    "Returns the Slack channel and message timestamp. Does not retry. After an error, verify in Slack before resending.",
    input_schema=_closed_object(
        {"text": {"type": "string", "minLength": 1, "maxLength": _TEXT_LIMIT, "description": "Plain message text."}},
        ["text"],
    ),
    output_schema=_closed_object({"channel": _CHANNEL, "ts": _TIMESTAMP, **_ERROR_PROPERTIES}, []),
)
async def send_message(
    *, configuration: dict[str, Any], context: HttpContext, text: str,
) -> dict[str, Any]:
    channel = _configured_channel(configuration)
    if not channel:
        return {"error": "invalid_configuration"}
    if not text.strip() or len(text) > _TEXT_LIMIT:
        return {"error": "invalid_text"}
    success, result = _slack_result(await context.post(
        "slack",
        path=["api", "chat.postMessage"],
        query=[],
        json_body={
            "channel": channel,
            "text": text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"),
            "mrkdwn": False,
            "parse": "none",
            "unfurl_links": False,
            "unfurl_media": False,
        },
        request_schema=_MESSAGE_REQUEST,
        response_schema=_MESSAGE_RESPONSE,
    ))
    if not success:
        return result
    if not _is_channel_id(result["channel"]) or not _is_timestamp(result["ts"]):
        return {"error": "response_contract_mismatch"}
    return {"channel": result["channel"], "ts": result["ts"]}
