from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from collections.abc import Awaitable


class HttpContext:
    def __init__(self, *, dispatch: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]) -> None:
        self._dispatch = dispatch

    async def call(
        self,
        operation: str,
        *,
        path: dict[str, str],
        query: dict[str, str | list[str]],
        **options: object,
    ) -> dict[str, Any]:
        bodies = set(options) - {"headers"}
        if type(operation) is not str or len(bodies) > 1 or bodies - {"json_body", "form_body", "binary_body", "multipart_body"}:
            return {"error": "invalid_request"}
        if "binary_body" in options and type(options["binary_body"]) is not str:
            return {"error": "invalid_request"}
        if "multipart_body" in options and not _valid_multipart(options["multipart_body"]):
            return {"error": "invalid_request"}
        if "form_body" in options and not _valid_form(options["form_body"]):
            return {"error": "invalid_request"}
        if "headers" in options and not _valid_parameters(options["headers"], repeated=False):
            return {"error": "invalid_request"}
        if not _valid_parameters(path, repeated=False) or not _valid_parameters(query, repeated=True):
            return {"error": "invalid_request"}
        request: dict[str, Any] = {"operation": operation, "path": path, "query": query}
        request.update(options)
        return await self._dispatch_json(request)

    async def request(
        self,
        target: str,
        *,
        path: list[str],
        query: list[list[str]],
        response_schema: dict[str, Any],
    ) -> dict[str, Any]:
        request = _relative_request("GET", target, path, query)
        request["response_mode"] = "json"
        request["response_schema"] = response_schema
        return await self._dispatch(request)

    async def request_status(
        self,
        target: str,
        *,
        path: list[str],
        query: list[list[str]],
    ) -> dict[str, Any]:
        request = _relative_request("GET", target, path, query)
        request["response_mode"] = "status"
        return await self._dispatch(request)

    async def post(
        self,
        target: str,
        *,
        path: list[str],
        query: list[list[str]],
        json_body: object,
        request_schema: dict[str, Any],
        response_schema: dict[str, Any],
    ) -> dict[str, Any]:
        request = _relative_post(target, path, query, json_body, request_schema)
        request["response_mode"] = "json"
        request["response_schema"] = response_schema
        return await self._dispatch_json(request)

    async def post_status(
        self,
        target: str,
        *,
        path: list[str],
        query: list[list[str]],
        json_body: object,
        request_schema: dict[str, Any],
    ) -> dict[str, Any]:
        request = _relative_post(target, path, query, json_body, request_schema)
        request["response_mode"] = "status"
        return await self._dispatch_json(request)

    async def _dispatch_json(self, request: dict[str, Any]) -> dict[str, Any]:
        if not _is_json(request):
            return {"error": "invalid_request"}
        return await self._dispatch(request)


def _valid_multipart(body: object) -> bool:
    if type(body) is not dict or set(body) != {"fields", "files"} or not _valid_form(body["fields"]):
        return False
    files = body["files"]
    if type(files) is not dict or not 1 <= len(files) <= 16:
        return False
    for name, file in files.items():
        if type(name) is not str or name in body["fields"] or type(file) is not dict:
            return False
        if set(file) != {"filename", "base64"} or type(file["filename"]) is not str or type(file["base64"]) is not str:
            return False
    return True


def _valid_form(body: object) -> bool:
    if type(body) is not dict or not _valid_parameters(body, repeated=True):
        return False
    return all(key and value != [] for key, value in body.items())


def _valid_parameters(parameters: object, *, repeated: bool) -> bool:
    if type(parameters) is not dict:
        return False
    for key, value in parameters.items():
        if type(key) is not str:
            return False
        if type(value) is str:
            continue
        if not repeated or type(value) is not list or not all(type(item) is str for item in value):
            return False
    return True


def _relative_request(method: str, target: str, path: list[str], query: list[list[str]]) -> dict[str, Any]:
    return {"target": target, "method": method, "path": path, "query": query}


def _relative_post(
    target: str, path: list[str], query: list[list[str]], json_body: object, request_schema: dict[str, Any]
) -> dict[str, Any]:
    request = _relative_request("POST", target, path, query)
    request["json_body"] = json_body
    request["request_schema"] = request_schema
    return request


def _is_json(value: Any) -> bool:
    try:
        return _is_json_value(value)
    except RecursionError:
        return False


def _is_json_value(value: Any) -> bool:
    kind = type(value)
    if value is None or kind is bool or kind is int or kind is str:
        return True
    if kind is float:
        return -float("inf") < value < float("inf")
    if kind is list:
        for item in value:
            if not _is_json_value(item):
                return False
        return True
    if kind is dict:
        for key, item in value.items():
            if type(key) is not str or not _is_json_value(item):
                return False
        return True
    return False
