import json
from hashlib import sha256

from ..models import SettingsSource
from ..ports import SettingsNotConfigured
from .models import (
    EditProviderGroupMappings,
    EffectiveProviderGroupMappings,
    InvalidProviderGroupMappingsEdit,
    ProviderGroupMappings,
    ProviderGroupMappingsChange,
    ProviderGroupMappingsRevision,
    ProviderGroupMappingsRevisionConflict,
    ProviderGroupMappingsUpdateResult,
    SetProviderGroupMappings,
    UnregisteredMappingGroups,
)


def snapshot(saved: ProviderGroupMappings | SettingsNotConfigured) -> EffectiveProviderGroupMappings:
    if saved is SettingsNotConfigured.UNSET:
        source, mappings = SettingsSource.BUILT_IN_DEFAULT, ()
    else:
        source, mappings = SettingsSource.ADMIN_OVERRIDE, saved
    content = json.dumps(
        {"source": source.value, "mappings": [pair.model_dump() for pair in mappings]},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return EffectiveProviderGroupMappings(
        source=source, mappings=mappings, revision=sha256(content.encode("utf-8")).hexdigest()
    )


def check_revision(
    current: EffectiveProviderGroupMappings, expected: ProviderGroupMappingsRevision
) -> EffectiveProviderGroupMappings | ProviderGroupMappingsRevisionConflict:
    if current.revision != expected:
        return ProviderGroupMappingsRevisionConflict()
    return current


def _edit(
    current: ProviderGroupMappings, command: EditProviderGroupMappings
) -> ProviderGroupMappings | InvalidProviderGroupMappingsEdit:
    existing = set(current)
    duplicates = tuple(i for i, pair in enumerate(command.add) if pair in existing)
    if duplicates:
        return InvalidProviderGroupMappingsEdit("add", duplicates, "already_mapped")
    missing = tuple(i for i, pair in enumerate(command.remove) if pair not in existing)
    if missing:
        return InvalidProviderGroupMappingsEdit("remove", missing, "not_mapped")
    removed = set(command.remove)
    return tuple(pair for pair in current if pair not in removed) + command.add


def apply_change(
    current: ProviderGroupMappings, command: ProviderGroupMappingsChange, registered: frozenset[str]
) -> ProviderGroupMappingsUpdateResult:
    if isinstance(command, SetProviderGroupMappings):
        mappings = command.mappings
    else:
        mappings = _edit(current, command)
        if isinstance(mappings, InvalidProviderGroupMappingsEdit):
            return mappings
    unknown = {pair for pair in mappings if pair.group_id not in registered}
    if not unknown:
        return snapshot(mappings)
    if isinstance(command, EditProviderGroupMappings):
        additions = tuple(i for i, pair in enumerate(command.add) if pair in unknown)
        if additions:
            return UnregisteredMappingGroups(additions, "add")
        mappings = current
    return UnregisteredMappingGroups(tuple(i for i, pair in enumerate(mappings) if pair in unknown), "mappings")
