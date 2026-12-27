import pytest

from umbod_sdk.connector_sources.assets import validate_file_names, validate_source_files

_OPEN = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
_ICON = _OPEN + '<g fill="#aef"><path d="M1 1L4,3l-2-.5Z" stroke="none"/></g></svg>'


def test_icon_counts_toward_file_and_utf8_budgets() -> None:
    icon = _ICON.ljust(16 * 1024)
    files = {f"file{i}.txt": "" for i in range(14)} | {"icon.svg": icon}
    validate_file_names((*files, "connector.py"))
    validate_source_files("é" * (24 * 1024), files)
    with pytest.raises(ValueError, match="64 KiB"):
        validate_source_files("é" * (24 * 1024) + "x", files)
    with pytest.raises(ValueError, match="files"):
        validate_source_files("entry", files | {"extra.txt": ""})
    with pytest.raises(ValueError, match="16 KiB"):
        validate_source_files("entry", {"icon.svg": icon + " "})


@pytest.mark.parametrize("names", [
    (), ("icon.svg",), ("connector.py", "connector.py"), ("Connector.py",),
    ("connector.py", "ICON.svg"), ("connector.py", "icon.SVG"), ("connector.py", "other.svg"),
    ("connector.py", "./icon.svg"), ("connector.py", "icon.svg", "icon.svg"),
    ("connector.py", "data.txt", "DATA.txt"), ("connector.py", "sys.py"),
])
def test_descriptor_rejects_aliases_and_invalid_entries(names: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match="source|module"):
        validate_file_names(names)


@pytest.mark.parametrize("entry", ["", " ", "bad\0text", "\ud800", pytest.param("a" * 65537, id="oversized")])
def test_single_file_does_not_skip_validation(entry: str) -> None:
    with pytest.raises(ValueError, match="Source|source"):
        validate_source_files(entry, {})


@pytest.mark.parametrize("svg", [
    "", "<svg/>", _OPEN, _ICON.replace("viewBox", "width"), _ICON.replace("16 16", "-1 16"),
    _ICON.replace("16 16", "1e999 16"), _ICON.replace("16 16", "16 0"), _ICON.replace("16 16", "NaN 1"),
    _ICON.replace("2000/svg", "other"), _ICON.replace("<g ", '<g xmlns:x="urn:foreign" '),
    _ICON.replace("<g ", '<g onclick="alert(1)" '), _ICON.replace("#aef", "url(https://example.test)"),
    _ICON.replace("#aef", "url(#local)"), _ICON.replace("#aef", "currentColor"), _ICON.replace("#aef", "&#35;abc"),
    '<?xml-stylesheet href="file:///private"?>' + _ICON,
    '<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///private">]>' + _ICON.replace("#aef", "&x;"),
    _OPEN + "<g>" * 8 + "</g>" * 8 + "</svg>", _OPEN + "<g/>" * 128 + "</svg>",
    *(_OPEN + item + "</svg>" for item in (
        "<script/>", "<style/>", "<animate/>", "<foreignObject/>", "<svg/>", "<text>secret</text>",
        "<g>unexpected text</g>", '<rect style="fill:red"/>', '<image href="https://example.test"/>',
        '<use href="#id"/>', '<path d="M 0 0 L 1"/>', '<circle r="1e9999"/>', '<g xmlns="urn:foreign"/>',
        '<g xmlns=""/>', '<g xml:base="https://example.test"/>', '<path d="url(#id)"/>',
    )),
])
def test_unsafe_or_malformed_icon_is_not_a_source_file(svg: str) -> None:
    with pytest.raises(ValueError, match="SVG"):
        validate_source_files("entry", {"icon.svg": svg})


def test_valid_static_geometry_and_exact_limits() -> None:
    shapes = (
        '<circle cx="8" cy="8" r="7" fill="red"/><ellipse rx="2" ry="3"/>'
        '<rect width="15" height="14" rx="1"/><polygon points="0,0 1,1 2,0"/>'
        '<line x1="0" x2="8" stroke="#abcdef" stroke-width=".5"/><polyline points="0,1 1,0"/>'
    )
    validate_source_files("entry", {"icon.svg": _OPEN + "<g>" * 6 + shapes + "</g>" * 6 + "<g/>" * 115 + "</svg>"})
