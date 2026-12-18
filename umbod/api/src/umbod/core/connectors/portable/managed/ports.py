from collections.abc import Mapping
from enum import Enum, auto
from typing import Protocol
from uuid import UUID

from .catalog_models import (
    ConfigurationReplacementResult,
    ManagedConnectorConfiguration,
    ManagedConnectorSummary,
    ManagedPermissionTarget,
    ManagedToolInventory,
)

from ..drafts import DraftReceipt
from .models import ManagedConnectorReceipt, PortableConnectorSubmission


class ManagedSubmissionMissing(Enum):
    NOT_SUBMITTED = auto()


class ManagedSubmissionConflict(Enum):
    DIFFERENT_REVISION = auto()


type ManagedSubmissionWriteResult = ManagedConnectorReceipt | ManagedSubmissionConflict
type ManagedSubmissionLookupResult = ManagedSubmissionWriteResult | ManagedSubmissionMissing


class ManagedSubmissionLookupUnavailable(Exception):
    pass


class ManagedSubmissionWriteUnconfirmed(Exception):
    pass


class ManagedConnectorNotFound(Exception):
    pass


class ManagedCatalogUnavailable(Exception):
    pass


class ManagedConfigurationWriteUnconfirmed(Exception):
    pass


class ManagedConnectorDeletionResult(Enum):
    DELETED = auto()
    HAS_GRANTS = auto()


class ManagedConnectorDeletionUnconfirmed(Exception):
    pass


class ManagedConnectorDeletion(Protocol):
    async def delete(self, connector_id: UUID) -> ManagedConnectorDeletionResult: ...


class ManagedConnectorCatalogStore(Protocol):
    async def list_connectors(self) -> tuple[ManagedConnectorSummary, ...]: ...

    async def read_summary(self, connector_id: UUID) -> ManagedConnectorSummary: ...

    async def require_connector(self, connector_id: UUID) -> None: ...

    async def read_configuration(self, connector_id: UUID) -> ManagedConnectorConfiguration: ...

    async def read_active_revision_id(self, connector_id: UUID) -> UUID: ...

    async def replace_configuration(
        self, connector_id: UUID, values: Mapping[str, object],
    ) -> ConfigurationReplacementResult: ...

    async def replace_if_current(
        self, connector_id: UUID, values: Mapping[str, object], *, expected_revision: str,
    ) -> ConfigurationReplacementResult: ...

    async def read_tool_inventory(self, connector_id: UUID) -> ManagedToolInventory: ...


class ManagedPermissionTargetReader(Protocol):
    async def list_permission_targets(self) -> tuple[ManagedPermissionTarget, ...]: ...

    async def read_permission_target(self, connector_id: UUID) -> ManagedPermissionTarget: ...


class ManagedConnectorStore(Protocol):
    async def find_submission(self, revision: DraftReceipt) -> ManagedSubmissionLookupResult: ...

    async def submit(self, submission: PortableConnectorSubmission) -> ManagedSubmissionWriteResult: ...
