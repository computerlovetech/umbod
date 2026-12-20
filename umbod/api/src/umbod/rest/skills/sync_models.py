from typing import Literal

from pydantic import ConfigDict

from umbod.core.skills.configuration import ConfigurationVersion
from umbod.core.skills.sources import SkillImportConflict, SkillSourceReadFailure
from umbod.proxies import Model


class SkillSyncFailureDetail(Model):
    code: (
        SkillImportConflict | SkillSourceReadFailure | Literal["internal_server_error"]
    )


class SkillSyncFailureResponse(Model):
    detail: SkillSyncFailureDetail


class PrepareSkillSyncRequest(Model):
    model_config = ConfigDict(extra="forbid")

    expected_configuration_version: ConfigurationVersion
