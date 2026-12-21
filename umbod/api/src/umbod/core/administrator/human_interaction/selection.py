from .models import Blocked, Direct, Eligibility, Mechanism, Present, Requirement


def select(requirement: Requirement, eligibility: Eligibility) -> Direct | Present | Blocked:
    if requirement is Requirement.NONE:
        return Direct()
    if requirement is Requirement.CONFIRMATION:
        if eligibility.form_confirmation is True:
            return Present(Mechanism.FORM_CONFIRMATION)
    elif requirement is not Requirement.CONFIGURATION:
        return Blocked()
    if eligibility.embedded_review is True:
        return Present(Mechanism.EMBEDDED_REVIEW)
    if eligibility.browser_review is True:
        return Present(Mechanism.BROWSER_REVIEW)
    return Blocked()
