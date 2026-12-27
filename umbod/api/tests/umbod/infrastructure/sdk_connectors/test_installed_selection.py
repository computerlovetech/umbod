from json import dumps

import pytest

from umbod.core.connectors.sdk.installed.models import InstalledPackage, InstalledSelection
from umbod.infrastructure.sdk_connectors.installed_selection import InvalidInstalledSelection, parse_installed_selection


_PACKAGE = {"name": "example-tools", "dist_info": "/data/tools-1.dist-info", "directories": ["Zulu", "Beta"]}


def test_selection_normalizes_order_and_paths_without_changing_directory_spelling() -> None:
    document = dumps({"generation": 2**63 - 1, "packages": [
        _PACKAGE, {"name": "a", "dist_info": "/data//./a-1.dist-info", "directories": ["my_tool"]},
    ]})
    assert parse_installed_selection(document) == InstalledSelection(2**63 - 1, (
        InstalledPackage("a", "/data/a-1.dist-info", ("my_tool",)),
        InstalledPackage("example-tools", "/data/tools-1.dist-info", ("Beta", "Zulu")),
    ))


def test_empty_selection_at_byte_limit_is_explicit_deselection() -> None:
    document = dumps({"generation": 1, "packages": []}).ljust(65536)
    assert parse_installed_selection(document) == InstalledSelection(1, ())


@pytest.mark.parametrize("document", [
    "", "null", "[]", "{}", "[" * 60000,
    '{"generation":1,"packages":[]}'.ljust(65537),
    '{"generation":1,"generation":2,"packages":[]}',
    '{"generation":1,"packages":[{"name":"a","name":"b","dist_info":"/a","directories":["a"]}]}',
    '{"generation":1,"packages":[],"ignored":true}',
    '{"generation":1,"packages":{}}',
    *[dumps({"generation": value, "packages": []}) for value in (0, -1, 2**63, 1.0, True, "1", None)],
])
def test_invalid_document_never_becomes_deselection(document: str) -> None:
    with pytest.raises(InvalidInstalledSelection) as error:
        parse_installed_selection(document)
    assert not str(error.value)
    assert error.value.__context__ is None


@pytest.mark.parametrize("change", [
    {"name": name} for name in ("", "Not-Canonical", "a_b", "a.b", "-a", "x/y", "x ", "a--b")
] + [
    {"dist_info": path} for path in ("relative", "/a/../b", "/", "/x/*", "/a\x00", "/a\n", "//server/a")
] + [
    {"directories": items} for items in (
        [], "a", ["a", "A"], ["a", "a"], ["a-b"], ["a/b"], ["1a"], ["a" * 65],
        ["con"], ["Nul"], ["LPT9"], [3], [f"item{i}" for i in range(17)],
    )
] + [{"other": "secret"}])
def test_malformed_package_invalidates_whole_selection(change: dict[str, object]) -> None:
    with pytest.raises(InvalidInstalledSelection):
        parse_installed_selection(dumps({"generation": 1, "packages": [{**_PACKAGE, **change}]}))


@pytest.mark.parametrize("packages", [
    [_PACKAGE, {**_PACKAGE, "dist_info": "/other"}],
    [_PACKAGE, {**_PACKAGE, "name": "other", "dist_info": "/Data//tools-1.dist-info"}],
    [{**_PACKAGE, "name": f"p{i}", "dist_info": f"/p{i}"} for i in range(17)],
])
def test_duplicate_or_excess_packages_are_rejected(packages: list[dict[str, object]]) -> None:
    with pytest.raises(InvalidInstalledSelection):
        parse_installed_selection(dumps({"generation": 1, "packages": packages}))
