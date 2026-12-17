from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum, auto
from re import fullmatch

from .models import Activity, Kind
from .producer import _CALL_KEYS


@dataclass(frozen=True, slots=True)
class OperationIdentity:
    operation_id: str
    aliases: tuple[str, ...]
    ambiguous: bool


class _Conflict(Enum):
    INVALID = auto()


_REQUESTS = {
    Kind.MODEL_REQUEST,
    Kind.CHAT,
    Kind.GENERATE_CONTENT,
    Kind.TEXT_COMPLETION,
    Kind.EMBEDDINGS,
    Kind.REALTIME_INFERENCE,
}


def _identifier(
    activity: Activity, attributes: Mapping[str, object], *keys: str
) -> str | _Conflict:
    selected = ""
    for key, value in (*activity.fact.dimensions, *attributes.items()):
        if key not in keys or (key in {"trace_id", "span_id"} and value == ""):
            continue
        if not (
            isinstance(value, str)
            and 0 < len(value) <= 256
            and value.isprintable()
            and value.strip()
        ):
            return _Conflict.INVALID
        if selected and selected != value:
            return _Conflict.INVALID
        selected = value
    return selected


def _conversation(
    activity: Activity, attributes: Mapping[str, object]
) -> str | _Conflict:
    family = activity.evidence.harness.family
    aliases: tuple[str, ...] = ()
    if family == "hermes":
        aliases = ("hermes.session_id", "session.id")
    elif family in {"claude", "codex"}:
        aliases = ("conversation_id", "conversation.id")
    return _identifier(activity, attributes, "gen_ai.conversation.id", *aliases)


def _execution(activity: Activity, attributes: Mapping[str, object]) -> str | _Conflict:
    producer = activity.evidence.harness.family in {"claude", "codex"}
    if activity.fact.kind == Kind.EXECUTE_TOOL:
        aliases = _CALL_KEYS if producer else ()
        return _identifier(activity, attributes, "gen_ai.tool.call.id", *aliases)
    if producer and activity.fact.kind in _REQUESTS:
        return _identifier(activity, attributes, "request_id", "request.id")
    return ""


def _attempt(attributes: Mapping[str, object]) -> str | _Conflict:
    if "attempt" not in attributes:
        return ""
    value = attributes["attempt"]
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**63:
        return str(value)
    if isinstance(value, str) and fullmatch(r"[0-9]{1,19}", value):
        return str(int(value))
    return _Conflict.INVALID


def _span_identity(
    activity: Activity, attributes: Mapping[str, object], attempt: str
) -> str | _Conflict:
    trace = _identifier(activity, attributes, "trace_id")
    span = _identifier(activity, attributes, "span_id")
    if not isinstance(trace, str) or not isinstance(span, str):
        return _Conflict.INVALID
    if not (
        fullmatch("[0-9a-f]{32}", trace)
        and fullmatch("[0-9a-f]{16}", span)
        and int(trace, 16)
        and int(span, 16)
    ):
        return ""
    return activity.evidence.scoped_id(
        "operation.span", activity.fact.kind, trace, span, attempt
    )


def _isolated(activity: Activity) -> OperationIdentity:
    evidence = activity.evidence
    key = evidence.scoped_id(
        "operation.evidence",
        activity.fact.kind,
        evidence.receipt_id,
        str(evidence.position),
    )
    return OperationIdentity(key, (), True)


def operation_identity(
    activity: Activity, attributes: Mapping[str, object]
) -> OperationIdentity:
    conversation = _conversation(activity, attributes)
    execution = _execution(activity, attributes)
    attempt = _attempt(attributes)
    if not isinstance(attempt, str):
        return _isolated(activity)
    span = _span_identity(activity, attributes, attempt)
    if not (
        isinstance(conversation, str)
        and isinstance(execution, str)
        and isinstance(span, str)
    ):
        return _isolated(activity)
    evidence = activity.evidence
    if evidence.instance.strip() and conversation and execution:
        key = evidence.scoped_id(
            "operation.execution", activity.fact.kind, conversation, execution, attempt
        )
        return OperationIdentity(key, (span,) if span else (), False)
    if span:
        return OperationIdentity(span, (), False)
    return _isolated(activity)
