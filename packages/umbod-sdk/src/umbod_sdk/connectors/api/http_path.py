from unicodedata import category


_PATH_FORBIDDEN = frozenset("/\\%:?#")
_MAX_PATH_BYTES = 2 * 1024


def checked_path(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError("invalid_request")
    segments: list[str] = []
    size = max(0, len(value) - 1)
    for segment in value:
        if not isinstance(segment, str) or not segment or segment in (".", ".."):
            raise ValueError("invalid_request")
        if size + len(segment) > _MAX_PATH_BYTES:
            raise ValueError("limit_exceeded")
        if any(
            character in _PATH_FORBIDDEN
            or character.isspace()
            or category(character) in ("Cc", "Cf")
            for character in segment
        ):
            raise ValueError("invalid_request")
        try:
            size += len(segment.encode("utf-8"))
        except UnicodeError:
            raise ValueError("invalid_request") from None
        if size > _MAX_PATH_BYTES:
            raise ValueError("limit_exceeded")
        segments.append(segment)
    return tuple(segments)
