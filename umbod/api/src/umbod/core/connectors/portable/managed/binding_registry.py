from .http_binding_store import HTTP_BINDINGS
from .inventory_store import INVENTORY_ROWS


BINDING_STORES = (HTTP_BINDINGS,)

if tuple(store.declarations for store in BINDING_STORES) != INVENTORY_ROWS:
    raise ValueError("Missing or duplicate managed binding storage")
