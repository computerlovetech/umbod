from json import loads
from sys import stdin, stdout

from umbod.core.connectors.sdk.draft_validation.models import validated_manifest_snapshot
from umbod.core.connectors.sdk.ports import SdkExecutionError
from umbod.core.connectors.sdk.validation import check_manifest_handlers, manifest_snapshot, read_manifest

MAX_MANIFEST_FRAME_BYTES = 1024 * 1024
INVALID_MANIFEST_EXIT_CODE = 2


def main() -> int:
    payload = stdin.buffer.read(MAX_MANIFEST_FRAME_BYTES + 1)
    if len(payload) > MAX_MANIFEST_FRAME_BYTES:
        return INVALID_MANIFEST_EXIT_CODE
    try:
        manifest = read_manifest(loads(payload))
        check_manifest_handlers(manifest)
        snapshot = validated_manifest_snapshot(manifest)
        frame = manifest_snapshot(snapshot.model_dump()).encode("ascii")
    except (ValueError, SdkExecutionError):
        return INVALID_MANIFEST_EXIT_CODE
    if len(frame) > MAX_MANIFEST_FRAME_BYTES:
        return INVALID_MANIFEST_EXIT_CODE
    stdout.buffer.write(frame)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
