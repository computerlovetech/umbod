from datetime import UTC, datetime

import pytest
from pydantic import SecretStr

from tests.persistence_runtime import create_inmemory_runtime
from umbod.core.capabilities.tools.names import PublicToolIdentity, PublicToolNameConflictError
from umbod.core.connectors.downstream_mcp.discovery_evidence import DiscoveryEvidenceUnavailable
from umbod.core.connectors.downstream_mcp.errors import ObsoleteDownstreamCatalogError
from umbod.core.connectors.downstream_mcp.management.unit_of_work import ApplyDiscoveredCatalog, KeepCatalog
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorHealthy,
    ConnectorUnhealthy,
    DiscoveryAdmission,
    DiscoveryFailed,
    DiscoveryResult,
    DiscoverySucceeded,
    MissingCatalogRevision,
    NoAuthConnectorDefinition,
    NoAuthCredentialState,
    OAuthConnectorDefinition,
    OAuthCredentialState,
    ToolCatalogSnapshot,
)
from umbod.core.connectors.downstream_mcp.probe import DiscoverDownstreamTools
from umbod.core.connectors.downstream_mcp.refresh import (
    ConnectorRefreshJob,
    RefreshFailed,
    RefreshObsolete,
    RefreshObsoleteFailure,
    RefreshRejected,
    RefreshSkipped,
    RefreshSkipReason,
    RefreshSucceeded,
)
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test as create_downstream_mcp_stores
from umbod.core.connectors.downstream_mcp.stores import (
    SaveConnectorDefinition,
    SaveCredential,
)


CHECKED_AT = datetime(2026, 1, 2, tzinfo=UTC)
CONNECTOR_ID = "weather"
PROBE_FAILURE = DiscoveryFailed(
    connector_id=CONNECTOR_ID,
    attempted_at=CHECKED_AT,
    reason="unclassified probe failure with a secret",
)


class ScriptedDiscovery:
    def __init__(self, result: DiscoveryResult) -> None:
        self._result = result
        self.commands: list[DiscoverDownstreamTools] = []

    async def discover(self, command: DiscoverDownstreamTools) -> DiscoveryResult:
        self.commands.append(command)
        return self._result


class InMemoryRefreshPorts:
    def __init__(self, obsolete: bool) -> None:
        self.admission = DiscoveryAdmission(
            definition=NoAuthConnectorDefinition(
                connector_id=CONNECTOR_ID, display_name="Weather", endpoint_url="https://weather.example/mcp",
            ),
            credential=NoAuthCredentialState(connector_id=CONNECTOR_ID),
            catalog_revision=MissingCatalogRevision(state="missing"),
            aggregate_revision=5,
        )
        self.identity = PublicToolIdentity(
            connector_id="native", tool_name_prefix="native", operation_name="forecast",
        )
        self.requested: list[str] = []
        self.commits: list[ApplyDiscoveredCatalog] = []
        self._obsolete = obsolete

    async def admit_discovery(self, connector_id: str) -> DiscoveryAdmission:
        self.requested.append(connector_id)
        return self.admission

    async def apply_discovery(self, command: ApplyDiscoveredCatalog) -> None:
        if self._obsolete:
            raise ObsoleteDownstreamCatalogError(command.connector_id)
        self.commits.append(command)

    async def identities(self) -> tuple[PublicToolIdentity, ...]:
        return (self.identity,)


class ConflictingRefreshPorts(InMemoryRefreshPorts):
    async def apply_discovery(self, command: ApplyDiscoveredCatalog) -> None:
        raise PublicToolNameConflictError("native_forecast", self.identity, self.identity)


def successful_discovery() -> DiscoverySucceeded:
    return DiscoverySucceeded(snapshot=ToolCatalogSnapshot(
        connector_id=CONNECTOR_ID, discovered_at=CHECKED_AT, tools=(),
    ))


@pytest.mark.asyncio
async def test_one_shot_job_probes_once_using_admitted_state_and_applies_empty_catalog() -> None:
    result = successful_discovery()
    discovery = ScriptedDiscovery(result)
    ports = InMemoryRefreshPorts(obsolete=False)
    job = ConnectorRefreshJob(discovery, ports, ports, ports)

    outcome = await job.refresh_connector(CONNECTOR_ID)

    assert outcome == RefreshSucceeded()
    assert ports.requested == [CONNECTOR_ID]
    assert discovery.commands == [DiscoverDownstreamTools(
        definition=ports.admission.definition, credential=ports.admission.credential,
    )]
    assert ports.commits == [ApplyDiscoveredCatalog(
        admission=ports.admission,
        native_identities=(ports.identity,),
        connector_id=CONNECTOR_ID,
        catalog=result.snapshot,
        health=ConnectorHealthy(connector_id=CONNECTOR_ID, checked_at=CHECKED_AT),
        operation_names=(),
    )]


@pytest.mark.asyncio
async def test_failed_probe_keeps_catalog_and_reports_only_sanitized_diagnostic() -> None:
    ports = InMemoryRefreshPorts(obsolete=False)
    job = ConnectorRefreshJob(ScriptedDiscovery(PROBE_FAILURE), ports, ports, ports)

    outcome = await job.refresh_connector(CONNECTOR_ID)

    assert isinstance(outcome, RefreshFailed)
    assert "secret" not in repr(outcome)
    assert outcome.diagnostic.reason != PROBE_FAILURE.reason
    assert ports.commits == [ApplyDiscoveredCatalog(
        admission=ports.admission,
        native_identities=(ports.identity,),
        connector_id=CONNECTOR_ID,
        catalog=KeepCatalog(),
        health=ConnectorUnhealthy(connector_id=CONNECTOR_ID, checked_at=CHECKED_AT, reason=PROBE_FAILURE.reason),
        operation_names=(),
    )]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("discovery_result", "expected_type"),
    [(successful_discovery(), RefreshObsolete), (PROBE_FAILURE, RefreshObsoleteFailure)],
)
async def test_rejected_apply_reports_obsolete_instead_of_an_applied_outcome(
    discovery_result: DiscoveryResult,
    expected_type: type[RefreshObsolete],
) -> None:
    ports = InMemoryRefreshPorts(obsolete=True)
    job = ConnectorRefreshJob(ScriptedDiscovery(discovery_result), ports, ports, ports)

    assert type(await job.refresh_connector(CONNECTOR_ID)) is expected_type
    assert not ports.commits


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [
    DiscoverySucceeded(snapshot=ToolCatalogSnapshot(connector_id="other", discovered_at=CHECKED_AT, tools=())),
    DiscoveryFailed(connector_id="other", attempted_at=CHECKED_AT, reason="probe failed"),
])
async def test_probe_for_another_connector_is_rejected_without_committing(result: DiscoveryResult) -> None:
    ports = InMemoryRefreshPorts(obsolete=False)
    job = ConnectorRefreshJob(ScriptedDiscovery(result), ports, ports, ports)

    outcome = await job.refresh_connector(CONNECTOR_ID)

    assert isinstance(outcome, RefreshRejected)
    assert outcome.diagnostic.reason == "connector_mismatch"
    assert isinstance(outcome.diagnostic.evidence, DiscoveryEvidenceUnavailable)
    assert not ports.commits


@pytest.mark.asyncio
async def test_public_tool_name_conflict_returns_a_safe_rejection() -> None:
    ports = ConflictingRefreshPorts(obsolete=False)
    job = ConnectorRefreshJob(ScriptedDiscovery(successful_discovery()), ports, ports, ports)

    outcome = await job.refresh_connector(CONNECTOR_ID)

    assert isinstance(outcome, RefreshRejected)
    assert outcome.diagnostic.reason == "catalog_name_conflict"
    assert "native_forecast" not in repr(outcome)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("definition_kind", "has_shared_credentials", "reason"),
    [
        ("missing", False, RefreshSkipReason.MISSING_CONNECTOR),
        ("shared", False, RefreshSkipReason.NO_SHARED_CREDENTIALS),
        ("personal", False, RefreshSkipReason.PERSONAL_CONNECTOR),
        ("personal", True, RefreshSkipReason.PERSONAL_CONNECTOR),
    ],
)
async def test_admission_skips_ineligible_connectors_without_probing_or_committing(
    definition_kind: str,
    has_shared_credentials: bool,
    reason: RefreshSkipReason,
) -> None:
    stores = await create_downstream_mcp_stores("test-secret", create_inmemory_runtime().database)
    if definition_kind != "missing":
        await stores.definitions.save(SaveConnectorDefinition(definition=OAuthConnectorDefinition(
            connector_id=CONNECTOR_ID,
            display_name="Weather",
            endpoint_url="https://weather.example/mcp",
            authorization_mode="personal" if definition_kind == "personal" else "shared",
        )))
    if has_shared_credentials:
        await stores.credentials.save(SaveCredential(credential=OAuthCredentialState(
            connector_id=CONNECTOR_ID, authorization=SecretStr("stale-shared-credential"),
        )))
    discovery = ScriptedDiscovery(successful_discovery())
    ports = InMemoryRefreshPorts(obsolete=False)
    job = ConnectorRefreshJob(discovery, stores.unit_of_work, ports, ports)

    assert await job.refresh_connector(CONNECTOR_ID) == RefreshSkipped(reason)
    assert not discovery.commands
    assert not ports.commits
