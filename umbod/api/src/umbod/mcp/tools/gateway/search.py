import re
from collections import Counter
from keyword import iskeyword
from typing import Any, Protocol
from unicodedata import normalize

from pydantic import ConfigDict, Field, model_validator

from umbod.core.capabilities.descriptions import CapabilityDescription
from umbod.core.connectors.sdk.managed.tool_names import SDK_CODE_FUNCTION_PREFIX, SDK_PUBLIC_TOOL_PREFIX
from umbod.proxies import Model


_IDENTIFIER_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NON_ALPHANUMERIC = re.compile(r"[^a-z0-9]+")


class ConnectorToolSearchCandidate(Model):
    model_config = ConfigDict(frozen=True)

    tool_name: str
    description: str
    connector_id: str
    connector_display_name: str = Field(default="", exclude=True)
    connector_capability_description: CapabilityDescription = Field(
        default="Connector capabilities", exclude=True
    )
    operation_name: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] = Field(default_factory=dict, exclude_if=lambda value: not value)
    executors: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)
    code_function_name: str = Field(default="", exclude_if=lambda value: not value)
    search_hints: tuple[str, ...] = Field(default=(), exclude=True)

    @model_validator(mode="before")
    @classmethod
    def default_connector_display_name(cls, data: Any) -> Any:
        if isinstance(data, dict) and not data.get("connector_display_name"):
            return {**data, "connector_display_name": data.get("connector_id", "")}
        return data


def _python_name(name: str) -> str:
    identifier = re.sub(r"\W", "_", normalize("NFKC", name))
    return f"_{identifier}" if identifier[:1].isdigit() else identifier


def eligible_code_names(
    candidates: list[ConnectorToolSearchCandidate], configured: set[str],
) -> dict[str, str]:
    aliases = {
        candidate.tool_name: candidate.code_function_name or _python_name(candidate.tool_name)
        for candidate in candidates
    }
    claims = Counter(aliases.values())
    claims.update(_python_name(name) for name in configured.difference(aliases))
    reserved = {"print", "_codemode_print", "_codemode_print_empty"}
    return {
        name: alias for name, alias in aliases.items()
        if claims[alias] == 1 and alias.isidentifier() and not iskeyword(alias)
        and alias not in reserved
        and alias.startswith(SDK_CODE_FUNCTION_PREFIX) == name.startswith(SDK_PUBLIC_TOOL_PREFIX)
    }


class ConnectorToolSearchInput(Model):
    model_config = ConfigDict(frozen=True)

    query: str = Field(min_length=1)
    limit: int = Field(default=10, ge=1, le=50)
    connector_ids: tuple[str, ...] = ()
    candidates: list[ConnectorToolSearchCandidate]


class ConnectorToolSearchMatch(ConnectorToolSearchCandidate):
    relevance_score: float


class ConnectorToolSearchOutput(Model):
    matches: list[ConnectorToolSearchMatch]


class ConnectorToolSearch(Protocol):
    def search(self, search_input: ConnectorToolSearchInput) -> ConnectorToolSearchOutput: ...


class InMemoryFuzzyConnectorToolSearch:
    def search(self, search_input: ConnectorToolSearchInput) -> ConnectorToolSearchOutput:
        query = _normalize(search_input.query)
        query_terms = frozenset(query.split())
        matches: list[ConnectorToolSearchMatch] = []
        connector_scope = frozenset(search_input.connector_ids)
        for candidate in search_input.candidates:
            if connector_scope and candidate.connector_id not in connector_scope:
                continue
            score = _candidate_score(candidate, query, query_terms)
            if score == 0:
                continue
            matches.append(_match(candidate, score))
        matches.sort(
            key=lambda match: (
                -match.relevance_score,
                match.tool_name,
                match.connector_id,
                match.operation_name,
            )
        )
        return ConnectorToolSearchOutput(matches=matches[: search_input.limit])


def _candidate_score(
    candidate: ConnectorToolSearchCandidate,
    query: str,
    query_terms: frozenset[str],
) -> float:
    weighted_fields = (
        (candidate.connector_display_name, 12.0),
        (candidate.connector_id, 11.0),
        (candidate.connector_capability_description, 10.5),
        (candidate.operation_name, 10.0),
        (candidate.tool_name, 6.0),
        (*candidate.search_hints, 8.0),
        (candidate.description, 3.0),
        (*_schema_property_names(candidate.input_schema), 0.5),
    )
    return round(
        sum(
            _field_score(value, weight, query, query_terms)
            for *values, weight in weighted_fields
            for value in values
        ),
        6,
    )


def _field_score(value: str, weight: float, query: str, query_terms: frozenset[str]) -> float:
    normalized = _normalize(value)
    if not normalized:
        return 0.0
    field_terms = frozenset(normalized.split())
    matched = len(query_terms & field_terms)
    if matched == 0 and query not in normalized:
        return 0.0
    score = weight * matched / len(query_terms)
    if normalized == query:
        score += weight
    elif query in normalized:
        score += weight * 0.25
    return score


def _normalize(value: str) -> str:
    separated = _IDENTIFIER_BOUNDARY.sub(" ", value)
    return _NON_ALPHANUMERIC.sub(" ", separated.casefold()).strip()


def _schema_property_names(schema: Any) -> tuple[str, ...]:
    names: list[str] = []
    if isinstance(schema, dict):
        properties = schema.get("properties")
        if isinstance(properties, dict):
            names.extend(str(name) for name in properties)
        for value in schema.values():
            names.extend(_schema_property_names(value))
    elif isinstance(schema, list):
        for value in schema:
            names.extend(_schema_property_names(value))
    return tuple(names)


def _match(
    candidate: ConnectorToolSearchCandidate, relevance_score: float
) -> ConnectorToolSearchMatch:
    return ConnectorToolSearchMatch(
        tool_name=candidate.tool_name,
        description=candidate.description,
        connector_id=candidate.connector_id,
        connector_display_name=candidate.connector_display_name,
        connector_capability_description=candidate.connector_capability_description,
        operation_name=candidate.operation_name,
        input_schema=candidate.input_schema,
        output_schema=candidate.output_schema,
        executors=candidate.executors,
        code_function_name=candidate.code_function_name,
        search_hints=candidate.search_hints,
        relevance_score=relevance_score,
    )
