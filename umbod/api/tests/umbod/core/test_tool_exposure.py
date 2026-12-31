import pytest
from pydantic import TypeAdapter, ValidationError

from umbod.core.tool_exposure import (
    ActiveExposure, Exposure, ExposureDecision, ExposureMode, InternalProvider,
    ProviderDefinition, ProviderExposure, ProviderKey, resolve_exposure,
)


@pytest.mark.parametrize(("groups", "forced", "override", "expected"), [
    ((), False, None, ExposureDecision("deferred", "default")),
    (("staff",), False, None, ExposureDecision("deferred", "default")),
    (("dev",), False, None, ExposureDecision("code_mode", "groups")),
    (("dev", "staff"), False, None, ExposureDecision("deferred", "groups")),
    (("dev", "admin"), False, None, ExposureDecision("direct", "groups")),
    (("admin",), False, "deferred", ExposureDecision("deferred", "target")),
    (("admin",), True, "code_mode", ExposureDecision("direct", "enforced_direct")),
])
def test_exposure_provenance_uses_exact_granting_groups(
    groups: tuple[str, ...], forced: bool, override: ActiveExposure, expected: ExposureDecision,
) -> None:
    policy = ProviderExposure(mode="deferred", groups={
        "dev": Exposure(mode="code_mode"),
        "admin": Exposure(mode="direct"),
    })
    assert resolve_exposure(
        policy, frozenset(groups), direct_only=forced, override=override,
    ) == expected


@pytest.mark.parametrize("name", ["unknown", "*", "internal:administrator", "sdk_authoring"])
def test_unknown_providers_cannot_receive_policies(name: str) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(InternalProvider).validate_python(name)
    with pytest.raises(ValidationError):
        TypeAdapter(ProviderKey).validate_python(f"internal:{name}")


@pytest.mark.parametrize("name", ["filesystem", "agent-behaviour", "administrator", "sdk-authoring"])
def test_configurable_providers_keep_their_original_keys(name: str) -> None:
    assert TypeAdapter(InternalProvider).validate_python(name) == name
    key = f"internal:{name}"
    assert TypeAdapter(ProviderKey).validate_python(key) == key


def test_provider_capabilities_restrict_default_and_group_modes() -> None:
    restricted = ProviderDefinition("restricted", "Restricted", ("direct", "deferred"), True)
    no_groups = ProviderDefinition("global", "Global", ("direct", "deferred"), False)
    policy = ProviderExposure(groups={"staff": Exposure(mode="deferred")})
    assert restricted.supports(policy)
    assert not no_groups.supports(policy)
    assert not restricted.supports(ProviderExposure(mode="code_mode"))
    assert not restricted.supports(ProviderExposure(groups={"staff": Exposure(mode="code_mode")}))


@pytest.mark.parametrize("policy", [
    {"discovery": "direct", "code_mode": True, "groups": {}},
    {"mode": "deferred", "code_mode": False},
    {"mode": "hidden"},
    {"mode": "direct", "groups": {"team": {"discovery": "deferred"}}},
    {"mode": "direct", "groups": {"team": {"mode": "direct", "code_mode": True}}},
])
def test_provider_exposure_rejects_legacy_policies(policy: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ProviderExposure.model_validate(policy)


@pytest.mark.parametrize(("mode", "executors"), [
    ("direct", ()),
    ("deferred", ("execute_tool",)),
    ("code_mode", ("execute_code",)),
])
def test_exposure_has_only_its_own_executor(mode: ExposureMode, executors: tuple[str, ...]) -> None:
    exposure = Exposure(mode=mode)
    assert exposure.executors == executors
    assert exposure.searchable is bool(executors)


@pytest.mark.parametrize(("first", "second", "expected"), [
    ("direct", "deferred", "direct"),
    ("direct", "code_mode", "direct"),
    ("deferred", "code_mode", "deferred"),
])
def test_effective_mode_is_independent_of_grant_order(
    first: ExposureMode, second: ExposureMode, expected: ExposureMode,
) -> None:
    for left, right in ((first, second), (second, first)):
        policy = ProviderExposure(mode="direct", groups={"a": Exposure(mode=left), "b": Exposure(mode=right)})
        assert policy.effective(frozenset({"a", "b"})).mode == expected


@pytest.mark.parametrize(("groups", "expected"), [
    ((), "deferred"),
    (("staff",), "deferred"),
    (("developers",), "code_mode"),
    (("developers", "staff"), "deferred"),
    (("developers", "staff", "admins"), "direct"),
])
def test_granting_groups_without_overrides_inherit_provider_mode(
    groups: tuple[str, ...], expected: ExposureMode,
) -> None:
    policy = ProviderExposure(mode="deferred", groups={
        "developers": Exposure(mode="code_mode"),
        "admins": Exposure(mode="direct"),
    })
    assert policy.effective(frozenset(groups)).mode == expected
