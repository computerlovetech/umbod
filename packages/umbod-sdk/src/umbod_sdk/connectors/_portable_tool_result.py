_FAILURE_CODES = (
    "invalid_input",
    "not_found",
    "conflict",
    "dependency_unavailable",
    "rate_limited",
    "permission_denied",
    "business_rule_rejected",
)


def _checked_code(code: str) -> str:
    if type(code) is not str or code not in _FAILURE_CODES:
        raise ValueError("Invalid portable tool failure code")
    return code


class ToolFailure:
    def __init__(self, *, code: str) -> None:
        self.code = _checked_code(code)


def _export_tool_result(result: object) -> list[object]:
    if type(result) is ToolFailure:
        return ["failure", _checked_code(result.code)]
    return ["success", result]
