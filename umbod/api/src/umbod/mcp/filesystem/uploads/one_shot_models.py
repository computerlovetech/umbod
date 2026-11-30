from uuid import UUID

from pydantic import ConfigDict

from umbod.core.filesystem.models import InputName
from umbod.proxies import Model

from ..inline_content import InlineContent
from ..nodes.models import FilesystemNodeMetadata


class UploadCommand(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    parent_id: UUID
    name: InputName
    metadata: FilesystemNodeMetadata
    content: InlineContent
