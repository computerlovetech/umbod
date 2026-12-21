from .models import Blocked, Direct, Mechanism, Present, Requirement
from .ports import EligibilityProbes


def select(requirement: Requirement, probes: EligibilityProbes) -> Direct | Present | Blocked:
    if requirement is Requirement.NONE:
        return Direct()
    if requirement is Requirement.CONFIRMATION:
        if probes.form_confirmation() is True:
            return Present(Mechanism.FORM_CONFIRMATION)
    elif requirement is not Requirement.CONFIGURATION:
        return Blocked()
    if probes.embedded_review() is True:
        return Present(Mechanism.EMBEDDED_REVIEW)
    if probes.browser_review() is True:
        return Present(Mechanism.BROWSER_REVIEW)
    return Blocked()
