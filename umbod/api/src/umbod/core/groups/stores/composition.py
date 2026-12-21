from umbod.core.persistence import Database, DatabaseSession
from umbod.core.group_grants.group_usage import ExplicitGrantGroupUsage
from umbod.core.groups.ports import GroupUsage
from umbod.core.groups.service import GroupManagementService
from umbod.core.filesystem.stores.group_usage import FilesystemGroupUsage
from umbod.core.permissions.stores.group_usage import PermissionGroupUsage
from umbod.core.skills.grant_usage import SkillGrantGroupUsage
from umbod.core.system_settings.provider_group_mappings.group_deletion import (
    ProviderMappingGroupDeletionPolicy,
)
from .service import DatabaseGroupCatalogue, DatabaseGroupCatalogueSession


class SharedGroupUsage:
    def __init__(self, usages: tuple[GroupUsage, ...]) -> None:
        self._usages = usages

    async def is_in_use(self, group_id: str) -> bool:
        for usage in self._usages:
            if await usage.is_in_use(group_id):
                return True
        return False


def shared_group_usage(session: DatabaseSession) -> GroupUsage:
    return SharedGroupUsage(
        (
            PermissionGroupUsage(session),
            FilesystemGroupUsage(session),
            SkillGrantGroupUsage(session),
            ExplicitGrantGroupUsage(session),
        )
    )


def group_catalogue_session(session: DatabaseSession) -> DatabaseGroupCatalogueSession:
    return DatabaseGroupCatalogueSession(session, shared_group_usage(session), ProviderMappingGroupDeletionPolicy())


def create_group_catalogue(database: Database) -> DatabaseGroupCatalogue:
    return DatabaseGroupCatalogue(database, group_catalogue_session)


def create_group_management(database: Database) -> GroupManagementService:
    return GroupManagementService(create_group_catalogue(database))
