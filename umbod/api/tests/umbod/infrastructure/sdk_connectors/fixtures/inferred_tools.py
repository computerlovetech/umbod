from typing import Annotated, Literal, Optional

from umbod_sdk.connectors import Connector


connector = Connector(
    id="filters",
    name="Filters",
    description="Inspect submitted filters.",
    capability_description="Read filters.",
    configuration={"type": "object", "properties": {}, "additionalProperties": False},
)


@connector.configuration_check
def check() -> bool:
    return True


@connector.tool(description="Inspect filters.", parameters={"query": "Search text.", "limit": "Maximum count."})
def inspect_filters(
    query: Annotated[str | None, "Search."],
    rows: Annotated[list[Literal["first", "last"]], "Rows."],
    *,
    limit: int = 0,
    enabled: Annotated[bool, "Enabled."] = False,
    score: Annotated[Optional[float], "Score."] = None,
    label: Annotated[str, "Label."] = "",
) -> list[object]:
    return [query, rows, limit, enabled, score, label]
