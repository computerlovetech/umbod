from typing import Protocol

from umbod_sdk.connector_init.models import InitPlan, InitRequest, ProjectSnapshot


class InitError(ValueError):
    pass


class ProjectFiles(Protocol):
    def inspect(self, request: InitRequest) -> ProjectSnapshot: ...

    def commit(self, plan: InitPlan) -> None: ...
