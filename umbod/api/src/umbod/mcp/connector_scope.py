from contextvars import ContextVar, Token


CONNECTOR_SCOPED_HTTP_REQUEST = "umbod.connector_scoped_http_request"
_REQUEST_CONNECTOR_SCOPE: ContextVar[str] = ContextVar(
    "mcp_connector_scope", default=""
)


def current_request_connector_scope() -> str:
    return _REQUEST_CONNECTOR_SCOPE.get()


def set_request_connector_scope(connector_id: str) -> Token[str]:
    return _REQUEST_CONNECTOR_SCOPE.set(connector_id)


def reset_request_connector_scope(token: Token[str]) -> None:
    _REQUEST_CONNECTOR_SCOPE.reset(token)
