from collections import Counter
from threading import Lock
from typing import Literal, get_args


RefreshOutcome = Literal[
    "direct_use", "attempt", "success", "unsupported", "denied", "uncertain", "temporary",
    "reconnect_required", "changed", "conflict", "joined",
]


class RefreshMetrics:
    def __init__(self) -> None:
        self._counts: Counter[RefreshOutcome] = Counter(dict.fromkeys(get_args(RefreshOutcome), 0))
        self._lock = Lock()

    def record(self, outcome: RefreshOutcome) -> None:
        with self._lock:
            if outcome not in self._counts:
                raise ValueError("Invalid renewal outcome")
            self._counts[outcome] += 1

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)


refresh_metrics = RefreshMetrics()
