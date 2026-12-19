from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY, ManagedHttpTargetDeclaration
from umbod.core.connectors.portable.managed.target_inventory import TargetInventory


def http_inventory(*targets: ManagedHttpTargetDeclaration) -> TargetInventory:
    return TargetInventory((HTTP_INVENTORY.group(targets, ""),))
