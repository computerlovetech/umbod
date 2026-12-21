from dataclasses import dataclass
from typing import cast

import pytest

from umbod.core.administrator.human_interaction import (
    Blocked,
    Direct,
    EligibilityProbes,
    Mechanism,
    Present,
    Requirement,
    select,
)


@dataclass(frozen=True)
class Support(EligibilityProbes):
    form: bool
    embedded: bool
    browser: bool

    def form_confirmation(self) -> bool:
        return self.form

    def embedded_review(self) -> bool:
        return self.embedded

    def browser_review(self) -> bool:
        return self.browser


FORM = Present(Mechanism.FORM_CONFIRMATION)
APP = Present(Mechanism.EMBEDDED_REVIEW)
BROWSER = Present(Mechanism.BROWSER_REVIEW)


@pytest.mark.parametrize("requirement", list(Requirement))
@pytest.mark.parametrize(
    "eligibility,confirmation,configuration",
    [
        (Support(False, False, False), Blocked(), Blocked()),
        (Support(False, False, True), BROWSER, BROWSER),
        (Support(False, True, False), APP, APP),
        (Support(False, True, True), APP, APP),
        (Support(True, False, False), FORM, Blocked()),
        (Support(True, False, True), FORM, BROWSER),
        (Support(True, True, False), FORM, APP),
        (Support(True, True, True), FORM, APP),
    ],
)
def test_selects_first_secure_mechanism_for_full_requirement(
    requirement: Requirement,
    eligibility: EligibilityProbes,
    confirmation: Present | Blocked,
    configuration: Present | Blocked,
) -> None:
    expected = {
        Requirement.NONE: Direct(),
        Requirement.CONFIRMATION: confirmation,
        Requirement.CONFIGURATION: configuration,
    }

    assert select(requirement, eligibility) == expected[requirement]


@pytest.mark.parametrize("unknown", ["none", "confirmation", "future"])
def test_unrecognized_requirement_blocks_even_with_every_mechanism(unknown: str) -> None:
    assert select(cast(Requirement, unknown), Support(True, True, True)) == Blocked()


@pytest.mark.parametrize("unknown", [None, "true", 1])
def test_only_explicit_true_establishes_eligibility(unknown: object) -> None:
    evidence = cast(bool, unknown)

    assert select(Requirement.CONFIRMATION, Support(evidence, evidence, evidence)) == Blocked()
