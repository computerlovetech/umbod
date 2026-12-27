from typing import Protocol

from ..source import ConnectorSource
from .models import InstalledPackage


class InstalledReader(Protocol):
    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]: ...
