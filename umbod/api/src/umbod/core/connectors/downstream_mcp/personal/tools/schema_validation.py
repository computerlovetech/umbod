import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import Enum, StrEnum, auto
from functools import partial

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic.types import JsonValue
from referencing import Registry, Resource
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012

from ...models import ValidatedJsonObject


class PersonalToolPolicyInvalid(ValueError):
    pass


class _SchemaAccepted(Enum):
    VALID = auto()


class _SchemaRejected(StrEnum):
    SIZE = "Schema exceeds size limit"
    COMPLEXITY = "Schema exceeds complexity limit"
    INVALID_SUBSCHEMA = "Invalid subschema"
    DIALECT = "Unsupported schema dialect"
    IDENTIFIER = "Unsupported schema identifier or reference"
    AMBIGUOUS_ANCHOR = "Ambiguous local anchor"
    NONLOCAL_REFERENCE = "Only local schema references are supported"
    NONSCHEMA_TARGET = "Reference does not target a subschema"
    NON_DESCENDING_RECURSION = "Schema recurses without descending into data"
    INVALID_SCHEMA = "Invalid or unresolved contract schema"


type _SchemaCheck = _SchemaAccepted | _SchemaRejected


@dataclass(frozen=True, slots=True)
class _SchemaGraph:
    nodes: dict[int, dict[str, JsonValue]]
    edges: dict[int, set[int]]


def _children(schema: dict[str, JsonValue]) -> Iterator[tuple[JsonValue, bool]]:
    for keyword in ("not", "if", "then", "else"):
        if keyword in schema:
            yield schema[keyword], True
    for keyword in ("additionalProperties", "unevaluatedProperties", "propertyNames", "items", "additionalItems", "contains", "unevaluatedItems", "contentSchema"):
        if keyword in schema:
            yield schema[keyword], False
    for keyword in ("allOf", "anyOf", "oneOf", "prefixItems"):
        value = schema.get(keyword)
        if isinstance(value, list):
            for child in value:
                yield child, keyword != "prefixItems"
    for keyword in ("properties", "patternProperties", "dependentSchemas", "$defs", "definitions"):
        value = schema.get(keyword)
        if isinstance(value, dict):
            for child in value.values():
                yield child, keyword == "dependentSchemas"


def _locations(schema: ValidatedJsonObject) -> _SchemaGraph | _SchemaRejected:
    pending: list[tuple[JsonValue, int]] = [(schema, 0)]
    nodes: dict[int, dict[str, JsonValue]] = {}
    edges: dict[int, set[int]] = {}
    count = 0
    while pending:
        current, depth = pending.pop()
        count += 1
        if depth > 48 or count > 2048:
            return _SchemaRejected.COMPLEXITY
        if isinstance(current, bool):
            continue
        if not isinstance(current, dict):
            return _SchemaRejected.INVALID_SUBSCHEMA
        nodes[id(current)] = current
        edges[id(current)] = set()
        for child, same_instance in _children(current):
            pending.append((child, depth + 1))
            if same_instance:
                edges[id(current)].add(id(child))
    return _SchemaGraph(nodes, edges)


def _keywords(nodes: dict[int, dict[str, JsonValue]]) -> _SchemaCheck:
    anchors: dict[str, int] = {}
    for identity, schema in nodes.items():
        if "$schema" in schema and schema["$schema"] != "https://json-schema.org/draft/2020-12/schema":
            return _SchemaRejected.DIALECT
        if "$id" in schema or "$recursiveRef" in schema:
            return _SchemaRejected.IDENTIFIER
        for keyword in ("$anchor", "$dynamicAnchor"):
            anchor = schema.get(keyword)
            if isinstance(anchor, str):
                if anchor in anchors and anchors[anchor] != identity:
                    return _SchemaRejected.AMBIGUOUS_ANCHOR
                anchors[anchor] = identity
        for keyword in ("$ref", "$dynamicRef"):
            if keyword in schema and (not isinstance(schema[keyword], str) or not schema[keyword].startswith("#")):
                return _SchemaRejected.NONLOCAL_REFERENCE
    return _SchemaAccepted.VALID


def _references(schema: ValidatedJsonObject, graph: _SchemaGraph) -> _SchemaCheck:
    resource = Resource.from_contents(schema, default_specification=DRAFT202012)
    resolver = Registry().with_resource("urn:umbod:personal-tool", resource).resolver("urn:umbod:personal-tool")
    for identity, current in graph.nodes.items():
        for keyword in ("$ref", "$dynamicRef"):
            reference = current.get(keyword)
            if not isinstance(reference, str):
                continue
            try:
                target = resolver.lookup(reference).contents
            except (Unresolvable, TypeError, ValueError):
                return _SchemaRejected.INVALID_SCHEMA
            if not isinstance(target, bool) and id(target) not in graph.nodes:
                return _SchemaRejected.NONSCHEMA_TARGET
            graph.edges[identity].add(id(target))
    return _SchemaAccepted.VALID


def _bounded_recursion(edges: dict[int, set[int]]) -> _SchemaCheck:
    completed: set[int] = set()
    active: set[int] = set()
    for start in edges:
        pending = [(start, False)]
        while pending:
            current, exiting = pending.pop()
            if exiting:
                active.remove(current)
                completed.add(current)
                continue
            if current in active:
                return _SchemaRejected.NON_DESCENDING_RECURSION
            if current in completed:
                continue
            active.add(current)
            pending.append((current, True))
            pending.extend((child, False) for child in edges.get(current, ()))
    return _SchemaAccepted.VALID


def _check_size(schema: ValidatedJsonObject) -> _SchemaCheck:
    try:
        size = len(json.dumps(schema, allow_nan=False).encode())
    except (TypeError, ValueError, RecursionError):
        return _SchemaRejected.INVALID_SCHEMA
    return _SchemaRejected.SIZE if size > 65536 else _SchemaAccepted.VALID


def _check_draft_schema(schema: ValidatedJsonObject) -> _SchemaCheck:
    try:
        Draft202012Validator.check_schema(schema)
    except (SchemaError, OverflowError, RecursionError):
        return _SchemaRejected.INVALID_SCHEMA
    return _SchemaAccepted.VALID


def _check_contract_schema(schema: ValidatedJsonObject) -> _SchemaCheck:
    size_check = _check_size(schema)
    if isinstance(size_check, _SchemaRejected):
        return size_check
    graph = _locations(schema)
    if isinstance(graph, _SchemaRejected):
        return graph
    checks: tuple[Callable[[], _SchemaCheck], ...] = (
        partial(_keywords, graph.nodes),
        partial(_check_draft_schema, schema),
        partial(_references, schema, graph),
        partial(_bounded_recursion, graph.edges),
    )
    for check in checks:
        outcome = check()
        if isinstance(outcome, _SchemaRejected):
            return outcome
    return _SchemaAccepted.VALID


def validate_contract_schema(schema: ValidatedJsonObject) -> None:
    outcome = _check_contract_schema(schema)
    if isinstance(outcome, _SchemaRejected):
        raise PersonalToolPolicyInvalid(outcome.value)
