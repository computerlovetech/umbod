from collections.abc import Callable
from datetime import datetime
from types import MappingProxyType

from umbod.core.persistence import Database

from ..managed.binding_registry import BINDING_STORES
from .http import HttpBindings, http_setup
from .models import BindingInput, TargetProposal, TargetReview
from .schema import PendingTarget
from .service import PortableSetupService
from .targets import SetupTargets


SETUP_INSPECTIONS = MappingProxyType({store.declarations.key.kind: store.credentials.target_ids for store in BINDING_STORES})


def create_portable_setup(database: Database, store: HttpBindings, *, clock: Callable[[], datetime]) -> PortableSetupService:
    targets = SetupTargets[TargetProposal, PendingTarget, TargetReview, BindingInput](http_setup(store))
    if targets.kinds != SETUP_INSPECTIONS.keys():
        raise ValueError("Missing portable target setup strategy")
    return PortableSetupService(database, targets, clock=clock)
