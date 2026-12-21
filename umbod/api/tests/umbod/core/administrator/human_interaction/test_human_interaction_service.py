import pytest

from umbod.core.administrator.human_interaction import (
    Blocked,
    Direct,
    EligibilityProbes,
    Fresh,
    HumanInteractionService,
    InteractionLifecycle,
    Mechanism,
    Recovered,
    Requirement,
    Started,
)

pytestmark = pytest.mark.asyncio

FORM = Mechanism.FORM_CONFIRMATION
APP = Mechanism.EMBEDDED_REVIEW
BROWSER = Mechanism.BROWSER_REVIEW


class RecordingLifecycle(InteractionLifecycle[str], EligibilityProbes):
    def __init__(self, attempt: Fresh | Recovered[str], *eligible: Mechanism) -> None:
        self.attempt = attempt
        self.eligible = eligible
        self.events: list[str | Mechanism] = []

    async def recover(self) -> Fresh | Recovered[str]:
        self.events.append("recover")
        return self.attempt

    def form_confirmation(self) -> bool:
        self.events.append("form")
        return FORM in self.eligible

    def embedded_review(self) -> bool:
        self.events.append("app")
        return APP in self.eligible

    def browser_review(self) -> bool:
        self.events.append("browser")
        return BROWSER in self.eligible

    async def start(self, mechanism: Mechanism) -> str:
        self.events.append(mechanism)
        return "pending"


@pytest.mark.parametrize("requirement", list(Requirement))
async def test_existing_attempt_returns_without_checking_eligibility_or_starting(requirement: Requirement) -> None:
    lifecycle = RecordingLifecycle(Recovered("declined"), FORM, APP, BROWSER)

    result = await HumanInteractionService().begin(requirement, lifecycle, lifecycle)

    assert result == Recovered("declined")
    assert lifecycle.events == ["recover"]


async def test_direct_operation_needs_no_evidence_or_delivery() -> None:
    lifecycle = RecordingLifecycle(Fresh())

    result = await HumanInteractionService().begin(Requirement.NONE, lifecycle, lifecycle)

    assert result == Direct()
    assert lifecycle.events == ["recover"]


@pytest.mark.parametrize(
    "requirement,eligible,probes",
    [
        (Requirement.CONFIRMATION, (), ["form", "app", "browser"]),
        (Requirement.CONFIGURATION, (FORM,), ["app", "browser"]),
    ],
)
async def test_ineligible_operation_remains_blocked_without_delivery(
    requirement: Requirement, eligible: tuple[Mechanism, ...], probes: list[str],
) -> None:
    lifecycle = RecordingLifecycle(Fresh(), *eligible)

    result = await HumanInteractionService().begin(requirement, lifecycle, lifecycle)

    assert result == Blocked()
    assert lifecycle.events == ["recover", *probes]


@pytest.mark.parametrize(
    "requirement,eligible,probes,mechanism",
    [
        (Requirement.CONFIRMATION, (FORM, APP, BROWSER), ["form"], FORM),
        (Requirement.CONFIRMATION, (APP, BROWSER), ["form", "app"], APP),
        (Requirement.CONFIRMATION, (BROWSER,), ["form", "app", "browser"], BROWSER),
        (Requirement.CONFIGURATION, (FORM, APP, BROWSER), ["app"], APP),
        (Requirement.CONFIGURATION, (FORM, BROWSER), ["app", "browser"], BROWSER),
    ],
)
async def test_fresh_attempt_stops_probing_at_first_eligible_mechanism(
    requirement: Requirement, eligible: tuple[Mechanism, ...], probes: list[str], mechanism: Mechanism,
) -> None:
    lifecycle = RecordingLifecycle(Fresh(), *eligible)

    result = await HumanInteractionService().begin(requirement, lifecycle, lifecycle)

    assert result == Started("pending")
    assert lifecycle.events == ["recover", *probes, mechanism]


async def test_failed_recovery_does_not_begin_a_new_attempt() -> None:
    class FailedRecovery(RecordingLifecycle):
        async def recover(self) -> Fresh | Recovered[str]:
            await super().recover()
            raise ValueError("invalid attempt")

    lifecycle = FailedRecovery(Fresh(), FORM, APP, BROWSER)

    with pytest.raises(ValueError, match="invalid attempt"):
        await HumanInteractionService().begin(Requirement.CONFIRMATION, lifecycle, lifecycle)

    assert lifecycle.events == ["recover"]


async def test_failed_preflight_does_not_start_delivery() -> None:
    class FailedPreflight(RecordingLifecycle):
        def form_confirmation(self) -> bool:
            super().form_confirmation()
            raise PermissionError("access revoked")

    lifecycle = FailedPreflight(Fresh(), APP, BROWSER)

    with pytest.raises(PermissionError, match="access revoked"):
        await HumanInteractionService().begin(Requirement.CONFIRMATION, lifecycle, lifecycle)

    assert lifecycle.events == ["recover", "form"]


async def test_uncertain_delivery_does_not_retry_or_switch_mechanisms() -> None:
    class FailedDelivery(RecordingLifecycle):
        async def start(self, mechanism: Mechanism) -> str:
            await super().start(mechanism)
            raise TimeoutError("delivery uncertain")

    lifecycle = FailedDelivery(Fresh(), FORM, APP, BROWSER)

    with pytest.raises(TimeoutError, match="delivery uncertain"):
        await HumanInteractionService().begin(Requirement.CONFIRMATION, lifecycle, lifecycle)

    assert lifecycle.events == ["recover", "form", FORM]
