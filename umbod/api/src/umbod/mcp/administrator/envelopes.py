from pydantic import ConfigDict

from umbod.proxies import Model


class AdminResponse[Payload](Model):
    result: Payload


class OperationResult[Operation: str, Payload](Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: Operation
    result: Payload
