from .models import Blocked, Direct, Fresh, Present, Recovered, Requirement, Started
from .ports import EligibilityProbes, InteractionLifecycle
from .selection import select


class HumanInteractionService:
    async def begin[T](
        self,
        requirement: Requirement,
        lifecycle: InteractionLifecycle[T],
        probes: EligibilityProbes,
    ) -> Direct | Blocked | Recovered[T] | Started[T]:
        attempt = await lifecycle.recover()
        if not isinstance(attempt, Fresh):
            return attempt

        decision = select(requirement, probes)
        if isinstance(decision, Present):
            return Started(await lifecycle.start(decision.mechanism))
        return decision
