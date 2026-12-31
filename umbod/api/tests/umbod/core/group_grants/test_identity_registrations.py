from dataclasses import replace
from uuid import uuid4

import pytest

from tests.umbod.core.permissions.connector_grants.service_target import ServiceAdapter
from umbod.core.group_grants.registry import (
    DEFAULT_IDENTITIES,
    DEFAULT_TARGET_REGISTRY,
    BearerBinding,
    GrantTargetNotFound,
    IdentityRegistration,
    IdentityRegistrations,
)


@pytest.fixture
def agent_binding() -> BearerBinding:
    agent = next(entry for entry in DEFAULT_IDENTITIES.entries if entry.target.kind == "agent")
    assert agent.bearer is not None
    return agent.bearer


def test_an_extended_application_does_not_change_default_recognition_or_target_resolution(
    agent_binding: BearerBinding,
) -> None:
    target = ServiceAdapter().registration()
    binding = replace(
        agent_binding, source="other", recognizes=lambda token: token.startswith("other-"), legacy_client_id=False,
    )
    extended = IdentityRegistrations((*DEFAULT_IDENTITIES.entries, IdentityRegistration(target, binding)))
    target_id = uuid4().hex
    recipient = extended.registry.target(target.kind, target_id)
    assert extended.registry.adapter(recipient) == target
    assert extended.reserved("other-invalid")
    assert not DEFAULT_IDENTITIES.reserved("other-invalid")
    assert DEFAULT_IDENTITIES.registry is DEFAULT_TARGET_REGISTRY
    with pytest.raises(GrantTargetNotFound):
        DEFAULT_TARGET_REGISTRY.target(target.kind, target_id)


def test_bearer_binding_requires_a_verifier_and_legacy_attribution_is_not_transferable(
    agent_binding: BearerBinding,
) -> None:
    target = ServiceAdapter().registration()
    with pytest.raises(ValueError, match="requires a target verifier"):
        IdentityRegistration(replace(target, verify=None), agent_binding)
    with pytest.raises(ValueError, match="legacy client attribution"):
        IdentityRegistrations((IdentityRegistration(target, agent_binding),))


def test_a_failed_recognizer_reserves_credentials_instead_of_falling_through(
    agent_binding: BearerBinding,
) -> None:
    def unavailable(token: str) -> bool:
        raise RuntimeError("unavailable")

    binding = replace(agent_binding, recognizes=unavailable, legacy_client_id=False)
    identities = IdentityRegistrations((IdentityRegistration(ServiceAdapter().registration(), binding),))
    assert identities.reserved("unclassified")
