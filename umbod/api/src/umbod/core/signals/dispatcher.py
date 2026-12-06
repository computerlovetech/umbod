from threading import Lock
from typing import Generic, TypeVar

from .ports import SignalFailureHandler, SignalReceiver

EventT = TypeVar("EventT")


class Signal(Generic[EventT]):
    def __init__(self, failure_handler: SignalFailureHandler) -> None:
        self._failure_handler = failure_handler
        self._receivers: dict[str, SignalReceiver[EventT]] = {}
        self._failure_count_lock = Lock()
        self._unreported_receiver_failures = 0

    @property
    def unreported_receiver_failures(self) -> int:
        with self._failure_count_lock:
            return self._unreported_receiver_failures

    def connect(self, receiver_name: str, receiver: SignalReceiver[EventT]) -> None:
        if receiver_name in self._receivers:
            if self._receivers[receiver_name] is receiver:
                return
            raise ValueError(f"Signal receiver name already registered: {receiver_name}")
        self._receivers[receiver_name] = receiver

    def is_connected(self, receiver_name: str) -> bool:
        return receiver_name in self._receivers

    def send(self, event: EventT) -> None:
        for receiver_name, receiver in tuple(self._receivers.items()):
            try:
                receiver(event)
            except Exception as error:
                self._report_receiver_failure(receiver_name, error)

    def _report_receiver_failure(self, receiver_name: str, error: Exception) -> None:
        try:
            self._failure_handler.handles(receiver_name, error)
        except Exception:
            with self._failure_count_lock:
                self._unreported_receiver_failures += 1
