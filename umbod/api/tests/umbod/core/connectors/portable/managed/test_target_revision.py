from dataclasses import dataclass

from umbod_sdk.connectors.api.targets import TargetKindId, TargetRef

from umbod.core.connectors.portable.managed.target_revision import TargetRevisionPolicy


@dataclass(frozen=True)
class _Lookup:
    target_id: str
    description: str
    edition: int


def _retain(before: _Lookup, after: _Lookup, installed: int) -> bool:
    return before.edition == after.edition == installed


def _validate(target: _Lookup, replacement: str) -> bool:
    return replacement == f"edition-{target.edition}"


def test_lookup_policy_classifies_bindings_and_requires_only_exact_replacements() -> None:
    kind = TargetKindId("lookup")
    policy = TargetRevisionPolicy(kind, _retain, _validate)
    baseline = tuple(_Lookup(key, "Original", 1) for key in ("removed", "same", "changed", "missing"))
    candidate = (
        _Lookup("same", "Renamed", 1), _Lookup("added", "New", 2),
        _Lookup("missing", "Missing", 1), _Lookup("changed", "Updated", 3),
    )
    plan = policy.plan(baseline, candidate, {"removed": 1, "same": 1, "changed": 1, "added": 2})
    assert [(change.ref, change.action) for change in plan.changes] == [
        (TargetRef(kind, "added"), "configure"),
        (TargetRef(kind, "changed"), "configure"),
        (TargetRef(kind, "missing"), "configure"),
        (TargetRef(kind, "removed"), "remove"),
        (TargetRef(kind, "same"), "retain"),
    ]
    assert plan.retained == {"same"}
    required = {"changed": "edition-3", "missing": "edition-1", "added": "edition-2"}
    assert plan.accepts(required)
    assert not plan.accepts({})
    assert not plan.accepts({**required, "changed": "edition-1"})
    assert not plan.accepts({**required, "same": "edition-1"})
    assert not plan.accepts({**required, "removed": "edition-1"})


def test_same_identifier_in_distinct_target_kinds_has_independent_decisions() -> None:
    targets = (_Lookup("shared", "Index", 2),)
    current = TargetRevisionPolicy(TargetKindId("current"), _retain, _validate).plan(targets, targets, {"shared": 2})
    stale = TargetRevisionPolicy(TargetKindId("stale"), _retain, _validate).plan(targets, targets, {"shared": 1})
    assert current.changes[0].ref != stale.changes[0].ref
    assert current.accepts({}) and not stale.accepts({})
    assert stale.accepts({"shared": "edition-2"})
