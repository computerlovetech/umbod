from typing import cast

from pydantic import Field as ModelField

from umbod.core.persistence import BooleanCodec, Field, IntegerCodec, KeyCodec, RowCodec, Table, TableIdentity, TextCodec
from umbod.proxies import Model

SYSTEM_ISSUER = "urn:umbod:installed"
SYSTEM_SUBJECT = "startup-reconciliation"


class FenceKey(Model):
    singleton: str


class FenceRow(FenceKey):
    generation: int = ModelField(gt=0)
    selection_sha256: str
    snapshot_sha256: str


class InstallationKey(Model):
    name: str = ModelField(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    directory: str = ModelField(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")


class InstallationRow(InstallationKey):
    draft_id: str
    connector_id: str
    generation: int = ModelField(gt=0)
    selected: bool
    status: str
    candidate_id: str
    candidate_sha256: str


_FENCE = TableIdentity("sdk_installed_fence")
SINGLETON = Field[FenceRow, str](_FENCE, "singleton", TextCodec())
_FENCE_KEY = cast(tuple[Field[FenceRow, object], ...], (SINGLETON,))
FENCE = Table(
    _FENCE,
    RowCodec(FenceRow, (*_FENCE_KEY,
        Field(_FENCE, "generation", IntegerCodec()),
        Field(_FENCE, "selection_sha256", TextCodec()),
        Field(_FENCE, "snapshot_sha256", TextCodec()),
    )),
    KeyCodec(FenceKey, _FENCE_KEY),
)


_INSTALLATIONS = TableIdentity("sdk_installed_connectors")
NAME = Field[InstallationRow, str](_INSTALLATIONS, "name", TextCodec())
DIRECTORY = Field[InstallationRow, str](_INSTALLATIONS, "directory", TextCodec())
DRAFT_ID = Field[InstallationRow, str](_INSTALLATIONS, "draft_id", TextCodec())
CONNECTOR_ID = Field[InstallationRow, str](_INSTALLATIONS, "connector_id", TextCodec())
SELECTED = Field[InstallationRow, bool](_INSTALLATIONS, "selected", BooleanCodec())
_KEY = cast(tuple[Field[InstallationRow, object], ...], (NAME, DIRECTORY))
INSTALLATIONS = Table(
    _INSTALLATIONS,
    RowCodec(InstallationRow, (*_KEY, DRAFT_ID, CONNECTOR_ID,
        Field(_INSTALLATIONS, "generation", IntegerCodec()), SELECTED,
        Field(_INSTALLATIONS, "status", TextCodec()),
        Field(_INSTALLATIONS, "candidate_id", TextCodec()),
        Field(_INSTALLATIONS, "candidate_sha256", TextCodec()),
    )),
    KeyCodec(InstallationKey, _KEY),
)
