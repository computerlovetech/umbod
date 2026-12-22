import json
from dataclasses import dataclass
from uuid import UUID

from ..models import Principal
from .models import ChangeKind


@dataclass(frozen=True)
class Subscription:
    user: Principal
    kind: ChangeKind
    node_id: UUID

    def binding(self) -> bytes:
        return json.dumps([1, self.user.issuer, self.user.id, self.kind.value, str(self.node_id)]).encode()
