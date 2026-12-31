import json
from uuid import UUID

from pydantic import ConfigDict

from umbod.core.group_grants.store import canonical_resource_key
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.skills.grants import SkillResource
from umbod.core.skills.models import SkillName
from umbod.proxies import Model

from .grant_targets import LEGACY_KEYS, GrantRows, HexId, StoredRows, _unique_fields

LEGACY_SKILLS = "skill_group_grants"
LEGACY_SKILL_KEY = ("source_id", "skill_name", "group_instance_id")
RETIRED_GRANT_TABLES = frozenset((*LEGACY_KEYS, LEGACY_SKILLS))


class _LegacyGrant(Model):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    group_instance_id: HexId
    instance_id: HexId
    source_id: str
    skill_name: SkillName

    def row(self) -> tuple[str, ...]:
        source_id = UUID(self.source_id)
        if (
            self.group_instance_id != self.instance_id
            or str(source_id) != self.source_id
        ):
            raise ValueError("Invalid skill grant identity")
        key = canonical_resource_key(
            SkillResource(kind="skill", source_id=source_id, name=self.skill_name)
        )
        return "group", self.instance_id, "skill", key, "use"


class _PublishedSkill(Model):
    name: SkillName


class _Snapshot(Model):
    skills: list[_PublishedSkill]


class _Publication(Model):
    model_config = ConfigDict(strict=True)

    source_id: str
    snapshot: str

    def names(self) -> set[str]:
        document = json.loads(self.snapshot, object_pairs_hook=_unique_fields)
        skills = _Snapshot.model_validate(document).skills
        names = {skill.name for skill in skills}
        if len(names) != len(skills):
            raise ValueError("Ambiguous published skill")
        return names


def upgraded_skill_grants(legacy: StoredRows, publications: StoredRows) -> GrantRows:
    try:
        published: dict[str, set[str]] = {}
        for record in publications:
            publication = _Publication.model_validate(record)
            if publication.source_id in published:
                raise ValueError("Ambiguous skill publication")
            published[publication.source_id] = publication.names()
        rows: GrantRows = []
        for record in legacy:
            grant = _LegacyGrant.model_validate(record)
            if grant.skill_name not in published[grant.source_id]:
                raise ValueError("Missing published skill")
            rows.append(grant.row())
        return rows
    except ValueError, KeyError, TypeError, RecursionError:
        raise PersistenceStartupError(
            "Invalid legacy skill grant identity or publication"
        ) from None


def verify_skill_grants(expected: GrantRows, actual: GrantRows) -> None:
    if len(actual) != len(expected) or set(actual) != set(expected):
        raise PersistenceStartupError(
            "Conflicting or incomplete skill grants or domain opt-ins"
        )
