from re import fullmatch
from typing import Any

from umbod_sdk.connectors.api._closed_schema import validate_parameter_name


def _segments(uri: str, *, template: bool) -> tuple[str, ...]:
    if not isinstance(uri, str):
        raise ValueError("Expected a resource URI")
    scheme, separator, path = uri.partition("://")
    authority, *segments = path.split("/")
    if (
        not separator or not fullmatch(r"[a-z][a-z0-9+.\-]*", scheme)
        or authority in (".", "..") or not fullmatch(r"[a-zA-Z0-9.\-]+", authority)
    ):
        raise ValueError("Invalid resource URI prefix")
    names: set[str] = set()
    for part in segments:
        if template and part.startswith("{") and part.endswith("}"):
            name = part[1:-1]
            validate_parameter_name(name)
            if name in names:
                raise ValueError("Duplicate resource URI placeholder")
            names.add(name)
        elif part in (".", "..") or not fullmatch(r"[a-zA-Z0-9._~\-]+", part):
            raise ValueError("Invalid resource URI segment")
    return (scheme, authority, *segments)


def _overlap(first: tuple[str, ...], second: tuple[str, ...]) -> bool:
    return len(first) == len(second) and all(
        a == b or a.startswith("{") or b.startswith("{") for a, b in zip(first, second, strict=True)
    )


def validate_resource_templates(resources: list[dict[str, Any]]) -> None:
    routes: list[tuple[str, ...]] = []
    for resource in resources:
        route = _segments(resource["uri_template"], template=True)
        names = {part[1:-1] for part in route if part.startswith("{")}
        schema = resource["input_schema"]
        if names != schema["properties"].keys() or names != set(schema.get("required", [])):
            raise ValueError("Resource URI placeholders must match all properties and required arguments")
        if any(_overlap(route, previous) for previous in routes):
            raise ValueError("Ambiguous resource URI templates")
        routes.append(route)


def match_resource(uri_template: str, uri: str) -> dict[str, str] | None:
    route = _segments(uri_template, template=True)
    try:
        parts = _segments(uri, template=False)
    except ValueError:
        return None
    if not _overlap(route, parts):
        return None
    return {
        part[1:-1]: value
        for part, value in zip(route, parts, strict=True)
        if part.startswith("{")
    }
