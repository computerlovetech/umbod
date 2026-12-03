from pydantic import ConfigDict, field_validator

from umbod.proxies import Model


class SimulatedUserIdentity(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: str
    email: str
    name: str
    membership_claim: str
    required_membership: str
    simulated_admin: bool

    @field_validator("membership_claim")
    @classmethod
    def validate_membership_claim(cls, value: str) -> str:
        if value in {"iss", "sub", "email", "name"}:
            raise ValueError("Development membership claim must not overwrite identity claims")
        return value
