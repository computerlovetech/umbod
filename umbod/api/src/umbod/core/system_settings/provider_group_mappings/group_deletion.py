from umbod.core.groups.models import (
    GroupDeletionAllowed,
    GroupDeletionCheckUnavailable,
    GroupDeletionPolicyRejection,
    GroupMapped,
)
from umbod.core.persistence import (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    ReadSession,
)

from ..ports import SettingsNotConfigured
from .store import read_saved_provider_group_mappings


class ProviderMappingGroupDeletionPolicy:
    async def check(
        self, session: ReadSession, group_id: str,
    ) -> GroupDeletionAllowed | GroupDeletionPolicyRejection:
        try:
            mappings = await read_saved_provider_group_mappings(session)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            return GroupDeletionCheckUnavailable()
        if mappings is not SettingsNotConfigured.UNSET and any(
            mapping.group_id == group_id for mapping in mappings
        ):
            return GroupMapped()
        return GroupDeletionAllowed()
