from collections.abc import Callable
from datetime import datetime
from types import MappingProxyType

from umbod.core.persistence import Database

from ..managed.http_binding_store import HTTP_BINDINGS
from ..managed.http_inventory import HTTP_INVENTORY
from ..managed.inventory_registry import MANAGED_TARGETS
from .http import HttpBindings, http_setup
from .models import BindingInput, TargetProposal, TargetReview
from .schema import PendingTarget
from .service import PortableSetupService
from .targets import SetupTargets


SETUP_INSPECTIONS = MappingProxyType({HTTP_INVENTORY.kind: HTTP_BINDINGS.credentials.target_ids})

if SETUP_INSPECTIONS.keys() != {key.kind for key in MANAGED_TARGETS.kinds}:
    raise ValueError("Missing portable target inspection")


def create_portable_setup(database: Database, store: HttpBindings, *, clock: Callable[[], datetime]) -> PortableSetupService:
    targets = SetupTargets[TargetProposal, PendingTarget, TargetReview, BindingInput](http_setup(store))
    if targets.kinds != SETUP_INSPECTIONS.keys():
        raise ValueError("Missing portable target setup strategy")
    return PortableSetupService(database, targets, clock=clock)
