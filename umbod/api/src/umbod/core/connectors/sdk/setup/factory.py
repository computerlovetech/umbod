from collections.abc import Awaitable, Callable
from datetime import datetime
from types import MappingProxyType

from umbod.core.persistence import Database

from ..managed.binding_registry import BINDING_STORES
from ..managed import factory as managed
from ..managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from .http import http_setup
from .models import BindingInput, TargetProposal, TargetReview
from .schema import PendingTarget
from .service import SdkSetupService
from .targets import SetupTargets


SETUP_INSPECTIONS = MappingProxyType({store.declarations.key.kind: store.credentials.target_ids for store in BINDING_STORES})


def create_sdk_setup(database: Database, store: DatabaseSdkHttpAuthenticationStore, *, clock: Callable[[], datetime]) -> SdkSetupService:
    async def preauthorized() -> bool:
        return True

    return create_authorized_sdk_setup(database, store, clock=clock, authoring=preauthorized)


def create_authorized_sdk_setup(
    database: Database, store: DatabaseSdkHttpAuthenticationStore, *, clock: Callable[[], datetime], authoring: Callable[[], Awaitable[bool]],
) -> SdkSetupService:
    targets = SetupTargets[TargetProposal, PendingTarget, TargetReview, BindingInput](http_setup(store))
    if targets.kinds != SETUP_INSPECTIONS.keys():
        raise ValueError("Missing SDK target setup strategy")
    return SdkSetupService(database, targets, managed.create_target_readiness(database, store), clock=clock, authoring=authoring)
