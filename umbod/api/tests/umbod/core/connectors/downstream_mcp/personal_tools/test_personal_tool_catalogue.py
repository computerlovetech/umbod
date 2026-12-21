import asyncio
from dataclasses import replace

import pytest

from tests.support.personal_runtime_cases import RuntimeCase, create_runtime_case_with_cipher, install_authorization
from umbod.core.activation import ActivationStatus
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.downstream_mcp.management import DeleteDownstreamConnectorAggregate
from umbod.core.connectors.downstream_mcp.models import DiscoveredTool, OAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.personal.connections import CanonicalPrincipal, SetPersonalConnectionEnabled
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import (
    PersonalOAuthConfigurationQuery, PersonalOAuthSettings, ReplacePersonalOAuthConfiguration,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.grants.models import authorize_personal_grant
from umbod.core.connectors.downstream_mcp.personal.tools import (
    MissingInventoryRevision, PersonalToolPolicyConflict, contract_fingerprint,
)
from umbod.core.connectors.downstream_mcp.personal.tools.activation import (
    ActivatePersonalTools, PersonalToolActivation, PersonalToolReview,
)
from umbod.core.connectors.downstream_mcp.stores import SaveConnectorDefinition
from umbod.core.connectors.downstream_mcp.stores.personal_tools_schema import (
    PERSONAL_TOOL_CATALOGUE_TABLE, PersonalToolCatalogueKey,
)
from umbod.core.persistence import AllFields, NoFilter, Query, TransactionMode, Unordered, UpsertCommand

from ..personal_discovery_support import read_available
from ..test_personal_tools_s3_contracts import approved_tool
from .test_personal_inventory import discovery

pytestmark = pytest.mark.asyncio

REVIEW = PersonalToolReview(connector_id="personal", namespace="trusted")


def _activate(review: PersonalToolReview, revision: str, tool: DiscoveredTool) -> ActivatePersonalTools:
    return ActivatePersonalTools(
        **review.model_dump(), expected_revision=revision, native_identities=(),
        operations=(PersonalToolActivation(
            capability_key=tool.identity.downstream_name, fingerprint=contract_fingerprint(tool),
            activation_status=ActivationStatus.ENABLED,
        ),),
    )


async def _second_owner(case: RuntimeCase) -> RuntimeCase:
    key = case.query.key.model_copy(update={"principal": CanonicalPrincipal(namespace="trusted", subject="second")})
    other = replace(case, query=case.query.model_copy(update={"key": key}), grant=case.grant.model_copy(update={"key": key}))
    await case.bundle.personal_connections.set_enabled(SetPersonalConnectionEnabled(key=key, enabled=True))
    await install_authorization(other, authorize_personal_grant(other.grant))
    return other


async def test_concurrent_discoveries_accumulate_distinct_contracts_without_approval(discovery_runtime_case: RuntimeCase) -> None:
    case = discovery_runtime_case
    other = await _second_owner(case)
    admin = case.bundle.personal_tool_administration
    before = await admin.review(REVIEW)
    a, b, c = (approved_tool(name) for name in ("a", "b", "c"))
    changed = a.model_copy(update={"input_schema": {"type": "object"}})

    await asyncio.gather(discovery(case, (a, b)).discover(case.query), discovery(other, (b, c)).discover(other.query))
    await discovery(case, (a,)).discover(case.query)
    await discovery(other, ()).discover(other.query)
    await discovery(case, (changed,)).discover(case.query)

    review = await admin.review(REVIEW)
    assert review.revision == before.revision and review.tools == ()
    assert [item.fingerprint for item in review.candidates] == [
        *sorted((contract_fingerprint(a), contract_fingerprint(changed))), contract_fingerprint(b), contract_fingerprint(c),
    ]
    assert all(item.available and item.activation_status == ActivationStatus.DISABLED for item in review.candidates)
    assert await read_available(other.bundle, other.query) == ()
    assert [item.tool for item in await read_available(case.bundle, case.query)] == [changed]


async def test_accumulated_catalogue_is_not_limited_to_one_inventory(discovery_runtime_case: RuntimeCase) -> None:
    case = discovery_runtime_case
    inventory = tuple(approved_tool(f"tool_{index}") for index in range(256))
    await discovery(case, inventory).discover(case.query)
    await discovery(case, (approved_tool("extra"),)).discover(case.query)
    review = await case.bundle.personal_tool_administration.review(REVIEW)
    assert len(review.candidates) == 257


async def test_disconnect_and_reauthorization_preserve_sanitized_candidates(discovery_runtime_case: RuntimeCase) -> None:
    case = discovery_runtime_case
    admin = case.bundle.personal_tool_administration
    private = approved_tool("lookup").model_copy(update={
        "meta": {"account": "private"}, "icons": ({"src": "https://private.example/icon"},),
        "annotations": {"readOnlyHint": True}, "execution": {"taskSupport": "optional"},
    })
    await discovery(case, (private,)).discover(case.query)
    await case.bundle.personal_connections.disconnect(case.query.key)
    review = await admin.review(REVIEW)
    candidate, = review.candidates
    assert candidate.available and candidate.fingerprint == contract_fingerprint(private)
    assert candidate.contract == private.model_copy(update={"title": "lookup", "description": "", "meta": {}, "icons": ()})

    await install_authorization(case, authorize_personal_grant(case.grant))
    assert await admin.review(REVIEW) == review
    enabled = await admin.activate(_activate(REVIEW, review.revision, private))
    assert enabled.tools == (candidate.contract,)
    assert enabled.candidates[0].activation_status == ActivationStatus.ENABLED
    assert await read_available(case.bundle, case.query) == ()


@pytest.mark.parametrize("change", ["namespace", "endpoint", "configuration", "connector"])
async def test_other_scope_cannot_approve_known_contracts(discovery_runtime_case: RuntimeCase, change: str) -> None:
    case = discovery_runtime_case
    admin = case.bundle.personal_tool_administration
    approved, pending = approved_tool("approved"), approved_tool("pending")
    await discovery(case, (approved, pending)).discover(case.query)
    initial = await admin.review(REVIEW)
    enabled = await admin.activate(_activate(REVIEW, initial.revision, approved))
    review = REVIEW
    if change == "namespace":
        review = REVIEW.model_copy(update={"namespace": "other"})
    elif change == "configuration":
        store = case.bundle.personal_oauth_configurations
        current = await store.get(PersonalOAuthConfigurationQuery(connector_id="personal"))
        await store.replace(ReplacePersonalOAuthConfiguration(
            connector_id="personal", expected_revision=current.policy.revision,
            settings=PersonalOAuthSettings(requested_scopes=("different",), client=current.policy.client),
        ))
    else:
        if change == "connector":
            review = REVIEW.model_copy(update={"connector_id": "other"})
        await case.bundle.definitions.save(SaveConnectorDefinition(definition=OAuthConnectorDefinition(
            connector_id=review.connector_id, display_name="Personal", authorization_mode="personal",
            endpoint_url="https://other.example/mcp" if change == "endpoint" else case.grant.resource,
        )))

    scoped = await admin.review(review)
    if change == "connector":
        assert scoped.candidates == ()
    else:
        candidate, = scoped.candidates
        assert not candidate.available and candidate.activation_status == ActivationStatus.ENABLED
        assert scoped.tools == enabled.tools
    with pytest.raises(PersonalToolPolicyConflict):
        await admin.activate(_activate(review, scoped.revision, pending))
    assert await admin.review(review) == scoped


@pytest.mark.parametrize("cleanup", ["policy", "aggregate"])
async def test_connector_deletion_clears_observations_and_candidates(discovery_runtime_case: RuntimeCase, cleanup: str) -> None:
    case = discovery_runtime_case
    await discovery(case, (approved_tool("read"),)).discover(case.query)
    assert (await case.bundle.personal_tool_administration.review(REVIEW)).candidates
    if cleanup == "aggregate":
        await case.bundle.unit_of_work.delete(DeleteDownstreamConnectorAggregate(connector_id="personal"))
        case = await create_runtime_case_with_cipher(case.database, AuthenticatedTextCipher("runtime-secret"))
    else:
        await case.bundle.personal_tool_policies.delete_connector("personal")
    async with case.database.read_session() as session:
        assert await session.find_many(PERSONAL_TOOL_CATALOGUE_TABLE, Query(NoFilter(), AllFields(), Unordered())) == ()
    assert (await case.bundle.personal_tool_administration.review(REVIEW)).candidates == ()
    assert isinstance((await case.bundle.personal_tool_access.admit_discovery(case.query)).inventory_revision, MissingInventoryRevision)


@pytest.mark.parametrize("corruption", ["ciphertext", "transplanted"])
async def test_bad_catalogue_record_does_not_affect_other_candidates(discovery_runtime_case: RuntimeCase, corruption: str) -> None:
    case = discovery_runtime_case
    await discovery(case, (approved_tool("one"), approved_tool("two"))).discover(case.query)
    async with case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        original, neighbor = await session.find_many(PERSONAL_TOOL_CATALOGUE_TABLE, Query(NoFilter(), AllFields(), Unordered()))
        key = PersonalToolCatalogueKey(**original.model_dump(exclude={"document"}))
        invalid = original.model_copy(update={"document": neighbor.document if corruption == "transplanted" else "invalid"})
        await session.upsert(PERSONAL_TOOL_CATALOGUE_TABLE, UpsertCommand(key=key, row=invalid))
    review = await case.bundle.personal_tool_administration.review(REVIEW)
    assert [item.fingerprint for item in review.candidates] == [neighbor.fingerprint]
