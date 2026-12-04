from collections.abc import Sequence
from enum import StrEnum

from fastapi.routing import APIRoute, iter_route_contexts
from starlette.routing import BaseRoute, Mount, Route
from starlette.types import Scope

_ACCESS_ROUTE_KEY = "umbod.access.route"


class DispatchRoute(StrEnum):
    UNMATCHED = "unmatched"
    FRONTEND = "/{frontend_path:path}"
    MCP = "/mcp"
    MCP_PROXY = "/mcp/proxies/{proxy}"


class AccessRouteSelection:
    def __init__(self) -> None:
        self.route = DispatchRoute.UNMATCHED


def select_access_route(scope: Scope, route: DispatchRoute) -> None:
    selection = scope.get(_ACCESS_ROUTE_KEY)
    if isinstance(selection, AccessRouteSelection):
        selection.route = route


def _register_template(templates: dict[int, str], identity: object, template: str) -> None:
    key = id(identity)
    if templates.setdefault(key, template) != template:
        templates[key] = DispatchRoute.UNMATCHED.value


class RegisteredRouteTemplates:
    def __init__(self, routes: Sequence[BaseRoute]) -> None:
        self._templates: dict[int, str] = {}
        self._plain_route_endpoints: dict[int, str] = {}
        self._register(routes, "")

    def start_request(self, scope: Scope) -> AccessRouteSelection:
        selection = AccessRouteSelection()
        scope[_ACCESS_ROUTE_KEY] = selection
        return selection

    def selected_template(self, scope: Scope, selection: AccessRouteSelection) -> str:
        if selection.route is not DispatchRoute.UNMATCHED:
            return selection.route.value
        route_identity = id(scope.get("route"))
        if route_identity in self._templates:
            return self._templates[route_identity]
        return self._plain_route_endpoints.get(id(scope.get("endpoint")), DispatchRoute.UNMATCHED.value)

    def _register(self, routes: Sequence[BaseRoute], prefix: str) -> None:
        for context in iter_route_contexts(routes):
            route = context.original_route
            path = context.path
            if type(path) is not str:
                continue
            if isinstance(route, Mount):
                self._register(route.routes, prefix + path)
            elif isinstance(route, (APIRoute, Route)):
                template = prefix + path
                _register_template(self._templates, route, template)
                if not isinstance(route, APIRoute):
                    _register_template(self._plain_route_endpoints, route.endpoint, template)
