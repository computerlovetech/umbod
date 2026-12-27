import re
from io import StringIO
from math import isfinite
from xml.etree import ElementTree

_NAMESPACE = "http://www.w3.org/2000/svg"
_GEOMETRY = {
    "svg": {"viewBox", "width", "height"},
    "g": set(),
    "path": {"d"},
    "rect": {"x", "y", "width", "height", "rx", "ry"},
    "circle": {"cx", "cy", "r"},
    "ellipse": {"cx", "cy", "rx", "ry"},
    "line": {"x1", "y1", "x2", "y2"},
    "polygon": {"points"},
    "polyline": {"points"},
}
_PAINT = {"fill", "stroke", "stroke-width", "fill-rule", "stroke-linecap", "stroke-linejoin"}
_COLORS = {
    "none", "black", "silver", "gray", "white", "maroon", "red", "purple", "fuchsia",
    "green", "lime", "olive", "yellow", "navy", "blue", "teal", "aqua", "orange", "transparent",
}
_HEX = re.compile(r"#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})")
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_COMMAND = re.compile(r"([MmLlHhVvCcSsQqTtAaZz])")
_ARITY = {"m": 2, "l": 2, "h": 1, "v": 1, "c": 6, "s": 4, "q": 4, "t": 2, "a": 7}


def _numbers(value: str) -> list[float]:
    numbers: list[float] = []
    position = 0
    for match in _NUMBER.finditer(value):
        separator = value[position:match.start()]
        if separator and not (numbers and re.fullmatch(r" *, *| +", separator)):
            raise ValueError("Invalid SVG separator")
        if position and not separator and match[0][0] not in "+-.":
            raise ValueError("Invalid SVG number")
        number = float(match[0])
        if not isfinite(number):
            raise ValueError("Invalid SVG number")
        numbers.append(number)
        position = match.end()
    if position != len(value):
        raise ValueError("Invalid SVG geometry")
    return numbers


def _valid_path(value: str) -> bool:
    if not value.startswith(("M", "m")):
        return False
    parts = _COMMAND.split(value)
    for command, args in zip(parts[1::2], parts[2::2], strict=True):
        kind = command.lower()
        values = _numbers(args.strip(" "))
        if kind == "z":
            if values:
                return False
            continue
        if not values or len(values) % _ARITY[kind]:
            return False
        if kind == "a" and any(flag not in (0, 1) for offset in (3, 4) for flag in values[offset::7]):
            return False
    return True


def _valid_attribute(name: str, value: str) -> bool:
    match name:
        case "fill" | "stroke":
            return value in _COLORS or bool(_HEX.fullmatch(value))
        case "stroke-linecap":
            return value in {"butt", "round", "square"}
        case "stroke-linejoin":
            return value in {"miter", "round", "bevel"}
        case "fill-rule":
            return value in {"evenodd", "nonzero"}
        case "d":
            return _valid_path(value)
    numbers = _numbers(value)
    if name == "viewBox":
        return len(numbers) == 4 and numbers[2] > 0 and numbers[3] > 0
    if name == "points":
        return len(numbers) >= 4 and len(numbers) % 2 == 0
    return len(numbers) == 1 and (name not in {"width", "height", "rx", "ry", "r", "stroke-width"} or numbers[0] >= 0)


def _validate_element(element: ElementTree.Element, depth: int) -> None:
    name = element.tag.removeprefix(f"{{{_NAMESPACE}}}")
    if name not in _GEOMETRY or (depth == 1) != (name == "svg"):
        raise ValueError("Invalid SVG element")
    if len(element) and name not in {"svg", "g"}:
        raise ValueError("Invalid SVG children")
    if (element.text or "").strip() or (element.tail or "").strip():
        raise ValueError("Unexpected SVG text")
    if name == "svg" and "viewBox" not in element.attrib:
        raise ValueError("Missing SVG viewBox")
    for attribute, value in element.attrib.items():
        if attribute not in _GEOMETRY[name] | _PAINT or not _valid_attribute(attribute, value.strip(" ")):
            raise ValueError("Invalid SVG attribute")


def validate_icon(content: str) -> None:
    if len(content.encode("utf-8")) > 16 * 1024 or any(token in content for token in ("<!", "<?", "&")):
        raise ValueError("Expected static SVG of at most 16 KiB")
    depth = count = 0
    try:
        for event, item in ElementTree.iterparse(StringIO(content), events=("start-ns", "start", "end")):
            if event == "start-ns":
                if depth or item != ("", _NAMESPACE):
                    raise ValueError("Invalid SVG namespace")
            elif event == "start":
                depth += 1
                count += 1
                if depth > 8 or count > 128:
                    raise ValueError("SVG complexity limit exceeded")
                if depth == 1 and item.tag != f"{{{_NAMESPACE}}}svg":
                    raise ValueError("Expected SVG namespace root")
            else:
                _validate_element(item, depth)
                depth -= 1
    except ElementTree.ParseError:
        raise ValueError("Malformed SVG") from None
