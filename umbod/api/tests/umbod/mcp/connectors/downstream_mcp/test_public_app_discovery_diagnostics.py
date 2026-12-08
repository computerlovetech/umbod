import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from unittest.mock import Mock

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.application_failures import CapturingApplicationFailures
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.config import InMemoryConnectorStoreConfig
from umbod.core.connectors.downstream_mcp.discovery_evidence import (
    DiscoveryDeadlineEvidence,
    DiscoveryEvidenceUnavailable,
    DiscoveryFailureEvidence,
    DiscoveryHttpResponseEvidence,
    discovery_exception_evidence,
)
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveryFailed,
    NoAuthConnectorDefinition,
    NoAuthCredentialState,
)
from umbod.core.connectors.downstream_mcp.probe import DiscoverDownstreamTools
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test as create_downstream_mcp_stores
from umbod.core.connectors.downstream_mcp.stores import (
    SaveConnectorDefinition,
    SaveCredential,
)
from umbod.core.connectors.native.runtime import ConnectorRuntime
from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind
from umbod.core.persistence import PersistenceRuntime
from umbod.logging import OpenTelemetryJsonFormatter, create_application_failure_signal
from umbod.mcp import public_app
from umbod.mcp.auth.transport import configured_mcp_transport_authentication
from umbod.mcp.runtime_adapters import create_configured_openapi_runtime_adapters
from umbod.mcp.settings import MCPAppSettings, MCPSettings
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry

_CONNECTOR_ID = "private-discovery-connector"
_SECRET = "secret-diagnostic-marker"


class FailedDiscovery:
    def __init__(self, evidence: DiscoveryFailureEvidence | DiscoveryEvidenceUnavailable, reason: str) -> None:
        self._evidence = evidence
        self._reason = reason

    async def discover(self, request: DiscoverDownstreamTools) -> DiscoveryFailed:
        return DiscoveryFailed(
            connector_id=request.definition.connector_id, attempted_at=datetime.now(UTC),
            reason=self._reason, evidence=self._evidence,
        )


def _unexpected_failure() -> DiscoveryFailureEvidence:
    try:
        raise RuntimeError(f"private downstream response: {_SECRET}")
    except RuntimeError as error:
        return DiscoveryFailureEvidence(
            reason="unexpected_failure", stage="list_capabilities", elapsed_ms=18,
            details=(discovery_exception_evidence(error),),
        )


def _failing_receiver(_event: ApplicationFailure) -> None:
    raise RuntimeError(_SECRET)


@pytest_asyncio.fixture
async def persistence() -> AsyncIterator[PersistenceRuntime]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "evidence,expected_fields,reason",
    (
        (
            DiscoveryEvidenceUnavailable(),
            {"discovery.reason": "discovery_failed", "discovery.stage": "unknown"},
            f"legacy reason containing {_SECRET}",
        ),
        (
            DiscoveryEvidenceUnavailable(),
            {"discovery.reason": "unreachable", "discovery.stage": "unknown"},
            "unreachable",
        ),
        (
            DiscoveryFailureEvidence(
                reason="timeout", stage="initialize", elapsed_ms=500,
                details=(DiscoveryDeadlineEvidence(timeout_ms=500),),
            ),
            {"discovery.reason": "timeout", "discovery.stage": "initialize",
             "discovery.elapsed_ms": 500, "discovery.timeout_ms": 500},
            "timeout",
        ),
        (
            DiscoveryFailureEvidence(
                reason="downstream_http_error", stage="connection_setup", elapsed_ms=13,
                details=(DiscoveryHttpResponseEvidence(status_code=503),),
            ),
            {"discovery.reason": "downstream_http_error", "discovery.stage": "connection_setup",
             "discovery.elapsed_ms": 13, "discovery.downstream.http.status_code": 503},
            "invalid_mcp_protocol",
        ),
        (
            _unexpected_failure(),
            {"discovery.reason": "unexpected_failure", "discovery.stage": "list_capabilities",
             "discovery.elapsed_ms": 18, "exception.type": "RuntimeError"},
            "invalid_mcp_protocol",
        ),
    ),
    ids=("unclassified", "classified", "deadline", "http_response", "unexpected_exception"),
)
async def test_public_mcp_emits_one_safe_diagnostic_per_scheduled_failed_discovery(
    persistence: PersistenceRuntime,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    evidence: DiscoveryFailureEvidence | DiscoveryEvidenceUnavailable,
    expected_fields: dict[str, str | int],
    reason: str,
) -> None:
    stores = await create_downstream_mcp_stores("test-credential-key", persistence.database)
    await stores.definitions.save(SaveConnectorDefinition(definition=NoAuthConnectorDefinition(
        connector_id=_CONNECTOR_ID, display_name="Discovery connector",
        endpoint_url=f"https://downstream.example/mcp?token={_SECRET}",
    )))
    await stores.credentials.save(SaveCredential(credential=NoAuthCredentialState(connector_id=_CONNECTOR_ID)))
    settings = MCPAppSettings(
        mcp=MCPSettings(downstream_discovery_enabled=False, _env_file=None),
        connector_store=InMemoryConnectorStoreConfig(),
        connector_security={"configuration_secret": "test-credential-key"}, _env_file=None,
    )
    runtime = ConnectorRuntime(
        connector_registrations=[], connector_configuration_store=InMemoryConnectorCurrentConfigurationStore(),
        connector_publishing_store=stores.publishing, connector_tool_mappings=[],
    )
    signal = create_application_failure_signal()
    signal.connect("broken-observer", _failing_receiver)
    captures = CapturingApplicationFailures()
    signal.connect("capture", captures.send)
    telemetry = replace(create_configured_mcp_telemetry(settings), application_failures=signal)
    monkeypatch.setattr(public_app, "create_downstream_mcp_discovery", Mock(return_value=FailedDiscovery(evidence, reason)))
    ciphers = ConnectorCiphers.from_settings(settings.connector_security)
    mcp = await public_app.build_mcp_with_openapi_adapters(
        settings, configured_mcp_transport_authentication(settings), runtime, (None, None),
        create_configured_openapi_runtime_adapters(settings), persistence,
        telemetry=telemetry, downstream_client_factory=Mock(),
        ciphers=ciphers,
    )

    await mcp.downstream_mcp_discovery_coordinator.refresh_configured_connectors(force=True)

    assert len(captures.events) == 1
    event = captures.events[0]
    assert event.kind is ApplicationFailureKind.DOWNSTREAM_DISCOVERY
    attributes = dict(event.attributes)
    assert attributes["connector.id_hash"] == sha256(_CONNECTOR_ID.encode()).hexdigest()
    assert attributes["failure_count"] == 1
    assert {key: attributes[key] for key in expected_fields} == expected_fields
    assert int(attributes["discovery.elapsed_ms"]) >= 0
    if "exception.type" in expected_fields:
        assert "in _unexpected_failure" in str(attributes["exception.stacktrace"])
    else:
        assert "exception.type" not in attributes
        assert "exception.stacktrace" not in attributes
    assert _SECRET not in event.model_dump_json()
    assert _CONNECTOR_ID not in event.model_dump_json()
    records = [record for record in caplog.records if record.msg == "Downstream MCP discovery failed"]
    assert len(records) == 1
    payload = json.loads(OpenTelemetryJsonFormatter("test").format(records[0]))
    assert payload["severity_text"] == "WARNING"
    assert {key: payload["attributes"][key] for key in attributes} == attributes
    assert "trace_id" not in payload
    assert _SECRET not in json.dumps(payload)
    assert _CONNECTOR_ID not in json.dumps(payload)
