from collections.abc import Callable

from .models import Blocked, Direct, Eligibility, Fresh, Present, Recovered, Requirement, Started
from .ports import InteractionLifecycle
from .selection import select


class HumanInteractionService:
    async def begin[T](
        self,
        requirement: Requirement,
        lifecycle: InteractionLifecycle[T],
        eligibility: Callable[[], Eligibility],
    ) -> Direct | Blocked | Recovered[T] | Started[T]:
        attempt = await lifecycle.recover()
        if not isinstance(attempt, Fresh):
            return attempt

        evidence = Eligibility() if requirement is Requirement.NONE else eligibility()
        decision = select(requirement, evidence)
        if isinstance(decision, Present):
            return Started(await lifecycle.start(decision.mechanism))
        return decision
