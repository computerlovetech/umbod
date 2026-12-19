from umbod_sdk.connectors.api.manifest import MANIFEST_TARGETS

from .http_inventory import HTTP_INVENTORY
from .target_inventory import InventoryRegistry


MANAGED_TARGETS = InventoryRegistry((HTTP_INVENTORY,))
if {key.kind for key in MANAGED_TARGETS.kinds} != {item.kind for item in MANIFEST_TARGETS.declarations}:
    raise ValueError("Missing managed target inventory strategy")
