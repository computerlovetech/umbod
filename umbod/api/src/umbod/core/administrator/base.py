from pydantic import ConfigDict

from umbod.proxies import Model


class AdministratorModel(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)
