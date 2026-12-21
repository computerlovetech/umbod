from typing import cast

import pytest

from umbod.core.administrator.human_interaction import (
    Blocked,
    Direct,
    Eligibility,
    Mechanism,
    Present,
    Requirement,
    select,
)

FORM = Present(Mechanism.FORM_CONFIRMATION)
APP = Present(Mechanism.EMBEDDED_REVIEW)
BROWSER = Present(Mechanism.BROWSER_REVIEW)


@pytest.mark.parametrize("requirement", list(Requirement))
@pytest.mark.parametrize(
    "eligibility,confirmation,configuration",
    [
        (Eligibility(), Blocked(), Blocked()),
        (Eligibility(False, False, True), BROWSER, BROWSER),
        (Eligibility(False, True, False), APP, APP),
        (Eligibility(False, True, True), APP, APP),
        (Eligibility(True, False, False), FORM, Blocked()),
        (Eligibility(True, False, True), FORM, BROWSER),
        (Eligibility(True, True, False), FORM, APP),
        (Eligibility(True, True, True), FORM, APP),
    ],
)
def test_selects_first_secure_mechanism_for_full_requirement(
    requirement: Requirement,
    eligibility: Eligibility,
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
    assert select(cast(Requirement, unknown), Eligibility(True, True, True)) == Blocked()


@pytest.mark.parametrize("unknown", [None, "true", 1])
def test_only_explicit_true_establishes_eligibility(unknown: object) -> None:
    evidence = cast(bool, unknown)

    assert select(Requirement.CONFIRMATION, Eligibility(evidence, evidence, evidence)) == Blocked()
