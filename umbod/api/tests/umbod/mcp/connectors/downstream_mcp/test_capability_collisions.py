import json
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from re import fullmatch
from typing import Literal

import pytest
from pydantic import ValidationError

from tests.support.application_failures import CapturingApplicationFailures
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredPrompt,
    DiscoveredResource,
    DiscoveredResourceTemplate,
    ToolCatalogSnapshot,
)
from umbod.core.connectors.downstream_mcp.stores import ToolCatalogFound
from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind, NoFailureContext
from umbod.logging import OpenTelemetryJsonFormatter, create_application_failure_signal
from umbod.mcp.connectors.downstream_mcp.capability_collisions import DownstreamCapabilityCollisionObserver
from umbod.mcp.connectors.downstream_mcp.runtime import DownstreamDiscoverySnapshot, DownstreamDiscoveryUnavailable
from umbod.mcp.connectors.downstream_mcp.runtime.catalog import InMemoryDownstreamDiscoveryRuntime

_OWNER_ALPHA = "private-owner-alpha"
_OWNER_BETA = "private-owner-beta"
_OWNER_GAMMA = "private-owner-gamma"
_PROMPT = "sensitive-prompt-name"
_URI = "https://private.example/data?token=resource-secret"
_TEMPLATE = "https://private.example/{account}?token=template-secret"
_METADATA = "private-catalog-metadata"


class MutableLoader:
    def __init__(self, snapshot: DownstreamDiscoverySnapshot) -> None:
        self.snapshot = snapshot
        self.fail = False

    async def load(self) -> DownstreamDiscoverySnapshot:
        if self.fail:
            raise RuntimeError("reconciliation failed")
        return self.snapshot


@pytest.fixture
def collision_snapshot() -> DownstreamDiscoverySnapshot:
    prompt = DiscoveredPrompt(name=_PROMPT, title=_METADATA, description=_METADATA)
    uri = DiscoveredResource(name="record", title=_METADATA, description=_METADATA, uri=_URI)
    template = DiscoveredResourceTemplate(name="record", title=_METADATA, description=_METADATA, uri_template=_TEMPLATE)
    discovered_at = datetime(2026, 1, 1, tzinfo=UTC)
    alpha = ToolCatalogSnapshot(connector_id=_OWNER_ALPHA, discovered_at=discovered_at, tools=(),
                                prompts=(prompt, prompt.model_copy(update={"name": "sensitive_prompt_name"})), resources=(uri,), resource_templates=(template,))
    beta = ToolCatalogSnapshot(connector_id=_OWNER_BETA, discovered_at=discovered_at, tools=(),
                               resources=(uri,), resource_templates=(template,))
    return DownstreamDiscoverySnapshot(
        personal_contracts={}, definitions=(), published_connector_ids=frozenset({_OWNER_ALPHA, _OWNER_BETA}), records=(),
        published_records=(), available_records=(), namespaces={}, descriptions={},
        catalogs=((_OWNER_ALPHA, ToolCatalogFound(snapshot=alpha)), (_OWNER_BETA, ToolCatalogFound(snapshot=beta))),
    )


def _identifier_hash(event: ApplicationFailure) -> str:
    fingerprint = dict(event.attributes)["collision.identifier_hash"]
    assert isinstance(fingerprint, str)
    return fingerprint


@pytest.mark.asyncio
async def test_collision_event_and_structured_warning_contain_only_safe_evidence(
    collision_snapshot: DownstreamDiscoverySnapshot,
    caplog: pytest.LogCaptureFixture,
) -> None:
    signal = create_application_failure_signal()
    captures = CapturingApplicationFailures()
    signal.connect("capture", captures.send)
    runtime = InMemoryDownstreamDiscoveryRuntime(
        MutableLoader(collision_snapshot), DownstreamCapabilityCollisionObserver(signal, b"test-app-key"),
    )

    await runtime.reconcile()

    records = [record for record in caplog.records if record.getMessage() == "Downstream MCP capability collision"]
    assert len(records) == len(captures.events) == 3
    assert sorted(dict(event.attributes)["collision.kind"] for event in captures.events) == ["prompt", "resource", "resource"]
    formatted = [json.loads(OpenTelemetryJsonFormatter("test").format(record)) for record in records]
    by_fingerprint = {payload["attributes"]["collision.identifier_hash"]: payload for payload in formatted}
    assert len(by_fingerprint) == 3
    envelope_fields = {"event.name", "component", "operation", "reason", "outcome", "failure.origin"}
    for event in captures.events:
        assert event.kind is ApplicationFailureKind.DOWNSTREAM_CAPABILITY_COLLISION
        assert isinstance(event.correlation, NoFailureContext)
        with pytest.raises(ValidationError, match="frozen"):
            event.kind = ApplicationFailureKind.DOWNSTREAM_DISCOVERY
        attributes = dict(event.attributes)
        assert set(attributes) - envelope_fields == {"collision.kind", "collision.identifier_hash", "collision.entry_count"}
        assert attributes["collision.entry_count"] == 2
        fingerprint = _identifier_hash(event)
        assert fullmatch(r"[a-f0-9]+", fingerprint)
        assert len(fingerprint) >= 32
        assert fingerprint not in {sha256(raw.encode()).hexdigest() for raw in (_URI, _TEMPLATE, f"private_owner_alpha_{_PROMPT.replace('-', '_')}")}
        payload = by_fingerprint[fingerprint]
        assert payload["body"] == "Downstream MCP capability collision"
        assert payload["severity_text"] == "WARNING"
        assert "trace_id" not in payload and "span_id" not in payload
        assert {key: value for key, value in payload["attributes"].items() if key != "logger.name"} == attributes
        serialized = event.model_dump_json() + json.dumps(payload)
        for sentinel in (_OWNER_ALPHA, _OWNER_BETA, _PROMPT, "private_owner_alpha_sensitive_prompt_name",
                         "sensitive_prompt_name", _URI, _TEMPLATE, "resource-secret", "template-secret", _METADATA, "test-app-key",
                         "exception.", "Traceback"):
            assert sentinel not in serialized


@pytest.mark.asyncio
async def test_unprojectable_prompt_does_not_block_acceptance_or_resource_collisions(
    collision_snapshot: DownstreamDiscoverySnapshot,
) -> None:
    (_, alpha), beta = collision_snapshot.catalogs
    malformed = ToolCatalogFound(snapshot=alpha.snapshot.model_copy(update={
        "connector_id": "---",
        "prompts": (DiscoveredPrompt(name="???", title=_METADATA, description=_METADATA),),
    }))
    snapshot = replace(collision_snapshot, catalogs=(("---", malformed), beta))
    captures = CapturingApplicationFailures()
    runtime = InMemoryDownstreamDiscoveryRuntime(
        MutableLoader(snapshot), DownstreamCapabilityCollisionObserver(captures, b"test-app-key"),
    )

    await runtime.reconcile()

    assert runtime.capture() is snapshot
    assert [dict(event.attributes)["collision.kind"] for event in captures.events] == ["resource", "resource"]


@pytest.mark.asyncio
async def test_reorder_and_failed_reconciliation_preserve_collision_baseline(
    collision_snapshot: DownstreamDiscoverySnapshot,
) -> None:
    captures = CapturingApplicationFailures()
    loader = MutableLoader(collision_snapshot)
    runtime = InMemoryDownstreamDiscoveryRuntime(loader, DownstreamCapabilityCollisionObserver(captures, b"test-app-key"))
    await runtime.reconcile()
    assert len(captures.events) == 3

    loader.snapshot = replace(collision_snapshot, catalogs=collision_snapshot.catalogs[::-1])
    await runtime.reconcile()
    loader.fail = True
    with pytest.raises(RuntimeError, match="reconciliation failed"):
        await runtime.reconcile()
    with pytest.raises(DownstreamDiscoveryUnavailable):
        runtime.capture()
    loader.fail = False
    await runtime.reconcile()

    assert len(captures.events) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("membership_change", ("owner", "entry_kind"))
async def test_collision_rewarns_only_on_membership_change_and_reappearance(
    collision_snapshot: DownstreamDiscoverySnapshot,
    membership_change: Literal["owner", "entry_kind"],
) -> None:
    captures = CapturingApplicationFailures()
    (alpha, alpha_catalog), (beta, beta_catalog) = collision_snapshot.catalogs
    alpha_catalog = ToolCatalogFound(snapshot=alpha_catalog.snapshot.model_copy(update={"resource_templates": ()}))
    loader = MutableLoader(replace(collision_snapshot, catalogs=((alpha, alpha_catalog), (beta, beta_catalog))))
    runtime = InMemoryDownstreamDiscoveryRuntime(loader, DownstreamCapabilityCollisionObserver(captures, b"test-app-key"))
    await runtime.reconcile()
    assert len(captures.events) == 2
    initial_resource_event, = (event for event in captures.events if dict(event.attributes)["collision.kind"] == "resource")
    beta_without_uri = ToolCatalogFound(snapshot=beta_catalog.snapshot.model_copy(update={"resources": ()}))
    if membership_change == "owner":
        changed_catalogs = (
            (alpha, alpha_catalog), (beta, beta_without_uri),
            (_OWNER_GAMMA, ToolCatalogFound(snapshot=beta_catalog.snapshot.model_copy(update={
                "connector_id": _OWNER_GAMMA, "resource_templates": (),
            }))),
        )
    else:
        beta_with_mixed_uri = ToolCatalogFound(snapshot=beta_without_uri.snapshot.model_copy(update={
            "resource_templates": (*beta_catalog.snapshot.resource_templates,
                                   beta_catalog.snapshot.resource_templates[0].model_copy(update={"uri_template": _URI})),
        }))
        changed_catalogs = ((alpha, alpha_catalog), (beta, beta_with_mixed_uri))
    changed_snapshot = replace(collision_snapshot, catalogs=changed_catalogs)

    loader.snapshot = changed_snapshot
    await runtime.reconcile()
    assert captures.events[2:] == [initial_resource_event]

    loader.snapshot = replace(collision_snapshot, catalogs=((alpha, alpha_catalog), (beta, beta_without_uri)))
    await runtime.reconcile()
    assert captures.events[2:] == [initial_resource_event]

    loader.snapshot = changed_snapshot
    await runtime.reconcile()
    assert captures.events[2:] == [initial_resource_event, initial_resource_event]
