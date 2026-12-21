from pydantic import ConfigDict

from umbod.proxies import Model


class SetupContract(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
