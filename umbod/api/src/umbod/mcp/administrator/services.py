from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from umbod.core.administrator import AdministratorChanges, AdministratorDiscovery, AdministratorInspection

from umbod.core.administrator.connector_deletion import ConnectorDeletion
from umbod.core.administrator.deletion_reviews import DeletionReviews
from umbod.core.administrator.human_interaction import HumanInteractionService

from umbod.core.connectors.portable.managed.binding_management import BindingManagement
from umbod.core.connectors.portable.managed.http_binding_management import HttpBindingMetadata as BindingMetadata

from umbod.core.skills.github_app_connections import GitHubAppConnection, GitHubAppConnectionFailure
from umbod.mcp.connector_setup import ConnectorSetup

from .confirmation import AdministratorConfirmation
from .downstream import DownstreamOperations
from .grants import AdministratorGrantOperations
from .namespace_deletion import AdministratorNamespaceDeletion
from .group_operations import AdministratorGroupOperations
from .internal_exposure import InternalExposureOperations
from .personal_tools import PersonalToolOperations
from .portable import PortableOperations
from .provider_group_mappings import AdministratorProviderGroupMappings
from .publication import PublicationOperations
from .review_delivery import ReviewDelivery
from .skill_sources import SkillSourceOperations


type ListGitHubAppConnections = Callable[[], Awaitable[tuple[GitHubAppConnection, ...] | GitHubAppConnectionFailure]]


@dataclass(frozen=True, slots=True)
class ConnectorDeletionServices:
    connectors: ConnectorDeletion
    confirmation: AdministratorConfirmation
    reviews: DeletionReviews
    interactions: HumanInteractionService
    delivery: ReviewDelivery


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
    deletion: ConnectorDeletionServices
    setup: ConnectorSetup
    bindings: BindingManagement[BindingMetadata]
    confirmation: AdministratorConfirmation
    grants: AdministratorGrantOperations
    provider_group_mappings: AdministratorProviderGroupMappings
    namespace_deletion: AdministratorNamespaceDeletion
    skill_sources: SkillSourceOperations
    list_github_app_connections: ListGitHubAppConnections
