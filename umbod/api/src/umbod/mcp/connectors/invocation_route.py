from contextvars import ContextVar

from umbod.core.tool_exposure import ExposureMode


invocation_route: ContextVar[ExposureMode] = ContextVar("connector_invocation_route", default="direct")
