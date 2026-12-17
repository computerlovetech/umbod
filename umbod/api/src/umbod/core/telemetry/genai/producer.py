from re import fullmatch

from ..normalization.models import (
    ModelRequest,
    NormalizedLogRecord,
    PermissionDecision,
    ProducerCost,
    ReportedDecimal,
    ResponseUsage,
    SkillActivation,
    StreamDiagnostic,
    TextEvidence,
    TextValue,
    ToolActivity,
    TurnCost,
)
from .models import Disposition, Fact, Kind, Outcome
from .usage import producer_usage, standard_usage


_CALL_KEYS = ("tool_call.id", "tool_call_id", "call_id", "tool_use_id")
_NO_USAGE = standard_usage({})
_Dimensions = tuple[tuple[str, str], ...]
_OUTCOMES = {
    "success": Outcome.SUCCESS,
    "failure": Outcome.ERROR,
    "unknown": Outcome.UNKNOWN,
}


def _identifier(key: str, value: TextEvidence) -> _Dimensions:
    if isinstance(value, TextValue) and fullmatch(
        r"[A-Za-z0-9_][A-Za-z0-9._-]{0,255}", value.value
    ):
        return ((key, value.value),)
    return ()


def _correlation(
    record: NormalizedLogRecord, dimension: str, aliases: tuple[str, ...]
) -> _Dimensions:
    values = {
        item.value for item in record.evidence.correlations if item.key in aliases
    }
    return _identifier(dimension, values.pop()) if len(values) == 1 else ()


def _cost(cost: ProducerCost) -> _Dimensions:
    if not isinstance(cost.selected_usd, ReportedDecimal):
        return ()
    return (
        ("umbod.cost.amount", cost.selected_usd.value),
        ("umbod.cost.currency", cost.currency),
        ("umbod.cost.origin", cost.authority),
        ("umbod.cost.scope", cost.scope),
    )


def _tool(
    record: NormalizedLogRecord, activity: ToolActivity, dimensions: _Dimensions
) -> Fact:
    dimensions += _identifier("gen_ai.tool.name", activity.tool_name)
    dimensions += _correlation(record, "gen_ai.tool.call.id", _CALL_KEYS)
    if activity.activity_kind != "tool_call":
        dimensions += (("umbod.tool.refinement", activity.activity_kind),)
    return Fact(Kind.EXECUTE_TOOL, _OUTCOMES[activity.outcome], dimensions, _NO_USAGE)


def _permission(
    record: NormalizedLogRecord, activity: PermissionDecision, dimensions: _Dimensions
) -> Fact:
    dimensions += _correlation(record, "gen_ai.tool.call.id", _CALL_KEYS)
    decision: str = activity.decision
    if record.mapping.producer == "codex" and record.evidence.decision in (
        "abort",
        "timed_out",
    ):
        decision = record.evidence.decision
    dimensions += (("umbod.permission.decision", decision),)
    return Fact(Kind.PERMISSION, Outcome.UNKNOWN, dimensions, _NO_USAGE)


def producer_fact(record: NormalizedLogRecord) -> Fact | Disposition:
    activity = record.activity
    dimensions = _correlation(
        record, "gen_ai.conversation.id", ("conversation.id", "conversation_id")
    )
    match activity:
        case ToolActivity():
            return _tool(record, activity, dimensions)
        case PermissionDecision():
            return _permission(record, activity, dimensions)
        case SkillActivation():
            dimensions += (("umbod.skill_activation.trigger", activity.trigger),)
            return Fact(Kind.SKILL_ACTIVATION, Outcome.UNKNOWN, dimensions, _NO_USAGE)
        case ModelRequest():
            dimensions += _identifier("gen_ai.request.model", activity.model)
            dimensions += (("umbod.model_request.scope", activity.scope),) + _cost(
                activity.cost
            )
            return Fact(
                Kind.MODEL_REQUEST,
                _OUTCOMES[activity.transport_outcome],
                dimensions,
                producer_usage(activity.usage),
            )
        case ResponseUsage():
            dimensions += _identifier("gen_ai.request.model", activity.model)
            usage = producer_usage(activity.usage)
            if usage == _NO_USAGE:
                return Disposition.FAILED
            return Fact(Kind.USAGE, Outcome.UNKNOWN, dimensions, usage)
        case TurnCost():
            cost = _cost(activity.cost)
            if not cost:
                return Disposition.FAILED
            return Fact(Kind.COST, Outcome.UNKNOWN, dimensions + cost, _NO_USAGE)
        case StreamDiagnostic():
            return Disposition.NON_ACTIVITY
        case _:
            return Disposition.UNMAPPED
