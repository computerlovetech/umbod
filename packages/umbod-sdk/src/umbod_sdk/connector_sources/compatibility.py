from collections.abc import Sequence

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version


def sdk_requirement(requirements: Sequence[str]) -> Requirement:
    expected = "Declare exactly one unconditional umbod-sdk runtime dependency and no others"
    if len(requirements) != 1 or not isinstance(requirements[0], str):
        raise ValueError(expected)
    try:
        requirement = Requirement(requirements[0])
    except InvalidRequirement:
        raise ValueError("Malformed dependency; use a constrained umbod-sdk requirement") from None
    if canonicalize_name(requirement.name) != "umbod-sdk":
        raise ValueError(expected)
    if requirement.url:
        raise ValueError("A direct URL is unsupported for umbod-sdk")
    if requirement.marker:
        raise ValueError("A conditional requirement is unsupported for umbod-sdk")
    if requirement.extras:
        raise ValueError("SDK extras are unsupported")
    if not requirement.specifier:
        raise ValueError("umbod-sdk needs a version specifier")
    return requirement


def validate_dependencies(requirements: Sequence[str], sdk_version: str) -> None:
    requirement = sdk_requirement(requirements)
    try:
        version = Version(sdk_version)
    except InvalidVersion:
        raise ValueError("Invalid SDK version") from None
    if not requirement.specifier.contains(version, prereleases=True):
        raise ValueError(f"{requirement} does not accept SDK {version}; review the declared requirement")
