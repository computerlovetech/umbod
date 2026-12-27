from hashlib import sha256
from typing import Any

import pytest

from umbod.core.connectors.sdk.source import (
    InvalidConnectorSource,
    SourceBundle,
    as_bundle,
    decode_source,
    encode_source,
    make_source,
    source_digest,
)


_ENTRY = "é\r\n"
_PAYLOAD = r'[1,"\u00e9\r\n",[["A.txt","\n"],["helper.py","x=1"]]]'
_BUNDLE_DIGEST = "35eb943600e96ff60f0cbecda80938a77d4a8c27024e7049d8de6de7b490a133"


def test_sorted_detached_files_have_a_fixed_storage_and_digest_vector() -> None:
    files = {"helper.py": "x=1", "A.txt": "\n"}
    source = make_source(_ENTRY, files)
    files.clear()
    assert source == make_source(_ENTRY, {"A.txt": "\n", "helper.py": "x=1"})
    assert as_bundle(source).files == (("A.txt", "\n"), ("helper.py", "x=1"))
    assert _ENTRY.strip() not in repr(source) and "x=1" not in repr(source)
    assert encode_source(source) == _PAYLOAD
    assert source_digest(source).hex() == _BUNDLE_DIGEST
    assert decode_source(_PAYLOAD, _BUNDLE_DIGEST) == source


@pytest.mark.parametrize(("entry", "digest"), [
    (_ENTRY, "64da669b12bbeda0ca8f2840891bd8834e5b8206f24c7703e20ac1d472612b0e"),
    (_PAYLOAD, "d3d1dd97b0eb1f885348c9d8a48c29d28f9b028b2da507bb6a455496bf261325"),
])
def test_no_extras_preserves_raw_storage_even_for_a_valid_envelope(entry: str, digest: str) -> None:
    assert make_source(entry, {}) == entry
    assert encode_source(as_bundle(entry)) == entry
    assert source_digest(as_bundle(entry)).hex() == digest
    assert decode_source(entry, digest) == entry


@pytest.mark.parametrize("files", [
    {"A.txt": "\r\n", "helper.py": "x=1"}, {"a.txt": "\n", "helper.py": "x=1"},
    {"A.txt": "\n", "helper.py": "x=2"}, {"A.txt": "\n", "other.py": "x=1"},
])
def test_renamed_or_edited_file_invalidates_the_receipt(files: dict[str, str]) -> None:
    source = make_source(_ENTRY, files)
    assert source_digest(source).hex() != _BUNDLE_DIGEST
    with pytest.raises(InvalidConnectorSource):
        decode_source(encode_source(source), _BUNDLE_DIGEST)


@pytest.mark.parametrize("name", [
    "", "a" * 62 + ".py", "_a.py", "1.py", "é.py", "a.PY", "a.bin", "a.b.py", "a.py\n",
    "../a.py", "a/b.py", "a\\b.py", "./a.py", "/a.py", "a-.txt", "a.txt ", "a:1.json",
    "CoNnEcToR.py", "CLASS.py", "True.py", "mAtch.py", "UmBod.py", "umbod_private.py",
    "umbod_sdk.py", "umbod_http_binding.py", "builtins.py", "Open.py", "ValueError.py",
    "JSON.py", "sqlite3.py", "pathLib.py", "sys.py", "monty.py", "pydantic_monty.py",
    "con.txt", "PRN.json", "aux.py", "nUl.txt", "com1.txt", "LpT9.py",
])
def test_unsafe_or_shadowing_filename_is_rejected(name: str) -> None:
    with pytest.raises(InvalidConnectorSource):
        make_source("entry", {name: "private"})


def test_maximum_file_count_and_name_length_allow_unparsed_contents() -> None:
    files = {f"data_{index}.txt": "" for index in range(13)}
    files["a" * 61 + ".py"] = "syntax error!"
    files["json.json"] = "not JSON"
    assert dict(as_bundle(make_source("not Python!", files)).files) == files
    with pytest.raises(InvalidConnectorSource):
        make_source("entry", {**files, "extra.txt": ""})


def test_total_utf8_budget_includes_entry_and_accepts_expanded_storage() -> None:
    data = "\x01" * 65532
    source = make_source(_ENTRY, {"data.txt": data})
    assert decode_source(encode_source(source), source_digest(source).hex()) == source
    with pytest.raises(InvalidConnectorSource):
        make_source(_ENTRY, {"data.txt": data + "a"})


@pytest.mark.parametrize(("entry", "files"), [
    (None, {}), (True, {}), ("", {}), (" \t\n", {}), ("x\0", {}), ("\ud800", {}), pytest.param("é" * 32769, {}, id="oversized-entry"),
    ("private", None), ("private", []), ("private", {1: ""}), ("private", {"a.txt": None}),
    ("private", {"a.txt": b"data"}), ("private", {"a.txt": "\udfff"}), ("private", {"a.txt": "\0"}),
    ("private", {"a.txt": "one", "A.txt": "two"}),
])
def test_invalid_sources_do_not_disclose_contents(entry: Any, files: Any) -> None:
    with pytest.raises(InvalidConnectorSource) as error:
        make_source(entry, files)
    assert "private" not in str(error.value)
    assert error.value.__context__ is None


@pytest.mark.parametrize("files", [[], (["a.txt", "x"],), (("a.txt",),), (("a.txt", "x"), ("a.txt", "y"))])
def test_direct_construction_and_revalidation_reject_mutable_or_invalid_pairs(files: Any) -> None:
    with pytest.raises(InvalidConnectorSource):
        SourceBundle("entry", files)
    bundle = SourceBundle("entry", ())
    object.__setattr__(bundle, "files", files)
    with pytest.raises(InvalidConnectorSource):
        as_bundle(bundle)
    with pytest.raises(InvalidConnectorSource):
        source_digest(bundle)


@pytest.mark.parametrize("payload", [
    "not json", pytest.param("[" * 2000, id="excessive-nesting"), "{}", '[1,"entry",[]]', '[true,"entry",[["a.txt",""]]]',
    '[1.0,"entry",[["a.txt",""]]]', '[2,"entry",[["a.txt",""]]]', '[1,"entry",{"a.txt":""}]',
    """[1,"entry",[["icon.svg","<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 1 1'><script/></svg>"]]]""",
    '[1,"entry",[["a.txt"]]]', '[1,"entry",[["a.txt",""],["a.txt",""]]]',
    '[1,"entry",[["A.txt",""],["a.txt",""]]]', '[1,"entry",[["b.txt",""],["a.txt",""]]]',
    '[1, "entry",[["a.txt",""]]]', '[1,"entry",[["os.py",""]]]', '[1,"entry",[["a.txt",false]]]',
    r'[1,"\ud800",[["a.txt",""]]]', r'[1,"\u0061",[["a.txt",""]]]', pytest.param(' ' * 524289, id="oversized-payload"),
])
def test_matching_multi_file_digest_cannot_authorize_malformed_or_noncanonical_storage(payload: str) -> None:
    digest = sha256(b"\xffumbod-source-v1:" + payload.encode("ascii")).hexdigest()
    with pytest.raises(InvalidConnectorSource):
        decode_source(payload, digest)
