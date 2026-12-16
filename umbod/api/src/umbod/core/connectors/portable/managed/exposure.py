PORTABLE_SHARED_TOOL_EXPOSURE_MODES = frozenset(("direct", "deferred", "codemode"))


def supports_portable_tools(exposure_mode: str, auth_mode: str) -> bool:
    return auth_mode != "none" and exposure_mode in PORTABLE_SHARED_TOOL_EXPOSURE_MODES
