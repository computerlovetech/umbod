from collections.abc import Mapping
from dataclasses import dataclass, field
from hashlib import sha256
from json import dumps, loads

from umbod_sdk.connector_sources.assets import MAX_DRAFT_SOURCE_BYTES as MAX_DRAFT_SOURCE_BYTES
from umbod_sdk.connector_sources.assets import MAX_EXTRA_FILES, validate_source_files

_MAX_PAYLOAD_BYTES = 512 * 1024
_DOMAIN = b"\xffumbod-source-v1:"


class InvalidConnectorSource(ValueError):
    pass


def _utf8(text: str) -> bytes:
    if type(text) is not str:
        raise InvalidConnectorSource
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        failure = InvalidConnectorSource()
    raise failure


@dataclass(frozen=True, slots=True)
class SourceBundle:
    entry: str = field(repr=False)
    files: tuple[tuple[str, str], ...] = field(repr=False)

    def __post_init__(self) -> None:
        if type(self.files) is not tuple or len(self.files) > MAX_EXTRA_FILES:
            raise InvalidConnectorSource
        if not all(type(pair) is tuple and len(pair) == 2 and type(pair[0]) is str for pair in self.files):
            raise InvalidConnectorSource
        files = dict(self.files)
        if len(files) != len(self.files):
            raise InvalidConnectorSource
        try:
            validate_source_files(self.entry, files)
        except ValueError:
            failure = InvalidConnectorSource()
        else:
            object.__setattr__(self, "files", tuple(sorted(self.files)))
            return
        raise failure


type ConnectorSource = str | SourceBundle


def make_source(entry: str, files: Mapping[str, str]) -> ConnectorSource:
    if not isinstance(files, Mapping) or len(files) > MAX_EXTRA_FILES:
        raise InvalidConnectorSource
    bundle = SourceBundle(entry, tuple(files.items()))
    return bundle if bundle.files else bundle.entry


def as_bundle(source: ConnectorSource) -> SourceBundle:
    if type(source) is SourceBundle:
        return SourceBundle(source.entry, source.files)
    return SourceBundle(source, ())


def encode_source(source: ConnectorSource) -> str:
    return _encode_bundle(as_bundle(source))


def _encode_bundle(bundle: SourceBundle) -> str:
    if not bundle.files:
        return bundle.entry
    return dumps([1, bundle.entry, bundle.files], ensure_ascii=True, separators=(",", ":"))


def source_digest(source: ConnectorSource) -> bytes:
    if type(source) is not str:
        bundle = as_bundle(source)
        if bundle.files:
            return _bundle_digest(_encode_bundle(bundle))
        source = bundle.entry
    return sha256(_utf8(source)).digest()


def _bundle_digest(payload: str) -> bytes:
    return sha256(_DOMAIN + payload.encode("ascii")).digest()


def _parse_payload(text: str) -> SourceBundle:
    try:
        payload = loads(text)
    except (ValueError, RecursionError):
        payload = []
    if type(payload) is not list or len(payload) != 3:
        raise InvalidConnectorSource
    version, entry, files = payload
    if type(version) is not int or version != 1 or type(files) is not list or not 1 <= len(files) <= MAX_EXTRA_FILES:
        raise InvalidConnectorSource
    if not all(type(pair) is list and len(pair) == 2 for pair in files):
        raise InvalidConnectorSource
    bundle = SourceBundle(entry, tuple((name, content) for name, content in files))
    if _encode_bundle(bundle) != text:
        raise InvalidConnectorSource
    return bundle


def decode_source(text: str, expected_sha256: str) -> ConnectorSource:
    if type(text) is not str or len(text) > _MAX_PAYLOAD_BYTES or type(expected_sha256) is not str:
        raise InvalidConnectorSource
    if source_digest(text).hex() == expected_sha256:
        return make_source(text, {})
    if not text.isascii() or _bundle_digest(text).hex() != expected_sha256:
        raise InvalidConnectorSource
    return _parse_payload(text)
