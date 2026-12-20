import asyncio
from math import isfinite
from time import monotonic
from typing import Iterator
from urllib.parse import SplitResult, urljoin, urlsplit

import httpx2
from mcp.shared.exceptions import MCPError
from mcp.types import Prompt, Resource, ResourceTemplate, Tool
from pydantic import ValidationError

from umbod.core.connectors.downstream_mcp.adapters.fastmcp.oauth import SignInRequired
from umbod.core.connectors.downstream_mcp.adapters.tool_mapping import map_sdk_tool
from umbod.core.connectors.downstream_mcp.connection import DownstreamMcpConnectionConfiguration
from umbod.core.connectors.downstream_mcp.discovery_evidence import (
    DiscoveryDeadlineEvidence,
    DiscoveryEvidenceUnavailable,
    DiscoveryFailureDetail,
    DiscoveryFailureEvidence,
    DiscoveryFailureReason,
    DiscoveryHttpResponseEvidence,
    DiscoveryStage,
    discovery_exception_evidence,
    discovery_failure_evidence,
)
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredPrompt,
    DiscoveredResource,
    DiscoveredResourceTemplate,
    DiscoveredServerIcon,
    PromptArgument,
)
from umbod.core.connectors.downstream_mcp.oauth.provider import OAuthFailure, OAuthTokenResponseFailure
from umbod.core.connectors.downstream_mcp.probe import (
    DiscoveredCapabilities,
    DiscoveredCapabilityTool,
    DownstreamConnectorValidationError,
    ProbeCapabilities,
    ProbeFailed,
    ProbeFailureCode,
    ProbeResult,
)

from .shared_connection import (
    FastMCPConnectionFactory,
    FastMCPConnectionStrategy,
)


class _MissingNegotiatedCapabilities(ValueError):
    pass


class FastMCPDownstreamConnection:
    def __init__(
        self,
        timeout_seconds: float,
        connection_factory: FastMCPConnectionFactory,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("probe timeout must be positive")
        self._timeout_seconds = timeout_seconds
        self.connection_factory = connection_factory

    async def probe(
        self, configuration: DownstreamMcpConnectionConfiguration
    ) -> ProbeResult:
        return await _DownstreamMcpProbeSession(self, monotonic()).run(configuration)

    @classmethod
    def _safe_redirect_url(cls, current_url: str, response: httpx2.Response) -> str | None:
        location = response.headers.get("location")
        if location is None:
            return None
        try:
            target_url = urljoin(current_url, location)
            current = urlsplit(current_url)
            target = urlsplit(target_url)
            _ = current.port, target.port
        except ValueError:
            return None
        if target.username is not None or target.password is not None or target.fragment:
            return None
        if cls._origin(current) == cls._origin(target):
            return target_url
        if not cls._is_proxy_trailing_slash_redirect(current, target):
            return None
        return target._replace(scheme="https").geturl()

    @classmethod
    def _is_proxy_trailing_slash_redirect(cls, current: SplitResult, target: SplitResult) -> bool:
        if current.scheme != "https" or target.scheme != "http":
            return False
        https_target = target._replace(scheme="https")
        if cls._origin(current) != cls._origin(https_target):
            return False
        if current.path.endswith("/") or target.path != f"{current.path}/":
            return False
        return target.query == current.query

    @staticmethod
    def _origin(parsed: SplitResult) -> tuple[str, str, int]:
        hostname = parsed.hostname or ""
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        return parsed.scheme, hostname, port

    @staticmethod
    def _map_tool(tool: Tool) -> DiscoveredCapabilityTool:
        return map_sdk_tool(tool)

    @staticmethod
    def _map_prompt(prompt: Prompt) -> DiscoveredPrompt:
        return DiscoveredPrompt(name=prompt.name, title=prompt.title or prompt.name, description=prompt.description or "", arguments=tuple(PromptArgument(name=item.name, title=item.title or "", description=item.description or "", required=item.required or False) for item in prompt.arguments or ()), icons=tuple(icon.model_dump(by_alias=True, exclude_none=True) for icon in prompt.icons or ()), meta=prompt.meta or {})

    @staticmethod
    def _map_resource(resource: Resource) -> DiscoveredResource:
        return DiscoveredResource(name=resource.name, title=resource.title or resource.name, uri=str(resource.uri), description=resource.description or "", mime_type=resource.mime_type or "", size=resource.size or 0, icons=tuple(icon.model_dump(by_alias=True, exclude_none=True) for icon in resource.icons or ()), annotations=resource.annotations.model_dump(by_alias=True, exclude_none=True) if resource.annotations is not None else {}, meta=resource.meta or {})

    @staticmethod
    def _map_template(template: ResourceTemplate) -> DiscoveredResourceTemplate:
        return DiscoveredResourceTemplate(name=template.name, title=template.title or template.name, uri_template=template.uri_template, description=template.description or "", mime_type=template.mime_type or "", icons=tuple(icon.model_dump(by_alias=True, exclude_none=True) for icon in template.icons or ()), annotations=template.annotations.model_dump(by_alias=True, exclude_none=True) if template.annotations is not None else {}, meta=template.meta or {})

    @staticmethod
    def _exception_chain(error: BaseException) -> Iterator[BaseException]:
        pending = [error]
        visited_exception_ids: set[int] = set()
        while pending:
            current = pending.pop()
            if id(current) in visited_exception_ids:
                continue
            visited_exception_ids.add(id(current))
            yield current
            if isinstance(current, BaseExceptionGroup):
                pending.extend(current.exceptions)
            cause = current.__cause__ or current.__context__
            if cause is not None:
                pending.append(cause)

    @classmethod
    def _response_from_exception(cls, error: BaseException) -> httpx2.Response | None:
        for current in cls._exception_chain(error):
            response = getattr(current, "response", None)
            if isinstance(response, httpx2.Response):
                return response
        return None

    @classmethod
    def _http_evidence(cls, error: Exception) -> tuple[DiscoveryHttpResponseEvidence, ...]:
        response = cls._response_from_exception(error)
        if response is not None and 100 <= response.status_code <= 599:
            return (DiscoveryHttpResponseEvidence(status_code=response.status_code),)
        for cause in cls._exception_chain(error):
            if isinstance(cause, OAuthTokenResponseFailure) and 100 <= cause.status_code <= 599:
                return (DiscoveryHttpResponseEvidence(status_code=cause.status_code),)
        return ()

    def _classify_exception(self, error: Exception) -> tuple[ProbeFailureCode, DiscoveryFailureReason]:
        response = self._response_from_exception(error)
        if response is not None:
            return _classify_http_status(response.status_code)
        protocol_error = False
        for current in self._exception_chain(error):
            if isinstance(current, (SignInRequired, OAuthFailure)):
                return "auth_rejected", "auth_rejected"
            if isinstance(current, DownstreamConnectorValidationError):
                return current.code, current.code
            if isinstance(current, httpx2.TimeoutException):
                return "timeout", "timeout"
            if isinstance(current, httpx2.TransportError):
                return "unreachable", "unreachable"
            if isinstance(current, (MCPError, ValidationError, _MissingNegotiatedCapabilities)):
                protocol_error = True
        reason = "invalid_mcp_protocol" if protocol_error else "unexpected_failure"
        return "invalid_mcp_protocol", reason


def _classify_http_status(status_code: int) -> tuple[ProbeFailureCode, DiscoveryFailureReason]:
    if status_code == 503:
        return "unreachable", "downstream_http_error"
    if status_code == 404:
        return "endpoint_not_found", "endpoint_not_found"
    if status_code in (401, 403):
        return "auth_rejected", "auth_rejected"
    return "invalid_mcp_protocol", "downstream_http_error"


async def _empty_catalog() -> list:
    return []


class _DownstreamMcpProbeSession:
    _MAX_REDIRECTS = 6

    def __init__(self, probe: FastMCPDownstreamConnection, started_at: float) -> None:
        self._probe = probe
        self._started_at = started_at
        self._stage: DiscoveryStage = "connection_setup"
        self._before_cleanup: DiscoveryFailureEvidence | DiscoveryEvidenceUnavailable = DiscoveryEvidenceUnavailable()

    async def run(self, configuration: DownstreamMcpConnectionConfiguration) -> ProbeResult:
        for redirect_count in range(self._MAX_REDIRECTS):
            self._stage = "connection_setup"
            self._before_cleanup = DiscoveryEvidenceUnavailable()
            try:
                connection = self._probe.connection_factory.create(configuration)
            except (DownstreamConnectorValidationError, SignInRequired, ValidationError) as error:
                return self._classified_failure(error)
            try:
                return await self._collect_capabilities(connection)
            except Exception as error:
                captured = self._before_cleanup
                if (
                    isinstance(captured, DiscoveryFailureEvidence)
                    and captured.reason == "downstream_http_error"
                    and DiscoveryHttpResponseEvidence(status_code=503) in captured.details
                ):
                    return ProbeFailed(code="unreachable", evidence=captured)
                if isinstance(error, TimeoutError):
                    return self._failure("timeout", "timeout", error)
                redirect = self._follow_redirect(connection.configuration, error, redirect_count)
                if redirect is None:
                    return self._classified_failure(error)
                if isinstance(redirect, ProbeFailed):
                    return self._rejected_redirect(redirect.code, error)
                configuration = redirect
        return ProbeFailed(
            code="redirect_limit_exceeded",
            evidence=discovery_failure_evidence("redirect_limit_exceeded", "redirect", self._started_at, ()),
        )

    def _classified_failure(self, error: Exception) -> ProbeFailed:
        code, reason = self._probe._classify_exception(error)
        return self._failure(code, reason, error)

    def _failure(
        self, code: ProbeFailureCode, reason: DiscoveryFailureReason, error: Exception,
    ) -> ProbeFailed:
        evidence = self._before_cleanup
        if isinstance(evidence, DiscoveryEvidenceUnavailable):
            evidence = self._snapshot_failure(reason, error)
        return ProbeFailed(code=code, evidence=evidence)

    def _rejected_redirect(self, code: ProbeFailureCode, error: Exception) -> ProbeFailed:
        captured = self._before_cleanup
        responses = self._probe._http_evidence(error)
        if isinstance(captured, DiscoveryFailureEvidence) and not any(
            response in captured.details for response in responses
        ):
            return ProbeFailed(code=code, evidence=captured)
        self._stage = "redirect"
        return ProbeFailed(code=code, evidence=self._snapshot_failure(code, error))

    def _snapshot_failure(self, reason: DiscoveryFailureReason, error: Exception) -> DiscoveryFailureEvidence:
        details: list[DiscoveryFailureDetail] = [
            discovery_exception_evidence(error), *self._probe._http_evidence(error),
        ]
        milliseconds = self._probe._timeout_seconds * 1000
        if self._stage in ("initialize", "list_capabilities", "close_session") and isfinite(milliseconds):
            details.append(DiscoveryDeadlineEvidence(timeout_ms=max(1, round(milliseconds))))
        return discovery_failure_evidence(reason, self._stage, self._started_at, tuple(details))

    async def _collect_capabilities(self, connection: FastMCPConnectionStrategy) -> ProbeCapabilities:
        self._stage = "initialize"
        async with asyncio.timeout(self._probe._timeout_seconds):
            client = connection.create_client(probe=True)
            async with client:
                try:
                    capabilities = client.server_capabilities
                    if capabilities is None:
                        raise _MissingNegotiatedCapabilities("Missing negotiated MCP capabilities")
                    self._stage = "list_capabilities"
                    tools, prompts, resources, templates = await asyncio.gather(
                        client.list_tools() if capabilities.tools is not None else _empty_catalog(),
                        client.list_prompts() if capabilities.prompts is not None else _empty_catalog(),
                        client.list_resources() if capabilities.resources is not None else _empty_catalog(),
                        client.list_resource_templates() if capabilities.resources is not None else _empty_catalog(),
                    )
                    server_info = client.server_info
                except TimeoutError as error:
                    self._before_cleanup = self._snapshot_failure("timeout", error)
                    raise
                except Exception as error:
                    _, reason = self._probe._classify_exception(error)
                    self._before_cleanup = self._snapshot_failure(reason, error)
                    raise
                self._stage = "close_session"
        self._stage = "map_capabilities"
        server_icons = (
            server_info.icons or ()
            if server_info is not None
            else ()
        )
        return ProbeCapabilities(
            endpoint_url=connection.configuration.endpoint_url,
            oauth_authorization=connection.export_authorization(),
            capabilities=DiscoveredCapabilities(
                tools=tuple(self._probe._map_tool(tool) for tool in tools),
                server_icons=tuple(
                    DiscoveredServerIcon(
                        src=icon.src,
                        mime_type=icon.mime_type or "",
                        sizes=tuple(icon.sizes or ()),
                        theme=icon.theme or "",
                    )
                    for icon in server_icons
                ),
                prompts=tuple(self._probe._map_prompt(prompt) for prompt in prompts),
                resources=tuple(self._probe._map_resource(resource) for resource in resources),
                resource_templates=tuple(
                    self._probe._map_template(template) for template in templates
                ),
            ),
        )

    def _follow_redirect(
        self,
        configuration: DownstreamMcpConnectionConfiguration,
        error: BaseException,
        redirect_count: int,
    ) -> DownstreamMcpConnectionConfiguration | ProbeFailed | None:
        response = self._probe._response_from_exception(error)
        if response is None or not response.is_redirect:
            return None
        if configuration.connection_type != "none":
            return ProbeFailed(code="unsafe_redirect")
        if redirect_count == self._MAX_REDIRECTS - 1:
            return ProbeFailed(code="redirect_limit_exceeded")
        redirected_url = self._probe._safe_redirect_url(
            str(configuration.endpoint_url),
            response,
        )
        if redirected_url is None:
            return ProbeFailed(code="unsafe_redirect")
        return configuration.model_copy(update={"endpoint_url": redirected_url})
