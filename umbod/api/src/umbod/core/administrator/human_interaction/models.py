from dataclasses import dataclass
from enum import Enum


class Requirement(Enum):
    NONE = "none"
    CONFIRMATION = "confirmation"
    CONFIGURATION = "configuration"


class Mechanism(Enum):
    FORM_CONFIRMATION = "form_confirmation"
    EMBEDDED_REVIEW = "embedded_review"
    BROWSER_REVIEW = "browser_review"


@dataclass(frozen=True)
class Eligibility:
    form_confirmation: bool = False
    embedded_review: bool = False
    browser_review: bool = False


@dataclass(frozen=True)
class Direct:
    pass


@dataclass(frozen=True)
class Present:
    mechanism: Mechanism


@dataclass(frozen=True)
class Blocked:
    pass


@dataclass(frozen=True)
class Fresh:
    pass


@dataclass(frozen=True)
class Recovered[T]:
    value: T


@dataclass(frozen=True)
class Started[T]:
    value: T
