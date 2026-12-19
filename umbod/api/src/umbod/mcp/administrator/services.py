from dataclasses import dataclass

from umbod.core.administrator import AdministratorChanges, AdministratorDiscovery, AdministratorInspection

from umbod.core.administrator.connector_deletion import ConnectorDeletion

from .confirmation import AdministratorConfirmation
from .downstream import DownstreamOperations
from .group_operations import AdministratorGroupOperations
from .internal_exposure import InternalExposureOperations
from .personal_tools import PersonalToolOperations
from .portable import PortableOperations
from .publication import PublicationOperations


@dataclass(frozen=True, slots=True)
class AdministratorServices:
    discovery: AdministratorDiscovery
    inspection: AdministratorInspection
    changes: AdministratorChanges
    groups: AdministratorGroupOperations
    membership_claim: str
    portable: PortableOperations
    personal: PersonalToolOperations
    internal: InternalExposureOperations
    publication: PublicationOperations
    downstream: DownstreamOperations
    deletion: ConnectorDeletion
    confirmation: AdministratorConfirmation
