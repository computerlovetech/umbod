from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic_monty import AsyncMontySession, CollectStreams, MountDir

from umbod.core.connectors.sdk.source import SourceBundle


@contextmanager
def source_mount(bundle: SourceBundle) -> Iterator[MountDir | None]:
    if not bundle.files:
        yield None
        return
    with TemporaryDirectory() as directory:
        root = Path(directory)
        for name, text in bundle.files:
            (root / name).write_bytes(text.encode("utf-8"))
        with MountDir(host_path=root, virtual_path="/bundle", mode="read-only") as mount:
            yield mount


@dataclass(frozen=True, slots=True)
class SourceFeed:
    session: AsyncMontySession
    mount: MountDir | None
    output: CollectStreams | Callable[[Literal["stdout", "stderr"], str], None]

    async def __call__(self, code: str, inputs: dict[str, object]) -> object:
        return await self.session.feed_run(
            code, inputs=inputs, mount=self.mount, cwd=self.mount.virtual_path if self.mount else "/",
            print_callback=self.output,
        )
