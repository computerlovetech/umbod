import pytest

from umbod.core.administrator.human_interaction import (
    Blocked,
    Direct,
    Eligibility,
    Fresh,
    HumanInteractionService,
    InteractionLifecycle,
    Mechanism,
    Recovered,
    Requirement,
    Started,
)

pytestmark = pytest.mark.asyncio


class RecordingLifecycle(InteractionLifecycle[str]):
    def __init__(self, attempt: Fresh | Recovered[str], evidence: Eligibility) -> None:
        self.attempt = attempt
        self.evidence = evidence
        self.events: list[str | Mechanism] = []

    async def recover(self) -> Fresh | Recovered[str]:
        self.events.append("recover")
        return self.attempt

    def eligibility(self) -> Eligibility:
        self.events.append("eligibility")
        return self.evidence

    async def start(self, mechanism: Mechanism) -> str:
        self.events.append(mechanism)
        return "pending"


@pytest.mark.parametrize("requirement", list(Requirement))
async def test_existing_attempt_returns_without_checking_eligibility_or_starting(requirement: Requirement) -> None:
    lifecycle = RecordingLifecycle(Recovered("declined"), Eligibility(True, True, True))

    result = await HumanInteractionService().begin(requirement, lifecycle, lifecycle.eligibility)

    assert result == Recovered("declined")
    assert lifecycle.events == ["recover"]


async def test_direct_operation_needs_no_evidence_or_delivery() -> None:
    lifecycle = RecordingLifecycle(Fresh(), Eligibility())

    result = await HumanInteractionService().begin(Requirement.NONE, lifecycle, lifecycle.eligibility)

    assert result == Direct()
    assert lifecycle.events == ["recover"]


async def test_ineligible_operation_remains_blocked_without_delivery() -> None:
    lifecycle = RecordingLifecycle(Fresh(), Eligibility(form_confirmation=True))

    result = await HumanInteractionService().begin(Requirement.CONFIGURATION, lifecycle, lifecycle.eligibility)

    assert result == Blocked()
    assert lifecycle.events == ["recover", "eligibility"]


@pytest.mark.parametrize(
    "requirement,mechanism",
    [
        (Requirement.CONFIRMATION, Mechanism.FORM_CONFIRMATION),
        (Requirement.CONFIGURATION, Mechanism.EMBEDDED_REVIEW),
    ],
)
async def test_fresh_attempt_starts_only_selected_mechanism(requirement: Requirement, mechanism: Mechanism) -> None:
    lifecycle = RecordingLifecycle(Fresh(), Eligibility(True, True, True))

    result = await HumanInteractionService().begin(requirement, lifecycle, lifecycle.eligibility)

    assert result == Started("pending")
    assert lifecycle.events == ["recover", "eligibility", mechanism]


async def test_failed_recovery_does_not_begin_a_new_attempt() -> None:
    class FailedRecovery(RecordingLifecycle):
        async def recover(self) -> Fresh | Recovered[str]:
            await super().recover()
            raise ValueError("invalid attempt")

    lifecycle = FailedRecovery(Fresh(), Eligibility(True, True, True))

    with pytest.raises(ValueError, match="invalid attempt"):
        await HumanInteractionService().begin(Requirement.CONFIRMATION, lifecycle, lifecycle.eligibility)

    assert lifecycle.events == ["recover"]


async def test_failed_preflight_does_not_start_delivery() -> None:
    lifecycle = RecordingLifecycle(Fresh(), Eligibility(True, True, True))

    def failed_preflight() -> Eligibility:
        raise PermissionError("access revoked")

    with pytest.raises(PermissionError, match="access revoked"):
        await HumanInteractionService().begin(Requirement.CONFIRMATION, lifecycle, failed_preflight)

    assert lifecycle.events == ["recover"]


async def test_uncertain_delivery_does_not_retry_or_switch_mechanisms() -> None:
    class FailedDelivery(RecordingLifecycle):
        async def start(self, mechanism: Mechanism) -> str:
            await super().start(mechanism)
            raise TimeoutError("delivery uncertain")

    lifecycle = FailedDelivery(Fresh(), Eligibility(True, True, True))

    with pytest.raises(TimeoutError, match="delivery uncertain"):
        await HumanInteractionService().begin(Requirement.CONFIRMATION, lifecycle, lifecycle.eligibility)

    assert lifecycle.events == ["recover", "eligibility", Mechanism.FORM_CONFIRMATION]
