from collections.abc import Callable, Mapping
from dataclasses import replace

from umbod.core.telemetry.normalization.classification import (
    ClassifiedSkill,
    ClassifiedTool,
    classify_declared_activity,
)

from .models import Disposition, Fact, Kind, Outcome, Span
from .usage import standard_usage

_OPERATIONS = {kind.value: kind for kind in Kind if not kind.value.startswith("umbod.")}
_COMMON = ("conversation.id", "agent.id", "agent.name", "agent.version")
_TOOL = ("tool.name", "tool.type", "tool.call.id", "skill.name", "skill.resource.name")
_MODEL = ("provider.name", "request.model", "response.model", "response.id")
_REFINEMENTS = {
    "load_skill": "load_skill",
    "load_skill_resource": "read_skill_resource",
    "read_skill_resource": "read_skill_resource",
    "command": "command",
}
_STATUS = {"ok": Outcome.SUCCESS, "error": Outcome.ERROR, "unset": Outcome.UNKNOWN}


def _label(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 256
        and value.isprintable()
        and bool(value.strip())
    )


def _dimensions(kind: Kind, attributes: Mapping[str, object]) -> dict[str, str]:
    keys = _COMMON + (_TOOL if kind == Kind.EXECUTE_TOOL else _MODEL)
    result: dict[str, str] = {}
    for suffix in keys:
        key = f"gen_ai.{suffix}"
        value = attributes.get(key)
        if isinstance(value, str) and _label(value):
            result[key] = value
    if "gen_ai.skill.name" in result:
        tool = result.get("gen_ai.tool.name", "")
        if tool in _REFINEMENTS:
            result["umbod.tool.refinement"] = _REFINEMENTS[tool]
    return result


def _span_outcome(span: Span) -> Outcome:
    if _label(span.attributes.get("error.type")):
        return Outcome.UNKNOWN if span.status == "ok" else Outcome.ERROR
    return _STATUS[span.status]


def outcome_conflict(span: Span, fact: Fact) -> bool:
    return (
        fact.outcome is Outcome.UNKNOWN
        and span.status == "ok"
        and _label(span.attributes.get("error.type"))
    )


def declared_span(
    span: Span, interpret: Callable[[Span], Fact | Disposition]
) -> Fact | Disposition:
    kind = span.attributes.get("umbod.activity.kind")
    if not isinstance(kind, str):
        return Disposition.UNMAPPED
    classification = classify_declared_activity(kind, "unknown")
    if isinstance(classification, ClassifiedSkill):
        return Fact(
            Kind.SKILL_ACTIVATION,
            Outcome.UNKNOWN,
            tuple(_dimensions(Kind.SKILL_ACTIVATION, span.attributes).items()),
            standard_usage({}),
        )
    if not isinstance(classification, ClassifiedTool):
        return Disposition.UNMAPPED
    tool_span = replace(
        span,
        attributes={
            **span.attributes,
            "gen_ai.operation.name": Kind.EXECUTE_TOOL.value,
        },
    )
    producer = interpret(tool_span)
    dimensions = _dimensions(Kind.EXECUTE_TOOL, span.attributes)
    outcome = _span_outcome(span)
    if isinstance(producer, Fact) and producer.kind is Kind.EXECUTE_TOOL:
        dimensions.update(producer.dimensions)
        outcome = producer.outcome
    if classification.activity_kind != "tool_call":
        dimensions["umbod.tool.refinement"] = classification.activity_kind
    reported = span.attributes.get("umbod.activity.outcome")
    if isinstance(reported, str) and (reported == "failure" or reported in Outcome):
        outcome = Outcome.ERROR if reported == "failure" else Outcome(reported)
        dimensions["umbod.outcome.authority"] = "explicit"
    return Fact(
        Kind.EXECUTE_TOOL,
        outcome,
        tuple(dimensions.items()),
        standard_usage(span.attributes),
    )


def standard_span(span: Span) -> Fact | Disposition:
    operation = span.attributes.get("gen_ai.operation.name")
    if not isinstance(operation, str) or operation not in _OPERATIONS:
        return Disposition.UNMAPPED
    kind = _OPERATIONS[operation]
    dimensions = _dimensions(kind, span.attributes)
    return Fact(
        kind,
        _span_outcome(span),
        tuple(dimensions.items()),
        standard_usage(span.attributes),
    )


def hermes_span(span: Span) -> Fact | Disposition:
    if span.attributes.get("gen_ai.operation.name") != Kind.EXECUTE_TOOL:
        return Disposition.UNMAPPED
    attributes = dict(span.attributes)
    for target, alias in (
        ("gen_ai.tool.name", "tool.name"),
        ("gen_ai.conversation.id", "hermes.session_id"),
        ("gen_ai.conversation.id", "session.id"),
    ):
        if alias in attributes:
            attributes.setdefault(target, attributes[alias])
    outcome = _span_outcome(span)
    if "hermes.tool.outcome" in attributes:
        reported = attributes["hermes.tool.outcome"]
        outcome = (
            Outcome(reported)
            if isinstance(reported, str) and reported in Outcome
            else Outcome.UNKNOWN
        )
    dimensions = _dimensions(Kind.EXECUTE_TOOL, attributes)
    if "hermes.tool.outcome" in attributes and outcome != Outcome.UNKNOWN:
        dimensions["umbod.outcome.authority"] = "explicit"
    return Fact(
        Kind.EXECUTE_TOOL,
        outcome,
        tuple(dimensions.items()),
        standard_usage(attributes),
    )
