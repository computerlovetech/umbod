from typing import Annotated

from pydantic import Field, model_validator

from umbod.core.activation.domain import ActivationStatus
from umbod.core.capabilities.tools.names import PublicToolIdentity

from ...models import DiscoveredTool, DomainModel
from .contract_validation import contract_fingerprint
from .models import PersonalToolPolicy, PersonalToolPolicyConflict, UnconfiguredPersonalToolPolicy

Fingerprint = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]


class PersonalToolCandidate(DomainModel):
    contract: DiscoveredTool
    fingerprint: Fingerprint
    available: bool
    activation_status: ActivationStatus


class ConfiguredTools(PersonalToolPolicy):
    candidates: tuple[PersonalToolCandidate, ...]


class UnconfiguredTools(UnconfiguredPersonalToolPolicy):
    candidates: tuple[PersonalToolCandidate, ...]


type PersonalTools = ConfiguredTools | UnconfiguredTools


class PersonalToolActivation(DomainModel):
    capability_key: str = Field(min_length=1, max_length=128)
    fingerprint: Fingerprint
    activation_status: ActivationStatus


class PersonalToolReview(DomainModel):
    connector_id: str = Field(min_length=1)
    namespace: str = Field(min_length=1)


class ActivatePersonalTools(PersonalToolReview):
    expected_revision: str = Field(min_length=1, max_length=128)
    operations: tuple[PersonalToolActivation, ...] = Field(min_length=1, max_length=256)
    native_identities: tuple[PublicToolIdentity, ...]

    @model_validator(mode="after")
    def unique_targets(self) -> "ActivatePersonalTools":
        if len({op.capability_key for op in self.operations}) != len(self.operations):
            raise ValueError("Duplicate activation target")
        return self

    def select(self, current: PersonalTools) -> tuple[DiscoveredTool, ...]:
        if self.expected_revision != current.revision:
            raise PersonalToolPolicyConflict("Personal tool policy revision conflict")
        selected = {tool.identity.downstream_name: tool for tool in current.tools}
        candidates = {(item.contract.identity.downstream_name, item.fingerprint): item for item in current.candidates}
        for op in self.operations:
            key = op.capability_key
            candidate = candidates.get((key, op.fingerprint))
            if candidate is None:
                raise PersonalToolPolicyConflict("Unknown personal tool revision")
            approved = key in selected and contract_fingerprint(selected[key]) == op.fingerprint
            if op.activation_status == ActivationStatus.DISABLED:
                if not approved:
                    raise PersonalToolPolicyConflict("Personal tool revision not approved")
            elif not approved:
                if not candidate.available:
                    raise PersonalToolPolicyConflict("Personal tool revision unavailable")
                selected[key] = candidate.contract
        return tuple(selected.values())


def personal_tools(
    policy: PersonalToolPolicy | UnconfiguredPersonalToolPolicy,
    available: dict[str, DiscoveredTool],
    statuses: dict[str, ActivationStatus],
) -> PersonalTools:
    approved = {contract_fingerprint(tool): tool for tool in policy.tools}
    contracts = available | approved
    candidates = tuple(
        PersonalToolCandidate(
            contract=contracts[fingerprint], fingerprint=fingerprint,
            available=fingerprint in available,
            activation_status=statuses.get(contracts[fingerprint].identity.downstream_name, ActivationStatus.DISABLED)
            if fingerprint in approved else ActivationStatus.DISABLED,
        )
        for fingerprint in sorted(contracts, key=lambda fp: (contracts[fp].identity.downstream_name, fp))
    )
    if isinstance(policy, PersonalToolPolicy):
        return ConfiguredTools(**policy.model_dump(), candidates=candidates)
    return UnconfiguredTools(**policy.model_dump(), candidates=candidates)
