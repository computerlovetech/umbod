from contextlib import AbstractAsyncContextManager
from typing import Protocol


class TargetStrategy[Invocation, Dispatch](Protocol):
    def open(self, invocation: Invocation, /) -> AbstractAsyncContextManager[Dispatch]: ...
