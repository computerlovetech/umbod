from io import StringIO

from yaml import SafeLoader, YAMLError, compose
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode


_STRING_TAG = "tag:yaml.org,2002:str"
_MAPPING_TAG = "tag:yaml.org,2002:map"
_MERGE_TAG = "tag:yaml.org,2002:merge"
_PYTHON_TAG_PREFIX = "tag:yaml.org,2002:python/"


def _is_delimiter(line: str) -> bool:
    return line.removesuffix("\r\n").removesuffix("\n").rstrip(" \t") == "---"


def _frontmatter_text(skill_md: bytes) -> str:
    try:
        text = skill_md.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("SKILL.md must be UTF-8") from error

    with StringIO(text) as document:
        if not _is_delimiter(document.readline()):
            raise ValueError("SKILL.md must start with YAML frontmatter")

        lines: list[str] = []
        for line in document:
            if _is_delimiter(line):
                return "".join(lines)
            lines.append(line)

    raise ValueError("SKILL.md frontmatter must end with ---")


def _reject_python_tags(root: Node) -> None:
    pending = [root]
    visited: set[int] = set()
    while pending:
        node = pending.pop()
        if id(node) in visited:
            continue
        visited.add(id(node))
        if node.tag.startswith(_PYTHON_TAG_PREFIX):
            raise ValueError(
                "SKILL.md frontmatter must not contain Python-specific YAML tags"
            )
        if isinstance(node, MappingNode):
            pending.extend(child for pair in node.value for child in pair)
        elif isinstance(node, SequenceNode):
            pending.extend(node.value)


def _frontmatter_fields(source: str) -> dict[str, Node]:
    try:
        root = compose(source, Loader=SafeLoader)
    except (YAMLError, RecursionError, ValueError) as error:
        raise ValueError("SKILL.md frontmatter must be valid YAML") from error

    if not isinstance(root, MappingNode) or root.tag != _MAPPING_TAG:
        raise ValueError("SKILL.md frontmatter must be a YAML mapping")

    _reject_python_tags(root)
    fields: dict[str, Node] = {}
    seen_keys: set[str] = set()
    for key, value in root.value:
        if not isinstance(key, ScalarNode):
            raise ValueError("SKILL.md frontmatter keys must be scalars")
        if key.tag == _MERGE_TAG:
            raise ValueError("SKILL.md frontmatter must not use YAML merge keys")
        if key.value in seen_keys:
            raise ValueError("SKILL.md frontmatter keys must be unique")
        seen_keys.add(key.value)
        if key.tag == _STRING_TAG:
            fields[key.value] = value
    return fields


def _required_text(fields: dict[str, Node], field: str) -> str:
    value = fields.get(field)
    if (
        not isinstance(value, ScalarNode)
        or value.tag != _STRING_TAG
        or not value.value.strip()
    ):
        raise ValueError(f"SKILL.md frontmatter {field} must be a nonblank string")
    return value.value


def read_skill_frontmatter(skill_md: bytes) -> tuple[str, str]:
    fields = _frontmatter_fields(_frontmatter_text(skill_md))
    return _required_text(fields, "name"), _required_text(fields, "description")
